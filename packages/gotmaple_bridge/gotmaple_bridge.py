"""GotMaple.ca bridge: your node as a host on gotmaple.ca's MeshCore backbone.  The backbone links meshes on the same radio settings
(frequency, bandwidth, spreading factor) across a region over the internet: every packet your radio hears goes up to gotmaple.ca,
and packets from the other hosts' meshes that yours hasn't heard come back down for your radio to send out - mesh first, internet
as backup, decided by gotmaple.ca (it waits 4 s for the mesh, never relays one twice, and caps each radio at 20 packets a minute).

You need a host key from the MeshCore tab on gotmaple.ca, and this radio added there.  Off until you switch it on; sending the
backbone's packets out over your radio is a separate switch, also off.  Bridges every node ticked under 'Use on these nodes' (1.1.0): each
radio connects on its own with its own identity and frequency, and a radio that reconnects with new settings starts over with them.  The main
node needs mcIRC listening for packets (Options > Connect: 'Listen between polls'; USB, Wi-Fi or Bluetooth); an extra node listens by itself.  Needs pip install websocket-client."""
import time
import tkinter as tk

from gui_addons import AddonBase
import gmbridge_core as core


class Addon(AddonBase):
    title = "GotMaple.ca bridge"
    version = "1.1.0"
    author = "mcIRC"
    description = ("Your node as a host on gotmaple.ca's MeshCore backbone: what your radio hears goes up, and packets from the other "
                   "hosts' meshes come back for your radio to send out (a separate switch). Needs a host key from gotmaple.ca. Off until you switch it on. "
                   "Works on every node ticked under 'Use on these nodes' (each radio connects on its own).")
    tick_seconds = 30
    switch = "enabled"           # its ON/OFF switch on the toolbar
    packets_from_all_nodes = True  # 1.1.0 (owner, 2026-12-20): extra nodes' packets too, each radio its own backbone connection

    def on_load(self):
        # One backbone connection per radio (node key 'main' or an extra node's label), each with the radio's own identity and settings.
        self.sessions, self.hellos, self.epochs, self.reading, self.limits = {}, {}, {}, set(), {}
        self.state = {}                        # node -> off / connecting / live / reconnecting / stopped
        self.counts = {"up": 0, "sent": 0, "refused": 0, "dropped": 0}
        self.stopped_for = {}                  # node -> why it stopped by itself (a refused key ...): it waits for the settings to change
        self.api.want_raw_packets(True)        # every packet the radio hears, whole, not only adverts
        self.api.add_menu_item("GotMaple.ca bridge status", self.show_status)
        if self.api.connected: self.on_connect()

    def on_unload(self):
        self.api.want_raw_packets(False)
        for node in list(self.sessions): self.stop_session(node)

    # The main radio's connection, as before 1.1.0 (kept for the status window and older callers).
    @property
    def session(self): return self.sessions.get("main")
    @session.setter
    def session(self, value):
        if value is None: self.sessions.pop("main", None)
        else: self.sessions["main"] = value
    @property
    def hello(self): return self.hellos.get("main")

    def settings(self):
        g = self.api.get
        return bool(g("enabled", False)), (g("host_key", "") or "").strip(), (g("url", core.DEFAULT_URL) or core.DEFAULT_URL).strip()

    def nodes(self):
        """The radios to bridge: those ticked under 'Use on these nodes' in its settings (default: the main node)."""
        used = getattr(self.api, "nodes_used", None)
        return list(used()) if used else ["main"]

    def ready(self, node):
        if node == "main": return bool(self.api.connected)
        ready = getattr(self.api, "node_ready", None)
        return bool(ready and ready(node))

    # ---- the radios ----
    def read_hello(self, node):
        """Read a radio's identity and settings in the background (it introduces itself to the backbone with them), then connect."""
        if node in self.reading: return
        self.reading.add(node)
        def read():
            import gui_nodecfg
            if node == "main": return gui_nodecfg.read_node()
            with self.api.on_node(node): return gui_nodecfg.read_node()      # the extra node's own settings
        def done(r):
            self.reading.discard(node)
            hello = core.radio_hello(r.get("info", {})) if isinstance(r, dict) else None
            if hello is None:
                self.api.log(f"GotMaple.ca bridge: couldn't read the key and settings of {self.name_of(node)} - not connecting it.", "warn")
                return
            if self.hellos.get(node) != hello: self.stop_session(node)          # new settings (another frequency ...): start over with them
            self.hellos[node] = hello
            self.on_tick()
        self.api.run_background(read, done)

    def name_of(self, node): return "the main node" if node == "main" else f"node '{node}'"

    def on_connect(self):
        self.read_hello("main")

    def on_disconnect(self):
        self.hellos.pop("main", None)
        self.stop_session("main", radio_lost=True)

    # ---- keeping the connections in step with the settings and the radios ----
    def on_tick(self):
        on, key, url = self.settings()
        nodes = self.nodes()
        for node in list(self.sessions):
            if node not in nodes: self.stop_session(node)                      # unticked in 'Use on these nodes'
        for node in nodes:
            if not self.ready(node):
                if node != "main" and node in self.hellos:                     # an extra node went away: its connection closes
                    self.hellos.pop(node, None)
                    self.stop_session(node, radio_lost=True)
                continue
            if node != "main":
                epoch = self.api.node_epoch(node) if hasattr(self.api, "node_epoch") else None
                if self.epochs.get(node) != epoch:                             # it (re)connected: its settings may have changed
                    self.epochs[node] = epoch
                    self.hellos.pop(node, None)
                if node not in self.hellos and on and key:
                    self.read_hello(node)
            s = self.sessions.get(node)
            running = s is not None and s.is_alive()
            want = on and bool(key) and self.hellos.get(node) is not None and not self.stopped_for.get(node)
            if want and not running:
                self.start_session(node, key, url)
            elif running and not want:
                self.stop_session(node)

    def start_session(self, node, key, url):
        self.state[node] = "connecting"
        s = core.Session(url, key, dict(self.hellos[node]), lambda kind, detail, n=node: self.event(kind, detail, n),
                         lambda raw, n=node: self.got_tx(raw, n))
        self.sessions[node] = s
        s.start()

    def stop_session(self, node="main", radio_lost=False):
        s = self.sessions.pop(node, None)
        if s is not None: s.stop(radio_lost=radio_lost)
        self.state[node] = "off"

    def event(self, kind, detail, node="main"):
        """From a connection's thread: what happened (api.log is safe from any thread)."""
        who = "" if node == "main" else f" [{node}]"
        if kind == "live":
            self.state[node] = "live"
            self.api.log(f"GotMaple.ca bridge{who}: connected to the backbone ({detail.get('community', '')}, {detail.get('settings', '')}; "
                         f"{detail.get('others', 0)} other host(s) online; relay {'on' if detail.get('relay_on') else 'off on gotmaple.ca'}).", "info")
        elif kind == "down":
            self.state[node] = "reconnecting"
            self.api.log(f"GotMaple.ca bridge{who}: connection lost ({detail}) - trying again.", "warn")
        elif kind == "stopped":
            self.state[node], self.stopped_for[node] = "stopped", detail
            self.api.log(f"GotMaple.ca bridge{who} stopped: {detail}.", "warn")

    # ---- packets ----
    def on_packet(self, pkt):
        """Every packet a bridged radio hears goes up through that radio's own connection (gotmaple.ca decides what to relay where)."""
        s = self.sessions.get(pkt.get("node") or "main")
        if s is None or not s.live: return
        msg = core.rx_message(pkt)
        if msg and s.post(msg): self.counts["up"] += 1

    def transmit_on(self, node):
        """'Let the backbone send packets out over my radio', as set for this node (its own tab, else the defaults)."""
        for_node = getattr(self.api, "for_node", None)
        if for_node is None or node == "main": return bool(self.api.get("transmit", False))
        with for_node(node): return bool(self.api.get("transmit", False))

    def got_tx(self, raw, node="main"):
        """From a connection's thread: gotmaple.ca wants this packet sent out over that radio."""
        s = self.sessions.get(node)
        limit = self.limits.setdefault(node, core.TxLimit())         # 20 a minute per radio
        if not self.transmit_on(node) or not limit.allow():
            self.counts["dropped"] += 1
            if s is not None: s.post({"type": "sent", "ok": False})
            return
        def done(r):
            ok = r is True
            self.counts["sent" if ok else "refused"] += 1
            if self.sessions.get(node) is not None: self.sessions[node].post({"type": "sent", "ok": ok})
        send = (lambda: self.api.send_raw_packet(raw)) if node == "main" else (lambda: self.api.send_raw_packet(raw, node=node))
        self.api.run_background(send, done)

    def show_status(self):
        on, key, url = self.settings()
        c = self.counts
        if not on: why = "switched off"
        elif not key: why = "no host key yet (its settings)"
        else:
            parts = []
            for node in self.nodes():
                state = (self.stopped_for.get(node) or self.state.get(node, "off")) if self.ready(node) else "not connected to this radio"
                parts.append(f"{self.name_of(node)}: {state}")
            why = "; ".join(parts) or "no node ticked under 'Use on these nodes'"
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
            "relays to it is set there too. It bridges every node ticked under 'Use on these nodes' above (each radio connects on its own, with its own "
            "frequency); on a node's own tab you can switch sending over that radio on or off. The main node needs mcIRC listening for packets "
            "(Options > Connect). Needs: pip install websocket-client")).pack(anchor="w", pady=(4, 0))
        return f

    def apply_options(self):
        before = self.settings()
        self.api.set("enabled", self.v["enabled"].get())
        self.api.set("transmit", self.v["transmit"].get())
        self.api.set("host_key", self.v["host_key"].get().strip())
        self.api.set("url", self.v["url"].get().strip() or core.DEFAULT_URL)
        if self.settings() != before:          # a new key or server, or switched off and on: start over
            self.stopped_for = {}
            for node in list(self.sessions): self.stop_session(node)
        self.on_tick()
