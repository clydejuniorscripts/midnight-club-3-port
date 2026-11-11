"""social.py -- the free-roam social layer on the relay: identity, crews, text chat and the
signalling for voice chat. Mounted on relay.py's app (make_app); no game code here either.

Identity: a page keeps a player id (pid, 32 hex) and a secret key in its browser
(localStorage mc3.pid / mc3.key). The first hello with a new pid registers it with
sha256(key); later hellos must bring the same key. That is all an "account" is: no
e-mail, no password. Losing the browser's storage loses the identity (and the crew place).

    WS  /social?room=<id>        JSON text messages, both ways (see handle()).
    GET /crews[?q=text]          [{tag, name, open, members, online, leader}]
    GET /crew/<tag>              {tag, name, open, leader, members:[{pid,name,cc,role,online}]}
    POST /crew                   {pid, key, op, ...}  the same crew operations as over WS
                                 (for the launcher site's card later)

The relay also tells this module where each player is (GHST frames carry the ghost id and
x, z; relay.py calls note_pos), for nearby chat, and asks it which crew tag a ghost may wear
(crew_for_gid): the crew text in a position frame is rewritten to the player's real crew.

Database: SQLite, MC3_SOCIAL_DB or ~/mc3-web/social.db (inside WSL: not /mnt/c, whose file
locking SQLite does not trust), else social.db beside this file.
"""
import asyncio, hashlib, json, os, pathlib, re, sqlite3, time
from aiohttp import web, WSMsgType

CHAT_MAX = 160            # characters per message
CHAT_BURST = 5            # messages ...
CHAT_WINDOW = 8.0         # ... per this many seconds
NEAR_M = 150.0            # nearby chat: within this many metres (world units)
POS_STALE = 5.0           # a position older than this does not count
RTC_PER_10S = 400         # voice signalling messages (offers, ICE candidates) per 10 s
SOCIAL_ROOM_MAX = 256     # social sockets per room (players + their second tabs)
CREW_MAX = 50             # members per crew
TAG_RX = re.compile(r"^[A-Za-z0-9_ ]{2,10}$")


def _db_path():
    p = os.environ.get("MC3_SOCIAL_DB")
    if p:
        return p
    home = pathlib.Path(os.path.expanduser("~/mc3-web"))
    if home.is_dir():
        return str(home / "social.db")
    return str(pathlib.Path(__file__).with_name("social.db"))


class DB:
    def __init__(self, path):
        self.c = sqlite3.connect(path, isolation_level=None)   # autocommit; tiny writes
        self.c.row_factory = sqlite3.Row
        self.c.executescript("""
            PRAGMA journal_mode=WAL;
            CREATE TABLE IF NOT EXISTS players (pid TEXT PRIMARY KEY, keyhash TEXT NOT NULL,
                name TEXT DEFAULT '', cc TEXT DEFAULT '', created REAL, seen REAL);
            CREATE TABLE IF NOT EXISTS crews (id INTEGER PRIMARY KEY, tag TEXT NOT NULL,
                tagkey TEXT UNIQUE NOT NULL, name TEXT DEFAULT '', open INTEGER DEFAULT 1,
                leader TEXT NOT NULL, created REAL);
            CREATE TABLE IF NOT EXISTS members (pid TEXT PRIMARY KEY, crew INTEGER NOT NULL,
                role TEXT DEFAULT 'member', joined REAL);
            CREATE TABLE IF NOT EXISTS invites (crew INTEGER, pid TEXT, by TEXT, t REAL,
                PRIMARY KEY (crew, pid));
            CREATE TABLE IF NOT EXISTS names (namekey TEXT PRIMARY KEY, name TEXT NOT NULL,
                pid TEXT UNIQUE NOT NULL, t REAL);
            CREATE TABLE IF NOT EXISTS bans (n INTEGER PRIMARY KEY AUTOINCREMENT, pid TEXT, ip TEXT,
                reason TEXT DEFAULT '', until REAL, t REAL, lifted REAL);
            CREATE TABLE IF NOT EXISTS mutes (pid TEXT PRIMARY KEY, until REAL, reason TEXT DEFAULT '', t REAL);
            CREATE TABLE IF NOT EXISTS friends (a TEXT, b TEXT, t REAL, PRIMARY KEY (a, b));
            CREATE TABLE IF NOT EXISTS freqs (frm TEXT, too TEXT, t REAL, PRIMARY KEY (frm, too));
            CREATE TABLE IF NOT EXISTS pms (id INTEGER PRIMARY KEY AUTOINCREMENT, frm TEXT, too TEXT,
                text TEXT, t REAL, delivered INTEGER DEFAULT 0);
            CREATE INDEX IF NOT EXISTS pms_to ON pms (too, delivered);
        """)
        cols = {r[1] for r in self.c.execute("PRAGMA table_info(players)")}
        if "ip" not in cols:
            self.c.execute("ALTER TABLE players ADD COLUMN ip TEXT DEFAULT ''")

    def q(self, sql, *a):
        return self.c.execute(sql, a).fetchall()

    def one(self, sql, *a):
        return self.c.execute(sql, a).fetchone()

    def x(self, sql, *a):
        return self.c.execute(sql, a)


db = None
clients = {}              # ws -> Client
pos = {}                  # (room, gid) -> (x, z, t)


class Client:
    __slots__ = ("ws", "room", "pid", "gid", "name", "cc", "voice", "chat_t", "rtc_t", "rtc_n", "ip", "name_note")
    def __init__(self, ws, room, ip=""):
        self.ws = ws; self.room = room; self.pid = None; self.gid = 0; self.ip = ip; self.name_note = None
        self.name = "Player"; self.cc = ""; self.voice = False
        self.chat_t = []; self.rtc_t = 0.0; self.rtc_n = 0


def _clean(s, n, rx=r"[^A-Za-z0-9_ ]"):
    return re.sub(rx, "", str(s or "")).strip()[:n]


def _text(s):
    s = re.sub(r"[\x00-\x1f\x7f​-‏‪-‮⁦-⁩]", "", str(s or ""))
    return re.sub(r"\s+", " ", s).strip()[:CHAT_MAX]


def crew_of(pid):
    """(crew row, role) or (None, None)"""
    m = db.one("SELECT crew, role FROM members WHERE pid=?", pid)
    if not m:
        return None, None
    return db.one("SELECT * FROM crews WHERE id=?", m["crew"]), m["role"]


def online_pids():
    return {c.pid for c in clients.values() if c.pid}


def crew_info(cr):
    on = online_pids()
    mem = db.q("SELECT m.pid, m.role, p.name, p.cc FROM members m LEFT JOIN players p ON p.pid=m.pid "
               "WHERE m.crew=? ORDER BY m.role='leader' DESC, m.joined", cr["id"])
    return {"tag": cr["tag"], "name": cr["name"], "open": bool(cr["open"]), "leader": cr["leader"],
            "members": [{"pid": r["pid"], "name": r["name"] or "Player", "cc": r["cc"] or "",
                         "role": r["role"], "online": r["pid"] in on} for r in mem]}


def me_msg(pid):
    cr, role = crew_of(pid)
    inv = db.q("SELECT c.tag, c.name, i.by, p.name AS byname FROM invites i JOIN crews c ON c.id=i.crew "
               "LEFT JOIN players p ON p.pid=i.by WHERE i.pid=? ORDER BY i.t DESC LIMIT 10", pid)
    cl = db.one("SELECT name FROM names WHERE pid=?", pid)
    return {"t": "me", "pid": pid, "crew": crew_info(cr) if cr else None, "role": role, "claimed": cl["name"] if cl else None,
            "invites": [{"tag": r["tag"], "name": r["name"], "by": r["byname"] or "Player"} for r in inv]}


def tag_of(pid):
    cr, _ = crew_of(pid)
    return cr["tag"] if cr else ""


def card(c):
    return {"pid": c.pid, "gid": c.gid, "name": c.name, "cc": c.cc, "crew": tag_of(c.pid), "v": c.voice}


async def send(ws, msg):
    if ws.closed:
        return
    try:
        await ws.send_str(json.dumps(msg, separators=(",", ":")))
    except Exception:
        pass


def fan(targets, msg):
    s = json.dumps(msg, separators=(",", ":"))
    for c in targets:
        if not c.ws.closed:
            asyncio.ensure_future(_raw(c.ws, s))


async def _raw(ws, s):
    try:
        await ws.send_str(s)
    except Exception:
        pass


def in_room(room):
    return [c for c in clients.values() if c.room == room and c.pid]


def by_pid(pid):
    return [c for c in clients.values() if c.pid == pid]


def crew_clients(crew_id):
    pids = {r["pid"] for r in db.q("SELECT pid FROM members WHERE crew=?", crew_id)}
    return [c for c in clients.values() if c.pid in pids]


def refresh_people(pids, rooms=()):
    """Players whose crew changed: send them their own state, tell their rooms."""
    for pid in pids:
        for c in by_pid(pid):
            fan([c], me_msg(pid))
            fan(in_room(c.room), {"t": "upd", "p": card(c)})


# --- the hook relay.py uses ----------------------------------------------------------------

def note_pos(room, gid, x, z):
    pos[(room, gid)] = (x, z, time.monotonic())


_gid_tag = {}             # (room, gid) -> (tag, t): which crew a ghost may wear, cached 2 s


def ghost_ident(room, gid):
    """(name, crew tag) the ghost gid may show; None if no verified player has it. Cached 2 s."""
    now = time.monotonic()
    hit = _gid_tag.get((room, gid))
    if hit and now - hit[1] < 2.0:
        return hit[0]
    ident = None
    for c in clients.values():
        if c.room == room and c.gid == gid and c.pid:
            ident = (c.name, tag_of(c.pid)); break
    _gid_tag[(room, gid)] = (ident, now)
    if len(_gid_tag) > 4096:
        _gid_tag.clear()
    return ident


def crew_for_gid(room, gid):
    i = ghost_ident(room, gid)
    return None if i is None else i[1]


blocked_gids = set()       # (room, gid) of banned players: the relay drops their frames, closes them


def blocked(room, gid):
    return (room, gid) in blocked_gids


def _where(c):
    p = pos.get((c.room, c.gid)) if c.gid else None
    if p and time.monotonic() - p[2] < POS_STALE:
        return p
    return None


# --- crew operations ---------------------------------------------------------------------

def crew_op(pid, op, a):
    """Returns (ok, message, pids whose state changed)."""
    cr, role = crew_of(pid)
    now = time.time()
    if op == "create":
        tag = _clean(a.get("tag"), 10)
        if not TAG_RX.match(tag):
            return False, "A crew tag is 2-10 letters, digits, _ or spaces.", []
        if cr:
            return False, "Leave your crew first.", []
        if db.one("SELECT 1 FROM crews WHERE tagkey=?", tag.lower()):
            return False, "That tag is taken.", []
        cur = db.x("INSERT INTO crews (tag, tagkey, name, open, leader, created) VALUES (?,?,?,?,?,?)",
                   tag, tag.lower(), _clean(a.get("name"), 24, r"[^A-Za-z0-9_ '.-]"), 1 if a.get("open", True) else 0, pid, now)
        db.x("INSERT INTO members (pid, crew, role, joined) VALUES (?,?,?,?)", pid, cur.lastrowid, "leader", now)
        db.x("DELETE FROM invites WHERE pid=?", pid)
        return True, "Crew [%s] created. You lead it." % tag, [pid]
    if op == "join":
        tag = _clean(a.get("tag"), 10)
        t = db.one("SELECT * FROM crews WHERE tagkey=?", tag.lower())
        if not t:
            return False, "No crew with that tag.", []
        if cr and cr["id"] == t["id"]:
            return False, "You are already in [%s]." % t["tag"], []
        if cr:
            return False, "Leave your crew first.", []
        invited = db.one("SELECT 1 FROM invites WHERE crew=? AND pid=?", t["id"], pid)
        if not t["open"] and not invited:
            return False, "[%s] is invite-only." % t["tag"], []
        if db.one("SELECT COUNT(*) n FROM members WHERE crew=?", t["id"])["n"] >= CREW_MAX:
            return False, "[%s] is full." % t["tag"], []
        db.x("INSERT INTO members (pid, crew, role, joined) VALUES (?,?,?,?)", pid, t["id"], "member", now)
        db.x("DELETE FROM invites WHERE pid=?", pid)
        return True, "You joined [%s]." % t["tag"], [r["pid"] for r in db.q("SELECT pid FROM members WHERE crew=?", t["id"])]
    if op == "decline":
        tag = _clean(a.get("tag"), 10)
        db.x("DELETE FROM invites WHERE pid=? AND crew IN (SELECT id FROM crews WHERE tagkey=?)", pid, tag.lower())
        return True, "", [pid]
    if not cr:
        return False, "You are not in a crew.", []
    mates = [r["pid"] for r in db.q("SELECT pid FROM members WHERE crew=?", cr["id"])]
    if op == "leave":
        db.x("DELETE FROM members WHERE pid=?", pid)
        rest = db.q("SELECT pid FROM members WHERE crew=? ORDER BY joined", cr["id"])
        if not rest:
            db.x("DELETE FROM crews WHERE id=?", cr["id"]); db.x("DELETE FROM invites WHERE crew=?", cr["id"])
            return True, "You left [%s]; it had no one else, so it is gone." % cr["tag"], mates
        if cr["leader"] == pid:                      # the longest-standing member leads now
            db.x("UPDATE crews SET leader=? WHERE id=?", rest[0]["pid"], cr["id"])
            db.x("UPDATE members SET role='leader' WHERE pid=?", rest[0]["pid"])
        return True, "You left [%s]." % cr["tag"], mates
    if op == "invite":
        to = str(a.get("pid") or "")
        if not db.one("SELECT 1 FROM players WHERE pid=?", to):
            return False, "No such player.", []
        if db.one("SELECT 1 FROM members WHERE pid=? AND crew=?", to, cr["id"]):
            return False, "Already in your crew.", []
        db.x("INSERT OR REPLACE INTO invites (crew, pid, by, t) VALUES (?,?,?,?)", cr["id"], to, pid, now)
        nm = db.one("SELECT name FROM players WHERE pid=?", to)["name"] or "Player"
        return True, "Invited %s to [%s]." % (nm, cr["tag"]), [to]
    if cr["leader"] != pid:
        return False, "Only the crew leader can do that.", []
    if op == "kick":
        to = str(a.get("pid") or "")
        if to == pid or not db.one("SELECT 1 FROM members WHERE pid=? AND crew=?", to, cr["id"]):
            return False, "Not a member you can remove.", []
        db.x("DELETE FROM members WHERE pid=?", to)
        return True, "Removed from [%s]." % cr["tag"], mates
    if op == "leader":
        to = str(a.get("pid") or "")
        if not db.one("SELECT 1 FROM members WHERE pid=? AND crew=?", to, cr["id"]):
            return False, "Not in your crew.", []
        db.x("UPDATE crews SET leader=? WHERE id=?", to, cr["id"])
        db.x("UPDATE members SET role='member' WHERE pid=?", pid)
        db.x("UPDATE members SET role='leader' WHERE pid=?", to)
        return True, "New leader of [%s]." % cr["tag"], mates
    if op == "open":
        db.x("UPDATE crews SET open=? WHERE id=?", 1 if a.get("open") else 0, cr["id"])
        return True, "[%s] is now %s." % (cr["tag"], "open to all" if a.get("open") else "invite-only"), mates
    if op == "rename":
        db.x("UPDATE crews SET name=? WHERE id=?", _clean(a.get("name"), 24, r"[^A-Za-z0-9_ '.-]"), cr["id"])
        return True, "Crew name changed.", mates
    return False, "Unknown crew operation.", []


def run_op(c_or_pid, op, a):
    pid = c_or_pid
    ok, text, changed = crew_op(pid, op, a)
    _gid_tag.clear()
    if ok:
        refresh_people(set(changed) | {pid})
    return ok, text


# --- the WebSocket -------------------------------------------------------------------------

def hello(c, m):
    pid = str(m.get("pid") or "").lower(); key = str(m.get("key") or "")
    if not re.fullmatch(r"[0-9a-f]{32}", pid) or len(key) < 16:
        return "bad id"
    kh = hashlib.sha256(key.encode()).hexdigest()
    row = db.one("SELECT keyhash FROM players WHERE pid=?", pid)
    if row is not None and row["keyhash"] != kh:
        return "this player id belongs to another browser"
    try: c.gid = int(m.get("gid") or 0) & 0xFFFFFFFF
    except Exception: c.gid = 0
    b = ban_of(pid, c.ip)
    if b:
        if c.gid: blocked_gids.add((c.room, c.gid))
        return b
    c.cc = _clean(m.get("cc"), 2, r"[^A-Z]") if len(_clean(m.get("cc"), 2, r"[^A-Z]")) == 2 else ""
    c.name, c.name_note = name_check(pid, _clean(m.get("name"), 10) or "Player")
    now = time.time()
    if row is None:
        db.x("INSERT INTO players (pid, keyhash, name, cc, created, seen, ip) VALUES (?,?,?,?,?,?,?)", pid, kh, c.name, c.cc, now, now, c.ip)
    else:
        db.x("UPDATE players SET name=?, cc=?, seen=?, ip=? WHERE pid=?", c.name, c.cc, now, c.ip, pid)
    c.voice = bool(m.get("voice"))
    c.pid = pid
    return None


def chat(c, m):
    text = _text(m.get("text"))
    if not text:
        return
    mu = mute_of(c.pid)
    if mu:
        fan([c], {"t": "sys", "text": "You are muted%s%s." % (until_text(mu["until"]), (": " + mu["reason"]) if mu["reason"] else "")}); return
    now = time.monotonic()
    c.chat_t = [t for t in c.chat_t if now - t < CHAT_WINDOW]
    if len(c.chat_t) >= CHAT_BURST:
        fan([c], {"t": "sys", "text": "Slow down: %d messages per %d seconds." % (CHAT_BURST, CHAT_WINDOW)}); return
    c.chat_t.append(now)
    ch = m.get("ch") if m.get("ch") in ("room", "crew", "near") else "room"
    msg = {"t": "chat", "ch": ch, "text": text, "ts": int(time.time() * 1000),
           "from": {"pid": c.pid, "name": c.name, "cc": c.cc, "crew": tag_of(c.pid)}}
    if ch == "crew":
        cr, _ = crew_of(c.pid)
        if not cr:
            fan([c], {"t": "sys", "text": "You are not in a crew: create or join one in the M panel."}); return
        fan(crew_clients(cr["id"]), msg)
    elif ch == "near":
        me = _where(c)
        if not me:
            fan([c], {"t": "sys", "text": "Nearby chat works while you drive in free-roam."}); return
        out = []
        for o in in_room(c.room):
            p = _where(o)
            if o is c or (p and (p[0] - me[0]) ** 2 + (p[1] - me[1]) ** 2 <= NEAR_M ** 2):
                out.append(o)
        fan(out, msg)
    else:
        fan(in_room(c.room), msg)


def rtc(c, m, kind):
    now = time.monotonic()
    if now - c.rtc_t > 10:
        c.rtc_t = now; c.rtc_n = 0
    c.rtc_n += 1
    if c.rtc_n > RTC_PER_10S:
        return
    to = str(m.get("to") or "")
    cr, _ = crew_of(c.pid)
    crew_pids = {r["pid"] for r in db.q("SELECT pid FROM members WHERE crew=?", cr["id"])} if cr else set()
    out = {"t": kind, "from": c.pid}
    if kind == "rtc":
        out["d"] = m.get("d")
    else:                                            # talk: who is talking on which channel
        if m.get("on") and mute_of(c.pid):
            fan([c], {"t": "sys", "text": "You are muted: voice is off for you."}); return
        out["ch"] = m.get("ch") if m.get("ch") in ("room", "crew", "near") else "room"
        out["on"] = bool(m.get("on"))
    if to:                                           # one player: same room, or a crew mate anywhere
        fan([o for o in by_pid(to) if o.room == c.room or to in crew_pids], out)
    else:                                            # talk state: the room and the crew
        fan([o for o in clients.values() if o is not c and o.pid and (o.room == c.room or o.pid in crew_pids)], out)


async def ws_social(request):
    room = request.query.get("room", "").strip()[:64] or "mc3"
    if sum(1 for c in clients.values() if c.room == room) >= SOCIAL_ROOM_MAX:
        return web.Response(status=409, text="room full")
    ws = web.WebSocketResponse(max_msg_size=64 * 1024, heartbeat=30)
    await ws.prepare(request)
    c = Client(ws, room, client_ip(request))
    clients[ws] = c
    try:
        async for msg in ws:
            if msg.type != WSMsgType.TEXT:
                continue
            if msg.data == "ping":
                await ws.send_str("pong"); continue
            try:
                m = json.loads(msg.data)
                if not isinstance(m, dict):
                    continue
            except Exception:
                continue
            t = m.get("t")
            if t == "hi":
                was = c.pid
                err = hello(c, m)
                if isinstance(err, dict):            # banned
                    await send(ws, err); await ws.close(); break
                if err:
                    await send(ws, {"t": "err", "e": err}); continue
                _gid_tag.clear()
                if c.name_note:
                    await send(ws, {"t": "name", "name": c.name, "note": c.name_note})
                await send(ws, me_msg(c.pid))
                await send(ws, friends_msg(c.pid))
                for r in db.q("SELECT p.*, pl.name AS fname, pl.cc AS fcc FROM pms p LEFT JOIN players pl ON pl.pid=p.frm "
                              "WHERE p.too=? AND p.delivered=0 ORDER BY p.id LIMIT 50", c.pid):
                    await send(ws, {"t": "pm", "from": {"pid": r["frm"], "name": r["fname"] or "Player", "cc": r["fcc"] or ""},
                                    "text": r["text"], "ts": int(r["t"] * 1000), "old": True})
                db.x("UPDATE pms SET delivered=1 WHERE too=? AND delivered=0", c.pid)
                if not was:
                    notify_friends(c.pid)
                await send(ws, {"t": "roster", "room": room, "players": [card(o) for o in in_room(room)]})
                fan([o for o in in_room(room) if o is not c], {"t": "upd" if was else "join", "p": card(c)})
                continue
            if not c.pid:
                await send(ws, {"t": "err", "e": "say hi first"}); continue
            if t == "chat":
                chat(c, m)
            elif t == "crew":
                ok, text = run_op(c.pid, str(m.get("op") or ""), m)
                if text:
                    await send(ws, {"t": "sys" if ok else "err", "text": text, "e": None if ok else text})
            elif t == "me":
                await send(ws, me_msg(c.pid))
            elif t == "friend":
                ok, text = friend_op(c, str(m.get("op") or ""), m)
                if text:
                    await send(ws, {"t": "sys" if ok else "err", "text": text, "e": None if ok else text})
            elif t == "pm":
                pm(c, m)
            elif t == "where":
                await send(ws, where(c, str(m.get("pid") or "")))
            elif t == "claim":
                ok, text = claim_op(c, bool(m.get("on", True)))
                await send(ws, {"t": "sys" if ok else "err", "text": text, "e": None if ok else text})
                await send(ws, me_msg(c.pid))
            elif t == "crews":
                await send(ws, {"t": "crews", "list": list_crews(str(m.get("q") or ""))})
            elif t == "voice":
                c.voice = bool(m.get("on"))
                fan(in_room(room), {"t": "upd", "p": card(c)})
            elif t in ("rtc", "talk"):
                rtc(c, m, t)
    finally:
        clients.pop(ws, None)
        if c.pid:
            fan(in_room(room), {"t": "part", "pid": c.pid, "gid": c.gid})
            if not by_pid(c.pid):
                notify_friends(c.pid)
            cr, _ = crew_of(c.pid)
            if cr:                                   # crew mates see who is online
                refresh_people([o.pid for o in crew_clients(cr["id"])])
    return ws


# --- friends: requests, list, private messages, where a friend is --------------------------

FRIENDS_MAX = 250
PM_KEEP = 100             # stored messages per pair (for friends who are offline)


def friend_pids(pid):
    return [r["b"] for r in db.q("SELECT b FROM friends WHERE a=?", pid)]


def friends_msg(pid):
    by = {}
    for c in clients.values():
        if c.pid and c.pid not in by:
            by[c.pid] = c
    out = []
    for r in db.q("SELECT f.b, p.name, p.cc, p.seen FROM friends f LEFT JOIN players p ON p.pid=f.b WHERE f.a=? ORDER BY lower(p.name)", pid):
        c = by.get(r["b"])
        cl = db.one("SELECT name FROM names WHERE pid=?", r["b"])
        out.append({"pid": r["b"], "name": c.name if c else (cl["name"] if cl else r["name"] or "Player"), "cc": c.cc if c else r["cc"] or "",
                    "crew": tag_of(r["b"]), "online": bool(c), "room": c.room if c else None, "gid": c.gid if c else 0,
                    "seen": r["seen"]})
    inc = [{"pid": r["frm"], "name": r["name"] or "Player", "cc": r["cc"] or ""} for r in
           db.q("SELECT q.frm, p.name, p.cc FROM freqs q LEFT JOIN players p ON p.pid=q.frm WHERE q.too=? ORDER BY q.t DESC LIMIT 50", pid)]
    outg = [{"pid": r["too"], "name": r["name"] or "Player"} for r in
            db.q("SELECT q.too, p.name FROM freqs q LEFT JOIN players p ON p.pid=q.too WHERE q.frm=? ORDER BY q.t DESC LIMIT 50", pid)]
    return {"t": "friends", "list": out, "in": inc, "out": outg, "max": FRIENDS_MAX}


def refresh_friends(*pids):
    for pid in set(pids):
        if pid:
            fan(by_pid(pid), friends_msg(pid))


def notify_friends(pid):
    """a player came online or went offline (or moved room): their friends' lists change"""
    refresh_friends(*[f for f in friend_pids(pid) if by_pid(f)])


def find_player(name):
    """a player id for a name: the one who claimed it, else the one online player using it"""
    n = _clean(name, 10)
    if not n:
        return None, "Type a name."
    r = db.one("SELECT pid FROM names WHERE namekey=?", n.lower())
    if r:
        return r["pid"], None
    on = {c.pid for c in clients.values() if c.pid and c.name.lower() == n.lower()}
    if len(on) == 1:
        return on.pop(), None
    if len(on) > 1:
        return None, "More than one player online is called %s: ask them to claim their name, or add them from the room list." % n
    return None, "No one called %s is online, and nobody has claimed that name." % n


def friend_op(c, op, a):
    me = c.pid
    if op == "add":
        to = str(a.get("pid") or "") or None
        if not to:
            to, err = find_player(str(a.get("name") or ""))
            if err:
                return False, err
        if to == me:
            return False, "That's you."
        if not db.one("SELECT 1 FROM players WHERE pid=?", to):
            return False, "No such player."
        if db.one("SELECT 1 FROM friends WHERE a=? AND b=?", me, to):
            return False, "Already friends."
        if db.one("SELECT COUNT(*) n FROM friends WHERE a=?", me)["n"] >= FRIENDS_MAX:
            return False, "Your friends list is full (%d)." % FRIENDS_MAX
        nm = (db.one("SELECT name FROM players WHERE pid=?", to) or {"name": "Player"})["name"]
        if db.one("SELECT 1 FROM freqs WHERE frm=? AND too=?", to, me):     # they asked first: friends now
            return friend_op(c, "accept", {"pid": to})
        if db.one("SELECT COUNT(*) n FROM freqs WHERE frm=?", me)["n"] >= 100:
            return False, "Too many requests waiting; wait for answers first."
        db.x("INSERT OR REPLACE INTO freqs (frm, too, t) VALUES (?,?,?)", me, to, time.time())
        refresh_friends(me, to)
        fan(by_pid(to), {"t": "sys", "text": "%s wants to be friends: answer in the M panel." % c.name})
        return True, "Friend request sent to %s." % nm
    to = str(a.get("pid") or "")
    if op == "accept":
        if not db.one("SELECT 1 FROM freqs WHERE frm=? AND too=?", to, me):
            return False, "No request from that player."
        for x, y in ((me, to), (to, me)):
            if db.one("SELECT COUNT(*) n FROM friends WHERE a=?", x)["n"] >= FRIENDS_MAX:
                return False, "A friends list is full."
        db.x("DELETE FROM freqs WHERE (frm=? AND too=?) OR (frm=? AND too=?)", to, me, me, to)
        now = time.time()
        db.x("INSERT OR IGNORE INTO friends (a, b, t) VALUES (?,?,?)", me, to, now)
        db.x("INSERT OR IGNORE INTO friends (a, b, t) VALUES (?,?,?)", to, me, now)
        refresh_friends(me, to)
        fan(by_pid(to), {"t": "sys", "text": "%s accepted: you are friends now." % c.name})
        return True, "You are friends now."
    if op in ("decline", "cancel"):
        db.x("DELETE FROM freqs WHERE (frm=? AND too=?) OR (frm=? AND too=?)", to, me, me, to)
        refresh_friends(me, to)
        return True, ""
    if op == "remove":
        db.x("DELETE FROM friends WHERE (a=? AND b=?) OR (a=? AND b=?)", me, to, to, me)
        refresh_friends(me, to)
        return True, "Removed from your friends."
    if op == "list":
        fan([c], friends_msg(me))
        return True, ""
    return False, "Unknown friends operation."


def pm(c, m):
    to = str(m.get("to") or ""); text = _text(m.get("text"))
    if not text:
        return
    if not db.one("SELECT 1 FROM friends WHERE a=? AND b=?", c.pid, to):
        fan([c], {"t": "sys", "text": "Private messages go to friends only."}); return
    mu = mute_of(c.pid)
    if mu:
        fan([c], {"t": "sys", "text": "You are muted%s." % until_text(mu["until"])}); return
    now = time.monotonic()
    c.chat_t = [t for t in c.chat_t if now - t < CHAT_WINDOW]
    if len(c.chat_t) >= CHAT_BURST:
        fan([c], {"t": "sys", "text": "Slow down: %d messages per %d seconds." % (CHAT_BURST, CHAT_WINDOW)}); return
    c.chat_t.append(now)
    msg = {"t": "pm", "from": {"pid": c.pid, "name": c.name, "cc": c.cc, "crew": tag_of(c.pid)}, "to": to,
           "text": text, "ts": int(time.time() * 1000)}
    targets = by_pid(to)
    db.x("INSERT INTO pms (frm, too, text, t, delivered) VALUES (?,?,?,?,?)", c.pid, to, text, time.time(), 1 if targets else 0)
    db.x("DELETE FROM pms WHERE id IN (SELECT id FROM pms WHERE (frm=? AND too=?) OR (frm=? AND too=?) ORDER BY id DESC LIMIT -1 OFFSET ?)",
         c.pid, to, to, c.pid, PM_KEEP)
    fan(targets + [o for o in by_pid(c.pid)], msg)
    if not targets:
        fan([c], {"t": "sys", "text": "Offline: they will get it when they next play."})


def where(c, pid):
    if not db.one("SELECT 1 FROM friends WHERE a=? AND b=?", c.pid, pid):
        return {"t": "where", "pid": pid, "error": "not a friend"}
    best = None
    for o in by_pid(pid):
        p = _where(o)
        if p or not best:
            best = (o, p)
    if not best:
        return {"t": "where", "pid": pid, "error": "offline"}
    o, p = best
    return {"t": "where", "pid": pid, "room": o.room, "gid": o.gid, "x": p[0] if p else None, "z": p[1] if p else None,
            "roam": bool(p)}


# --- claimed names, bans, mutes ---------------------------------------------------------------

NAME_MIN = 3
GUEST_RX = re.compile(r"^(player|p-|guest)", re.I)


def client_ip(request):
    return (request.headers.get("Cf-Connecting-Ip") or request.remote or "").strip()[:64]


def _local_ip(ip):
    return ip in ("", "127.0.0.1", "::1", "localhost") or ip.startswith(("172.", "10.", "192.168."))


def until_text(until):
    if not until:
        return ""
    return " until " + time.strftime("%Y-%m-%d %H:%M UTC", time.gmtime(until))


def ban_of(pid, ip=""):
    """the ban that applies to this player (by id, or by address if the ban has one), as the
    message the page shows, else None"""
    now = time.time()
    r = db.one("SELECT * FROM bans WHERE lifted IS NULL AND (until IS NULL OR until > ?) AND (pid=? OR (ip != '' AND ip=?)) "
               "ORDER BY n DESC LIMIT 1", now, pid, ip or "-")
    if not r:
        return None
    return {"t": "banned", "n": r["n"], "reason": r["reason"] or "", "until": r["until"]}


def ip_banned(ip):
    """a ban that names this address (bans by address are only made on request: shared networks)"""
    if not ip or _local_ip(ip):
        return False
    return bool(db.one("SELECT 1 FROM bans WHERE lifted IS NULL AND (until IS NULL OR until > ?) AND ip=?", time.time(), ip))


def mute_of(pid):
    r = db.one("SELECT * FROM mutes WHERE pid=?", pid)
    if r and (r["until"] is None or r["until"] > time.time()):
        return r
    return None


def name_check(pid, name):
    """the name this player may use: their own claim, an unclaimed name, or (when someone else
    claimed it) a stand-in -- with a note for the page"""
    r = db.one("SELECT pid, name FROM names WHERE namekey=?", name.lower())
    if r and r["pid"] != pid:
        mine = db.one("SELECT name FROM names WHERE pid=?", pid)
        if mine:
            return mine["name"], "%s is another player's claimed name; you are %s (your claimed name)." % (name, mine["name"])
        stand = ("P-" + pid[:4]).upper()[:10]
        return stand, "%s is another player's claimed name; you show as %s until you pick another name." % (name, stand)
    return name, None


def claim_op(c, on):
    if not on:
        db.x("DELETE FROM names WHERE pid=?", c.pid)
        return True, "You let go of your claimed name."
    n = c.name
    if len(n) < NAME_MIN or GUEST_RX.match(n):
        return False, "Pick a name of your own (3-10 letters, not Player...) before claiming it."
    r = db.one("SELECT pid FROM names WHERE namekey=?", n.lower())
    if r and r["pid"] != c.pid:
        return False, "%s is already claimed." % n
    db.x("DELETE FROM names WHERE pid=?", c.pid)
    db.x("INSERT INTO names (namekey, name, pid, t) VALUES (?,?,?,?)", n.lower(), n, c.pid, time.time())
    return True, "The name %s is yours now: nobody else can use it." % n


def kick(pid, msg):
    for o in by_pid(pid):
        if o.gid:
            blocked_gids.add((o.room, o.gid))
        fan([o], msg)
        asyncio.get_event_loop().call_later(0.3, lambda w=o.ws: asyncio.ensure_future(w.close()))
    _gid_tag.clear()


# --- admin: local only (never through the tunnel); relay/admin.py drives it ----------------------

def _admin_ok(request):
    if request.headers.get("Cf-Connecting-Ip") or request.headers.get("Cf-Ray"):
        return False
    return (request.remote or "") in ("127.0.0.1", "::1")


def _player_row(r):
    on = online_pids()
    cl = db.one("SELECT name FROM names WHERE pid=?", r["pid"])
    return {"pid": r["pid"], "name": r["name"], "cc": r["cc"], "claimed": cl["name"] if cl else None,
            "seen": r["seen"], "online": r["pid"] in on, "crew": tag_of(r["pid"]),
            "ban": ban_of(r["pid"]), "muted": bool(mute_of(r["pid"]))}


async def admin(request):
    if not _admin_ok(request):
        return web.Response(status=403, text="admin is local only")
    act = request.match_info["act"]
    a = dict(request.query)
    if request.method == "POST":
        try: a.update(await request.json())
        except Exception: pass
    now = time.time()
    pid = str(a.get("pid") or "").lower()
    if act == "find":
        q = str(a.get("q") or "").lower()
        rows = db.q("SELECT * FROM players WHERE lower(name) LIKE ? OR pid LIKE ? OR pid IN "
                    "(SELECT pid FROM names WHERE namekey LIKE ?) ORDER BY seen DESC LIMIT 30", "%" + q + "%", q + "%", "%" + q + "%")
        return web.json_response([_player_row(r) for r in rows])
    if act == "bans":
        return web.json_response([dict(r) for r in db.q("SELECT * FROM bans ORDER BY n DESC LIMIT 100")])
    if act == "unban":
        if a.get("n"):
            db.x("UPDATE bans SET lifted=? WHERE n=?", now, int(a["n"]))
        else:
            db.x("UPDATE bans SET lifted=? WHERE pid=? AND lifted IS NULL", now, pid)
        blocked_gids.clear()
        return web.json_response({"ok": True})
    if act == "unclaim":
        db.x("DELETE FROM names WHERE namekey=?", str(a.get("name") or "").lower())
        return web.json_response({"ok": True})
    row = db.one("SELECT * FROM players WHERE pid=?", pid)
    if not row:
        return web.json_response({"ok": False, "text": "no such player id"}, status=404)
    if act == "ban":
        days = float(a.get("days") or 0)
        ip = row["ip"] if a.get("ip") and not _local_ip(row["ip"] or "") else ""
        cur = db.x("INSERT INTO bans (pid, ip, reason, until, t) VALUES (?,?,?,?,?)", pid, ip,
                   str(a.get("reason") or "")[:200], now + days * 86400 if days > 0 else None, now)
        kick(pid, ban_of(pid))
        return web.json_response({"ok": True, "n": cur.lastrowid, "ip": ip or None})
    if act == "mute":
        mins = float(a.get("minutes") or 0)
        until = now + mins * 60 if mins > 0 else None
        db.x("INSERT OR REPLACE INTO mutes (pid, until, reason, t) VALUES (?,?,?,?)", pid, until, str(a.get("reason") or "")[:200], now)
        for o in by_pid(pid):
            fan([o], {"t": "sys", "text": "You are muted%s%s." % (until_text(until), (": " + a["reason"]) if a.get("reason") else "")})
        return web.json_response({"ok": True})
    if act == "unmute":
        db.x("DELETE FROM mutes WHERE pid=?", pid)
        return web.json_response({"ok": True})
    return web.json_response({"ok": False, "text": "unknown action"}, status=400)


# --- HTTP ------------------------------------------------------------------------------------

def list_crews(q=""):
    on = online_pids()
    rows = db.q("SELECT c.*, (SELECT COUNT(*) FROM members m WHERE m.crew=c.id) AS n FROM crews c "
                "WHERE c.tagkey LIKE ? OR lower(c.name) LIKE ? ORDER BY n DESC, c.created LIMIT 50",
                "%" + q.lower() + "%", "%" + q.lower() + "%")
    out = []
    for r in rows:
        pids = [x["pid"] for x in db.q("SELECT pid FROM members WHERE crew=?", r["id"])]
        out.append({"tag": r["tag"], "name": r["name"], "open": bool(r["open"]), "members": r["n"],
                    "online": sum(1 for p in pids if p in on)})
    return out


CORS = {"Access-Control-Allow-Origin": "*", "Access-Control-Allow-Headers": "Content-Type",
        "Cache-Control": "no-store", "Cross-Origin-Resource-Policy": "cross-origin"}


async def http_crews(request):
    return web.json_response(list_crews(request.query.get("q", "")[:20]), headers=CORS)


async def http_crew(request):
    cr = db.one("SELECT * FROM crews WHERE tagkey=?", request.match_info["tag"].lower()[:10])
    if not cr:
        return web.json_response({"error": "no such crew"}, status=404, headers=CORS)
    return web.json_response(crew_info(cr), headers=CORS)


async def http_crew_post(request):
    try:
        m = await request.json()
        pid = str(m.get("pid") or "").lower()
        row = db.one("SELECT keyhash FROM players WHERE pid=?", pid)
        if not row or row["keyhash"] != hashlib.sha256(str(m.get("key") or "").encode()).hexdigest():
            return web.json_response({"ok": False, "text": "unknown player"}, status=403, headers=CORS)
        ok, text = run_op(pid, str(m.get("op") or ""), m)
        return web.json_response({"ok": ok, "text": text, "me": me_msg(pid)}, headers=CORS)
    except Exception as e:
        return web.json_response({"ok": False, "text": str(e)}, status=400, headers=CORS)


async def http_options(request):
    return web.Response(headers=dict(CORS, **{"Access-Control-Allow-Methods": "GET, POST, OPTIONS"}))


def install(app):
    global db
    db = DB(_db_path())
    app.router.add_get("/social", ws_social)
    app.router.add_get("/crews", http_crews)
    app.router.add_get("/crew/{tag}", http_crew)
    app.router.add_post("/crew", http_crew_post)
    app.router.add_route("OPTIONS", "/crew", http_options)
    app.router.add_route("*", "/admin/{act}", admin)
    import cloud, tempfile                      # cloud saves (cloud.py), kept beside the database
    dp = _db_path()
    cloud.install(app, tempfile.mkdtemp(prefix="mc3cloud") if dp == ":memory:" else os.path.dirname(os.path.abspath(dp)))
