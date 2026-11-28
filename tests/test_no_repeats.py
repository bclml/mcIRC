import os as _os; _os.environ["MCIRC_NO_LOG_FILE"] = "1"      # tests must never write to the bot's real log
import os, sys
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT); os.chdir(ROOT)
"""The same alert isn't broadcast twice: a transit agency rewording it ('#1 DTEX at 3:22 ...' -> '#1 DTEX 3:22 ...') is not sent again.
No radio."""
import importlib.util

sys.path[:0] = [os.path.join(ROOT, "packages", "area_alerts")]
import aa_sources as src

fails = []
def ok(label, cond, detail=""):
    print(f"[{'PASS' if cond else 'FAIL'}] {label}" + (f" - {detail}" if detail and not cond else ""))
    if not cond: fails.append(label)

spec = importlib.util.spec_from_file_location("t_nr_area", os.path.join(ROOT, "packages", "area_alerts", "area_alerts.py"))
area = importlib.util.module_from_spec(spec); spec.loader.exec_module(area)
w = area.wording
ok("the same alert reworded has the same words", w("BC Transit: #1 DTEX at 3:22 is cancelled due to staff shortage.") == w("BC Transit: #1 DTEX 3:22 is cancelled due to staff shortage"))
ok("...but another time, route or stop is another alert", len({w("#1 DTEX 3:22 cancelled"), w("#1 DTEX 3:52 cancelled"), w("#10 DTEX 3:22 cancelled"),
                                                               w("#1 CCEX 3:22 cancelled")}) == 4)

class API:
    def __init__(self): self.s, self.lines = {"enabled": True, "broadcast": True}, []
    def get(self, k, d=None): return self.s.get(k, d)
    def set(self, k, v): self.s[k] = v
    def write(self, win, text): self.lines.append(text)
    def log(self, *a, **k): pass
    connected = False
a = area.Addon.__new__(area.Addon); a.api = API()
a.busy, a.unloaded, a.quiet_next, a.queue, a.sent_times, a.source_of, a.current = False, False, False, [], [], {}, []
a.drain = lambda: None
a._checked(([("Nanaimo", src.Alert("t1", "transit", "BC Transit: #1 DTEX at 3:22 is cancelled due to staff shortage.", ""))], []))
ok("a new alert is broadcast", [q.id for q in a.queue] == ["t1"])
a._checked(([("Nanaimo", src.Alert("t2", "transit", "BC Transit: #1 DTEX 3:22 is cancelled due to staff shortage", ""))], []))
ok("the agency rewords it (a new id): shown as '(again, not sent)', not broadcast again", [q.id for q in a.queue] == ["t1"]
   and a.api.lines[-1].startswith("(again, not sent)"), a.api.lines)
a._checked(([("Nanaimo", src.Alert("t3", "transit", "BC Transit: #1 DTEX 3:52 is cancelled due to staff shortage", ""))], []))
ok("another bus (3:52) is broadcast", [q.id for q in a.queue] == ["t1", "t3"])
a.api.s["sent_words"] = {k: v - area.SAME_WORDS - 1 for k, v in a.api.s["sent_words"].items()}
a._checked(([("Nanaimo", src.Alert("t4", "transit", "BC Transit: #1 DTEX 3:22 is cancelled due to staff shortage", ""))], []))
ok("...after 6 hours the same words count as new again", [q.id for q in a.queue][-1] == "t4")

# one earthquake near several of your areas: one alert, worded for the nearest area (not one per area)
q = lambda d, name: src.Alert("usgs:uw1", "quakes", f"Earthquake M3.3: 19 km ESE of Forks, Washington ({d} km from {name})", "USGS")
a.queue, a.api.lines = [], []
a._checked(([("Lower Mainland", q(170, "Lower Mainland")), ("Vancouver Island", q(80, "Vancouver Island")), ("Nanaimo", q(139, "Nanaimo")),
             ("Capital Regional District", q(80, "Capital Regional District (Victoria)")),
             ("Nanaimo", src.Alert("usgs:uw2", "quakes", "Earthquake M4.1: 30 km W of Port Alice (60 km from Nanaimo)", "USGS"))], []))
ok("one quake in four areas: queued once, plus the other quake", [x.id for x in a.queue] == ["usgs:uw1", "usgs:uw2"], [x.text for x in a.queue])
ok("...worded for the nearest area (the first of two equally near)", a.queue[0].text.endswith("(80 km from Vancouver Island)"), a.queue[0].text)
ok("...and shown once in the window", sum("Forks" in l for l in a.api.lines) == 1, a.api.lines)
a._checked(([("Sea to Sky", q(211, "Sea to Sky"))], []))
ok("...and not again at the next check from another area", [x.id for x in a.queue] == ["usgs:uw1", "usgs:uw2"])

# a source that is down is said once, not every check for every area - and once more when it answers again
E = ["disasters for Lower Mainland: HTTPSConnectionPool(host='www.gdacs.org', port=443): Read timed out. (read timeout=20)",
     "disasters for Vancouver Island: 503 Server Error: Service Unavailable for url: https://www.gdacs.org/gdacsapi/api/x",
     "disasters for Sunshine Coast: HTTPSConnectionPool(host='www.gdacs.org', port=443): Read timed out. (read timeout=20)",
     "weather for Lower Mainland: HTTPSConnectionPool(host='weather.gc.ca', port=443): Max retries exceeded (Failed to resolve)"]
ok("one source per service, whatever the area, with a short reason", area.failing_sources(E) ==
   {"natural disasters (GDACS)": "it didn't answer in time", "weather warnings": "no connection"}, area.failing_sources(E))
logged = []
a.api.log = lambda text, level="info": logged.append((level, text))
a.failing = {}
a.report_failing(E)
ok("first check with GDACS down: one line for it (not one per area)", [l for l in logged if "GDACS" in l[1]] ==
   [("warn", "Area alerts: couldn't read natural disasters (GDACS) (it didn't answer in time). It keeps trying at every check and says so here when it answers again.")], logged)
logged.clear()
for _ in range(5): a.report_failing(E)
ok("...the next checks while it is still down: nothing more", logged == [], logged)
a.report_failing(E[3:])
ok("GDACS answers again: said once", logged == [("info", "Area alerts: natural disasters (GDACS) is answering again.")], logged)
logged.clear(); a.report_failing([])
ok("...and the weather source too, when it does", logged == [("info", "Area alerts: weather warnings is answering again.")], logged)
logged.clear(); a._checked(([], E[:1]))
ok("a whole check with a failing source reports it the same way", logged and "GDACS" in logged[0][1], logged)

print("\nALL PASSED" if not fails else f"\n{len(fails)} FAILED: {fails}")
sys.exit(1 if fails else 0)
