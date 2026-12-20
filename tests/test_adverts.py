from unittest import mock
import os as _os; _os.environ["MCIRC_NO_LOG_FILE"] = "1"      # tests must never write to the bot's real log
import os, sys
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT); os.chdir(ROOT)
import json, os, subprocess, sys, tempfile, threading, time, textwrap, queue
sys.path.insert(0, ROOT)
import tkinter as tk
import meshcore_io as io
import gui_adverts as ga

fails = []
def ok(label, cond, detail=""):
    print(f"[{'PASS' if cond else 'FAIL'}] {label}" + (f" - {detail}" if detail and not cond else ""))
    if not cond: fails.append(label)

# ---------------------------------------------------------------- connection argument mapping
ok("USB -> --serial", ga.helper_args(["-s", "COM4"]) == ["--serial", "COM4"])
ok("USB with baud", ga.helper_args(["-s", "COM4", "-b", "9600"]) == ["--serial", "COM4", "--baud", "9600"])
ok("TCP -> --tcp/--port", ga.helper_args(["-t", "10.0.0.5", "-p", "5000"]) == ["--tcp", "10.0.0.5", "--port", "5000"])
ok("Bluetooth -> --ble (it stays connected; sends go through it)", ga.helper_args(["-a", "AA:BB:CC:DD:EE:FF"]) == ["--ble", "AA:BB:CC:DD:EE:FF"]
   and ga.helper_args(None) is None and ga.helper_args(["-a", ""]) is None)

# ---------------------------------------------------------------- the real helper script against a stand-in meshcore library
stub = tempfile.mkdtemp()
os.makedirs(os.path.join(stub, "meshcore"))
open(os.path.join(stub, "meshcore", "__init__.py"), "w").write(textwrap.dedent('''
    import asyncio, enum, sys
    class EventType(enum.Enum):
        CONTACTS = "contacts"; NEW_CONTACT = "new_contact"; ADVERTISEMENT = "advertisement"; RX_LOG_DATA = "rx_log_data"
        MESSAGES_WAITING = "messages_waiting"; NO_MORE_MSGS = "no_more_messages"; ERROR = "error"; CHANNEL_MSG_RECV = "channel_message"; OK = "ok"
    class Ev:
        def __init__(self, payload, type=None): self.payload = payload; self.type = type
    INBOX = [{"type": "CHAN", "channel_idx": 10, "text": "Ann: hello mesh", "path_len": 2, "SNR": 7.0, "sender_timestamp": 1}]
    class Cmds:
        def __init__(self, mc): self.mc = mc
        async def get_msg(self):
            if INBOX: return Ev(INBOX.pop(0), EventType.CHANNEL_MSG_RECV)
            return Ev({}, EventType.NO_MORE_MSGS)
        async def send_chan_msg(self, idx, text):
            print("STUB chan %d %s" % (idx, text), file=sys.stderr, flush=True); return Ev({}, EventType.CHANNEL_MSG_RECV)
        async def send_msg(self, contact, text):
            print("STUB msg %s %s" % (contact["public_key"][:6], text), file=sys.stderr, flush=True); return Ev({}, EventType.CHANNEL_MSG_RECV)
        async def send(self, data, expected_events=None, timeout=None):
            print("STUB raw %s" % data.hex(), file=sys.stderr, flush=True); return Ev({}, EventType.OK)
        async def get_contacts(self, lastmod=0):
            print("STUB get_contacts lastmod=%d" % lastmod, file=sys.stderr, flush=True)
            await self.mc.fire(EventType.CONTACTS, {"k1": {"public_key": "aa" * 32, "adv_name": "Catchup Node", "type": 2, "adv_lat": 49.1, "adv_lon": -123.1, "lastmod": 5}})
    class MeshCore:
        _lastmod = 0
        auto_update_contacts = False
        def __init__(self): self.subs = {}; self.commands = Cmds(self)
        @classmethod
        async def create_serial(cls, port, baud=115200):
            mc = cls(); asyncio.get_event_loop().call_later(0.4, lambda: asyncio.ensure_future(mc.later())); return mc
        @classmethod
        async def create_tcp(cls, host, port): return await cls.create_serial(host)
        @classmethod
        async def create_ble(cls, addr): return await cls.create_serial(addr)
        def get_contact_by_key_prefix(self, prefix):
            return {"public_key": "dd" * 32} if ("dd" * 32).startswith(prefix) else None
        def subscribe(self, et, cb): self.subs.setdefault(et, []).append(cb)
        async def fire(self, et, payload):
            for cb in self.subs.get(et, []): await cb(Ev(payload))
        async def later(self):
            await self.fire(EventType.ADVERTISEMENT, {"public_key": "bb" * 32})
            await self.fire(EventType.CONTACTS, {"k2": {"public_key": "bb" * 32, "adv_name": "Fresh Repeater", "type": 2, "adv_lat": 49.3, "adv_lon": -123.3, "lastmod": 9}})
            await self.fire(EventType.NEW_CONTACT, {"public_key": "cc" * 32, "adv_name": "Pending Guy", "type": 1})
            await self.fire(EventType.RX_LOG_DATA, {"path_len": 2, "path": "a1b2", "path_hash_size": 1, "payload_typename": "GRP_TXT", "snr": 6.5, "message": "secret text"})
            if "--messages" in sys.argv:
                INBOX.append({"type": "CHAN", "channel_idx": 10, "text": "Bob: second one", "path_len": 255, "SNR": 9.0, "sender_timestamp": 2})
                await self.fire(EventType.MESSAGES_WAITING, {})
                await asyncio.sleep(0.2)
        async def disconnect(self): print("STUB disconnect", file=sys.stderr, flush=True)
'''))
env = dict(os.environ, PYTHONPATH=stub, PYTHONUTF8="1")
def run_helper(lastmod, *more):
    p = subprocess.run([sys.executable, ga.HELPER, "--serial", "COM9", "--lastmod", str(lastmod), "--seconds", "4", *more], capture_output=True, text=True, env=env, timeout=30)
    return [json.loads(l) for l in p.stdout.splitlines() if l.startswith("{")], p.stderr
ev, err = run_helper(100)
kinds = [e["event"] for e in ev]
ok("helper: catch-up contact, ready, advert, contact, new_contact, heard route", kinds == ["contact", "ready", "advert", "contact", "new_contact", "rx"], kinds)
rx = next((e for e in ev if e["event"] == "rx"), {})
ok("a heard route is passed on as its path only - never any message text", rx.get("path") == "a1b2" and "secret" not in json.dumps(rx), rx)
ok("helper asks only for changes since lastmod and disconnects", "lastmod=100" in err and "STUB disconnect" in err, err)
ev0, err0 = run_helper(0)
ok("helper: with nothing known the first full load is silent", [e["event"] for e in ev0][0] == "ready" and "lastmod=0" in err0, [e["event"] for e in ev0])
ok("helper prints no message text fields", not any("text" in json.dumps(e) for e in ev))
evm, _ = run_helper(100, "--messages")
msgs = [e["payload"]["text"] for e in evm if e["event"] == "msg"]
ok("--messages: what the node had waiting comes right after 'ready', and a new one as soon as the node says it arrived",
   msgs == ["Ann: hello mesh", "Bob: second one"] and [e["event"] for e in evm].index("msg") == [e["event"] for e in evm].index("ready") + 1, [e["event"] for e in evm])

# --commands: sends through the listener's own connection
cmds_in = "\n".join(json.dumps(c) for c in ({"id": 1, "cmd": "chan", "idx": 3, "text": "hello chan"}, {"id": 2, "cmd": "msg", "to": "dddddd", "text": "hi dd"},
                                             {"id": 3, "cmd": "msg", "to": "eeeeee", "text": "nobody"}, {"id": 4, "cmd": "raw", "hex": "1100aabbcc"},
                                             {"id": 5, "cmd": "raw", "hex": "11" * 200})) + "\n"
pc = subprocess.run([sys.executable, ga.HELPER, "--ble", "AA:BB", "--lastmod", "100", "--seconds", "4", "--commands"], input=cmds_in, capture_output=True,
                    text=True, env=env, timeout=30)
sent = {e["id"]: e for e in (json.loads(l) for l in pc.stdout.splitlines() if l.startswith("{")) if e["event"] == "sent"}
ok("--ble --commands: channel and private messages go out over the listener's connection, each answered", sent.get(1, {}).get("ok") and sent.get(2, {}).get("ok")
   and "STUB chan 3 hello chan" in pc.stderr and "STUB msg dddddd hi dd" in pc.stderr, (sent, pc.stderr[-300:]))
ok("a raw packet goes out unchanged with CMD_SEND_RAW_PACKET (0x41, priority 1)", sent.get(4, {}).get("ok") and "STUB raw 41011100aabbcc" in pc.stderr, (sent.get(4), pc.stderr[-300:]))
ok("...one longer than the radio can send is refused without asking the radio", sent.get(5, {}).get("ok") is False and "STUB raw 4101" + "11" * 200 not in pc.stderr)
ok("...an unknown contact is reported as such (mcIRC then puts the contact back on the radio)", sent.get(3, {}).get("ok") is False
   and "err_code_not_found" in sent.get(3, {}).get("error", ""), sent.get(3))

# ---------------------------------------------------------------- AdvertWatcher with a fake helper (timing / preemption / failure)
import mcIRC
root = tk.Tk()
app = mcIRC.App(root, demo=True)
app.settings["advert_listen"] = True
w = app.adverts
io.CONNECTION_ARGS = ["-s", "COM9"]
fake = os.path.join(stub, "fake_helper.py")
open(fake, "w").write(textwrap.dedent('''
    import json, sys, time
    p = lambda **k: print(json.dumps(k), flush=True)
    time.sleep(0.3); p(event="ready"); time.sleep(0.4)
    p(event="advert", public_key="dd" * 32)
    p(event="contact", contact={"public_key": "dd" * 32, "adv_name": "Instant Node", "type": 2, "adv_lat": 49.2, "adv_lon": -123.2, "lastmod": 50})
    time.sleep(60)
'''))
ga.HELPER = fake
while not app.q.empty(): app.q.get_nowait()
stop = threading.Event()
t0 = time.time(); got = []
th = threading.Thread(target=lambda: w.listen(30, stop), daemon=True); th.start()
item = None
while time.time() - t0 < 8 and item is None:
    try:
        it = app.q.get(timeout=0.05)
        if it[0] == "advert": item = it
    except queue.Empty: pass
latency = time.time() - t0
ok("an advert reaches the app queue within ~2 s (instant, not at the next poll)", item and item[0] == "advert" and item[2]["adv_name"] == "Instant Node" and latency < 3, (item, latency))
# someone else needs the radio -> listener lets go quickly
t1 = time.time()
with io.MESH_LOCK:
    waited = time.time() - t1
ok("another user of the radio gets the lock quickly (listener stepped aside)", waited < 3, waited)
th.join(10)
ok("listener thread ended and process is gone", not th.is_alive() and w.proc is None)
ok("lock is free afterwards", io.MESH_LOCK.acquire(False) and (io.MESH_LOCK.release() or True))
# sends go through the running listener - no new connection, the listener keeps listening
echo = os.path.join(stub, "echo_helper.py")
open(echo, "w").write(textwrap.dedent('''
    import json, sys, threading, time
    p = lambda **k: print(json.dumps(k), flush=True)
    def rd():
        for line in sys.stdin:
            c = json.loads(line)
            print("GOT " + c["cmd"] + " " + str(c.get("idx", c.get("to"))) + " " + c["text"], file=sys.stderr, flush=True)
            p(event="sent", id=c["id"], ok=c["text"] != "refuse me", error="" if c["text"] != "refuse me" else "the node refused it")
    threading.Thread(target=rd, daemon=True).start()
    time.sleep(0.2); p(event="ready"); time.sleep(60)
'''))
ga.HELPER = echo
stop2 = threading.Event()
th2 = threading.Thread(target=lambda: w.listen(30, stop2), daemon=True); th2.start()
t0 = time.time()
while not w.ready and time.time() - t0 < 8: time.sleep(0.05)
saved_ea = io.FAST_SEND
calls = []
with mock.patch.object(io, "_run_cli", side_effect=lambda *a, **k: calls.append(a) or (_ for _ in ()).throw(AssertionError("meshcli used"))):
    t1 = time.time()
    r1 = io.execute_mesh_command(io.CONNECTION_ARGS + ["chan", "3", "hi there"])
    r2 = io.execute_mesh_command(io.CONNECTION_ARGS + ["public", "hello all"])
    r3 = io.execute_mesh_command(io.CONNECTION_ARGS + ["msg", "ab" * 6, "psst"])
    took = time.time() - t1
    try: io.execute_mesh_command(io.CONNECTION_ARGS + ["chan", "3", "refuse me"]); refused = None
    except RuntimeError as e: refused = str(e)
ok("with the listener connected, channel / Public / private sends go through it - no meshcli, no new connection", w.ready and r1.returncode == 0
   and r2.returncode == 0 and r3.returncode == 0 and not calls and took < 3 and th2.is_alive(), (w.ready, calls, took))
ok("...a send the node refuses is reported as failed (not sent again by meshcli)", refused and "refused" in refused and not calls, refused)
ok("...other commands still take the radio from the listener as before", io.FAST_SEND is not None and saved_ea(["infos"]) is None)
# over Bluetooth every other command runs on the listener's connection too (meshcli's own code, its output passed back)
open(echo, "w").write(textwrap.dedent('''
    import json, sys, threading, time
    p = lambda **k: print(json.dumps(k), flush=True)
    def rd():
        for line in sys.stdin:
            c = json.loads(line)
            if c["cmd"] == "cli": p(event="cli", id=c["id"], stdout=json.dumps({"tx_power": 22, "name": "Node"}) + " ran:" + " ".join(c["args"]), stderr="")
            else: p(event="sent", id=c["id"], ok=True, error="")
    threading.Thread(target=rd, daemon=True).start()
    time.sleep(0.2); p(event="ready"); time.sleep(60)
'''))
stop2.set(); w.interrupt(); th2.join(10)
io.CONNECTION_ARGS = ["-a", "AA:BB:CC:DD:EE:FF"]
stop3 = threading.Event(); duty_calls = []
th3 = threading.Thread(target=lambda: w.listen(30, stop3, lambda: duty_calls.append(io.execute_mesh_command(io.CONNECTION_ARGS + [".infos"]))), daemon=True)
th3.start()
t0 = time.time()
while not w.ready and time.time() - t0 < 8: time.sleep(0.05)
with mock.patch.object(io, "_run_cli", side_effect=AssertionError("meshcli used")):
    r = io.execute_mesh_command(io.CONNECTION_ARGS + [".infos", ".ver"])
    t1 = time.time()
    while not duty_calls and time.time() - t1 < 6: time.sleep(0.1)
ok("Bluetooth: any command runs on the listener's open connection and gives meshcli's output", r.returncode == 0 and "ran:.infos .ver" in r.stdout
   and '"tx_power"' in r.stdout, r.stdout)
ok("...the connection's routine jobs run through it while it listens (no new Bluetooth connection each time)", duty_calls and "ran:.infos" in duty_calls[0].stdout)
ok("...'reboot' still goes the usual way", w.run_through(["reboot"]) is None)
stop3.set(); w.interrupt(); th3.join(10)
io.CONNECTION_ARGS = ["-s", "COM9"]
ok("USB / Wi-Fi: other commands keep their own connection (cheap there); only messages go through the listener", w.run_through([".infos"]) is None)
import gui_nodes
with mock.patch.object(io, "execute_mesh_command", return_value=mock.Mock(stdout="Connected... timed out", stderr="")):
    try: gui_nodes.fetch_radio_contacts(); empty = "returned"
    except RuntimeError as e: empty = str(e)
ok("a contact list that didn't come back is an error, not 'no contacts' (which made favorites disappear)", "did not come back" in empty, empty)
ok("...after the listener has stopped, sends go through meshcli again", w.send_through(["chan", "3", "x"]) is None and not w.ready)
# a stretch that ends while a send is on its way waits for the radio's answer (it was marked NOT SENT though it went out)
slow = os.path.join(stub, "slow_helper.py")
open(slow, "w").write(textwrap.dedent("""
    import json, sys, threading, time
    p = lambda **k: print(json.dumps(k), flush=True)
    def rd():
        for line in sys.stdin:
            c = json.loads(line); time.sleep(1.5); p(event="sent", id=c["id"], ok=True, error="")
    threading.Thread(target=rd, daemon=True).start()
    time.sleep(0.2); p(event="ready"); time.sleep(60)
"""))
ga.HELPER = slow
stop4 = threading.Event()
th4 = threading.Thread(target=lambda: w.listen(1, stop4), daemon=True); th4.start()      # a 1-second stretch
t0 = time.time()
while not w.ready and time.time() - t0 < 8: time.sleep(0.05)
try: late = w.send_through(["chan", "3", "just in time"])
except RuntimeError as e: late = e
th4.join(30)
ok("a send handed over just before the stretch ends is waited for - not marked as failed", getattr(late, "returncode", None) == 0, late)
stop5 = threading.Event(); res5 = {}
th5 = threading.Thread(target=lambda: w.listen(30, stop5), daemon=True); th5.start()
t0 = time.time()
while not w.ready and time.time() - t0 < 8: time.sleep(0.05)
def send5():
    try: res5["r"] = w.send_through(["chan", "3", "on its way"])
    except RuntimeError as e: res5["r"] = e
sender = threading.Thread(target=send5, daemon=True); sender.start()
time.sleep(0.3)
with io.MESH_LOCK:                                   # another part of mcIRC needs the radio while that send is on its way
    got_lock_after = time.time() - t0
sender.join(10); th5.join(15)
ok("...and when another part of mcIRC needs the radio meanwhile, the send is still confirmed first (was: killed, NOT SENT)",
   getattr(res5.get("r"), "returncode", None) == 0, res5)
ga.HELPER = fake
ga.HELPER = fake

# an ordinary (uncontended) hold must be fully released: another thread gets the lock straight away
def hold_once():
    with io.MESH_LOCK: pass
hold_once(); hold_once()
res = []
def other():
    got = io.MESH_LOCK.acquire(True, 2); res.append(got)
    if got: io.MESH_LOCK.release()
th2 = threading.Thread(target=other, daemon=True); th2.start(); th2.join(3)
ok("an uncontended with-block fully releases the lock (no leaked hold)", res == [True], res)
# lock still re-entrant like an RLock
with io.MESH_LOCK:
    with io.MESH_LOCK: pass
ok("MESH_LOCK stays re-entrant", True)

# failure handling: helper that cannot connect
open(fake, "w").write('import json; print(json.dumps({"event": "error", "message": "could not open port"}), flush=True)\n')
for i in range(3):
    t = time.time(); w.listen(2, threading.Event())
ok("after 3 failures listening switches itself off", w.disabled is True and w.failures >= 3)
t = time.time(); w.listen(1, threading.Event())
ok("then it just waits like before", 0.8 < time.time() - t < 2.5)
w.disabled = False; w.failures = 0

# turned off in Options / Bluetooth -> plain wait, nothing started
app.settings["advert_listen"] = False
t = time.time(); w.listen(1, threading.Event()); ok("setting off -> plain wait", w.proc is None and 0.8 < time.time() - t < 2.5)
app.settings["advert_listen"] = True
io.CONNECTION_ARGS = ["-a", "AA:BB:CC:DD:EE:FF"]
t = time.time(); w.listen(1, threading.Event()); ok("Bluetooth -> plain wait", w.proc is None and 0.8 < time.time() - t < 2.5)
io.CONNECTION_ARGS = None

# ---------------------------------------------------------------- GUI side
while not app.q.empty(): app.q.get_nowait()
app.adverts._event({"event": "msg", "payload": {"type": "CHAN", "channel_idx": 0, "text": "Ann: via the listener", "path_len": 1, "SNR": 6.0}})
got = []
while not app.q.empty(): got.append(app.q.get_nowait())
ok("a message the listener fetched goes to mcIRC exactly like one from the regular poll", any(g[0] == "chat" and g[1] == "in" and g[3].endswith("via the listener")
   and g[4] == "Ann" for g in got), got)
ok("with the listener working, one listening stretch is a minute; without it, the poll interval",
   (app.adverts.window(20) == 60) == app.adverts.enabled() and app.adverts.window(90) >= 90)
while not app.q.empty(): app.q.get_nowait()
app.settings["advert_notices"] = True
key = "ee" * 32
# a DM window that only knows the key prefix
app._dm_in("hi", key[:12], {"snr": 5, "hops": 1})
ok("setup: key-only window exists", "@" + key[:8] in app.windows, list(app.windows))
app._h_advert("contact", {"public_key": key, "adv_name": "Frenchie Cap", "type": 1, "adv_lat": 49.1, "adv_lon": -123.0, "last_advert": 7, "lastmod": 7})
ok("advert: node stored", app.nodes.find_by_prefix(key[:12])["name"] == "Frenchie Cap")
ok("advert: the key-only private window got its real name at once", "@Frenchie Cap" in app.windows and "@" + key[:8] not in app.windows, list(app.windows))
status = app.status.text.get("1.0", "end")
ok("first sighting announced in Status", "New companion heard: Frenchie Cap" in status, status[-200:])
app._h_advert("contact", {"public_key": key, "adv_name": "Frenchie Cap", "type": 1, "lastmod": 8})
ok("a repeat advert is not announced again", app.status.text.get("1.0", "end").count("New companion heard: Frenchie Cap") == 1)
app._h_advert("new_contact", {"public_key": "ff" * 32, "adv_name": "Waiting Node", "type": 2})
n = app.nodes.find_by_prefix("ff" * 6)
ok("manual-add advert remembered as not on the radio", n and n["on_radio"] == 0)
ok("...and announced as waiting for approval", "waiting for approval" in app.status.text.get("1.0", "end"))
app.settings["advert_notices"] = False
app._h_advert("contact", {"public_key": "12" * 32, "adv_name": "Quiet Node", "type": 2})
ok("notices can be switched off", "Quiet Node" not in app.status.text.get("1.0", "end") and app.nodes.find_by_prefix("12" * 6))
app.open_node_list(); root.update()
app._h_advert("contact", {"public_key": "34" * 32, "adv_name": "Listed Live", "type": 2}); root.update()
ok("open node list updates live", any("Listed Live" in str(app.nodes_win.t.item(i, "values")) for i in app.nodes_win.t.get_children()))
ok("max_lastmod works", app.nodes.max_lastmod() >= 0)
ok("Options has the new switches", "advert_listen" in app.settings and "advert_notices" in app.settings)
root.destroy()
print("\nALL PASSED" if not fails else f"\n{len(fails)} FAILED: {fails}")
sys.exit(1 if fails else 0)
