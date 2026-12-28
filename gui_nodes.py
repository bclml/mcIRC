"""Long-term memory of every node the radio has told us about.

A MeshCore node only holds a limited number of contacts (about 350).  This store keeps everything it has ever
listed (in nodes.db next to the script) so the map and node list can show far more than the radio can, and
forgets nodes that haven't been seen for N days."""
import json, logging, os, re, sqlite3, threading, time

import meshcore_io as ea

DB_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), "nodes.db")
TYPE_NAMES = {1: "Companion", 2: "Repeater", 3: "Room server", 4: "Sensor"}
MIN_SANE_TS = 1577836800  # 2020-01-01; radio clocks that were never set report tiny/garbage times


def _first_seen(adv, mod, now):
    """Best guess of when a contact was last heard, for a node we've never stored before.  The radio's `lastmod` is
    often years stale even for nodes advertising right now (confirmed on a live node: lastmod Aug 2024, last_advert
    this week), so use whichever of the two is newest.  Values in the future (a node with a wrong clock) count as now."""
    times = [t for t in (adv, mod) if t > MIN_SANE_TS]
    return min(max(times), now) if times else now


class NodeStore:
    def __init__(self, path=DB_PATH):
        self.lock = threading.RLock()
        self.db = sqlite3.connect(path, check_same_thread=False)
        self.db.row_factory = sqlite3.Row
        self.db.execute("""CREATE TABLE IF NOT EXISTS nodes (
            public_key TEXT PRIMARY KEY, name TEXT, type INTEGER, lat REAL, lon REAL,
            first_seen INTEGER, last_seen INTEGER, last_advert INTEGER, lastmod INTEGER, on_radio INTEGER)""")
        # which of your nodes heard it ('main' or an extra node's label from Options > More nodes) - the map filters on it
        self.db.execute("CREATE TABLE IF NOT EXISTS heard_by (public_key TEXT, via TEXT, last_seen INTEGER, PRIMARY KEY (public_key, via))")
        self.db.commit()

    def _heard(self, keys, via, now):
        self.db.executemany("INSERT OR REPLACE INTO heard_by VALUES (?,?,?)", [(k, via, now) for k in keys if k])

    def heard_by(self):
        """{public_key: {'main', '915', ...}} - nodes remembered from before this was kept count as heard by the main node."""
        with self.lock:
            out = {}
            for r in self.db.execute("SELECT public_key, via FROM heard_by"): out.setdefault(r["public_key"], set()).add(r["via"])
        return out

    def update_from_radio(self, contacts, now=None, min_seen=0):
        """contacts: the `.contacts` JSON dict (public_key -> fields).  Returns (new_nodes, on_radio_count).
        Contacts the radio still holds but that were last seen before `min_seen` are not remembered (otherwise a
        pruned node would come straight back on the next sync)."""
        now = int(now or time.time())
        new = 0
        with self.lock:
            known = {r["public_key"]: r for r in self.db.execute("SELECT * FROM nodes")}
            self.db.execute("UPDATE nodes SET on_radio = 0")
            for key, c in contacts.items():
                key = c.get("public_key", key)
                lat, lon = float(c.get("adv_lat") or 0), float(c.get("adv_lon") or 0)
                adv, mod = int(c.get("last_advert") or 0), int(c.get("lastmod") or 0)
                row = known.get(key)
                if row is None:
                    seen = _first_seen(adv, mod, now)
                    if seen < min_seen: continue
                    new += 1
                    self.db.execute("INSERT INTO nodes VALUES (?,?,?,?,?,?,?,?,?,1)",
                                    (key, c.get("adv_name") or key[:8], int(c.get("type") or 0), lat, lon, now, seen, adv, mod))
                else:
                    seen = now if (mod > row["lastmod"] or adv > row["last_advert"]) else row["last_seen"]
                    if not (lat or lon): lat, lon = row["lat"], row["lon"]  # keep a remembered position if the radio lost it
                    self.db.execute("UPDATE nodes SET name=?, type=?, lat=?, lon=?, last_seen=?, last_advert=?, lastmod=?, on_radio=1 WHERE public_key=?",
                                    (c.get("adv_name") or row["name"], int(c.get("type") or row["type"]), lat, lon, seen, adv, mod, key))
            self._heard([c.get("public_key", k) for k, c in contacts.items()], "main", now)
            self.db.commit()
        return new, len(contacts)

    def touch_contact(self, c, now=None, via="main"):
        """Remember one radio contact as seen right now (used when a node we only knew by key sends us a message).  via: which of your
        nodes has it ('main' or an extra node's label)."""
        now = int(now or time.time())
        key = c.get("public_key")
        if not key: return
        lat, lon = float(c.get("adv_lat") or 0), float(c.get("adv_lon") or 0)
        with self.lock:
            row = self.db.execute("SELECT lat, lon, first_seen, on_radio FROM nodes WHERE public_key=?", (key,)).fetchone()
            if row and not (lat or lon): lat, lon = row["lat"], row["lon"]
            # 'on_radio' means the MAIN radio's contact list: a contact an extra node has keeps what it was (counting those too showed
            # '700/350 on radio' with two nodes)
            on_main = 1 if via == "main" else (int(row["on_radio"] or 0) if row else 0)
            self.db.execute("INSERT OR REPLACE INTO nodes VALUES (?,?,?,?,?,?,?,?,?,?)",
                            (key, c.get("adv_name") or key[:8], int(c.get("type") or 0), lat, lon, row["first_seen"] if row else now, now,
                             int(c.get("last_advert") or 0), int(c.get("lastmod") or 0), on_main))
            self._heard([key], via, now)
            self.db.commit()

    def max_lastmod(self):
        """Newest 'last modified' stamp the radio ever gave us (the advert listener asks the radio only for what changed after it)."""
        with self.lock:
            r = self.db.execute("SELECT MAX(lastmod) FROM nodes WHERE on_radio = 1").fetchone()
        return int(r[0] or 0)

    def remember_pending(self, c, now=None):
        """An advert from a node the radio did not add (manual-add mode): remember it, marked as not on the radio.  Returns True if new."""
        now = int(now or time.time())
        key = c.get("public_key")
        if not key: return False
        lat, lon = float(c.get("adv_lat") or 0), float(c.get("adv_lon") or 0)
        with self.lock:
            row = self.db.execute("SELECT public_key FROM nodes WHERE public_key=?", (key,)).fetchone()
            if row:
                self.db.execute("UPDATE nodes SET last_seen=?, name=COALESCE(NULLIF(?, ''), name) WHERE public_key=?", (now, c.get("adv_name") or "", key))
            else:
                self.db.execute("INSERT INTO nodes VALUES (?,?,?,?,?,?,?,?,?,0)", (key, c.get("adv_name") or key[:8], int(c.get("type") or 0), lat, lon,
                                                                                    now, now, int(c.get("last_advert") or 0), int(c.get("lastmod") or 0)))
            self._heard([key], "main", now)
            self.db.commit()
        return row is None

    def prune(self, days, now=None):
        """Forget nodes not seen for `days` days (0 = never).  Returns [(public_key, was_on_radio)]."""
        if days <= 0: return []
        cutoff = int(now or time.time()) - int(days * 86400)
        with self.lock:
            rows = [(r["public_key"], bool(r["on_radio"])) for r in self.db.execute("SELECT public_key, on_radio FROM nodes WHERE last_seen < ?", (cutoff,))]
            self.db.execute("DELETE FROM nodes WHERE last_seen < ?", (cutoff,))
            self.db.execute("DELETE FROM heard_by WHERE public_key NOT IN (SELECT public_key FROM nodes)")
            self.db.commit()
        return rows

    def find_by_prefix(self, prefix):
        """The remembered node whose public key starts with this hex prefix (direct messages carry only a prefix)."""
        if not prefix: return None
        with self.lock:
            r = self.db.execute("SELECT * FROM nodes WHERE public_key LIKE ? LIMIT 1", (prefix.lower() + "%",)).fetchone()
        return dict(r) if r else None

    def find_by_name(self, name):
        with self.lock:
            r = self.db.execute("SELECT * FROM nodes WHERE lower(name) = lower(?) ORDER BY last_seen DESC LIMIT 1", (name,)).fetchone()
        return dict(r) if r else None

    def all(self):
        with self.lock: return [dict(r) for r in self.db.execute("SELECT * FROM nodes ORDER BY last_seen DESC")]

    def stats(self):
        with self.lock:
            r = self.db.execute("SELECT COUNT(*) t, COALESCE(SUM(on_radio),0) r, COALESCE(SUM(lat!=0 OR lon!=0),0) p FROM nodes").fetchone()
        return {"total": r["t"], "on_radio": r["r"], "positioned": r["p"]}


INCOMPLETE = "CONTACT_LIST_INCOMPLETE"             # in the output when the list didn't arrive in time (gui_contactwait.py)


def fetch_radio_contacts():
    """Reads the radio's contact list through meshcli (`.contacts` -> JSON dict)."""
    res = ea.execute_mesh_command(ea.CONNECTION_ARGS + [".contacts"], timeout=90, retries=1)
    out = f"{res.stdout}\n{res.stderr}"
    i = out.find("{")
    if i == -1: raise RuntimeError("the node's contact list did not come back")       # never 'no contacts': that would forget favorites
    data, _ = json.JSONDecoder().raw_decode(out[i:])
    if not data and INCOMPLETE in out: raise RuntimeError("the node's contact list did not arrive in time")      # the same: not 'no contacts'
    return data


def remove_from_radio(keys):
    """Deletes contacts from the radio itself (frees slots).  Batches several remove_contact commands per call."""
    removed = 0
    for i in range(0, len(keys), 10):
        args = [a for k in keys[i:i + 10] for a in ("remove_contact", k)]
        try:
            with ea.MESH_LOCK: ea.execute_mesh_command(ea.CONNECTION_ARGS + args, timeout=120, retries=0)
            removed += len(keys[i:i + 10])
        except Exception as e:
            logging.error(f"Removing nodes from the radio failed: {e}")
    return removed


def _add_args(rows):
    """meshcli arguments that add these remembered nodes to the radio.  The radio learns the key, type and name; the path is reset so messages go out as a flood until a route is learned."""
    args = []
    for r in rows:
        name = (r["name"] or "").strip() or r["public_key"][:8]
        if name.startswith("-"): name = r["public_key"][:8]               # (meshcli would take it for an option)
        args += ["add_contact", r["public_key"], str(int(r["type"] or 1)), name[:31], "reset_path", r["public_key"]]
    return args


def add_to_radio(rows):
    """Puts remembered nodes back on the radio itself, one at a time when a direct message to them fails because the radio lost them.  Returns how many were sent; a batch that fails is logged and skipped."""
    done = 0
    for i in range(0, len(rows), 5):
        batch = rows[i:i + 5]
        try:
            with ea.MESH_LOCK: ea.execute_mesh_command(ea.CONNECTION_ARGS + _add_args(batch), timeout=120, retries=0)
            done += len(batch)
        except Exception as e:
            logging.error(f"Putting nodes back on the radio failed: {e}")
    return done


REFUSED_RE = re.compile(r"Error adding contact", re.IGNORECASE)        # meshcli prints this (and still exits 0) when the radio says no
FULL_RE = re.compile(r"TABLE_FULL|table full", re.IGNORECASE)          # ...because its contact list is full


def _text(res): return f"{getattr(res, 'stdout', '') or ''}\n{getattr(res, 'stderr', '') or ''}"


def room_to_make(contacts, keep_key):
    """The radio contact to take off when its list is full: the one heard longest ago, but only a companion or a sensor - never a
    favorite (starred on the node), a repeater or a room server, and never the person being added."""
    cands = [c for c in contacts.values() if isinstance(c, dict) and c.get("public_key") and c["public_key"] != keep_key
             and not int(c.get("flags") or 0) & 1 and int(c.get("type") or 1) in (1, 4)]
    return min(cands, key=lambda c: max(int(c.get("last_advert") or 0), int(c.get("lastmod") or 0)), default=None)


def put_back(row, run):
    """Puts one remembered node back on a radio (its contact list was cleared or it was pruned), making room first when the list is full.
    run(args) runs meshcli on that radio and returns its result.  -> (ok, removed contact dict or None, why it failed)."""
    out = _text(run(_add_args([row])))
    if not REFUSED_RE.search(out): return True, None, ""
    if not FULL_RE.search(out): return False, None, "the radio refused to add the contact back"
    res = run([".contacts"])                                       # full: which contact can go?
    text = _text(res)
    i = text.find("{")
    try: contacts = json.JSONDecoder().raw_decode(text[i:])[0] if i != -1 else {}
    except ValueError: contacts = {}
    if not contacts:                                               # a full radio can't have an empty list: it wasn't read, so nobody is taken off
        return False, None, "the radio's contact list is full, and it couldn't be read to make room - try again in a moment"
    victim = room_to_make(contacts, row["public_key"])
    if not victim:
        return False, None, "the radio's contact list is full and holds only favorites, repeaters and room servers - none was removed"
    run(["remove_contact", victim["public_key"]])                  # (it stays in mcIRC's node memory and comes back with its next advert)
    out = _text(run(_add_args([row])))
    if REFUSED_RE.search(out): return False, victim, "the radio's contact list is still full after making room"
    return True, victim, ""


def sync(store, prune_days, also_remove_from_radio):
    """One full cycle: read the radio, remember everything, forget the stale. Returns a summary dict."""
    contacts = fetch_radio_contacts()
    now = time.time()
    new, on_radio = store.update_from_radio(contacts, now, min_seen=now - prune_days * 86400 if prune_days > 0 else 0)
    gone = store.prune(prune_days, now)
    removed_radio = remove_from_radio([k for k, was in gone if was]) if (also_remove_from_radio and gone) else 0
    starred = {(c.get("adv_name") or "").strip() for c in contacts.values() if int(c.get("flags") or 0) & 1} - {""}     # the node's favorites (stars)
    return {"new": new, "on_radio": on_radio, "pruned": len(gone), "removed_from_radio": removed_radio, "favorites": starred, **store.stats()}
