import os as _os; _os.environ["MCIRC_NO_LOG_FILE"] = "1"      # tests must never write to the bot's real log
import os, sys
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT); os.chdir(ROOT)
"""GotMaple.ca bridge: gotmaple.ca's host protocol (sign in, introduce the radio, packets up, packets down), its limits and stops, and the
addon around it.  A pretend gotmaple.ca and a pretend radio: no network, nothing transmitted."""
import base64, importlib.util, json, threading, time, types

sys.path[:0] = [os.path.join(ROOT, "packages", "gotmaple_bridge")]
try:
    import websocket                                        # (pip install websocket-client)
except ImportError:                                         # a stand-in with the three names the bridge uses
    websocket = types.ModuleType("websocket")
    class _T(Exception): pass
    websocket.WebSocketTimeoutException = _T
    websocket.ABNF = types.SimpleNamespace(OPCODE_TEXT=1, OPCODE_CLOSE=8)
    sys.modules["websocket"] = websocket
import gmbridge_core as core

fails = []
def ok(label, cond, detail=""):
    print(f"[{'PASS' if cond else 'FAIL'}] {label}" + (f" - {detail}" if detail and not cond else ""))
    if not cond: fails.append(label)

KEY = "ab" * 32
INFO = {"public_key": KEY.upper(), "name": "Test Node", "radio_freq": 910.525, "radio_bw": 62.5, "radio_sf": 7, "radio_cr": 5}

# ---- the small parts
ok("the radio introduces itself the way gotmaple.ca wants (kHz, Hz, lower-case key)", core.radio_hello(INFO) ==
   {"public_key": KEY, "name": "Test Node", "freq_khz": 910525, "bw_hz": 62500, "sf": 7, "cr": 5}, core.radio_hello(INFO))
ok("...nothing without a proper key or settings", core.radio_hello(dict(INFO, public_key="xyz")) is None and core.radio_hello({"public_key": KEY}) is None)
ok("a heard packet goes up as base64 with its signal", core.rx_message({"packet": "1100aabb", "snr": 6.25, "rssi": -98}) ==
   {"type": "rx", "raw": base64.b64encode(bytes.fromhex("1100aabb")).decode(), "snr": 6.25, "rssi": -98})
ok("...a packet without bytes doesn't", core.rx_message({"packet": ""}) is None and core.rx_message({"packet": "zz"}) is None)
ok("a packet to send: bytes; too long or not base64: refused", core.tx_packet({"raw": base64.b64encode(b"\x11\x00ab").decode()}) == b"\x11\x00ab"
   and core.tx_packet({"raw": base64.b64encode(b"x" * 175).decode()}) is None and core.tx_packet({"raw": "%%%"}) is None)
clock = [0.0]
lim = core.TxLimit(clock=lambda: clock[0])
got = [lim.allow() for _ in range(25)]
ok("at most 20 packets sent out a minute; the rest dropped", got.count(True) == 20)
clock[0] = 61
ok("...a minute later it may send again", lim.allow())


# ---- a pretend gotmaple.ca
class FakeWS:
    """Plays the server's side: script = what it answers after each message the bridge sends ({type: [replies]}), then extra pushes."""
    def __init__(self, server): self.server, self.inbox, self.closed = server, [], False
    def settimeout(self, t): pass
    def send(self, text):
        msg = json.loads(text)
        self.server.got.append(msg)
        for reply in self.server.answers.get(msg["type"], []): self.inbox.append(reply)
    def recv_data(self, control_frame=False):
        deadline = time.time() + 0.2
        while time.time() < deadline:
            if self.server.push: self.inbox.append(self.server.push.pop(0))
            if self.inbox:
                r = self.inbox.pop(0)
                if isinstance(r, int): return websocket.ABNF.OPCODE_CLOSE, r.to_bytes(2, "big")
                return websocket.ABNF.OPCODE_TEXT, json.dumps(r).encode()
            time.sleep(0.01)
        raise websocket.WebSocketTimeoutException()
    def close(self): self.closed = True

class FakeServer:
    def __init__(self, answers): self.answers, self.got, self.push, self.connects = answers, [], [], 0
    def connect(self, url, timeout):
        self.connects += 1
        self.url = url
        return FakeWS(self)

def run(server, on_tx=lambda raw: None, seconds=1.0):
    events = []
    s = core.Session("wss://example.invalid/ws/mesh/host/", "gmh_test", core.radio_hello(INFO), lambda k, d: events.append((k, d)), on_tx,
                     connect=server.connect)
    s.start()
    return s, events

def wait(cond, seconds=3):
    end = time.time() + seconds
    while time.time() < end and not cond(): time.sleep(0.02)
    return cond()

WELCOME = {"type": "welcome", "added": False, "community": "Testville", "settings": "910.525 MHz", "others": 2, "relay_on": True}
server = FakeServer({"auth": [{"type": "authed", "community": "Testville"}], "hello": [WELCOME]})
txs = []
s, events = run(server, on_tx=txs.append)
ok("signs in with the key, then introduces the radio", wait(lambda: s.live) and [m["type"] for m in server.got[:2]] == ["auth", "hello"]
   and server.got[0]["key"] == "gmh_test" and server.got[1]["radio"]["freq_khz"] == 910525, server.got[:2])
ok("...and reports it's connected", ("live", WELCOME) in events, events)
s.post(core.rx_message({"packet": "1100aabb", "snr": 5.0, "rssi": -100}))
ok("a heard packet goes up", wait(lambda: any(m["type"] == "rx" for m in server.got)))
server.push.append({"type": "tx", "raw": base64.b64encode(b"\x11\x00hello").decode()})
ok("a packet from the backbone is handed to the radio unchanged", wait(lambda: txs == [b"\x11\x00hello"]), txs)
server.push.append({"type": "tx", "raw": base64.b64encode(b"x" * 300).decode()})
ok("...one too long for the radio is answered 'not sent'", wait(lambda: {"type": "sent", "ok": False} in server.got) and len(txs) == 1)
s.stop(radio_lost=True)
ok("radio unplugged: the server is told, and the connection closes", {"type": "radio_lost"} in server.got and not s.live and wait(lambda: not s.is_alive()))

server = FakeServer({"auth": [4403]})
s, events = run(server)
ok("a key gotmaple.ca refuses (4403): it stops and says why, no retrying", wait(lambda: not s.is_alive()) and events and events[-1][0] == "stopped"
   and "refused the host key" in events[-1][1] and server.connects == 1, events)
server = FakeServer({"auth": [{"type": "authed"}], "hello": [{"type": "setup_needed"}]})
s, events = run(server)
ok("a radio not added on gotmaple.ca yet: it stops and says to add it", wait(lambda: not s.is_alive()) and "add it on gotmaple.ca" in events[-1][1], events)
server = FakeServer({"auth": [{"type": "authed"}], "hello": [WELCOME]})
s, events = run(server)
wait(lambda: s.live)
server.push.append(4408)
ok("a dropped connection: said, and it connects again (after a wait)", wait(lambda: any(k == "down" for k, d in events)) and s.is_alive(), events)
core_backoff = core.BACKOFF
s.stop()
ok("...the waits get longer: 5 s, 15 s, 30 s ... up to 5 minutes", core_backoff[0] == 5 and core_backoff[-1] == 300)

# 1.1.1 (owner, 2026-12-26: a gotmaple.ca update kept the bridge away for 5 minutes): the waits it asks for, with a stand-in clock
def waits(connected_for, drops=8, code=1012):
    """The wait after each of these drops, when every connection lasted this many seconds (None = it never connected)."""
    s = core.Session("wss://example.invalid/", "gmh_test", core.radio_hello(INFO), lambda k, d: None, lambda raw: None, clock=lambda: now[0])
    now, asked = [0.0], []
    def session():
        if connected_for is None: raise OSError("no connection")
        s.live_since = now[0]; now[0] += connected_for
        return code
    def wait_for(seconds): asked.append(seconds); return len(asked) >= drops
    s._session = session
    s.stop_evt = types.SimpleNamespace(is_set=lambda: len(asked) >= drops, wait=wait_for, set=lambda: None)
    s.run()
    return asked
ok("a connection that worked comes back after 5 s, however many updates there were", waits(600) == [5] * 8, waits(600))
ok("...one that never connects still waits longer each time", waits(None) == [5, 15, 30, 60, 120, 300, 300, 300], waits(None))
ok("...and so does one that drops right after connecting", waits(3) == [5, 15, 30, 60, 120, 300, 300, 300], waits(3))
server = FakeServer({"auth": [{"type": "authed"}], "hello": [WELCOME]})
s, events = run(server)
ok("...the time it connected is kept", wait(lambda: s.live) and s.live_since is not None)
s.stop()

# ---- the addon in mcIRC (a stand-in for the app)
spec = importlib.util.spec_from_file_location("t_gmb", os.path.join(ROOT, "packages", "gotmaple_bridge", "gotmaple_bridge.py"))
m = importlib.util.module_from_spec(spec); spec.loader.exec_module(m)
class Api:
    def __init__(s): s.s, s.logs, s.notes, s.connected, s.raw, s.sent_raw = {}, [], [], True, set(), []
    def get(s, k, d=None): return s.s.get(k, d)
    def set(s, k, v): s.s[k] = v
    def log(s, t, level="info"): s.logs.append((level, t))
    def notice(s, t, level="info"): s.notes.append(t)
    def want_raw_packets(s, on=True): (s.raw.add if on else s.raw.discard)("gotmaple_bridge")
    def add_menu_item(s, *a): pass
    def run_background(s, fn, done):
        try: r = fn()
        except Exception as e: r = e
        done(r)
    def send_raw_packet(s, raw): s.sent_raw.append(raw); return True
api = Api()
import gui_nodecfg
gui_nodecfg.read_node = lambda: {"info": INFO}
started = []
m.core.Session = lambda url, key, hello, events, on_tx: types.SimpleNamespace(
    url=url, key=key, hello=hello, live=True, posted=[], start=lambda: started.append((url, key)), stop=lambda radio_lost=False: started.append("stop"),
    is_alive=lambda: True, post=lambda msg: None)
a = m.Addon(api); a.on_load()
ok("it asks for every packet the radio hears", api.raw == {"gotmaple_bridge"})
ok("off by default: no connection", started == [])
api.s.update(enabled=True); a.on_tick()
ok("switched on without a key: still no connection", started == [])
api.s["host_key"] = "gmh_test"; a.on_tick()
ok("with a key: it connects to gotmaple.ca with the radio's identity", started == [(m.core.DEFAULT_URL, "gmh_test")] and a.session.hello["public_key"] == KEY, started)
posted = []
a.session.post = lambda msg: posted.append(msg) or True
a.got_tx(b"\x11\x00x")
ok("a packet from the backbone while sending is switched off (the default): not sent, answered 'not sent'", api.sent_raw == [] and posted == [{"type": "sent", "ok": False}])
api.s["transmit"] = True; posted.clear()
a.got_tx(b"\x11\x00x")
ok("sending switched on: the radio sends it, answered 'sent'", api.sent_raw == [b"\x11\x00x"] and posted == [{"type": "sent", "ok": True}])
for _ in range(25): a.got_tx(b"\x11\x00y")
ok("...at most 20 a minute (1 dropped earlier while off + 6 over the limit)", len(api.sent_raw) == 20 and a.counts["dropped"] == 7, (len(api.sent_raw), a.counts))
a.on_packet({"packet": "1100aabb", "snr": 1.0, "rssi": -90}); a.on_packet({"packet": ""})
ok("heard packets go up (empty ones don't)", [p["type"] for p in posted if p["type"] == "rx"] == ["rx"], posted[-3:])
a.event("stopped", "gotmaple.ca refused the host key")
ok("stopped by gotmaple.ca: it says so and doesn't reconnect by itself", api.logs[-1][0] == "warn" and a.stopped_for)
a.session = None; started.clear(); a.on_tick()
ok("...not even at the next check", started == [])
top = __import__("tkinter").Tk(); top.withdraw()
f = a.build_options(top); a.v["host_key"].set("gmh_new"); a.apply_options()
ok("a new key in the settings: it tries again", started and started[-1] == (m.core.DEFAULT_URL, "gmh_new") and not a.stopped_for, started)
a.show_status()
ok("the status line says what happened, never the key", api.notes and "gmh_" not in api.notes[-1] and "sent out over the radio" in api.notes[-1], api.notes)
ok("the key is never written to the log", not any("gmh_" in t for _, t in api.logs))
a.on_disconnect()
ok("radio disconnected: the connection closes", a.session is None and "stop" in started)
a.on_unload(); top.destroy()
ok("unloaded: no more packets asked for", api.raw == set())

# ---- 1.1.0: every node ticked under 'Use on these nodes', each radio its own connection (owner, 2026-12-20)
import contextlib
INFO2 = dict(INFO, public_key="cd" * 32, name="wifi 1", radio_freq=909.0)
class Api2(Api):
    def __init__(s):
        super().__init__()
        s.used, s.ready_nodes, s.epoch, s.target = ["main", "wifi 1"], {"wifi 1"}, {"wifi 1": 1}, ["main"]
    def nodes_used(s): return list(s.used)
    def node_ready(s, key="main"): return key in s.ready_nodes
    def node_epoch(s, key="main"): return s.epoch.get(key)
    @contextlib.contextmanager
    def on_node(s, key):
        s.target.append(key); yield; s.target.pop()
    @contextlib.contextmanager
    def for_node(s, key, own=False):
        yield s
    def send_raw_packet(s, raw, node="main"): s.sent_raw.append((node, raw)); return True
api2 = Api2()
gui_nodecfg.read_node = lambda: {"info": INFO2 if api2.target[-1] == "wifi 1" else INFO}
sessions = []
def fake_session(url, key, hello, events, on_tx):
    x = types.SimpleNamespace(hello=hello, live=True, posted=[], stopped=False, on_tx=on_tx, events=events)
    x.start = lambda: sessions.append(x)
    x.stop = lambda radio_lost=False: setattr(x, "stopped", True)
    x.is_alive = lambda: not x.stopped
    x.post = lambda msg: x.posted.append(msg) or True
    return x
m.core.Session = fake_session
b = m.Addon(api2); api2.s.update(enabled=True, host_key="gmh_test", transmit=True); b.on_load(); b.on_tick()
ok("1.1.0: both ticked radios connect, each with its own identity and frequency",
   sorted(x.hello["freq_khz"] for x in sessions) == [909000, 910525] and set(b.sessions) == {"main", "wifi 1"},
   [x.hello for x in sessions])
b.on_packet({"packet": "1100aabb", "node": "wifi 1"})
ok("...a packet wifi 1 heard goes up through wifi 1's connection only",
   [p["type"] for p in b.sessions["wifi 1"].posted] == ["rx"] and not b.sessions["main"].posted)
b.sessions["wifi 1"].on_tx(b"\x11\x00z")
ok("...a packet for wifi 1 is sent out over wifi 1", api2.sent_raw == [("wifi 1", b"\x11\x00z")], api2.sent_raw)
old = b.sessions["wifi 1"]
INFO2["radio_freq"] = 915.0; api2.epoch["wifi 1"] = 2; b.on_tick()
ok("...wifi 1 reconnected on another frequency: its connection starts over with the new one",
   old.stopped and b.sessions["wifi 1"].hello["freq_khz"] == 915000, b.sessions["wifi 1"].hello)
api2.ready_nodes.discard("wifi 1"); b.on_tick()
ok("...wifi 1 disconnected: its connection closes, the main one stays", "wifi 1" not in b.sessions and "main" in b.sessions)
api2.ready_nodes.add("wifi 1"); api2.used = ["main"]; api2.epoch["wifi 1"] = 3; b.on_tick()
ok("...unticked under 'Use on these nodes': not connected", set(b.sessions) == {"main"})
ok("it says it handles other nodes' packets", m.Addon.packets_from_all_nodes is True)
b.on_unload()

print("\nALL PASSED" if not fails else f"\n{len(fails)} FAILED: {fails}")
sys.exit(1 if fails else 0)
