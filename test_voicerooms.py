"""Headless tests for VoiceRooms: categories, voice-first modes, signaling relay, kick,
limits, avatars, admin on/off + settings, and the built-in Google sign-in (against a FAKE
local OpenID Connect provider, because live Google needs real credentials and a browser).
Real microphone audio can't be tested headless. Run: python test_voicerooms.py"""
import asyncio, base64, json, secrets, sys, tempfile, time
from pathlib import Path
from urllib.parse import urlencode
import aiohttp
from aiohttp import web
sys.path.insert(0, str(Path(__file__).parent))
import dev_host

A, B, P = "http://127.0.0.1:8099", "http://127.0.0.1:8098", "http://127.0.0.1:8097"
V = "/addons/voicerooms"
ok = 0
def check(cond, label):
    global ok
    print(("PASS " if cond else "FAIL ") + label)
    if not cond: sys.exit(1)
    ok += 1

async def until(ws, t):
    while True:
        m = await asyncio.wait_for(ws.receive_json(), 5)
        if m["t"] == t: return m

async def got(ws, t, wait=0.4):                   # None if nothing of type t arrives
    try:
        while True:
            m = await asyncio.wait_for(ws.receive_json(), wait)
            if m["t"] == t: return m
    except asyncio.TimeoutError:
        return None

def jar(): return aiohttp.ClientSession(cookie_jar=aiohttp.CookieJar(unsafe=True))

# ---- fake OpenID Connect provider (stands in for Google) ----
grants, BREAK = {}, {}
def jwt(claims):
    b = lambda d: base64.urlsafe_b64encode(json.dumps(d).encode()).rstrip(b"=").decode()
    return b({"alg": "none"}) + "." + b(claims) + ".sig"

async def authorize(request):
    q, auth_code = request.query, secrets.token_hex(4)
    grants[auth_code] = {"nonce": q["nonce"], "aud": q["client_id"], "scope": q["scope"]}
    state = q["state"] + ("x" if BREAK.get("state") else "")
    raise web.HTTPFound(q["redirect_uri"] + "?" + urlencode({"code": auth_code, "state": state}))

async def token(request):
    d = await request.post()
    info = grants.pop(d["code"], None)
    if not info or d["client_secret"] != "sekret":
        return web.json_response({"error": "invalid_grant"}, status=400)
    return web.json_response({"id_token": jwt({
        "iss": "https://accounts.google.com", "aud": "other" if BREAK.get("aud") else info["aud"],
        "exp": time.time() + 3600, "nonce": "bad" if BREAK.get("nonce") else info["nonce"],
        "sub": "1234", "name": "Gina Google", "email": "secret.person@example.com",
        "picture": "https://lh3.googleusercontent.com/a/gina=s96"})})

async def setcfg(s, base, **kw):
    """Save admin settings: True/False for checkboxes, lists as newline strings."""
    d = {"enabled": "on", "max_room_size": "8", "chat_max_len": "500", "show_avatars": "on"}
    for k, v in kw.items():
        if v is True: d[k] = "on"
        elif v is False: d.pop(k, None)
        else: d[k] = v
    await s.post(base + "/admin/addons", data=d)

async def pair(s, base, q1="?name=Ann", q2="?name=Ben", **create):
    x, y = await s.ws_connect(base + V + "/ws" + q1), await s.ws_connect(base + V + "/ws" + q2)
    wx = await until(x, "welcome"); await until(y, "welcome")
    await x.send_json({"t": "create", "category": "Hangout", **create}); jx = await until(x, "joined")
    await y.send_json({"t": "join", "room": jx["room"]["id"]}); jy = await until(y, "joined")
    await until(x, "peer-join")
    return x, y, wx, jx, jy

async def main():
    tmp = Path(tempfile.mkdtemp())
    pa = dev_host.make_app(login_hook=True, state=tmp / "a.json", data_dir=tmp / "dataA")
    pb = dev_host.make_app(login_hook=False, state=tmp / "b.json", data_dir=tmp / "dataB")
    prov = web.Application(); prov.router.add_get("/authorize", authorize); prov.router.add_post("/token", token)
    runners = []
    for app, port in ((pa, 8099), (pb, 8098), (prov, 8097)):
        r = web.AppRunner(app); await r.setup(); await web.TCPSite(r, "127.0.0.1", port).start(); runners.append(r)
    real = dict(pb["addon"].GOOGLE)
    check(real["auth"] == "https://accounts.google.com/o/oauth2/v2/auth" and real["token"] == "https://oauth2.googleapis.com/token",
          "built-in endpoints are Google's (patched to a fake provider below for testing)")
    pb["addon"].GOOGLE.update(auth=P + "/authorize", token=P + "/token")   # point at the fake provider

    async with jar() as s:
        # ===== App A: forum-login hook, defaults =====
        r = await s.get(A + V + "/"); body = await r.text()
        check(r.status == 200 and "RTCPeerConnection" in body, "page serves")
        js = body.split("<script>")[1].replace("location.protocol", "").replace("https:", "")
        check("http" not in js and "<script src" not in body, "no CDN / outside URLs in client")
        check(V + "/" in await (await s.get(A + "/")).text(), "nav link added via hook")

        a = await s.ws_connect(A + V + "/ws?name=Alice&role=mod"); w = await until(a, "welcome")
        check(w["mode"] == "voice", "default mode is voice (voice-first)")
        check([c["name"] for c in w["categories"]] == ["Language Exchange", "Gaming", "Music", "Hangout", "Support"],
              "default categories: Language Exchange, Gaming, Music, Hangout, Support")
        check([c["name"] for c in w["categories"] if c["lang"]] == ["Language Exchange"], "only Language Exchange has language tags")
        check(w["ice"][0]["urls"].startswith("stun:") and w["signin"] is False, "STUN config; no sign-in button when forum login exists")

        await a.send_json({"t": "create", "category": "Language Exchange", "lang": "Spanish", "level": "intermediate",
                           "topic": "<b>Travel</b>", "max": 4})
        j = await until(a, "joined"); rid = j["room"]["id"]
        check(j["room"]["category"] == "Language Exchange" and j["room"]["lang"] == "Spanish"
              and j["room"]["learning"] and j["room"]["mode"] == "voice", "language room: tags + learning on + voice mode")
        b = await s.ws_connect(A + V + "/ws?name=Bob"); wb = await until(b, "welcome")
        await b.send_json({"t": "create", "category": "Gaming", "lang": "French", "level": "native", "topic": "Chess"})
        jg = await until(b, "joined")
        check(jg["room"]["lang"] == "" and jg["room"]["level"] == "" and not jg["room"]["learning"],
              "non-language category: no language/level tags, no learning tools")
        await b.send_json({"t": "prompt"}); await b.send_json({"t": "timer", "minutes": 5})
        check(await got(b, "prompt") is None and await got(b, "timer") is None, "learning tools off outside Language Exchange")
        await b.send_json({"t": "leave"})

        lst = lambda q: s.get(A + V + "/api/rooms" + q)
        check(len((await (await lst("?category=Language%20Exchange")).json())["rooms"]) == 1, "lobby filter: category")
        check(len((await (await lst("?category=Gaming")).json())["rooms"]) == 0, "lobby filter: empty category (room closed)")
        check(len((await (await lst("?lang=French")).json())["rooms"]) == 0 and
              len((await (await lst("?lang=Spanish")).json())["rooms"]) == 1, "lobby filter: language")

        await b.send_json({"t": "join", "room": rid}); jb = await until(b, "joined")
        check([p["name"] for p in jb["peers"]] == ["Alice"], "Bob joined, sees Alice"); await until(a, "peer-join")
        await b.send_json({"t": "signal", "to": jb["peers"][0]["id"], "data": {"sdp": {"type": "offer", "sdp": "v=0"}}})
        sa = await until(a, "signal"); check(sa["data"]["sdp"]["type"] == "offer", "offer relayed B->A")
        await a.send_json({"t": "signal", "to": wb["id"], "data": {"sdp": {"type": "answer", "sdp": "v=0"}}})
        check((await until(b, "signal"))["data"]["sdp"]["type"] == "answer", "answer relayed A->B")
        await a.send_json({"t": "signal", "to": wb["id"], "data": {"ice": {"candidate": "c1"}}})
        check((await until(b, "signal"))["data"]["ice"]["candidate"] == "c1", "ICE relayed")
        await b.send_json({"t": "mute", "muted": True}); check((await until(a, "mute"))["muted"] is True, "mute shared")
        await a.send_json({"t": "chat", "text": "hi"}); check(await got(b, "chat") is None, "voice mode: chat blocked")

        await a.send_json({"t": "prompt"}); pr = await until(b, "prompt")
        check(pr["text"] in pw_prompts(pa), "learning tool: prompt card delivered to the room")
        await a.send_json({"t": "timer", "minutes": 15}); check((await until(b, "timer"))["secs"] == 900 and await got(a, "timer") is not None, "learning tool: owner timer 15 min (all members)")
        await b.send_json({"t": "timer", "minutes": 5}); await got(b, "timer")
        check(await got(a, "timer") is None, "learning tool: non-owner timer ignored")

        await b.send_json({"t": "kick", "id": j["owner"]}); await asyncio.sleep(0.2)
        check((await (await lst("")).json())["rooms"][0]["count"] == 2, "non-owner kick ignored")
        await a.send_json({"t": "kick", "id": wb["id"]}); await until(b, "kicked")
        await b.send_json({"t": "join", "room": rid}); check("removed" in (await until(b, "error"))["msg"], "owner kick works; kicked user can't rejoin")
        for _ in range(120): await b.send_json({"t": "x"})
        check("Slow down" in (await until(b, "error"))["msg"], "token-bucket rate limit")
        await a.close(); await b.close()

        # staff (forum mod) can kick in someone else's room
        o = await s.ws_connect(A + V + "/ws?name=Olly"); await until(o, "welcome")
        await o.send_json({"t": "create", "category": "Music"}); jo = await until(o, "joined")
        st = await s.ws_connect(A + V + "/ws?name=Mia&role=mod"); await until(st, "welcome")
        v = await s.ws_connect(A + V + "/ws?name=Vic"); wv = await until(v, "welcome")
        for x in (st, v): await x.send_json({"t": "join", "room": jo["room"]["id"]}); await until(x, "joined")
        await until(st, "peer-join")
        await st.send_json({"t": "kick", "id": wv["id"]}); check((await until(v, "kicked"))["t"] == "kicked", "forum moderator can kick")
        for x in (o, st, v): await x.close()

        # modes
        await setcfg(s, A, mode="text")
        x, y, wx, jx, _ = await pair(s, A)
        await x.send_json({"t": "chat", "text": "yo"})
        await y.send_json({"t": "signal", "to": wx["id"], "data": {"sdp": {}}}); await y.send_json({"t": "mute", "muted": True})
        check(jx["room"]["mode"] == "text" and await got(y, "chat") is not None and await got(x, "signal") is None
              and await got(x, "mute") is None, "TEXT mode: chat works; voice signaling + mute blocked")
        await x.close(); await y.close()
        await setcfg(s, A, mode="voice")
        x, y, wx, jx, _ = await pair(s, A)
        await y.send_json({"t": "signal", "to": wx["id"], "data": {"sdp": {}}}); await x.send_json({"t": "chat", "text": "yo"})
        check(jx["room"]["mode"] == "voice" and await got(x, "signal") is not None and await got(y, "chat") is None,
              "VOICE mode: signaling works; chat blocked")
        await x.close(); await y.close()
        await setcfg(s, A, mode="both")
        x, y, wx, jx, _ = await pair(s, A, mode="text")
        await y.send_json({"t": "signal", "to": wx["id"], "data": {"sdp": {}}}); await x.send_json({"t": "chat", "text": "a" * 900})
        ch = await got(y, "chat")
        check(jx["room"]["mode"] == "both" and await got(x, "signal") is not None and ch and len(ch["text"]) == 500,
              "BOTH mode: voice + chat; override ignored when off; chat capped at 500")
        await asyncio.sleep(0.9)
        await x.send_json({"t": "chat", "text": "one"}); await x.send_json({"t": "chat", "text": "two"})
        check(await got(y, "chat") is not None and await got(y, "chat") is None, "chat flood limit")
        await x.close(); await y.close()
        await setcfg(s, A, mode="both", room_override=True)
        x, y, wx, jx, _ = await pair(s, A, mode="text")
        await y.send_json({"t": "signal", "to": wx["id"], "data": {"sdp": {}}})
        check(jx["room"]["mode"] == "text" and await got(x, "signal") is None, "override ON: room narrowed to text-only")
        await x.close(); await y.close()
        await setcfg(s, A, mode="voice", room_override=True)
        x, y, wx, jx, _ = await pair(s, A, mode="both")
        check(jx["room"]["mode"] == "voice", "voice site mode can't be widened by a room"); await x.close(); await y.close()

        # avatars
        await setcfg(s, A, mode="voice", show_avatars=True)
        good = "https://lh3.googleusercontent.com/a/example=s96"
        x, y, wx, jx, jy = await pair(s, A, f"?name=Ann&avatar={good}", "?name=Ben&avatar=javascript:alert(1)")
        check(jy["peers"][0]["avatar"] == good and wx["avatar"] == good, "avatar: https picture passed to peers")
        await x.close(); await y.close()
        z = await s.ws_connect(A + V + "/ws?name=Zed&avatar=javascript:alert(1)")
        check((await until(z, "welcome"))["avatar"] == "", "avatar: non-https dropped (initials)"); await z.close()
        await setcfg(s, A, show_avatars=False)
        z = await s.ws_connect(A + V + f"/ws?name=Ann&avatar={good}")
        check((await until(z, "welcome"))["avatar"] == "", "avatar: hidden when setting off"); await z.close()

        # admin-managed categories
        await setcfg(s, A, categories="Poetry\nChess|lang\n\nStudy Hall", languages="Italian\nGreek", show_avatars=True)
        z = await s.ws_connect(A + V + "/ws?name=Cat"); wz = await until(z, "welcome")
        check([(c["name"], c["lang"]) for c in wz["categories"]] == [("Poetry", False), ("Chess", True), ("Study Hall", False)]
              and wz["languages"] == ["Italian", "Greek"], "admin added/edited/removed categories + languages")
        await z.send_json({"t": "create", "category": "Gaming"}); jz = await until(z, "joined")
        check(jz["room"]["category"] == "Poetry", "unknown/removed category falls back to the first one"); await z.close()

        # misc security + admin
        try:
            await s.ws_connect(A + V + "/ws", headers={"Origin": "http://evil.example"}); evil = False
        except aiohttp.WSServerHandshakeError as e: evil = e.status == 403
        check(evil, "cross-site WebSocket origin rejected")
        await setcfg(s, A, require_login=True)
        try:
            await s.ws_connect(A + V + "/ws"); blocked = False
        except aiohttp.WSServerHandshakeError as e: blocked = e.status == 403
        z = await s.ws_connect(A + V + "/ws?name=Ann"); ok_named = (await until(z, "welcome"))["name"] == "Ann"; await z.close()
        check(blocked and ok_named, "require_login: guest refused, member allowed")
        await s.post(A + "/admin/addons", data={"max_room_size": "8"})        # "Enabled" box left unchecked = off
        check((await s.get(A + V + "/")).status == 404 and V not in await (await s.get(A + "/")).text(), "addon off: 404 + nav link hidden")
        await setcfg(s, A, turn_servers="turn:127.0.0.1:3478|user|pass", max_room_size="3")
        z = await s.ws_connect(A + V + "/ws"); wz = await until(z, "welcome")
        check(wz["ice"][-1]["username"] == "user" and wz["max"] == 3 and wz["name"].startswith("Guest-"), "re-enabled: TURN + new settings applied"); await z.close()

    # ===== App B: no forum login hook -> built-in Google sign-in =====
    async with jar() as s:
        g = await s.ws_connect(B + V + "/ws"); wg = await until(g, "welcome"); await g.close()
        check(wg["signin"] is False and (await s.get(B + V + "/auth/login", allow_redirects=False)).status == 404,
              "no Google client ID: sign-in off, guests only")
        await setcfg(s, B, google_client_id="cid-123", google_client_secret="sekret", public_url="")
        g = await s.ws_connect(B + V + "/ws"); wg = await until(g, "welcome"); await g.close()
        check(wg["signin"] is True and wg["name"].startswith("Guest-"), "client ID set: guests see Sign in with Google")
        check("sekret" not in await (await s.get(B + "/admin/addons")).text(), "client secret never printed back in admin page")
        r = await s.get(B + V + "/auth/login", allow_redirects=False)
        loc = r.headers["Location"]
        check(r.status == 302 and loc.startswith(P + "/authorize?") and "scope=openid+email+profile" in loc
              and "response_type=code" in loc and "state=" in loc and "nonce=" in loc and "cid-123" in loc, "login redirect: Google, code flow, openid email profile only")

        # full login against the fake provider
        r = await s.get(B + V + "/auth/login")                    # follows redirects to fake provider and back
        check(r.status == 200 and any(c.key == "vr_sid" for c in s.cookie_jar), "login completes; session cookie set")
        check(grants == {}, "authorization code used once")
        g = await s.ws_connect(B + V + "/ws"); wg = await until(g, "welcome")
        check(wg["name"] == "Gina Google" and wg["avatar"].startswith("https://lh3.googleusercontent.com/")
              and wg["profile"]["edit"] and wg["signin"] is False, "Google name = nickname, Google picture = avatar")
        await g.send_json({"t": "create", "category": "Hangout"}); jg = await until(g, "joined")
        h = await s.ws_connect(B + V + "/ws"); await until(h, "welcome")      # (same cookies = same member; fine for this check)
        seen = [json.dumps(wg), json.dumps(jg), await (await s.get(B + V + "/api/rooms")).text(), await (await s.get(B + V + "/")).text()]
        await h.send_json({"t": "join", "room": jg["room"]["id"]}); seen.append(json.dumps(await until(h, "joined")))
        seen.append(json.dumps(await until(g, "peer-join")))
        check(not any("secret.person" in t or "@example.com" in t for t in seen), "email is never sent to any client")
        await g.close(); await h.close()

        # profile: nickname + avatar choices
        pj = lambda body, **kw: s.post(B + V + "/auth/profile", json=body, **kw)
        check((await pj({"nickname": "Gigi <b>", "avatar_mode": "hide"})).status == 200, "profile saved")
        g = await s.ws_connect(B + V + "/ws"); wg = await until(g, "welcome"); await g.close()
        check(wg["name"] == "Gigi <b>" and wg["avatar"] == "", "editable nickname + hide avatar option")
        await pj({"nickname": "Gigi", "avatar_mode": "custom", "custom": "https://img.example/me.png"})
        g = await s.ws_connect(B + V + "/ws"); wg = await until(g, "welcome"); await g.close()
        check(wg["avatar"] == "https://img.example/me.png", "custom avatar link (https only)")
        await pj({"nickname": "Gigi", "avatar_mode": "custom", "custom": "javascript:alert(1)"})
        g = await s.ws_connect(B + V + "/ws"); wg = await until(g, "welcome"); await g.close()
        check(wg["avatar"] == "", "unsafe custom avatar dropped")
        stored = json.loads((tmp / "dataB" / "profiles.json").read_text())
        check(list(stored) == ["1234"] and "email" not in json.dumps(stored), "profile file holds only nickname + avatar choice")
        check((await s.post(B + V + "/auth/profile", data={"nickname": "x"})).status == 403, "profile: non-JSON (CSRF-style) post refused")
        check((await pj({"nickname": "x"}, headers={"Origin": "http://evil.example"})).status == 403, "profile: cross-site origin refused")
        async with jar() as anon:
            check((await anon.post(B + V + "/auth/profile", json={"nickname": "x"})).status == 403, "profile: needs sign-in")

        # require login with Google
        await setcfg(s, B, google_client_id="cid-123", require_login=True)
        async with jar() as anon:
            try: await anon.ws_connect(B + V + "/ws"); refused = False
            except aiohttp.WSServerHandshakeError as e: refused = e.status == 403
        g = await s.ws_connect(B + V + "/ws"); fine = (await until(g, "welcome"))["name"] == "Gigi"; await g.close()
        check(refused and fine, "require_login: guest refused, Google member allowed")

        # logout
        await s.post(B + V + "/auth/logout", json={})
        await setcfg(s, B, google_client_id="cid-123", require_login=False)
        g = await s.ws_connect(B + V + "/ws"); check((await until(g, "welcome"))["name"].startswith("Guest-"), "sign out returns to guest"); await g.close()

        # failure modes: each must be refused
        async def attempt(label, **brk):
            BREAK.clear(); BREAK.update(brk)
            async with jar() as t:
                r = await t.get(B + V + "/auth/login")
                good = r.status == 400 and not any(c.key == "vr_sid" for c in t.cookie_jar)
            BREAK.clear(); check(good, label)
        await attempt("login refused: state mismatch", state=True)
        await attempt("login refused: wrong audience", aud=True)
        await attempt("login refused: wrong nonce", nonce=True)
        await setcfg(s, B, google_client_id="cid-123", google_client_secret="wrong-secret")
        await attempt("login refused: token exchange rejected")
        async with jar() as t:
            check((await t.get(B + V + "/auth/callback?code=x&state=nope")).status == 400, "callback without our state cookie refused")

    # ===== forum hook wins over Google =====
    async with jar() as s:
        await setcfg(s, A, google_client_id="cid", google_client_secret="sekret")
        z = await s.ws_connect(A + V + "/ws?name=Bob"); wz = await until(z, "welcome")
        check(wz["name"] == "Bob" and wz["signin"] is False and wz["profile"]["edit"] is False, "forum login hook takes priority over Google"); await z.close()

    for r in runners: await r.cleanup()
    print(f"\nAll {ok} checks passed.")

def pw_prompts(app):                                  # the default prompt list from the addon's own settings
    return [x for sdef in app["addon"].SETTINGS if sdef["key"] == "prompts" for x in sdef["default"]]

asyncio.run(main())
