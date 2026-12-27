"""GotMaple.ca bridge - the connection to gotmaple.ca's MeshCore backbone (no tkinter), so it can be tested on its own.

It speaks the same WebSocket protocol as GotMaple's browser host page and host script (hub/mesh/consumers.py there):
  -> {"type": "auth", "key": "gmh_..."}        first message: the host key from the MeshCore tab on gotmaple.ca
  <- {"type": "authed", "community": name}
  -> {"type": "hello", "radio": {public_key, name, freq_khz, bw_hz, sf, cr}}    read from the radio itself
  <- {"type": "welcome", ...} or {"type": "setup_needed"}
  -> {"type": "rx", "raw": base64, "snr": float, "rssi": int}   every packet the radio hears (the server decides what to relay)
  <- {"type": "tx", "raw": base64}                              send this packet out unchanged
  -> {"type": "sent", "ok": bool}                               after each tx
  -> {"type": "ping"} every 15 s (45 s of silence = offline);  -> {"type": "radio_lost"} when the radio goes away
The server closes with 4403 (key unknown or deleted), 4409 (the same radio connected somewhere else) or 4408 (silence)."""
import base64
import json
import queue
import threading
import time

DEFAULT_URL = "wss://gotmaple.ca/ws/mesh/host/"
PING_EVERY = 15                    # seconds; the server drops a host after 45 s of silence
TX_PER_MINUTE = 20                 # the most packets the backbone may send out over this radio in a minute (the server's own cap too)
MAX_SEND_BYTES = 174               # the companion's CMD_SEND_RAW_PACKET limit
BACKOFF = (5, 15, 30, 60, 120, 300)   # seconds before reconnecting after a dropped connection, longer each time it fails
STEADY_AFTER = 60                  # seconds connected before a drop counts as a fresh one, so the wait starts at 5 s again (a site update)
OUTBOX_MAX = 200                   # packets waiting to go up; more than that (the link is slow) and the oldest are dropped
CLOSE_REASONS = {4403: "gotmaple.ca refused the host key (wrong, deleted, or this account may not host yet)",
                 4409: "this radio was connected to the backbone from somewhere else, which took over",
                 4408: "gotmaple.ca heard nothing for 45 seconds"}
STOP_CODES = (4403, 4409)          # retrying these can't help: the bridge stops until the settings change


def radio_hello(info):
    """The radio's own answer to .infos -> the 'hello' it introduces itself with, or None when something is missing.
    mcIRC reads the frequency in MHz and the bandwidth in kHz; gotmaple.ca wants kHz and Hz."""
    try:
        key = str(info["public_key"]).lower()
        int(key, 16)
        hello = {"public_key": key, "name": str(info.get("name", ""))[:40], "freq_khz": round(float(info["radio_freq"]) * 1000),
                 "bw_hz": round(float(info["radio_bw"]) * 1000), "sf": int(info["radio_sf"]), "cr": int(info["radio_cr"])}
    except (KeyError, TypeError, ValueError):
        return None
    return hello if len(key) == 64 else None


def rx_message(pkt):
    """A packet mcIRC's listener heard (on_packet: 'packet' hex, 'snr', 'rssi') -> the 'rx' message, or None if it has no bytes."""
    try: raw = bytes.fromhex(pkt.get("packet") or "")
    except (TypeError, ValueError): return None
    if not raw: return None
    msg = {"type": "rx", "raw": base64.b64encode(raw).decode()}
    if isinstance(pkt.get("snr"), (int, float)): msg["snr"] = float(pkt["snr"])
    if isinstance(pkt.get("rssi"), (int, float)): msg["rssi"] = int(pkt["rssi"])
    return msg


def tx_packet(msg):
    """A 'tx' message -> the packet's bytes, or None when it isn't one the radio can send."""
    try: raw = base64.b64decode(msg.get("raw") or "", validate=True)
    except (ValueError, TypeError): return None
    return raw if 1 < len(raw) <= MAX_SEND_BYTES else None


class TxLimit:
    """At most TX_PER_MINUTE packets sent out in any 60 seconds; the rest are dropped, never kept for later."""
    def __init__(self, per_minute=TX_PER_MINUTE, clock=time.monotonic):
        self.per_minute, self.clock, self.times = per_minute, clock, []

    def allow(self):
        now = self.clock()
        self.times = [t for t in self.times if now - t < 60]
        if len(self.times) >= self.per_minute: return False
        self.times.append(now)
        return True


def default_connect(url, timeout):
    """A WebSocket to gotmaple.ca (the websocket-client package: pip install websocket-client)."""
    import websocket
    return websocket.create_connection(url, timeout=timeout, header=["User-Agent: mcIRC gotmaple_bridge"])


class Session(threading.Thread):
    """Keeps one host connection open on its own thread: signs in, introduces the radio, sends what it hears, hands each 'tx' to
    on_tx(raw), pings, and reconnects (waiting longer each time) after a dropped connection.  events(kind, detail) reports what happens:
    'live' (welcome dict), 'setup' (the radio isn't on the backbone yet), 'down' (why), 'stopped' (why: a key the server refused ...).
    events and on_tx are called on this thread: the addon passes them on to the GUI thread itself."""

    def __init__(self, url, key, hello, events, on_tx, connect=default_connect, sleep=time.sleep, clock=time.monotonic):
        super().__init__(daemon=True, name="gotmaple-bridge")
        self.url, self.key, self.hello = url, key, hello
        self.events, self.on_tx, self.connect, self.sleep, self.clock = events, on_tx, connect, sleep, clock
        self.outbox = queue.Queue()
        self.stop_evt = threading.Event()
        self.live = False
        self.live_since = None                       # when the backbone welcomed this radio (clock), None while it hasn't
        self.ws = None
        self.send_lock = threading.Lock()

    # ---- from the GUI thread ----
    def post(self, msg):
        """Queue a message to send ('rx' or 'sent'); only while the backbone knows this radio.  A full outbox drops the oldest."""
        if not self.live: return False
        if self.outbox.qsize() >= OUTBOX_MAX:
            try: self.outbox.get_nowait()
            except queue.Empty: pass
        self.outbox.put(msg)
        return True

    def stop(self, radio_lost=False):
        """Close the connection (telling the server the radio went away, when it did) and end the thread."""
        if radio_lost and self.live:
            try: self._send({"type": "radio_lost"})
            except Exception: pass
        self.live = False
        self.stop_evt.set()
        ws = self.ws
        if ws is not None:
            try: ws.close()
            except Exception: pass

    # ---- the thread ----
    def run(self):
        tries = 0
        while not self.stop_evt.is_set():
            code = None
            self.live_since = None
            try:
                code = self._session()
                tries = 0 if code is None else tries
            except Exception as e:                       # (no connection, TLS, a timeout ...)
                if self.stop_evt.is_set(): break
                self.events("down", f"{type(e).__name__}: {e}"[:200])
            self.live = False
            if self.stop_evt.is_set(): break
            if code in STOP_CODES:
                self.events("stopped", CLOSE_REASONS[code])
                return
            if code is not None: self.events("down", CLOSE_REASONS.get(code, f"the connection closed ({code})"))
            # It was connected and working: gotmaple.ca only restarted (an update), so come back quickly.  A connection that keeps
            # failing, or drops right after connecting, still waits longer each time.
            if self.live_since is not None and self.clock() - self.live_since >= STEADY_AFTER: tries = 0
            wait = BACKOFF[min(tries, len(BACKOFF) - 1)]
            tries += 1
            if self.stop_evt.wait(wait): break

    def _send(self, msg):
        with self.send_lock:
            self.ws.send(json.dumps(msg))

    def _recv(self):
        """The next text message as a dict, None on a timeout, or ('closed', code) when the server closed the connection."""
        import websocket
        try:
            opcode, data = self.ws.recv_data(control_frame=True)
        except websocket.WebSocketTimeoutException:
            return None
        if opcode == websocket.ABNF.OPCODE_CLOSE:
            return ("closed", int.from_bytes(data[:2], "big") if len(data) >= 2 else 1000)
        if opcode != websocket.ABNF.OPCODE_TEXT: return None
        try: msg = json.loads(data.decode("utf-8"))
        except (ValueError, UnicodeDecodeError): return None
        return msg if isinstance(msg, dict) else None

    def _wait_for(self, kinds, seconds=20):
        """Read until one of these message types arrives -> the message, or ('closed', code)."""
        end = self.clock() + seconds
        while self.clock() < end and not self.stop_evt.is_set():
            msg = self._recv()
            if isinstance(msg, tuple) or (msg and msg.get("type") in kinds): return msg
        raise TimeoutError(f"gotmaple.ca didn't answer ({' / '.join(kinds)})")

    def _session(self):
        """One connection, from sign-in to close.  -> None when it ends normally, else the server's close code."""
        self.ws = self.connect(self.url, 15)
        self.ws.settimeout(1)
        self._send({"type": "auth", "key": self.key})
        msg = self._wait_for(("authed",))
        if isinstance(msg, tuple): return msg[1]
        self._send({"type": "hello", "radio": self.hello})
        msg = self._wait_for(("welcome", "setup_needed"))
        if isinstance(msg, tuple): return msg[1]
        if msg["type"] == "setup_needed":
            self.events("stopped", "this radio isn't on the backbone yet - add it on gotmaple.ca (MeshCore tab), then switch the bridge on again")
            self.stop_evt.set()
            return None
        self.live = True
        self.live_since = self.clock()
        self.events("live", msg)
        last_ping = self.clock()
        while not self.stop_evt.is_set():
            while True:
                try: out = self.outbox.get_nowait()
                except queue.Empty: break
                self._send(out)
            if self.clock() - last_ping >= PING_EVERY:
                self._send({"type": "ping"})
                last_ping = self.clock()
            msg = self._recv()
            if isinstance(msg, tuple): return msg[1]
            if msg and msg.get("type") == "tx":
                raw = tx_packet(msg)
                if raw is None: self._send({"type": "sent", "ok": False})
                else: self.on_tx(raw)
        return None
