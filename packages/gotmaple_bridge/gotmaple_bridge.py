"""GotMaple.ca bridge: your node as a host on gotmaple.ca's MeshCore backbone.  The backbone links meshes on the same radio settings
(frequency, bandwidth, spreading factor) across a region over the internet: every packet your radio hears goes up to gotmaple.ca,
and packets from the other hosts' meshes that yours hasn't heard come back down for your radio to send out - mesh first, internet
as backup, decided by gotmaple.ca (it waits 4 s for the mesh, never relays one twice, and caps each radio at 20 packets a minute).

You need a host key from the MeshCore tab on gotmaple.ca, and this radio added there.  Off until you switch it on; sending the
backbone's packets out over your radio is a separate switch, also off.  Main node only; needs mcIRC listening for packets
(Options > Connect: 'Listen between polls'; USB, Wi-Fi or Bluetooth).  Needs pip install websocket-client."""
import time
import tkinter as tk

from gui_addons import AddonBase
import gmbridge_core as core


class Addon(AddonBase):
    title = "GotMaple.ca bridge"
    version = "1.0.0"
    author = "mcIRC"
    description = ("Your node as a host on gotmaple.ca's MeshCore backbone: what your radio hears goes up, and packets from the other "
                   "hosts' meshes come back for your radio to send out (a separate switch). Needs a host key from gotmaple.ca. Off until you switch it on.")
    tick_seconds = 30
    switch = "enabled"           # its ON/OFF switch on the toolbar

    def on_load(self):
        self.session, self.hello, self.state = None, None, "off"
        self.limit = core.TxLimit()
        self.counts = {"up": 0, "sent": 0, "refused": 0, "dropped": 0}
        self.stopped_for = ""                  # why it stopped by itself (a refused key ...): it waits for the settings to change
        self.api.want_raw_packets(True)        # every packet the radio hears, whole, not only adverts
        self.api.add_menu_item("GotMaple.ca bridge status", self.show_status)
        if self.api.connected: self.on_connect()

    def on_unload(self):
        self.api.want_raw_packets(False)
        self.stop_session()

    def settings(self):
        g = self.api.get
        return bool(g("enabled", False)), (g("host_key", "") or "").strip(), (g("url", core.DEFAULT_URL) or core.DEFAULT_URL).strip()

    # ---- the radio ----
    def on_connect(self):
        """Read the radio's identity and settings (it introduces itself to the backbone with them), then connect if switched on."""
        def read():
            import gui_nodecfg
            return gui_nodecfg.read_node()
        def done(r):
            self.hello = core.radio_hello(r.get("info", {})) if isinstance(r, dict) else None
            if self.hello is None: self.api.log("GotMaple.ca bridge: couldn't read this radio's key and settings - not connecting.", "warn")
            self.on_tick()
        self.api.run_background(read, done)

    def on_disconnect(self):
        self.hello = None
        self.stop_session(radio_lost=True)

    # ---- keeping the connection in step with the settings ----
    def on_tick(self):
        on, key, url = self.settings()
        running = self.session is not None and self.session.is_alive()
        want = on and bool(key) and self.hello is not None and self.api.connected and not self.stopped_for
        if want and not running:
            self.start_session(key, url)
        elif running and not want:
            self.stop_session()

    def start_session(self, key, url):
        self.state = "connecting"
        self.session = core.Session(url, key, dict(self.hello), self.event, self.got_tx)
        self.session.start()

    def stop_session(self, radio_lost=False):
        if self.session is not None: self.session.stop(radio_lost=radio_lost)
        self.session, self.state = None, "off"

    def event(self, kind, detail):
        """From the connection's thread: what happened (api.log is safe from any thread)."""
        if kind == "live":
            self.state = "live"
            self.api.log(f"GotMaple.ca bridge: connected to the backbone ({detail.get('community', '')}, {detail.get('settings', '')}; "
                         f"{detail.get('others', 0)} other host(s) online; relay {'on' if detail.get('relay_on') else 'off on gotmaple.ca'}).", "info")
        elif kind == "down":
            self.state = "reconnecting"
            self.api.log(f"GotMaple.ca bridge: connection lost ({detail}) - trying again.", "warn")
        elif kind == "stopped":
            self.state, self.stopped_for = "stopped", detail
            self.api.log(f"GotMaple.ca bridge stopped: {detail}.", "warn")

    # ---- packets ----
    def on_packet(self, pkt):
        """Every packet the main radio hears goes up (gotmaple.ca decides what to relay where)."""
        s = self.session
        if s is None or not s.live: return
        msg = core.rx_message(pkt)
        if msg and s.post(msg): self.counts["up"] += 1

    def got_tx(self, raw):
        """From the connection's thread: gotmaple.ca wants this packet sent out over the radio."""
        s = self.session
        if not self.api.get("transmit", False) or not self.limit.allow():
            self.counts["dropped"] += 1
            if s is not None: s.post({"type": "sent", "ok": False})
            return
        def done(r):
            ok = r is True
            self.counts["sent" if ok else "refused"] += 1
            if self.session is not None: self.session.post({"type": "sent", "ok": ok})
        self.api.run_background(lambda: self.api.send_raw_packet(raw), done)

    def show_status(self):
        on, key, url = self.settings()
        c = self.counts
        why = ("switched off" if not on else "no host key yet (its settings)" if not key else
               "not connected to a radio" if not self.api.connected else self.stopped_for or self.state)
        self.api.notice(f"GotMaple.ca bridge: {why}. Since mcIRC started: {c['up']} packet(s) sent up; {c['sent']} sent out over the radio, "
                        f"{c['refused']} refused by the radio, {c['dropped']} not sent ({'over 20 a minute' if self.api.get('transmit', False) else 'sending is switched off'}).")

    # ---- options ----
    def build_options(self, parent):
        bg = parent["bg"]
        f = tk.Frame(parent, bg=bg)
        g = self.api.get
        self.v = {"enabled": tk.BooleanVar(value=g("enabled", False)), "transmit": tk.BooleanVar(value=g("transmit", False)),
                  "host_key": tk.StringVar(value=g("host_key", "")), "url": tk.StringVar(value=g("url", core.DEFAULT_URL))}
        tk.Checkbutton(f, text="Connect my node to gotmaple.ca's MeshCore backbone (what my radio hears goes up)", variable=self.v["enabled"], bg=bg).pack(anchor="w")
        tk.Checkbutton(f, text=f"Let the backbone send packets out over my radio (at most {core.TX_PER_MINUTE} a minute)", variable=self.v["transmit"],
                       bg=bg).pack(anchor="w")
        for label, key, show in (("Host key (from the MeshCore tab on gotmaple.ca):", "host_key", "*"), ("Server:", "url", "")):
            r = tk.Frame(f, bg=bg)
            r.pack(fill="x", pady=2)
            tk.Label(r, text=label, bg=bg).pack(side="left")
            tk.Entry(r, textvariable=self.v[key], width=44, show=show).pack(side="left", padx=4)
        tk.Label(f, bg=bg, fg="#555", justify="left", wraplength=500, text=(
            "The key is kept in mcIRC's settings on this PC (never shown in bug reports). Add this radio on gotmaple.ca first; whether the backbone "
            "relays to it is set there too. Main node only, and mcIRC must be listening for packets (Options > Connect). Needs: pip install websocket-client")).pack(anchor="w", pady=(4, 0))
        return f

    def apply_options(self):
        before = self.settings()
        self.api.set("enabled", self.v["enabled"].get())
        self.api.set("transmit", self.v["transmit"].get())
        self.api.set("host_key", self.v["host_key"].get().strip())
        self.api.set("url", self.v["url"].get().strip() or core.DEFAULT_URL)
        if self.settings() != before:          # a new key or server, or switched off and on: start over
            self.stopped_for = ""
            self.stop_session()
        self.on_tick()
