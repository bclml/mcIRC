"""Area alerts: natural disasters, earthquakes, tsunamis, official weather warnings, public emergency alerts, public transit service alerts,
road closures and BC Ferries for the areas you choose - anywhere in the world (country, then region, then area).  Since 2.0 it also does
what the Traffic, transit and weather addon did (aa_extras.py): 'route <address>' by private message, the map's DriveBC and earthquake
layers, daily forecast posts and the weekly reminder - and it takes that addon's settings over.  Since 2.1 it also answers the Weather
bot's commands (aa_wx.py: wx <place>, aqi, sun, moon, solar, rain, aurora ...) and takes the Weather bot's settings over.

Sources: GDACS, USGS, NOAA tsunami centres, Environment Canada, the US National Weather Service, MeteoAlarm (no key); the transit agencies
of the Mobility Database (most open, some need a free key); DriveBC (no key) and 20 other 511 road sites (free developer key each).

Off until switched on.  Switched on, alerts show in the 'Area alerts' window on this PC; they are broadcast to the mesh only with 'Broadcast
to the mesh' ticked - each alert once, at most one every 30 seconds and 10 an hour, each kind to its own channel (added to the node when
missing; never Public).  The first check after switching on only shows what is already in force.  Keys stay in this PC's settings and
never appear in messages or logs."""
import re
import time
import tkinter as tk
import webbrowser
from tkinter import ttk

from gui_addons import AddonBase
import aa_places as places
import aa_sources as src
import aa_traffic as traffic
import aa_transit as transit
import aa_ferries as ferries
from aa_extras import Extras
from aa_wx import WeatherCmds

KINDS = {"disasters": ("Natural disasters (GDACS: earthquakes, cyclones, floods, volcanoes, droughts, wildfires)", "#alerts"),
         "quakes": ("Earthquakes (USGS)", "#alerts"),
         "tsunami": ("Tsunami warnings (NOAA tsunami centres)", "#alerts"),
         "weather": ("Weather warnings (Environment Canada, US NWS, MeteoAlarm Europe)", "#weather"),
         "emergency": ("Public emergency alerts (Canada: Alert Ready, US: FEMA IPAWS)", "#alerts"),
         "transit": ("Public transit: service stops and big delays (the agencies ticked on the Public transit tab)", "#transit"),
         "traffic": ("Roads: closures and incidents (DriveBC, 511 sites - see the Traffic tab)", "#traffic"),
         "ferries": ("BC Ferries: service notices and sailing delays (British Columbia)", "#bcferries")}
DEFAULT_ON = ("disasters", "weather")
CHECK_EVERY = 300            # seconds between checks
GAP, PER_HOUR = 30, 10       # broadcasting limits
MAX_WAITING = 30             # alerts waiting to be broadcast; the oldest are dropped past this
MAX_CHANNELS = 5             # channels one alert may go to (each is a transmission)
FORGET = 6 * 3600            # an alert not in force for this long is forgotten: if it comes back, it is announced again
WINDOW = "Area alerts"
SAME_WORDS = FORGET           # an alert worded like one already broadcast this long ago is not broadcast again (agencies reword them)
FILLER = {"at", "the", "is", "are", "a", "an", "of", "to", "due", "has", "been", "will", "be", "on", "for"}


def wording(text):
    """An alert's words for spotting the same alert reworded: '#1 DTEX at 3:22 is cancelled due to staff shortage.' and
    '#1 DTEX 3:22 is cancelled due to staff shortage' match; '3:22' and '3:52', or route #1 and #10, don't."""
    words = re.findall(r"[a-z0-9#]+(?:[:.][0-9]+)*", (text or "").lower())
    return " ".join(w for w in words if w not in FILLER)


SOURCE_NAMES = {"disasters": "natural disasters (GDACS)", "quakes": "earthquakes (USGS)", "tsunami": "tsunami warnings (NOAA)",
                "weather": "weather warnings", "emergency": "public emergency alerts", "ferries": "BC Ferries"}


def failing_sources(errors):
    """This check's errors -> {source: short reason}: 'disasters for Lower Mainland: <why>' and the same for every other area are one
    source ('natural disasters (GDACS)'), so a service that is down is reported once, not once per area at every check."""
    out = {}
    for e in errors:
        head, _, why = e.partition(": ")
        name = re.sub(r" for .*$", "", head)                    # (the area doesn't matter: the service is down for all of them)
        name = SOURCE_NAMES.get(name, name)
        w = why.lower()
        reason = ("it didn't answer in time" if "timed out" in w or "timeout" in w else
                  "503 Service Unavailable" if "503" in w else
                  "no connection" if "connection" in w or "resolve" in w or "unreachable" in w else why.strip()[:100])
        out.setdefault(name, reason)
    return out


def one_per_event(found):
    """The same event found for several of your areas (one earthquake: '80 km from Vancouver Island', '170 km from Lower Mainland', ...)
    -> once, for the nearest area; the order stays that of the first sighting."""
    def dist(al):
        m = re.search(r"(\d+) km from ", al.text)
        return int(m.group(1)) if m else float("inf")
    best = {}
    for lab, al in found:
        if al.id not in best or dist(al) < dist(best[al.id][1]): best[al.id] = (lab, al)
    out, done = [], set()
    for _, al in found:
        if al.id not in done: done.add(al.id); out.append(best[al.id])
    return out


def _chan_field(parent, var, width=24, **options):
    """A channel setting: the list with 'Add' / x (gui_chanbox, mcIRC 2026.10.13 and later), else the old text box."""
    try: from gui_chanbox import channel_box
    except ImportError: return tk.Entry(parent, textvariable=var, width=width)
    return channel_box(parent, var, **options)


class Addon(WeatherCmds, Extras, AddonBase):
    KINDS, DEFAULT_ON, WINDOW = KINDS, DEFAULT_ON, WINDOW
    title = "Area alerts"
    version = "2.1.4"
    author = "mcIRC"
    description = ("Natural disasters, earthquakes, tsunamis, weather warnings, public emergency alerts (Canada, US), public transit alerts, road closures and BC Ferries "
                   "for the areas you choose anywhere in the world (country, region, area), plus 'route <address>' by private message and daily forecasts "
                   "(all of Traffic, transit and weather), and the Weather bot's commands (wx <place>, aqi, sun, moon, rain ...). Shown on this PC; "
                   "broadcast to the mesh only if you tick it. Off until you switch it on.")
    tick_seconds = 60
    switch = "enabled"

    def on_load(self):
        self.busy, self.last_check, self.queue, self.sent_times = False, 0.0, [], []
        self.source_of = {}                                 # alert id -> 'transit:<feed id>' / 'drivebc' / '511:<site>' (its own channel)
        self.current = []                                   # [(where, Alert)] from the last check
        self.failing = {}                                   # source -> why, for the sources that couldn't be read at the last check
        self.quiet_next = True                              # the first check (after starting, switching on, new areas ...) only shows
        self.was_on, self.unloaded = self.api.get("enabled", False), False
        self.api.add_menu_item("Check now", lambda: self.check(force=True))
        self.api.add_menu_item("Alerts in force...", self.show_current)
        self.extras_load()
        self.wx_load()

    def on_unload(self):
        self.queue.clear()
        self.unloaded = True                                # a check still running finds nothing to send to

    # ---- checking ----
    def on_tick(self):
        self.wx_tick()                                      # the weather commands' rain warning: whether or not alerts are checked
        on = self.api.get("enabled", False)
        if on and not self.was_on: self.quiet_next = True   # switched on (toolbar or settings): what is in force now is only shown
        self.was_on = on
        if not on:
            self.queue.clear()
            return
        self.drain()
        if time.time() - self.last_check >= CHECK_EVERY: self.check()
        self.extras_tick()

    def check(self, force=False):
        if self.busy or not (self.api.get("enabled", False) or force): return
        areas, on = list(self.api.get("areas", [])), self.kinds_on()
        if not areas or not on:
            if force: self.api.notice("Area alerts: choose areas and alert kinds in its settings first.", "warn")
            return
        self.busy, self.last_check = True, time.time()
        g = self.api.get
        opts = {"min_level": g("min_level", "orange"), "min_mag": float(g("min_mag", 5.0)), "radius": int(g("quake_radius", 300)),
                "keys": dict(g("keys", {})), "feeds": list(g("transit_feeds", [])), "all": bool(g("transit_all", False)),
                "road_km": int(g("traffic_km", traffic.DEFAULT_KM)), "roadwork": bool(g("roadwork", False))}

        sources = {}

        def add(found, where, got, source=None):
            texts = {al.text for w, al in found if w == where}
            for al in got:                          # the same warning for neighbouring districts: once per place
                if al.text not in texts: found.append((where, al)); texts.add(al.text)
                if source: sources[al.id] = source

        def work():
            found, errors = [], []
            if "traffic" in on:
                try: traffic.prefetch_drivebc(areas, opts["road_km"])          # DriveBC once for all the areas (it limits requests)
                except Exception as e: errors.append(f"traffic (DriveBC): {e}")
            for a in areas:
                for kind in on:
                    if kind == "transit": continue
                    try:
                        if kind == "disasters": got = src.gdacs(a, opts["min_level"])
                        elif kind == "quakes": got = src.usgs(a, opts["min_mag"], opts["radius"])
                        elif kind == "ferries": got = ferries.ferries(a)
                        elif kind == "traffic":
                            site = traffic.site_for(a)
                            got = traffic.traffic(a, opts["keys"].get(f"511:{site[0]}", "") if site else "", opts["road_km"], opts["roadwork"])
                        else: got = src.SOURCES[kind](a)
                        add(found, places.label(a), got, traffic.slot_for(a) if kind == "traffic" else None)
                    except Exception as e:
                        errors.append(f"{kind} for {a.get('name')}: {e}")
            if "transit" in on:
                by_id = {f["id"]: f for f in transit.feeds()}
                for fid in opts["feeds"]:
                    f = by_id.get(fid)
                    if not f: continue
                    key = opts["keys"].get(f"transit:{fid}", "")
                    if f["auth"] and not key: continue
                    try: add(found, transit.label(f), transit.alerts(f, key, opts["all"]), f"transit:{fid}")
                    except Exception as e: errors.append(f"transit alerts of {f['provider']}: {e}")
            self.source_of.update(sources)
            return found, errors
        show_only = not self.api.get("enabled", False)          # 'Check now' with the addon off: shown, never sent
        self.api.run_background(work, lambda r: self._checked(r, show_only))

    def _checked(self, r, show_only=False):
        self.busy = False
        if self.unloaded: return
        if isinstance(r, Exception): return self.api.log(f"Area alerts: check failed: {r}", "warn")
        found, errors = r
        found = one_per_event(found)                            # one quake near several of your areas: one alert, not one per area
        self.report_failing(errors)
        self.current = found
        now = time.time()
        seen = self.api.get("seen", {})
        seen = dict(seen) if isinstance(seen, dict) else {i: now for i in seen}         # (1.3 and older: a plain list)
        quiet = show_only or self.quiet_next
        said = {w: t for w, t in dict(self.api.get("sent_words", {})).items() if now - t < SAME_WORDS}
        for lab, al in found:
            if al.id in seen: continue
            again = wording(al.text) in said                  # the agency reworded / republished one that already went out
            self.api.write(WINDOW, f"{'(in force) ' if quiet else '(again, not sent) ' if again else ''}{al.text}  [{lab}]")
            if not quiet and not again and self.api.get("broadcast", False): self.queue.append(al)
            said.setdefault(wording(al.text), now)
        self.api.set("sent_words", dict(sorted(said.items(), key=lambda x: -x[1])[:2000]))
        del self.queue[:-MAX_WAITING]
        seen.update({al.id: now for _, al in found})
        keep = sorted(((t, i) for i, t in seen.items() if now - t < FORGET), reverse=True)[:5000]      # only what is (about) in force now
        self.api.set("seen", {i: t for t, i in keep})
        if not show_only: self.quiet_next = False
        self.drain()

    def report_failing(self, errors):
        """A source that can't be read is said once in Status - not every 5 minutes for every area - and once more when it answers again."""
        now, before = failing_sources(errors), getattr(self, "failing", {})       # (before: {} if on_load hasn't set it)
        for name, why in now.items():
            if name not in before:
                self.api.log(f"Area alerts: couldn't read {name} ({why}). It keeps trying at every check and says so here when it answers again.", "warn")
        for name in [n for n in before if n not in now]:
            self.api.log(f"Area alerts: {name} is answering again.", "info")
        self.failing = now

    def drain(self):
        """Broadcast what is waiting: at most one every GAP seconds and PER_HOUR an hour."""
        if not self.queue or not self.api.get("enabled", False) or not self.api.get("broadcast", False) or not self.api.connected: return
        now = time.time()
        self.sent_times = [t for t in self.sent_times if now - t < 3600]
        per_hour = int(self.api.get("per_hour", PER_HOUR))
        if len(self.sent_times) >= per_hour or (self.sent_times and now - self.sent_times[-1] < GAP): return
        chans = self.channels_for(self.queue[0])
        if len(self.sent_times) + len(chans) > per_hour: return     # every channel is one transmission
        al = self.queue.pop(0)
        prefix = (self.api.get("prefix", "") or "").strip()            # e.g. '[on]' - a group's region code (Route and more)
        for ch in chans:
            self.api.send(ch, f"{prefix} {al.text}" if prefix else al.text)
            self.sent_times.append(now)
        if self.queue: self.api.after(GAP * 1000 + 500, self.drain)

    def kinds_on(self):
        saved = self.api.get("kinds", {})
        return [k for k in KINDS if saved.get(k, k in DEFAULT_ON)]

    def channel_for(self, al):
        """The alert's own channel: its transit agency's or road source's when one is set (the daily forecasts': theirs), else its kind's."""
        src_ = self.source_of.get(al.id, "")
        if al.id.startswith("forecast") and (self.api.get("forecast_channels", "") or "").strip(): return self.api.get("forecast_channels")
        if src_.startswith("transit:"): own = self.api.get("transit_channels", {}).get(src_[8:])
        elif src_: own = self.api.get("traffic_channels", {}).get(src_)
        else: own = None
        return (own or "").strip() or self.channel(al.kind)

    def channels_for(self, al):
        """Every channel the alert goes to: a channel box may hold several ('#weather, #mcirc'), each once, never Public."""
        out = []
        for n in re.split(r"[,;\s]+", self.channel_for(al)):
            n = n.strip()
            if not n.lstrip("#") or n.lstrip("#").lower() == "public": continue
            n = n if n.startswith("#") else "#" + n
            if n.lower() not in (o.lower() for o in out): out.append(n)
        return out[:MAX_CHANNELS] or [KINDS[al.kind][1]]

    def channels_used(self):
        """Where its alerts go while it broadcasts: each ticked kind's channels, the transit agencies' and road sources' own, the daily
        forecasts' - and where the weather commands are answered (mcIRC adds these to the node when it lacks them)."""
        wx = self.wx_channels_used()
        if not (self.api.get("enabled", False) and self.api.get("broadcast", False)): return wx
        boxes = [self.channel(k) for k in self.kinds_on()] + ([(self.api.get("forecast_channels", "") or "").strip() or self.channel("weather")] if self.api.get("forecast_on", False) else [])
        if "transit" in self.kinds_on(): boxes += list(self.api.get("transit_channels", {}).values())
        if "traffic" in self.kinds_on(): boxes += list(self.api.get("traffic_channels", {}).values())
        return [n for b in boxes for n in re.split(r"[,;\s]+", b or "") if n.strip()] + wx

    def channel(self, kind):
        return (self.api.get("channels", {}).get(kind) or KINDS[kind][1]).strip()

    def show_current(self):
        lines = [f"{al.text}  [{lab}]" for lab, al in self.current] or ["Nothing in force for your areas at the last check."]
        text = "\n".join(lines) + f"\n\nLast check: {time.strftime('%H:%M', time.localtime(self.last_check)) if self.last_check else 'not yet'}"
        show = getattr(self.api, "show_text", None)
        if show: show("Area alerts - in force now", text)
        else: self.api.notice(text)

    # ---- settings ----
    def build_options(self, parent):
        bg = parent["bg"]
        f = tk.Frame(parent, bg=bg)
        g = self.api.get
        self.v_on, self.v_bc = tk.BooleanVar(value=g("enabled", False)), tk.BooleanVar(value=g("broadcast", False))
        tk.Checkbutton(f, text="Check for alerts (they show in the 'Area alerts' window on this PC)", variable=self.v_on, bg=bg).pack(anchor="w")
        tk.Checkbutton(f, text="Broadcast to the mesh (this transmits on your radio)", variable=self.v_bc, bg=bg,
                       font=("TkDefaultFont", 9, "bold")).pack(anchor="w")
        tk.Label(f, bg=bg, fg="#555", wraplength=560, justify="left", text=(
            "Each alert once, at most one every 30 seconds (and 10 messages an hour - see Route and more), never in Public. A channel box can hold up to 5 channels "
            "(Add): the alert goes to each. A channel your node doesn't have is added to it. "
            "The first check (after starting mcIRC, switching on or adding areas) only shows what is already in force.")).pack(anchor="w", padx=18)
        self.keys = dict(g("keys", {}))
        self.key_vars = {}
        tabs = ttk.Notebook(f); tabs.pack(fill="both", expand=True, pady=4)
        pages = {}
        for name in ("Areas and alerts", "Public transit", "Traffic", "Weather commands", "Route and more"):
            pages[name] = tk.Frame(tabs, bg=bg); tabs.add(pages[name], text=name)
        self._areas_page(pages["Areas and alerts"], bg)
        self.extras_page(pages["Route and more"], bg)
        self.wx_page(pages["Weather commands"], bg)
        self.transit_page, self.traffic_page = pages["Public transit"], pages["Traffic"]
        self.feed_vars = {fid: tk.BooleanVar(value=True) for fid in g("transit_feeds", [])}
        self.tch_vars, self.rch_vars = {}, {}
        self.v_all = tk.BooleanVar(value=g("transit_all", False))
        self.v_km, self.v_roadwork = tk.StringVar(value=str(g("traffic_km", traffic.DEFAULT_KM))), tk.BooleanVar(value=g("roadwork", False))
        self._fill_transit(); self._fill_traffic()
        return f

    def _areas_page(self, page, bg):
        g = self.api.get
        box = tk.LabelFrame(page, text="Your areas", bg=bg); box.pack(fill="x", pady=4)
        row = tk.Frame(box, bg=bg); row.pack(fill="x", padx=4, pady=2)
        self._countries = places.countries()
        self.c_box = ttk.Combobox(row, values=[n for n, _ in self._countries], state="readonly", width=22)
        self.r_box = ttk.Combobox(row, state="readonly", width=22)
        self.a_box = ttk.Combobox(row, state="readonly", width=26)
        for w, lab in ((self.c_box, "Country"), (self.r_box, "Region"), (self.a_box, "Area")):
            tk.Label(row, text=lab + ":", bg=bg).pack(side="left"); w.pack(side="left", padx=(2, 8))
        self.c_box.bind("<<ComboboxSelected>>", lambda e: self._fill_regions())
        self.r_box.bind("<<ComboboxSelected>>", lambda e: self._fill_areas())
        row2 = tk.Frame(box, bg=bg); row2.pack(fill="x", padx=4, pady=2)
        self.chosen = list(g("areas", []))
        self.lst = tk.Listbox(row2, height=4, width=70)
        self.lst.pack(side="left", fill="x", expand=True)
        b = tk.Frame(row2, bg=bg); b.pack(side="left", padx=4)
        ttk.Button(b, text="Add area", command=self._add).pack(fill="x")
        ttk.Button(b, text="Remove", command=self._remove).pack(fill="x", pady=2)
        self._fill_list()

        kinds = tk.LabelFrame(page, text="Alert kinds, and the channel each goes to", bg=bg); kinds.pack(fill="x", pady=4)
        saved, chans = g("kinds", {}), g("channels", {})
        self.k_vars, self.ch_vars = {}, {}
        for i, (k, (title, default_ch)) in enumerate(KINDS.items()):
            self.k_vars[k] = tk.BooleanVar(value=saved.get(k, k in DEFAULT_ON))
            self.ch_vars[k] = tk.StringVar(value=chans.get(k, default_ch))
            tk.Checkbutton(kinds, text=title, variable=self.k_vars[k], bg=bg, anchor="w").grid(row=i, column=0, sticky="w")
            _chan_field(kinds, self.ch_vars[k], 20, public=False, max_items=MAX_CHANNELS, empty=f"({default_ch})").grid(row=i, column=1, padx=4, sticky="w")
        self._forecast_rows(kinds, bg, len(KINDS))
        opt = tk.Frame(page, bg=bg); opt.pack(fill="x", pady=2)
        self.v_level = tk.StringVar(value=g("min_level", "orange"))
        self.v_mag, self.v_rad = tk.StringVar(value=str(g("min_mag", 5.0))), tk.StringVar(value=str(g("quake_radius", 300)))
        tk.Label(opt, text="GDACS from level:", bg=bg).pack(side="left")
        ttk.Combobox(opt, textvariable=self.v_level, values=src.LEVELS, state="readonly", width=7).pack(side="left", padx=(2, 10))
        tk.Label(opt, text="Earthquakes from magnitude", bg=bg).pack(side="left")
        tk.Entry(opt, textvariable=self.v_mag, width=4).pack(side="left", padx=2)
        tk.Label(opt, text="within km", bg=bg).pack(side="left")
        tk.Entry(opt, textvariable=self.v_rad, width=5).pack(side="left", padx=2)
        tk.Label(page, bg=bg, fg="#555", wraplength=560, justify="left", text=(
            "Sources (free, no key): GDACS (UN / EU JRC), USGS, NOAA tsunami warning centres, Environment Canada, the US National Weather "
            "Service, MeteoAlarm. Places: GeoNames (CC BY 4.0). Official weather warnings are available for Canada, the US and 38 European "
            "countries; natural disasters and earthquakes everywhere.")).pack(anchor="w", pady=(4, 0))

    def _forecast_rows(self, parent, bg, row):
        """Daily weather: on / off, the time of each post, its channels (empty: the Weather warnings channels)."""
        g = self.api.get
        self.v_fc = tk.BooleanVar(value=g("forecast_on", False))
        self.v_fc3, self.v_fc5 = tk.BooleanVar(value=g("forecast_3day", True)), tk.BooleanVar(value=g("forecast_5day", True))
        self.v_fc3_at, self.v_fc5_at = tk.StringVar(value=g("forecast_3day_at", "06:00")), tk.StringVar(value=g("forecast_5day_at", "08:00"))
        self.v_fc_ch = tk.StringVar(value=g("forecast_channels", ""))
        tk.Checkbutton(parent, text="Daily weather for each area (Open-Meteo):", variable=self.v_fc, bg=bg, anchor="w").grid(row=row, column=0, sticky="w")
        _chan_field(parent, self.v_fc_ch, 20, public=False, max_items=MAX_CHANNELS, empty="(the Weather warnings channels)").grid(row=row, column=1, padx=4, sticky="w")
        times = tk.Frame(parent, bg=bg); times.grid(row=row + 1, column=0, columnspan=2, sticky="w", padx=(22, 0))
        for var, at, text in ((self.v_fc3, self.v_fc3_at, "3-day forecast at"), (self.v_fc5, self.v_fc5_at, "5-day outlook at")):
            tk.Checkbutton(times, text=text, variable=var, bg=bg).pack(side="left")
            tk.Entry(times, textvariable=at, width=6).pack(side="left", padx=(2, 12))
        tk.Label(times, text="(24-hour, e.g. 06:00 or 18:30)", bg=bg, fg="#555").pack(side="left")

    def _key_row(self, parent, bg, slot, help_text, url):
        """'How to get a free key' in plain words, a button opening the sign-up page, and the box for the key."""
        tk.Label(parent, text=help_text, bg=bg, fg="#8a4b00", wraplength=520, justify="left").pack(anchor="w", padx=22)
        row = tk.Frame(parent, bg=bg); row.pack(anchor="w", padx=22, pady=(0, 4))
        var = self.key_vars.get(slot) or tk.StringVar(value=self.keys.get(slot, ""))
        self.key_vars[slot] = var
        tk.Label(row, text="Free key:", bg=bg).pack(side="left")
        tk.Entry(row, textvariable=var, width=40, show="*").pack(side="left", padx=4)
        if url: ttk.Button(row, text="Open the sign-up page", command=lambda: webbrowser.open(url)).pack(side="left")

    def _scrolled(self, page, bg):
        for w in page.winfo_children(): w.destroy()
        canvas = tk.Canvas(page, bg=bg, highlightthickness=0, height=300)
        bar = ttk.Scrollbar(page, orient="vertical", command=canvas.yview)
        inner = tk.Frame(canvas, bg=bg)
        inner.bind("<Configure>", lambda e: canvas.configure(scrollregion=canvas.bbox("all")))
        canvas.create_window((0, 0), window=inner, anchor="nw"); canvas.configure(yscrollcommand=bar.set)
        canvas.pack(side="left", fill="both", expand=True); bar.pack(side="right", fill="y")
        return inner

    def _fill_transit(self):
        bg = self.transit_page["bg"]
        inner = self._scrolled(self.transit_page, bg)
        tk.Label(inner, bg=bg, wraplength=560, justify="left", text=(
            "The transit agencies serving your areas (from the Mobility Database). Tick the ones to follow. Alerts in force now; by default "
            "only service stops and big delays. Where an area has more than one agency, each has its own channel.")).pack(anchor="w")
        tk.Checkbutton(inner, text="All their alerts (detours, stop changes, lifts out of service ... - many)", variable=self.v_all, bg=bg).pack(anchor="w")
        seen = set()
        for a in self.chosen:
            feeds = [f for f in transit.feeds_for(a) if f["id"] not in seen]
            if not feeds: continue
            tk.Label(inner, text=places.label(a), bg=bg, font=("TkDefaultFont", 9, "bold")).pack(anchor="w", pady=(6, 0))
            for f in feeds:
                seen.add(f["id"])
                var = self.feed_vars.setdefault(f["id"], tk.BooleanVar(value=False))
                row = tk.Frame(inner, bg=bg); row.pack(anchor="w", fill="x", padx=10)
                tk.Checkbutton(row, text=transit.label(f) + ("   (free key needed)" if f["auth"] else ""), variable=var, bg=bg).pack(side="left")
                own = "#" + transit.slug(f) if len(feeds) > 1 or len(transit.feeds_for(a)) > 1 else self.ch_vars["transit"].get()
                ch = self.tch_vars.setdefault(f["id"], tk.StringVar(value=self.api.get("transit_channels", {}).get(f["id"], own)))
                _chan_field(row, ch, 22, public=False, max_items=MAX_CHANNELS, empty="(the kind's channel)").pack(side="right", padx=4)
                tk.Label(row, text="channel:", bg=bg).pack(side="right")
                if f["auth"]: self._key_row(inner, bg, f"transit:{f['id']}", transit.key_help(f), f["info"])
        if not seen:
            tk.Label(inner, bg=bg, fg="#555", wraplength=560, justify="left", text=(
                "No transit alert feed is known for your areas yet (add areas on the first tab). The Mobility Database lists the agencies "
                "that publish one: mobilitydatabase.org.")).pack(anchor="w", pady=6)

    def _fill_traffic(self):
        bg = self.traffic_page["bg"]
        inner = self._scrolled(self.traffic_page, bg)
        self._traffic_rows = set()
        tk.Label(inner, bg=bg, wraplength=560, justify="left", text=(
            "Road closures, crashes and incidents near your areas. British Columbia: DriveBC, no key. 20 other provinces, territories and "
            "US states: their 511 site, each needs a free developer key. With more than one road source, each has its own channel.")).pack(anchor="w")
        row = tk.Frame(inner, bg=bg); row.pack(anchor="w", pady=2)
        tk.Label(row, text="Within km of each area:", bg=bg).pack(side="left")
        tk.Entry(row, textvariable=self.v_km, width=5).pack(side="left", padx=4)
        tk.Checkbutton(inner, text="Roadwork too (only full closures otherwise)", variable=self.v_roadwork, bg=bg).pack(anchor="w")
        sites, slots = set(), {traffic.slot_for(a) for a in self.chosen} - {None}
        for a in self.chosen:
            tk.Label(inner, text=f"{places.label(a)}: {traffic.available(a)}", bg=bg, anchor="w").pack(anchor="w", pady=(6, 0))
            slot = traffic.slot_for(a)
            if slot and slot not in self._traffic_rows:
                self._traffic_rows.add(slot)
                row = tk.Frame(inner, bg=bg); row.pack(anchor="w", padx=22)
                own = "#" + traffic.slug(slot) if len(slots) > 1 else self.ch_vars["traffic"].get()
                ch = self.rch_vars.setdefault(slot, tk.StringVar(value=self.api.get("traffic_channels", {}).get(slot, own)))
                tk.Label(row, text=f"{traffic.label(slot)} goes to channel:", bg=bg).pack(side="left")
                _chan_field(row, ch, 22, public=False, max_items=MAX_CHANNELS, empty="(the kind's channel)").pack(side="left", padx=4)
            site = traffic.site_for(a)
            if site and site[0] not in sites:
                sites.add(site[0])
                self._key_row(inner, bg, f"511:{site[0]}", traffic.key_help(site),
                              f"https://{site[0]}{site[2]}" if site[2] else f"https://{site[0]}/my511/register")
        if not self.chosen: tk.Label(inner, text="Add areas on the first tab.", bg=bg, fg="#555").pack(anchor="w", pady=6)

    def _fill_regions(self):
        cc = dict(self._countries).get(self.c_box.get())
        self.r_box.config(values=places.regions(cc) if cc else []); self.r_box.set(""); self.a_box.config(values=[]); self.a_box.set("")

    def _fill_areas(self):
        cc = dict(self._countries).get(self.c_box.get())
        self.a_box.config(values=[a[0] for a in places.areas(cc, self.r_box.get())]); self.a_box.set("")

    def _add(self):
        cc = dict(self._countries).get(self.c_box.get())
        a = places.make(cc, self.r_box.get(), self.a_box.get()) if cc else None
        if a and not any(places.label(x) == places.label(a) for x in self.chosen):
            self.chosen.append(a); self._areas_changed()

    def _remove(self):
        for i in reversed(self.lst.curselection()): del self.chosen[i]
        self._areas_changed()

    def _areas_changed(self):
        self._fill_list()
        if hasattr(self, "transit_page"): self._fill_transit(); self._fill_traffic()

    def _fill_list(self):
        self.lst.delete(0, "end")
        for a in self.chosen: self.lst.insert("end", places.label(a))

    def apply_options(self):
        was_on = self.api.get("enabled", False)
        before = (self.api.get("areas", []), self.api.get("kinds", {}), self.api.get("transit_feeds", []))
        self.api.set("enabled", bool(self.v_on.get()))
        self.api.set("broadcast", bool(self.v_bc.get()))
        self.api.set("areas", self.chosen)
        self.api.set("kinds", {k: bool(v.get()) for k, v in self.k_vars.items()})
        self.api.set("channels", {k: v.get().strip() or KINDS[k][1] for k, v in self.ch_vars.items()})
        self.api.set("min_level", self.v_level.get() if self.v_level.get() in src.LEVELS else "orange")
        try: self.api.set("min_mag", max(2.5, float(self.v_mag.get())))
        except ValueError: pass
        try: self.api.set("quake_radius", max(10, min(2000, int(self.v_rad.get()))))
        except ValueError: pass
        self.api.set("transit_feeds", [fid for fid, v in self.feed_vars.items() if v.get()])
        self.api.set("transit_all", bool(self.v_all.get()))
        try: self.api.set("traffic_km", max(5, min(300, int(self.v_km.get()))))
        except ValueError: pass
        self.api.set("roadwork", bool(self.v_roadwork.get()))
        self.extras_apply()
        self.wx_apply()
        ticked = {fid for fid, v in self.feed_vars.items() if v.get()}
        self.api.set("transit_channels", {fid: v.get().strip() for fid, v in self.tch_vars.items() if fid in ticked and v.get().strip()})
        slots = {traffic.slot_for(a) for a in self.chosen} - {None}
        self.api.set("traffic_channels", {slot: v.get().strip() for slot, v in self.rch_vars.items() if slot in slots and v.get().strip()})
        keys = dict(self.keys)
        keys.update({slot: v.get().strip() for slot, v in self.key_vars.items()})
        self.api.set("keys", {k: v for k, v in keys.items() if v})
        if (self.v_on.get() and not was_on) or before != (self.api.get("areas", []), self.api.get("kinds", {}), self.api.get("transit_feeds", [])):
            self.quiet_next = True          # switched on, or new areas / kinds / agencies: what is already in force there is only shown
        self.last_check = 0.0
