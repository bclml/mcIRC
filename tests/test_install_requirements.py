import os as _os; _os.environ["MCIRC_NO_LOG_FILE"] = "1"      # tests must never write to the bot's real log
import os, sys
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT); os.chdir(ROOT)
"""Installing an addon that needs Python packages this PC lacks: the install box offers to install them now (pip for mcIRC's own
Python), only plain package names from addon.json, pip --user when needed, and the addon is reloaded after.  pip is a stand-in: nothing
is downloaded or installed."""
import types
from unittest import mock

import gui_addons as ga
import gui_update_ui as gu

fails = []
def ok(label, cond, detail=""):
    print(f"[{'PASS' if cond else 'FAIL'}] {label}" + (f" - {detail}" if detail and not cond else ""))
    if not cond: fails.append(label)

# ---- pip, as a stand-in
runs = []
def fake_run(results):
    """subprocess.run that answers each call with the next return code (0 = installed)."""
    codes = list(results)
    def run(cmd, **kw):
        runs.append(cmd)
        return types.SimpleNamespace(returncode=codes.pop(0) if codes else 1, stdout="pip says hi\n", stderr="")
    return run

with mock.patch("subprocess.run", fake_run([0])), mock.patch.object(ga, "missing_requirements", lambda names: []):
    still, said = ga.pip_install(["websocket-client"])
ok("pip installs the package into mcIRC's own Python", runs[-1] == [sys.executable, "-m", "pip", "install", "websocket-client"] and still == [], runs)
runs.clear()
with mock.patch("subprocess.run", fake_run([1, 0])), mock.patch.object(ga, "missing_requirements", lambda names: []), mock.patch("shutil.which", lambda n: None):
    still, said = ga.pip_install(["requests", "paho-mqtt"])
ok("not allowed for everyone: tried again with --user", [c[3:5] for c in runs] == [["install", "requests"], ["install", "--user"]] and still == [], runs)
runs.clear()
bad = ["--index-url=http://evil", "pkg==1.0", "http://x/y.whl", "../local", "a b", "-e", "git+https://x"]
with mock.patch("subprocess.run", fake_run([0])):
    still, said = ga.pip_install(bad)
ok("only plain package names: options, versions, paths and web addresses are never passed to pip", runs == [] and still == bad and "not plain" in said, runs)
with mock.patch("subprocess.run", fake_run([0])), mock.patch.object(ga, "missing_requirements", lambda names: []):
    ga.pip_install(["good-name", "--evil"])
ok("...mixed with a good name, only the good one goes to pip", runs[-1][-1] == "good-name" and "--evil" not in runs[-1], runs[-1])
runs.clear()
with mock.patch("subprocess.run", fake_run([1, 1])), mock.patch("shutil.which", lambda n: None), mock.patch.object(ga, "missing_requirements", lambda names: list(names)):
    still, said = ga.pip_install(["no-such-pkg"])
ok("pip fails: what is still missing, and pip's words", still == ["no-such-pkg"] and "pip says hi" in said)
ok("'websocket-client' is looked up as the module 'websocket'", ga.PIP_MODULES["websocket-client"] == "websocket")


# ---- the install box
class App:
    def __init__(s): s.lines, s.reloaded, s.addons = [], [], types.SimpleNamespace(loaded={"gotmaple_bridge": 1}, reload=lambda n: s.reloaded.append(n))
    def status_line(s, t, tag="text"): s.lines.append(t)
    def bg(s, fn, done):
        try: r = fn()
        except Exception as e: r = e
        done(r)
INFO = {"name": "gotmaple_bridge", "title": "GotMaple.ca bridge", "version": "1.0.0", "missing": ["websocket-client"]}
shown, asked = [], []
def boxes(answer):
    return (mock.patch.object(gu.messagebox, "showinfo", lambda t, m, **k: shown.append(("info", m))),
            mock.patch.object(gu.messagebox, "showerror", lambda t, m, **k: shown.append(("error", m))),
            mock.patch.object(gu.messagebox, "askyesno", lambda t, m, **k: asked.append(m) or answer))

app = App()
b = boxes(True)
with b[0], b[1], b[2], mock.patch.object(ga, "pip_install", lambda p: ([], "ok")):
    gu.installed_box(app, None, dict(INFO, missing=[]))
ok("nothing missing: just 'installed and switched on'", shown[-1] == ("info", "'GotMaple.ca bridge' 1.0.0 installed and switched on.") and not asked)
installed = []
with b[0], b[1], b[2], mock.patch.object(ga, "pip_install", lambda p: installed.append(p) or ([], "ok")):
    gu.installed_box(app, None, INFO)
ok("a package missing: it asks to install it now, naming it", asked and "websocket-client" in asked[-1] and "Install them now?" in asked[-1], asked[-1:])
ok("...yes: pip installs exactly what addon.json lists, and the addon is reloaded to use it", installed == [["websocket-client"]] and app.reloaded == ["gotmaple_bridge"]
   and shown[-1] == ("info", "Installed websocket-client. 'GotMaple.ca bridge' is ready."), (installed, app.reloaded, shown[-1:]))
ok("...Status says it's installing, then that it's ready", any("Installing websocket-client" in l for l in app.lines) and "is ready" in app.lines[-1], app.lines)
app = App(); installed.clear(); asked.clear()
b = boxes(False)
with b[0], b[1], b[2], mock.patch.object(ga, "pip_install", lambda p: installed.append(p) or ([], "ok")):
    gu.installed_box(app, None, INFO)
ok("no: nothing is installed, and the question said how to do it later", installed == [] and "pip install websocket-client" in asked[-1] and not app.reloaded)
app = App()
b = boxes(True)
with b[0], b[1], b[2], mock.patch.object(ga, "pip_install", lambda p: (["websocket-client"], "ERROR: no internet")):
    gu.installed_box(app, None, INFO)
ok("pip fails: an error with pip's words and the command to try, the addon not reloaded", shown[-1][0] == "error" and "no internet" in shown[-1][1]
   and "pip install websocket-client" in shown[-1][1] and not app.reloaded, shown[-1:])

print("\nALL PASSED" if not fails else f"\n{len(fails)} FAILED: {fails}")
sys.exit(1 if fails else 0)
