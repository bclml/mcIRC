import os as _os; _os.environ["MCIRC_NO_LOG_FILE"] = "1"      # tests must never write to the bot's real log
import os, sys
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT); os.chdir(ROOT)
"""Bots' answers are cut by bytes, as the radio counts them (accents 2, emoji 4), and translated before the cutting.  No radio."""
import filecmp
sys.path[:0] = [os.path.join(ROOT, "packages", "area_alerts")]
import aa_sources
import gui_lang
import meshbot_common as mc

fails = []                                                  # 126 bytes: the radio's 160, less the longest node name (31), ': ' and a spare
def ok(label, cond, detail=""):
    print(f"[{'PASS' if cond else 'FAIL'}] {label}" + (f" - {ascii(detail)}" if detail and not cond else ""))
    if not cond: fails.append(label)

size = lambda t: len(t.encode("utf-8"))
ok("all five bots ship the same helper", all(filecmp.cmp(f"packages/{b}/meshbot_common.py", "packages/mesh_bot/meshbot_common.py", shallow=False)
   for b in ("area_alerts", "channel_list", "fun_bot", "hf_conditions")))
plain = "Hope: " + " ".join(["fourteen"] * 11) + " | " + " ".join(["second"] * 12)
ok("plain English is cut where it always was", mc.split_message(plain) == plain.split(" | "), mc.split_message(plain))
accents = " ".join(["éééé"] * 40)
ok("accented words: every part fits, no word lost", all(size(p) <= 126 for p in mc.split_message(accents, max_parts=9)) and
   " ".join(mc.split_message(accents, max_parts=9)) == accents)
ok("one long run of emoji: cut to fit, never through a character", size(mc.split_message("🐬" * 60)[0]) <= 126 and set(mc.split_message("🐬" * 60)[0]) == {"🐬"})
cut = mc.split_message(accents, max_parts=1)
ok("too long for the messages allowed: '…' at the end, and it still fits", len(cut) == 1 and cut[0].endswith("…") and size(cut[0]) <= 126, cut)
ok("the '@name: ' in front is counted in bytes too", mc.name_room({"nick": "Zoé🐬"}) == size("Zoé🐬") + 5)

import importlib.util
spec = importlib.util.spec_from_file_location("t_cmds", os.path.join(ROOT, "packages", "mesh_bot", "meshbot_cmds.py"))
cmds = importlib.util.module_from_spec(spec); spec.loader.exec_module(cmds)
one = [mc.split_message(cmds.greeting_for("Public One", g, "Public"), limit=115 - mc.name_room({"nick": "Public One"}), max_parts=2) for g in cmds.DEFAULT_GREETINGS]
ok("each default greeting is still one message (their symbols take a few bytes more)", all(len(p) == 1 for p in one), one)

class Api:                                                  # collects what would be sent, as mcIRC sends it: '@[name]: ' in front, translated once more
    def __init__(self): self.sent = []
    def after(self, ms, fn): fn()
    def reply(self, msg, text, private=None): self.sent.append(f"@[{msg['nick']}]: " + gui_lang.mesh(text))
hf = ("HF 0003Z: SFI 189, SSN 122, A 14, K 0 (quiet), noise S0-S1 | Day: 80m-40m Good, 30m-20m Fair, 17m-15m Poor, 12m-10m Poor | "
      "Night: 80m-40m Good, 30m-20m Fair, 17m-15m Poor, 12m-10m Poor")
wx = "Trois-Rivières: 14C thunderstorm, hail, wind 20 km/h SW, 80% RH | Today 14/8C freezing drizzle 80%rain | Mon 12/4C heavy showers 90%rain"
for code in ("fr", "es", "de", "pt"):
    gui_lang.set_mesh(code)
    for text in (hf, wx):
        api = Api(); mc.send_parts(api, {"nick": "Zoé Très-Long 🐬", "channel": "#x"}, text, label=True)
        ok(f"{code}: translated answers fit with the name in front", api.sent and all(size(s) <= 126 for s in api.sent), [size(s) for s in api.sent])
        ok(f"{code}: translating twice changes nothing more", gui_lang.mesh(gui_lang.mesh(text)) == gui_lang.mesh(text))
gui_lang.set_mesh("en")
fr = "AVERTISSEMENT de tempête hivernale en vigueur pour Québec, Lévis et l'Île-d'Orléans : visibilité réduite, poudrerie élevée, routes glacées"
ok("a French warning is shortened by bytes", size(aa_sources.short(fr)) <= 113 and aa_sources.short(fr).endswith("..."), aa_sources.short(fr))
ok("...a short one is left alone", aa_sources.short("Fin de l'alerte à Montréal") == "Fin de l'alerte à Montréal")

print("\nALL PASSED" if not fails else f"\n{len(fails)} FAILED: {fails}")
sys.exit(1 if fails else 0)
