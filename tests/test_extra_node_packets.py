import os as _os; _os.environ["MCIRC_NO_LOG_FILE"] = "1"      # tests must never write to the bot's real log
import os, sys
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT); os.chdir(ROOT)
"""Packets heard by an extra node (2026.12.20, GotMaple.ca bridge on more than one radio): its own listener runs only while an addon that works on
that node wants every packet; those packets reach only addons that say they handle other nodes (packets_from_all_nodes) and have that node
ticked; the main radio's packets reach every addon as before; send_raw_packet(node=...) goes through that node's listener.  Pretend radios only."""
from types import SimpleNamespace

import gui_addons
import gui_multinode as gm

fails = []
def ok(label, cond, detail=""):
    print(f"[{'PASS' if cond else 'FAIL'}] {label}" + (f" - {detail}" if detail and not cond else ""))
    if not cond: fails.append(label)

got = []
class Old:                       # an addon from before: main radio only
    def on_packet(self, pkt): got.append(("old", pkt.get("node")))
class Multi:                     # handles every node it works on
    packets_from_all_nodes = True
    def on_packet(self, pkt): got.append(("multi", pkt.get("node")))

app = SimpleNamespace(settings={"addons": {"old": {"_nodes": ["main", "wifi 1"]}, "multi": {"_nodes": ["main", "wifi 1"]}}},
                      raw_packets_wanted={"multi"}, status_line=lambda *a, **k: None)
mgr = gui_addons.AddonManager.__new__(gui_addons.AddonManager)
mgr.app, mgr.loaded = app, {"old": (Old(), SimpleNamespace()), "multi": (Multi(), SimpleNamespace())}
app.addons = mgr
mgr.dispatch("on_packet", {"packet": "11"})
ok("the main radio's packets: every addon, as before", sorted(got) == [("multi", None), ("old", None)], got)
got.clear()
mgr.dispatch("on_packet", {"packet": "11", "node": "wifi 1"})
ok("an extra node's packets: only addons that handle other nodes and work on it", got == [("multi", "wifi 1")], got)
got.clear(); app.settings["addons"]["multi"]["_nodes"] = ["main"]
mgr.dispatch("on_packet", {"packet": "11", "node": "wifi 1"})
ok("...not when that node isn't ticked for it", got == [], got)

node = gm.ExtraNode(app, {"label": "wifi 1", "mode": "usb", "port": "COM5"})
ok("an extra node's listener uses its own port and lock", node.watcher._conn() == ["-s", "COM5"] and node.watcher._lock() is node.lock)
ok("...off while no addon working on it wants every packet", not node.watcher.wanted())
app.settings["addons"]["multi"]["_nodes"] = ["main", "wifi 1"]
ok("...on once one does", node.watcher.wanted() and node.watcher.enabled())
ok("...it never fetches messages (the node's own polls do) and reads no contacts", not node.watcher._takes_messages() and node.watcher._wants_raw())
ok("each connect counts up (addons see a reconnect)", node.epoch == 0)

app.extra_nodes = {"wifi 1": node}
api = gui_addons.AddonAPI(app, "multi")
ok("send_raw_packet to an extra node that isn't connected: nothing sent", api.send_raw_packet(b"\x11\x00x", node="wifi 1") is None)
node.connected = True
node.watcher.send_raw = lambda raw: ("wifi 1", raw)
ok("...connected: it goes through that node's listener", api.send_raw_packet(b"\x11\x00x", node="wifi 1") == ("wifi 1", b"\x11\x00x"))
node.epoch = 4
ok("api.node_epoch for an extra node; None for the main one", api.node_epoch("wifi 1") == 4 and api.node_epoch("main") is None)

print("\nALL PASSED" if not fails else f"\n{len(fails)} FAILED: {fails}")
sys.exit(1 if fails else 0)
