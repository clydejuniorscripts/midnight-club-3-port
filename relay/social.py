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
        """)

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
    __slots__ = ("ws", "room", "pid", "gid", "name", "cc", "voice", "chat_t", "rtc_t", "rtc_n")
    def __init__(self, ws, room):
        self.ws = ws; self.room = room; self.pid = None; self.gid = 0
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
    return {"t": "me", "pid": pid, "crew": crew_info(cr) if cr else None, "role": role,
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


def crew_for_gid(room, gid):
    """The crew tag the ghost gid may show, '' for none, None if no verified player has it."""
    now = time.monotonic()
    hit = _gid_tag.get((room, gid))
    if hit and now - hit[1] < 2.0:
        return hit[0]
    tag = None
    for c in clients.values():
        if c.room == room and c.gid == gid and c.pid:
            tag = tag_of(c.pid); break
    _gid_tag[(room, gid)] = (tag, now)
    if len(_gid_tag) > 4096:
        _gid_tag.clear()
    return tag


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
    c.name = _clean(m.get("name"), 10) or "Player"
    c.cc = _clean(m.get("cc"), 2, r"[^A-Z]") if len(_clean(m.get("cc"), 2, r"[^A-Z]")) == 2 else ""
    now = time.time()
    if row is None:
        db.x("INSERT INTO players (pid, keyhash, name, cc, created, seen) VALUES (?,?,?,?,?,?)", pid, kh, c.name, c.cc, now, now)
    elif row["keyhash"] != kh:
        return "this player id belongs to another browser"
    else:
        db.x("UPDATE players SET name=?, cc=?, seen=? WHERE pid=?", c.name, c.cc, now, pid)
    try: c.gid = int(m.get("gid") or 0) & 0xFFFFFFFF
    except Exception: c.gid = 0
    c.voice = bool(m.get("voice"))
    c.pid = pid
    return None


def chat(c, m):
    text = _text(m.get("text"))
    if not text:
        return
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
    c = Client(ws, room)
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
                if err:
                    await send(ws, {"t": "err", "e": err}); continue
                _gid_tag.clear()
                await send(ws, me_msg(c.pid))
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
            cr, _ = crew_of(c.pid)
            if cr:                                   # crew mates see who is online
                refresh_people([o.pid for o in crew_clients(cr["id"])])
    return ws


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
