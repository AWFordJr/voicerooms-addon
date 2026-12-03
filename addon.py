"""VoiceRooms addon: free voice-first chat rooms in admin-managed categories.
By Anthony W. Ford, Jr. (Tony Ford) & AI Team. Not open source.

The host forum loads this file and calls setup(forum). Required hooks on `forum`:
  add_route(method, path, handler)   add_nav_link(label, path)   get_settings()
Optional hooks (the addon degrades gracefully without them):
  current_user(request) -> {"id","name","role","avatar"} or None   (forum login)
  is_staff(user) -> bool                                           (Admin / Mod)
  data_dir -> folder for the small profiles.json (nickname/avatar choices)
Login: forum login if the hook gives a user, else built-in "Sign in with Google"
(OpenID Connect, scopes openid email profile) when a client ID is set, else guest.
Voice is browser to browser (WebRTC). Rooms live in memory: no recordings, no chat
logs, no database. The only thing saved is profiles.json (nickname + avatar choice).
"""
import base64, json, random, secrets, time, uuid
from pathlib import Path
from urllib.parse import urlencode, urlparse
import aiohttp
from aiohttp import web, WSMsgType

BASE = "/addons/voicerooms"
GOOGLE = {"auth": "https://accounts.google.com/o/oauth2/v2/auth",
          "token": "https://oauth2.googleapis.com/token",
          "issuers": ("https://accounts.google.com", "accounts.google.com")}
MODES = ["text", "voice", "both"]
LEVELS = ["beginner", "elementary", "intermediate", "advanced", "native"]
HERE = Path(__file__).parent

# What the admin settings page shows. type: lines | int | bool | select | text | password
SETTINGS = [
    {"key": "mode", "label": "Chat mode for the whole site", "type": "select",
     "options": MODES, "default": "voice"},
    {"key": "room_override", "label": "Let room creators pick their own mode (site mode both only)",
     "type": "bool", "default": False},
    {"key": "categories", "label": "Categories, one per line: Name or Name|lang "
     "(|lang turns on language/level tags and learning tools)", "type": "lines",
     "default": ["Language Exchange|lang", "Gaming", "Music", "Hangout", "Support"]},
    {"key": "languages", "label": "Languages for |lang categories (one per line)", "type": "lines",
     "default": ["English", "Spanish", "French", "German", "Portuguese", "Japanese",
                 "Korean", "Chinese", "Arabic", "Russian", "Italian", "Hindi"]},
    {"key": "prompts", "label": "Conversation prompt cards (one per line)", "type": "lines",
     "default": ["Describe your favorite food.", "What did you do last weekend?",
                 "Where would you travel next, and why?", "Tell us about your family.",
                 "What music do you like right now?", "Describe your hometown.",
                 "What is your dream job?", "Teach us one useful phrase."]},
    {"key": "stun_servers", "label": "STUN servers (one per line)", "type": "lines",
     "default": ["stun:stun.l.google.com:19302"]},
    {"key": "turn_servers", "label": "TURN servers: url|username|password (one per line)",
     "type": "lines", "default": []},
    {"key": "max_room_size", "label": "Max people per room", "type": "int", "default": 8},
    {"key": "chat_max_len", "label": "Max chat message length", "type": "int", "default": 500},
    {"key": "show_avatars", "label": "Show member avatars", "type": "bool", "default": True},
    {"key": "require_login", "label": "Only signed-in members can join", "type": "bool",
     "default": False},
    {"key": "google_client_id", "label": "Google sign-in: OAuth client ID (blank = off)",
     "type": "text", "default": ""},
    {"key": "google_client_secret", "label": "Google sign-in: OAuth client secret",
     "type": "password", "default": ""},
    {"key": "public_url", "label": "Public site address, e.g. https://example.com (for Google redirect)",
     "type": "text", "default": ""},
]

rooms, peers = {}, {}          # live rooms and open sockets (memory only)
sessions, pending = {}, {}     # Google sign-in sessions / in-flight logins (memory only)


# ---------- small helpers ----------
def cfg(forum):
    """Saved settings over defaults; empty list settings fall back to defaults."""
    saved = forum.get_settings() or {}
    out = {s["key"]: saved.get(s["key"], s["default"]) for s in SETTINGS}
    for k in ("languages", "stun_servers", "categories", "prompts"):
        out[k] = out[k] or next(s["default"] for s in SETTINGS if s["key"] == k)
    return out


def categories(c):
    cats = []
    for line in c["categories"]:
        name, _, flags = line.partition("|")
        if clean(name, 30):
            cats.append({"name": clean(name, 30), "lang": "lang" in flags.split(",")})
    return cats or [{"name": "Hangout", "lang": False}]


def ice_servers(c):
    out = [{"urls": u} for u in c["stun_servers"] if u.strip()]
    for line in c["turn_servers"]:
        p = line.split("|")
        if len(p) == 3:
            out.append({"urls": p[0], "username": p[1], "credential": p[2]})
    return out


def clean(text, limit):
    """Trim, drop control characters, cap length. The client shows text with
    textContent, so HTML in a message is never rendered."""
    return "".join(ch for ch in str(text or "") if ch.isprintable()).strip()[:limit]


def safe_avatar(url):
    """Only plain https links pass; the browser loads them directly (no disk used)."""
    url = str(url or "")
    return url if url.startswith("https://") and len(url) <= 300 and url.isprintable() else ""


def room_info(r):
    return {"id": r["id"], "category": r["category"], "mode": r["mode"], "lang": r["lang"],
            "level": r["level"], "topic": r["topic"], "max": r["max"], "learning": r["learning"],
            "count": len(r["members"]), "owner": peers[r["owner"]]["name"] if r["owner"] in peers else ""}


async def send(peer, msg):
    try:
        await peer["ws"].send_json(msg)
    except Exception:
        pass                                   # socket closing; handler cleans up


async def broadcast_lobby():
    msg = {"t": "rooms", "rooms": [room_info(r) for r in rooms.values()]}
    for p in list(peers.values()):
        await send(p, msg)


async def to_room(room, msg, skip=None):
    for pid in list(room["members"]):
        if pid != skip and pid in peers:
            await send(peers[pid], msg)


def allowed(peer, cost=1.0, rate=15.0, burst=60.0):
    """Token bucket per connection (ICE bursts are fine, floods are not)."""
    now = time.monotonic()
    peer["tokens"] = min(burst, peer["tokens"] + (now - peer["last"]) * rate)
    peer["last"] = now
    if peer["tokens"] < cost:
        return False
    peer["tokens"] -= cost
    return True


# ---------- identity: forum login, else Google, else guest ----------
def data_dir(forum):
    d = Path(getattr(forum, "data_dir", HERE / "data"))
    d.mkdir(parents=True, exist_ok=True)
    return d


def load_profiles(forum):
    f = data_dir(forum) / "profiles.json"
    return json.loads(f.read_text()) if f.exists() else {}


def session_of(request):
    s = sessions.get(request.cookies.get("vr_sid", ""))
    return s if s and s["exp"] > time.time() else None


def who(forum, request):
    hook = getattr(forum, "current_user", None)
    user = hook(request) if hook else None
    if user:                                            # the forum owns the account
        staff = getattr(forum, "is_staff", lambda u: False)
        return {"uid": str(user["id"]), "name": user["name"], "avatar": user.get("avatar"),
                "staff": bool(staff(user)), "edit": False, "mode": "", "custom": ""}
    s = session_of(request)
    if s:                                               # built-in Google sign-in
        p = load_profiles(forum).get(s["sub"], {})
        mode = p.get("avatar_mode", "google")
        av = {"google": s["picture"], "custom": p.get("custom", ""), "hide": ""}.get(mode, "")
        return {"uid": "g:" + s["sub"], "name": p.get("nickname") or s["name"], "avatar": av,
                "staff": False, "edit": True, "mode": mode, "custom": p.get("custom", "")}
    return None                                         # guest


def same_origin(request):
    """Cookie logins need a check against cross-site requests."""
    o = request.headers.get("Origin")
    return not o or urlparse(o).netloc == request.host


def id_claims(token):
    """Read the ID token payload. It came straight from Google's token endpoint over
    TLS, so (OpenID Connect Core 3.1.3.7) the signature check may be skipped; we
    still check issuer, audience, expiry and the nonce."""
    return json.loads(base64.urlsafe_b64decode(token.split(".")[1] + "=="))


# ---------- room logic ----------
async def leave_room(peer):
    room = rooms.get(peer["room"])
    peer["room"] = None
    if not room:
        return
    room["members"].discard(peer["id"])
    if not room["members"]:
        del rooms[room["id"]]                           # empty rooms vanish
    else:
        if room["owner"] == peer["id"]:
            room["owner"] = next(iter(room["members"]))
            await to_room(room, {"t": "owner", "id": room["owner"]})
        await to_room(room, {"t": "peer-leave", "id": peer["id"]})
    await broadcast_lobby()


async def join_room(peer, room):
    if peer["id"] in room["banned"] or peer["uid"] in room["banned"]:
        return await send(peer, {"t": "error", "msg": "You were removed from this room."})
    if len(room["members"]) >= room["max"]:
        return await send(peer, {"t": "error", "msg": "Room is full."})
    if peer["room"]:
        await leave_room(peer)
    others = [{"id": pid, "name": peers[pid]["name"], "muted": peers[pid]["muted"],
               "avatar": peers[pid]["avatar"]} for pid in room["members"] if pid in peers]
    room["members"].add(peer["id"])
    peer["room"] = room["id"]
    # The newcomer gets the peer list and sends a WebRTC offer to each of them.
    await send(peer, {"t": "joined", "room": room_info(room), "owner": room["owner"], "peers": others})
    await to_room(room, {"t": "peer-join", "peer": {"id": peer["id"], "name": peer["name"],
                         "muted": peer["muted"], "avatar": peer["avatar"]}}, skip=peer["id"])
    await broadcast_lobby()


async def handle(peer, msg, c):
    t, room = msg.get("t"), rooms.get(peer["room"])
    if t == "create":
        cats = categories(c)
        cat = next((x for x in cats if x["name"] == msg.get("category")), cats[0])
        lang = level = ""
        if cat["lang"]:                                 # language tags only where enabled
            lang = msg["lang"] if msg.get("lang") in c["languages"] else c["languages"][0]
            level = msg["level"] if msg.get("level") in LEVELS else "beginner"
        mode = c["mode"] if c["mode"] in MODES else "voice"
        if mode == "both" and c["room_override"] and msg.get("mode") in MODES:
            mode = msg["mode"]                          # only "both" sites can narrow a room
        size = max(2, min(int(msg.get("max", c["max_room_size"])), c["max_room_size"]))
        rid = uuid.uuid4().hex[:8]
        rooms[rid] = {"id": rid, "category": cat["name"], "learning": cat["lang"], "mode": mode,
                      "lang": lang, "level": level, "max": size, "owner": peer["id"],
                      "topic": clean(msg.get("topic"), 80) or "Free talk",
                      "members": set(), "banned": set()}
        await join_room(peer, rooms[rid])
    elif t == "join" and msg.get("room") in rooms:
        await join_room(peer, rooms[msg["room"]])
    elif t == "leave":
        await leave_room(peer)
    elif t == "signal" and room and room["mode"] != "text" and msg.get("to") in room["members"]:
        # Relay offer / answer / ICE only between people in the same room.
        await send(peers[msg["to"]], {"t": "signal", "from": peer["id"], "data": msg["data"]})
    elif t == "chat" and room and room["mode"] != "voice":
        now = time.monotonic()
        text = clean(msg.get("text"), c["chat_max_len"])
        if text and now - peer["last_chat"] >= 0.8:     # chat flood limit
            peer["last_chat"] = now
            await to_room(room, {"t": "chat", "from": peer["id"], "name": peer["name"], "text": text})
    elif t == "mute" and room and room["mode"] != "text":
        peer["muted"] = bool(msg.get("muted"))
        await to_room(room, {"t": "mute", "id": peer["id"], "muted": peer["muted"]})
    elif t == "prompt" and room and room["learning"]:   # learning tool: conversation card
        await to_room(room, {"t": "prompt", "text": random.choice(c["prompts"])})
    elif t == "timer" and room and room["learning"] and (room["owner"] == peer["id"] or peer["staff"]):
        mins = max(1, min(int(msg.get("minutes", 15)), 60))   # learning tool: turn timer
        await to_room(room, {"t": "timer", "secs": mins * 60})
    elif t == "kick" and room and (room["owner"] == peer["id"] or peer["staff"]):
        target = peers.get(msg.get("id"))
        if target and target["room"] == room["id"] and target is not peer:
            room["banned"].update({target["id"], target["uid"]})
            await send(target, {"t": "kicked"})
            await leave_room(target)


# ---------- routes ----------
def make_handlers(forum):
    async def page(request):
        return web.FileResponse(HERE / "static" / "voicerooms.html")

    async def api_rooms(request):
        cat, lang = request.query.get("category"), request.query.get("lang")
        out = [room_info(r) for r in rooms.values()
               if (not cat or r["category"] == cat) and (not lang or r["lang"] == lang)]
        return web.json_response({"rooms": out})

    async def socket(request):
        c = cfg(forum)
        if not same_origin(request):
            raise web.HTTPForbidden(text="Cross-site connections are not allowed.")
        me = who(forum, request)
        if c["require_login"] and not me:
            raise web.HTTPForbidden(text="Please sign in first.")
        ws = web.WebSocketResponse(heartbeat=25, max_msg_size=64 * 1024)
        await ws.prepare(request)
        pid, is_guest = uuid.uuid4().hex[:10], me is None
        me = me or {"uid": pid, "name": "Guest-" + pid[:4], "avatar": "", "staff": False,
                    "edit": False, "mode": "", "custom": ""}
        peer = {"id": pid, "uid": me["uid"], "name": clean(me["name"], 32) or "Guest",
                "avatar": safe_avatar(me["avatar"]) if c["show_avatars"] else "",
                "staff": me["staff"], "ws": ws, "room": None, "muted": False,
                "tokens": 60.0, "last": time.monotonic(), "last_chat": 0.0}
        peers[pid] = peer
        await send(peer, {"t": "welcome", "id": pid, "name": peer["name"], "avatar": peer["avatar"],
                          "ice": ice_servers(c), "languages": c["languages"], "levels": LEVELS,
                          "categories": categories(c), "mode": c["mode"], "override": c["room_override"],
                          "max": c["max_room_size"], "rooms": [room_info(r) for r in rooms.values()],
                          "signin": is_guest and bool(c["google_client_id"] and c["google_client_secret"]),
                          "profile": {"edit": me["edit"], "nickname": peer["name"],
                                      "avatar_mode": me["mode"], "custom": me["custom"]}})
        try:
            async for raw in ws:
                if raw.type != WSMsgType.TEXT:
                    continue
                if not allowed(peer):
                    await send(peer, {"t": "error", "msg": "Slow down a little."})
                    continue
                try:
                    await handle(peer, json.loads(raw.data), c)
                except Exception:               # one bad message never drops the socket
                    await send(peer, {"t": "error", "msg": "Bad message."})
        finally:
            await leave_room(peer)
            peers.pop(pid, None)
        return ws

    # ----- built-in Sign in with Google (OpenID Connect, authorization code flow) -----
    def redirect_uri(request, c):
        base = c["public_url"].rstrip("/") or f"{request.scheme}://{request.host}"
        return base + BASE + "/auth/callback", base.startswith("https://")

    async def auth_login(request):
        c = cfg(forum)
        if not (c["google_client_id"] and c["google_client_secret"]):
            raise web.HTTPNotFound(text="Google sign-in is not set up.")
        state, nonce = secrets.token_urlsafe(24), secrets.token_urlsafe(24)
        pending[state] = {"nonce": nonce, "t": time.time()}
        uri, secure = redirect_uri(request, c)
        url = GOOGLE["auth"] + "?" + urlencode({
            "client_id": c["google_client_id"], "redirect_uri": uri, "response_type": "code",
            "scope": "openid email profile", "state": state, "nonce": nonce,
            "prompt": "select_account"})
        resp = web.HTTPFound(url)
        resp.set_cookie("vr_state", state, max_age=600, httponly=True, secure=secure, samesite="Lax")
        raise resp

    async def auth_callback(request):
        c = cfg(forum)
        state, code = request.query.get("state", ""), request.query.get("code", "")
        job = pending.pop(state, None)
        bad = web.HTTPBadRequest(text="Sign-in failed. Please go back and try again.")
        if not (job and code and time.time() - job["t"] < 600
                and request.cookies.get("vr_state") == state):
            raise bad
        uri, secure = redirect_uri(request, c)
        try:                                            # server-to-server exchange over TLS
            async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=10)) as cs:
                async with cs.post(GOOGLE["token"], data={
                        "code": code, "client_id": c["google_client_id"], "grant_type": "authorization_code",
                        "client_secret": c["google_client_secret"], "redirect_uri": uri}) as r:
                    claims = id_claims((await r.json())["id_token"])
        except Exception:
            raise bad
        if (claims.get("iss") not in GOOGLE["issuers"] or claims.get("aud") != c["google_client_id"]
                or claims.get("exp", 0) < time.time() or claims.get("nonce") != job["nonce"]
                or not claims.get("sub")):
            raise bad
        sid = secrets.token_urlsafe(32)
        for k in [k for k, v in sessions.items() if v["exp"] < time.time()]:
            del sessions[k]                             # forget expired sessions
        sessions[sid] = {"sub": str(claims["sub"]), "name": clean(claims.get("name"), 32) or "Member",
                         "picture": safe_avatar(claims.get("picture")),
                         "email": claims.get("email", ""),      # kept server-side only, never sent out
                         "exp": time.time() + 7 * 86400}
        resp = web.HTTPFound(BASE + "/")
        resp.set_cookie("vr_sid", sid, max_age=7 * 86400, httponly=True, secure=secure, samesite="Lax")
        resp.del_cookie("vr_state")
        raise resp

    async def auth_profile(request):
        s = session_of(request)
        if not (s and same_origin(request) and request.content_type == "application/json"):
            raise web.HTTPForbidden()
        d = await request.json()
        mode = d.get("avatar_mode") if d.get("avatar_mode") in ("google", "custom", "hide") else "google"
        profs = load_profiles(forum)
        profs[s["sub"]] = {"nickname": clean(d.get("nickname"), 32), "avatar_mode": mode,
                           "custom": safe_avatar(d.get("custom"))}
        (data_dir(forum) / "profiles.json").write_text(json.dumps(profs))
        return web.json_response({"ok": True})

    async def auth_logout(request):
        if same_origin(request):
            sessions.pop(request.cookies.get("vr_sid", ""), None)
        resp = web.json_response({"ok": True})
        resp.del_cookie("vr_sid")
        return resp

    return [("GET", "/", page), ("GET", "/api/rooms", api_rooms), ("GET", "/ws", socket),
            ("GET", "/auth/login", auth_login), ("GET", "/auth/callback", auth_callback),
            ("POST", "/auth/profile", auth_profile), ("POST", "/auth/logout", auth_logout)]


def setup(forum):
    """Called by the forum when the addon is enabled."""
    for method, path, handler in make_handlers(forum):
        forum.add_route(method, BASE + path, handler)
    forum.add_nav_link("Voice Rooms", BASE + "/")


async def teardown(forum):
    """Called when the addon is disabled: close sockets, forget rooms and sign-ins."""
    for p in list(peers.values()):
        await p["ws"].close()
    for d in (rooms, peers, sessions, pending):
        d.clear()
