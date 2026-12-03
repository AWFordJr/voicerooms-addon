"""Tiny stand-in for a forum, only for testing the addon locally. It shows the hooks
a host forum provides: load addons from addons/<id>/, an admin On/Off switch, a
settings page drawn from the addon's SETTINGS list, and nav links.
Run:  python dev_host.py [port] [--forum-login]
  --forum-login adds the optional current_user/is_staff hooks (?name=Bob&role=mod);
  without it the addon uses built-in Google sign-in or guests.
The admin page here has NO login (127.0.0.1 testing only); a real host must protect it."""
import html, importlib.util, json, sys
from pathlib import Path
from aiohttp import web

ROOT = Path(__file__).parent


class Forum:
    """The hook object handed to the addon's setup()."""
    def __init__(self, app, state, data_dir, login_hook):
        self.app, self.state, self.data_dir, self.nav = app, state, data_dir, []
        if login_hook:                                  # optional hooks only when the host has accounts
            self.current_user = self._current_user
            self.is_staff = lambda u: u.get("role") in ("admin", "mod")

    def add_route(self, method, path, handler):
        self.app.router.add_route(method, path, handler)

    def add_nav_link(self, label, path):
        self.nav.append((label, path))

    def get_settings(self):
        return load_state(self.state)["settings"]

    def _current_user(self, request):
        name = request.query.get("name")                # real forum: read the login session
        if not name:
            return None
        return {"id": "u-" + name, "name": name, "role": request.query.get("role", "member"),
                "avatar": request.query.get("avatar")}


def load_state(path):
    return json.loads(path.read_text()) if path.exists() else {"enabled": True, "settings": {}}


def make_app(login_hook=False, state=ROOT / "addon_state.json", data_dir=ROOT / "data"):
    app = web.Application()
    forum = Forum(app, Path(state), data_dir, login_hook)
    spec = importlib.util.spec_from_file_location("voicerooms_addon", ROOT / "addon.py")
    addon = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(addon)
    app["addon"], meta = addon, json.loads((ROOT / "addon.json").read_text())

    @web.middleware
    async def gate(request, handler):                   # disabled addon = its routes are 404
        if request.path.startswith(addon.BASE) and not load_state(forum.state)["enabled"]:
            raise web.HTTPNotFound(text="This addon is turned off.")
        return await handler(request)
    app.middlewares.append(gate)
    addon.setup(forum)

    async def home(request):
        on = load_state(forum.state)["enabled"]
        links = "".join(f'<a href="{p}">{html.escape(l)}</a> ' for l, p in forum.nav) if on else ""
        return web.Response(content_type="text/html",
                            text=f"<h1>Dev forum</h1><nav>{links}</nav><a href='/admin/addons'>Admin</a>")

    async def admin(request):
        st = load_state(forum.state)
        if request.method == "POST":
            form = await request.post()
            st["enabled"] = form.get("enabled") == "on"
            for s in addon.SETTINGS:
                k, v = s["key"], form.get(s["key"], "")
                if s["type"] == "password" and not v:
                    continue                            # blank = keep the saved secret
                st["settings"][k] = (
                    [x.strip() for x in v.splitlines() if x.strip()] if s["type"] == "lines"
                    else int(v or s["default"]) if s["type"] == "int"
                    else v == "on" if s["type"] == "bool" else v)
            forum.state.write_text(json.dumps(st, indent=2))
            if not st["enabled"]:
                await addon.teardown(forum)
        cur, rows = addon.cfg(forum), ""
        for s in addon.SETTINGS:
            k, v, t = s["key"], cur[s["key"]], s["type"]
            if t == "lines":
                field = f'<textarea name="{k}" rows=4 cols=60>{html.escape(chr(10).join(v))}</textarea>'
            elif t == "bool":
                field = f'<input type=checkbox name="{k}" {"checked" if v else ""}>'
            elif t == "select":
                opts = "".join(f"<option {'selected' if o == v else ''}>{o}</option>" for o in s["options"])
                field = f'<select name="{k}">{opts}</select>'
            elif t == "password":                       # never print a saved secret back
                field = f'<input type=password name="{k}" placeholder="{"(saved)" if v else ""}">'
            else:
                field = f'<input name="{k}" size=50 value="{html.escape(str(v))}">'
            rows += f"<p><label>{html.escape(s['label'])}<br>{field}</label></p>"
        on = "checked" if st["enabled"] else ""
        return web.Response(content_type="text/html", text=(
            f"<h1>Addons</h1><h2>{html.escape(meta['name'])} v{meta['version']}</h2>"
            f"<form method=post><p><label><input type=checkbox name=enabled {on}> Enabled</label></p>"
            f"{rows}<button>Save</button></form>"))

    app.router.add_get("/", home)
    app.router.add_route("*", "/admin/addons", admin)
    return app


if __name__ == "__main__":
    port = int(next((a for a in sys.argv[1:] if a.isdigit()), 8080))
    web.run_app(make_app(login_hook="--forum-login" in sys.argv), host="127.0.0.1", port=port)
