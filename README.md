# VoiceRooms

I made this as a free voice chat addon for Python forums, with categories you can set yourself. You can make one category for language exchange, and others for gaming, music, hangouts, or whatever you need. There are no VIP or paid features. I wanted people to have the good stuff for free.

By Anthony W. Ford, Jr. (Tony Ford) & AI Team

It works with any Python (aiohttp-compatible) forum that can load an addon folder. Voice is browser to browser (WebRTC). Nothing is recorded. Rooms live in memory.

## What it does

- Categories you choose (Language Exchange is included as one of the defaults)
- The site owner picks text, voice, or both
- Optional Google sign-in, with the Google picture used as the avatar
- Guests can join if you allow it
- Shareable with other forums that can load this kind of addon

## How to install and use it

1. Copy this folder to `addons/voicerooms/` in your forum.
2. The forum reads `addon.json`, imports `addon.py`, and calls `setup(forum)`.
3. Turn it on or off in Admin > Addons. Off means `teardown(forum)` runs and every route answers 404.
4. To remove it, delete the folder (and `data/profiles.json` if you want the nicknames gone too).

### Hooks your forum gives the addon

Required:

- `forum.add_route(method, path, handler)` — aiohttp handlers; all paths live under `/addons/voicerooms/`
- `forum.add_nav_link(label, path)` — menu link (hide it when the addon is off)
- `forum.get_settings()` — the saved settings (the settings page is drawn from `addon.SETTINGS`)

Optional (the addon works without them):

- `forum.current_user(request)` — returns `{"id","name","role","avatar"}` or `None`. If this is present, the forum owns login.
- `forum.is_staff(user)` — true for Admin or Mod (they can kick in any room).
- `forum.data_dir` — a folder for `profiles.json` (nickname and avatar choice only).

If there is no `current_user` hook, set a Google OAuth client ID and secret in the settings and the built-in "Sign in with Google" turns on. If you set neither, everyone joins as a guest (unless you turn on "Only signed-in members can join").

### Settings

You can set the site mode (voice, text, or both; default is voice), whether room creators may pick their own mode, categories, languages, prompts, STUN and TURN servers, room size, chat length, avatars, login rules, Google client ID and secret, and the public site address.

Categories are one per line: `Name` or `Name|lang`. The `|lang` tag turns on language and level tags and the learning tools (prompt cards and a turn timer) for that category. Defaults are Language Exchange (with `|lang`), Gaming, Music, Hangout, and Support.

### Google sign-in (free)

Official docs:

- [OpenID Connect](https://developers.google.com/identity/openid-connect/openid-connect)
- [Web server OAuth flow](https://developers.google.com/identity/protocols/oauth2/web-server)
- [Manage OAuth clients](https://support.google.com/cloud/answer/6158849)
- [Credentials page](https://console.cloud.google.com/apis/credentials)

Create an OAuth client of type "Web application". Add the authorized redirect URI `https://YOUR-SITE/addons/voicerooms/auth/callback`. Paste the client ID and secret into the addon settings (never into the code). Set "Public site address" to `https://YOUR-SITE`. The scopes used are `openid`, `email`, and `profile` only.

The Google name is the default nickname (it can be edited). The Google picture is the avatar (or a custom https link, or hidden). The email is kept in the server session only and is never sent to any browser. The client secret is a password field and is never printed back on the admin page.

### Run the demo

```bash
pip install aiohttp
python dev_host.py                 # Google or guest mode
python dev_host.py --forum-login   # simulates a forum with accounts (?name=Bob&role=mod)
python test_voicerooms.py          # headless tests (uses a fake local Google)
```

Open [http://127.0.0.1:8080/addons/voicerooms/](http://127.0.0.1:8080/addons/voicerooms/). The admin demo page is `/admin/addons` (no login: testing only). Browsers allow the microphone only on https or localhost.

## Privacy notes

- Rooms live in memory. There are no recordings, no chat logs, and no database.
- The only thing saved is `profiles.json` (nickname and avatar choice).
- Google email stays in the server session and is never sent to a browser.
- Put your Google client secret in the settings, never in the code, and never commit it.
- On a real forum: protect the admin page, serve over https, and put TURN behind your own credentials.
- WebSocket and profile requests refuse cross-site origins. Sessions are in memory, so a restart means people sign in again.


## Credit and license

By Anthony W. Ford, Jr. (Tony Ford) & AI Team

This is free to use, but it is not open source. Anyone, including businesses, may use and share it free. You may not modify it for redistribution, make money or profit of any kind from it, or share it in or with paid content. It comes as-is with no promises, and I am not responsible for how people use or misuse it. The full terms are in the LICENSE file.

If you have an opinion or an idea for a future update, please open a GitHub Issue on this repository. I like hearing what would make it better.

