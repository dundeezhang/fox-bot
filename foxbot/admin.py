"""Owner-only admin page. Two sign-in modes (``FOXBOT_ADMIN_AUTH``):

* ``email`` (a public server): magic link by email, then TOTP, then a session.
  POST /login (email) -> emailed link /auth?t=... -> GET shows a button (link scanners can't use the link up)
  -> POST /auth consumes the single-use link -> /2fa -> TOTP -> fresh session id -> dashboard.
  HTTPS is terminated by the reverse proxy in front. The app refuses requests that didn't arrive over HTTPS,
  trusts X-Forwarded-* only from configured proxy addresses, and uses __Host- cookies (Secure, HttpOnly,
  SameSite=Strict, Path=/).
* ``local`` (a Mac, or a server you reach over an SSH tunnel): no code to type. ``foxbotctl admin`` (``python -m foxbot admin-link``)
  writes a single-use, 2-minute link token into the bot's database, which only the owner's account can read, and
  opens http://127.0.0.1:<port>/open?t=...; that sets an 8-hour session. Another user on the computer can't make such
  a link, so reaching the port isn't enough. Plain HTTP on loopback, so the cookie can't be
  Secure or __Host-; it is HttpOnly, SameSite=Strict, Path=/. Requests must come from a loopback address with a
  loopback Host header (stops DNS rebinding); POSTs need the CSRF token and an Origin that is this page or
  "null"; Referrer-Policy is same-origin so browsers send the real Origin. Forwarded headers are ignored.
"""
from __future__ import annotations

import asyncio
import hashlib
import hmac
import html
import logging
import secrets
import time

from aiohttp import web

from . import mail, totp
from .settings import CHAT_PRICES, DEFAULT_PERSONALITY, LiveConfig

log = logging.getLogger("foxbot.admin")
COOKIE = "__Host-foxbot"
LOCAL_COOKIE = "foxbot_local"
LOCAL_LINK_TTL = 120
LOOPBACK_PEERS = ("127.0.0.1", "::1")
LINK_TTL = 600            # magic links: 10 minutes, single use
PENDING_TTL = 300         # between link and TOTP: 5 minutes
SESSION_TTL = 8 * 3600
TOTP_TRIES = 5
APP_KEY = web.AppKey("foxbot_app", object)
# A new value every time the bot starts. The settings form carries it, so a save from a page that an older (or
# just restarted) bot rendered is refused instead of writing that page's stale or missing fields.
PAGE_EPOCH = secrets.token_hex(8)


def h(s: str) -> str:
    return hashlib.sha256(s.encode()).hexdigest()


def esc(x) -> str:
    return html.escape("" if x is None else str(x), quote=True)


# ---------------------------------------------------------------------------- request helpers
def is_local(request: web.Request) -> bool:
    return request.app[APP_KEY].env.admin_auth == "local"


def cookie_name(request: web.Request) -> str:
    return LOCAL_COOKIE if is_local(request) else COOKIE


def local_ok(request: web.Request) -> bool:
    """Local mode: loopback peer, loopback Host (no DNS rebinding), same-origin POSTs."""
    port = request.app[APP_KEY].env.admin_port
    hosts = {f"127.0.0.1:{port}", f"localhost:{port}", f"[::1]:{port}"}
    if (request.remote or "") not in LOOPBACK_PEERS or request.headers.get("Host", "") not in hosts:
        return False
    origin = request.headers.get("Origin")
    # "null": what browsers send for a same-origin form POST under a strict referrer policy; every POST still
    # needs its CSRF token, which only a page from this server has
    if request.method == "POST" and origin is not None and origin not in {f"http://{x}" for x in hosts} | {"null"}:
        return False
    return True


def client_ip(request: web.Request) -> str:
    app = request.app[APP_KEY]
    peer = request.remote or ""
    if is_local(request):
        return peer
    if app.env.trust_proxy and peer in app.env.trusted_proxies:
        fwd = request.headers.get("X-Forwarded-For", "")
        if fwd:
            return fwd.split(",")[-1].strip()
        return request.headers.get("X-Real-IP", peer)
    return peer


def is_https(request: web.Request) -> bool:
    app = request.app[APP_KEY]
    if app.env.dev_insecure_http:
        return True
    peer = request.remote or ""
    if app.env.trust_proxy and peer in app.env.trusted_proxies:
        proto = request.headers.get("X-Forwarded-Proto", "").lower()
        return proto == "https" or (not proto and app.env.assume_https_from_proxy)
    return request.secure


@web.middleware
async def security(request: web.Request, handler):
    local = is_local(request)
    if local and not local_ok(request):
        return web.Response(status=403, text="This admin page only answers http://127.0.0.1 on this computer")
    if not local and not is_https(request):
        return web.Response(status=400, text="HTTPS only")
    resp = await handler(request)
    resp.headers.update({
        "Content-Security-Policy": "default-src 'none'; style-src 'unsafe-inline'; form-action 'self'; "
                                   "frame-ancestors 'none'; base-uri 'none'",
        "X-Content-Type-Options": "nosniff", "Referrer-Policy": "same-origin" if local else "no-referrer",
        "X-Frame-Options": "DENY", "Cache-Control": "no-store",
    })
    if not local:
        resp.headers["Strict-Transport-Security"] = "max-age=31536000"
    return resp


def page(title: str, body: str, status: int = 200) -> web.Response:
    return web.Response(status=status, content_type="text/html", text=f"""<!doctype html><html><head>
<meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><title>{esc(title)}</title>
<style>body{{font:15px/1.5 system-ui,sans-serif;max-width:860px;margin:2rem auto;padding:0 1rem;color:#222}}
input,select,textarea{{font:inherit;padding:.3rem;margin:.2rem 0;width:100%;box-sizing:border-box}}
button{{font:inherit;padding:.4rem 1rem;margin:.3rem 0;cursor:pointer}} .row{{display:grid;grid-template-columns:1fr 1fr;gap:1rem}}
table{{border-collapse:collapse;width:100%;font-size:13px}} td,th{{border-bottom:1px solid #ddd;padding:.25rem;text-align:left;vertical-align:top}}
.bad{{color:#a00}} .ok{{color:#070}} fieldset{{border:1px solid #ccc;margin:1rem 0}}</style></head>
<body><h1>{esc(title)}</h1>{body}</body></html>""")


class Sessions:
    def __init__(self, db):
        self.db = db

    def create(self, stage: str, ttl: int, ip: str) -> tuple[str, str]:
        sid, csrf = secrets.token_urlsafe(32), secrets.token_urlsafe(24)
        now = time.time()
        self.db.x("INSERT INTO sessions(sid_hash, stage, created, expires, csrf, ip) VALUES (?,?,?,?,?,?)",
                  (h(sid), stage, now, now + ttl, csrf, ip))
        return sid, csrf

    def get(self, request: web.Request):
        sid = request.cookies.get(cookie_name(request))
        if not sid:
            return None
        r = self.db.q("SELECT * FROM sessions WHERE sid_hash=?", (h(sid),))
        if not r or r[0]["expires"] < time.time():
            return None
        return r[0]

    def drop(self, sid_hash: str) -> None:
        self.db.x("DELETE FROM sessions WHERE sid_hash=?", (sid_hash,))


def set_cookie(request: web.Request, resp: web.StreamResponse, sid: str, ttl: int) -> None:
    if is_local(request):    # plain http on loopback: a Secure cookie would never come back
        resp.set_cookie(LOCAL_COOKIE, sid, max_age=ttl, path="/", secure=False, httponly=True, samesite="Strict")
    else:
        resp.set_cookie(COOKIE, sid, max_age=ttl, path="/", secure=True, httponly=True, samesite="Strict")


async def form(request: web.Request) -> dict:
    data = await request.post()
    return {k: str(v) for k, v in data.items()}


def check_csrf(sess, data: dict) -> bool:
    return bool(sess) and hmac.compare_digest(sess["csrf"], data.get("csrf", ""))


# ---------------------------------------------------------------------------- handlers
async def login_get(request):
    if is_local(request):
        return local_login(request)
    return page("foxbot admin", """<form method="post" action="/login"><label>Email
<input name="email" type="email" autocomplete="email" required></label><button>Send me a sign-in link</button></form>""")


def local_login(request):
    """Local mode has no sign-in form: the owner opens the page with `foxbotctl admin`."""
    return page("foxbot admin", "<p>Open the admin page with <code>foxbotctl admin</code> on the bot's computer. "
                                 "It signs you in with a one-time link.</p>")


async def open_get(request):
    """Local mode: consume a one-time link from `foxbotctl admin` and start a session."""
    app = request.app[APP_KEY]
    if not is_local(request):
        raise web.HTTPNotFound()
    ip = client_ip(request)
    if not app.db.hit("local-open", 3600, 60):
        return page("Slow down", "<p>Too many attempts. Try again later.</p>", 429)
    t = request.query.get("t", "")
    now = time.time()
    if not t or app.db.x("UPDATE magic_links SET used=? WHERE token_hash=? AND used IS NULL AND expires>?",
                         (now, h(t), now)) != 1:
        app.db.audit("admin_link_bad", ip, mode="local")
        return page("Link not valid", "<p>That link is used up or expired. Run <code>foxbotctl admin</code> again.</p>", 400)
    sid, _ = app.sessions.create("full", SESSION_TTL, ip)
    app.db.audit("admin_login", ip, mode="local")
    resp = web.HTTPSeeOther("/")
    set_cookie(request, resp, sid, SESSION_TTL)
    return resp


def make_local_link(db, port: int) -> str:
    """For `python -m foxbot admin-link`: a single-use 2-minute link, stored hashed in the owner-only database."""
    token = secrets.token_urlsafe(32)
    now = time.time()
    db.x("INSERT INTO magic_links(token_hash, created, expires, used, ip) VALUES (?,?,?,NULL,?)",
         (h(token), now, now + LOCAL_LINK_TTL, "foxbotctl"))
    return f"http://127.0.0.1:{port}/open?t={token}"


async def login_post(request):
    app = request.app[APP_KEY]
    if is_local(request):
        raise web.HTTPNotFound()
    ip = client_ip(request)
    data = await form(request)
    email = data.get("email", "").strip().lower()
    sent = "If that's the owner's address, a sign-in link is on its way. It works once, for 10 minutes."
    if not (app.db.hit(f"link-ip:{ip}", 3600, 5) and app.db.hit("link-all", 3600, 20)):
        app.db.audit("admin_rate_limited", ip, step="link")
        return page("Slow down", "<p>Too many sign-in requests. Try again later.</p>", 429)
    app.db.audit("admin_link_request", ip, matched=email == app.env.admin_email)
    if app.env.admin_email and hmac.compare_digest(email, app.env.admin_email):
        token = secrets.token_urlsafe(32)
        now = time.time()
        app.db.x("INSERT INTO magic_links(token_hash, created, expires, used, ip) VALUES (?,?,?,NULL,?)",
                 (h(token), now, now + LINK_TTL, ip))
        link = f"{app.env.admin_url}/auth?t={token}"
        body = (f"Sign in to the foxbot admin page:\n\n{link}\n\nThe link works once and expires in 10 minutes.\n"
                f"Requested from {ip}. If this wasn't you, ignore this email.")
        try:
            await asyncio.to_thread(mail.send, app.env, app.env.admin_email, "foxbot admin sign-in", body)
        except Exception as e:
            log.error("magic link mail failed: %s", type(e).__name__)
            app.db.audit("admin_mail_failed", ip, error=type(e).__name__)
    return page("Check your email", f"<p>{esc(sent)}</p>")


async def auth_get(request):
    if is_local(request):
        raise web.HTTPNotFound()
    t = request.query.get("t", "")
    return page("Sign in", f"""<form method="post" action="/auth"><input type="hidden" name="t" value="{esc(t)}">
<button>Continue</button></form>""")


async def auth_post(request):
    app = request.app[APP_KEY]
    if is_local(request):
        raise web.HTTPNotFound()
    ip = client_ip(request)
    if not app.db.hit(f"auth-ip:{ip}", 3600, 20):
        return page("Slow down", "<p>Too many attempts.</p>", 429)
    t = (await form(request)).get("t", "")
    now = time.time()
    with_lock = app.db.x("UPDATE magic_links SET used=? WHERE token_hash=? AND used IS NULL AND expires>?",
                         (now, h(t), now))
    if with_lock != 1:
        app.db.audit("admin_link_bad", ip)
        return page("Link not valid", "<p>That link is used up or expired. <a href='/login'>Get a new one</a>.</p>", 400)
    sid, _ = app.sessions.create("totp", PENDING_TTL, ip)
    app.db.audit("admin_link_ok", ip)
    resp = web.HTTPSeeOther("/2fa")
    set_cookie(request, resp, sid, PENDING_TTL)
    return resp


async def twofa_get(request):
    if is_local(request):
        raise web.HTTPNotFound()
    sess = request.app[APP_KEY].sessions.get(request)
    if not sess or sess["stage"] != "totp":
        raise web.HTTPSeeOther("/login")
    return page("Two-factor code", f"""<form method="post" action="/2fa"><input type="hidden" name="csrf" value="{esc(sess['csrf'])}">
<label>6-digit code from your authenticator app<input name="code" inputmode="numeric" autocomplete="one-time-code"
pattern="[0-9 ]*" required autofocus></label><button>Sign in</button></form>""")


async def twofa_post(request):
    app = request.app[APP_KEY]
    if is_local(request):
        raise web.HTTPNotFound()
    ip = client_ip(request)
    sess = app.sessions.get(request)
    data = await form(request)
    if not sess or sess["stage"] != "totp" or not check_csrf(sess, data):
        raise web.HTTPSeeOther("/login")
    if not app.env.totp_secret:
        return page("Not set up", "<p>TOTP isn't configured on the server.</p>", 500)
    last = int(app.db.get_kv("totp_last_counter", "0"))
    matched = totp.verify(app.env.totp_secret, data.get("code", ""), last)
    if matched is None:
        fails = sess["totp_failures"] + 1
        app.db.x("UPDATE sessions SET totp_failures=? WHERE sid_hash=?", (fails, sess["sid_hash"]))
        app.db.audit("admin_totp_bad", ip, failures=fails)
        if fails >= TOTP_TRIES or not app.db.hit(f"totp-ip:{ip}", 900, 10):
            app.sessions.drop(sess["sid_hash"])
            return page("Locked out", "<p>Too many wrong codes. <a href='/login'>Start again</a>.</p>", 429)
        return page("Wrong code", "<p class='bad'>That code didn't match.</p><p><a href='/2fa'>Try again</a></p>", 401)
    app.db.set_kv("totp_last_counter", str(matched))
    app.sessions.drop(sess["sid_hash"])          # new session id after login (no fixation)
    sid, _ = app.sessions.create("full", SESSION_TTL, ip)
    app.db.audit("admin_login", ip)
    resp = web.HTTPSeeOther("/")
    set_cookie(request, resp, sid, SESSION_TTL)
    return resp


def full_session(request):
    sess = request.app[APP_KEY].sessions.get(request)
    if not sess or sess["stage"] != "full":
        raise web.HTTPSeeOther("/login")
    return sess


def _sel(name: str, options, current: str) -> str:
    opts = "".join(f"<option{' selected' if o == current else ''}>{esc(o)}</option>" for o in options)
    return f"<select name='{name}'>{opts}</select>"


async def dashboard(request):
    sess = full_session(request)
    app = request.app[APP_KEY]
    cfg = app.config.get()
    msg = esc(request.query.get("msg", ""))
    audit = "".join(f"<tr><td>{time.strftime('%m-%d %H:%M', time.localtime(r['ts']))}</td><td>{esc(r['kind'])}</td>"
                    f"<td>{esc(r['actor'])}</td><td>{esc(r['data'][:200])}</td></tr>" for r in app.db.recent_audit(40))
    c = esc(sess["csrf"])
    lines = lambda xs: esc("\n".join(xs))  # noqa: E731
    state = "<b class='bad'>PAUSED</b>" if cfg.paused else "<b class='ok'>running</b>"
    return page("foxbot admin", f"""<p>{msg}</p>
<p>Status: {state}</p>
<pre>{esc(app.court.status_lines())}</pre>
<form method="post" action="/pause"><input type="hidden" name="csrf" value="{c}">
<button name="paused" value="{'0' if cfg.paused else '1'}">{'Resume' if cfg.paused else 'Kill switch: the chat stops answering and the queen stops at her next step'}</button></form>
<form method="post" action="/settings" id="settings"><input type="hidden" name="csrf" value="{c}">
<input type="hidden" name="page" value="{PAGE_EPOCH}">
<fieldset><legend>Chat</legend>
<p>Everyone who tags the bot in a channel talks with this first. It answers by itself and hands work to the queen, who gets a
thread on the message. It remembers people in the knowledge base below. Now: {esc(app.chat.status())}</p><div class="row">
<label>On{_sel('chat', ('on', 'off'), 'on' if cfg.chat else 'off')}</label>
<label>Chat model{_sel('chat_model', tuple(CHAT_PRICES), cfg.chat_model)}</label>
<label>The queen's model{_sel('work_model', tuple(CHAT_PRICES), cfg.work_model)}</label>
<label>Who may talk to it{_sel('chat_everyone', CHAT_WHO, CHAT_WHO[cfg.chat_everyone])}</label>
<label>How many of the channel's last messages it reads when tagged (0: only what was said to it)<input name="chat_history" inputmode="numeric" value="{cfg.chat_history}"></label>
<label>Dollars a day at most, for the whole server<input name="chat_daily_usd" inputmode="decimal" value="{cfg.chat_daily_usd:g}"></label>
<label>Dollars a day at most for general work, the queen's (empty: no limit)<input name="work_daily_usd" inputmode="decimal" placeholder="no limit" value="{f'{cfg.work_daily_usd:g}' if cfg.work_daily_usd else ''}"></label>
<label>Faces: recognising people in photos, for people who did /face learn or whom you added with /face add, and /mog (on this machine, no AI service){_sel('faces', ('on', 'off'), 'on' if cfg.faces else 'off')}</label>
<label>Knowledge base repo<input name="knowledge_repo" value="{esc(cfg.knowledge_repo)}"></label>
<label>Everybody in this server is an adult (off: anybody whose age isn't certain counts as under 18 for what it saves){_sel('adults_only', ('off', 'on'), 'on' if cfg.adults_only else 'off')}</label>
<label>Time zone (like Europe/Lisbon)<input name="timezone" value="{esc(cfg.timezone)}"></label>
</div></fieldset>
<fieldset><legend>Who can use it</legend>
<p>The people listed here can talk to the bot (and, with the setting above, everybody in its channels). Owner ids can use the owner
commands (/foxbot, /face add).</p><div class="row">
<label>Server (guild) id<input name="guild_id" value="{esc(cfg.guild_id)}"></label>
<label>Where it answers{_sel('all_channels', CHAT_WHERE, CHAT_WHERE[cfg.all_channels])}</label>
<label>Channel ids (one per line)<textarea name="channel_ids" rows="2">{lines(cfg.channel_ids)}</textarea></label>
<label>Channels where every message is for the bot, no tag needed (ids, one per line)<textarea name="open_channel_ids" rows="2">{lines(cfg.open_channel_ids)}</textarea></label>
<label>Owner Discord ids<textarea name="owner_ids" rows="2">{lines(cfg.owner_ids)}</textarea></label>
<label>Allowed user ids<textarea name="allow_ids" rows="4">{lines(cfg.allow_ids)}</textarea></label>
<label>Allowed usernames (weaker than ids)<textarea name="allow_usernames" rows="4">{lines(cfg.allow_usernames)}</textarea></label>
</div></fieldset>
<button>Save settings</button></form>
<fieldset><legend>Personality / voice (tone only)</legend>
<textarea name="personality" rows="5" form="settings" placeholder="{esc(DEFAULT_PERSONALITY)}">{esc(cfg.personality)}</textarea>
<p>How the bot talks in Discord. Empty = the built-in voice (shown greyed). It never changes facts or the hard
rules. Saved with the settings above.</p></fieldset>
<h2>Audit log</h2><table>{audit}</table>
<form method="post" action="/logout"><input type="hidden" name="csrf" value="{c}"><button>Sign out</button></form>""")


CHAT_WHERE = ("only the channels below", "every channel it can see")
CHAT_WHO = ("the people on the list", "everybody in the channels")


def _ids(text: str) -> list[str]:
    return [x.strip() for x in text.replace(",", "\n").splitlines() if x.strip()]


async def settings_post(request):
    sess = full_session(request)
    app = request.app[APP_KEY]
    data = await form(request)
    if not check_csrf(sess, data):
        return page("Bad request", "<p>Stale form; reload the page.</p>", 403)
    if not hmac.compare_digest(data.get("page", ""), PAGE_EPOCH):
        return page("Reload the page", "<p>The bot was updated or restarted after this page was opened, so nothing "
                                       "was saved. <a href='/'>Reload</a> and save again.</p>", 409)
    cfg: LiveConfig = app.config.get()
    try:
        if "all_channels" in data:
            cfg.all_channels = data["all_channels"] == CHAT_WHERE[True]
        if "open_channel_ids" in data:
            cfg.open_channel_ids = _ids(data["open_channel_ids"])
        if "chat" in data:
            cfg.chat, cfg.chat_model = data["chat"] == "on", data["chat_model"]
            cfg.chat_everyone = data["chat_everyone"] == CHAT_WHO[True]
            cfg.chat_history, cfg.chat_daily_usd = int(data["chat_history"].strip() or 0), float(data["chat_daily_usd"].strip() or 0)
            cfg.knowledge_repo = data["knowledge_repo"].strip()
            cfg.timezone = data.get("timezone", "").strip() or "UTC"
            if "adults_only" in data:
                cfg.adults_only = data["adults_only"] == "on"
            if "work_model" in data:
                cfg.work_model = data["work_model"]
            if "faces" in data:
                cfg.faces = data["faces"] == "on"
            if "work_daily_usd" in data:
                cfg.work_daily_usd = float(data["work_daily_usd"].strip() or 0)
        cfg.guild_id = data.get("guild_id", "").strip()
        cfg.channel_ids, cfg.owner_ids, cfg.allow_ids = (_ids(data.get(k, "")) for k in ("channel_ids", "owner_ids", "allow_ids"))
        cfg.allow_usernames = [u.lower().lstrip("@") for u in _ids(data.get("allow_usernames", ""))]
        if "personality" in data:
            cfg.personality = data["personality"].strip()
    except (KeyError, ValueError):
        return page("Bad request", "<p>Missing or malformed field.</p>", 400)
    before = app.config.get().to_json()
    errs = app.config.update(cfg)
    if errs:
        return page("Not saved", "<ul>" + "".join(f"<li class='bad'>{esc(e)}</li>" for e in errs) + "</ul><a href='/'>Back</a>", 400)
    after = cfg.to_json()
    app.db.audit("settings", f"admin:{client_ip(request)}",
                 changed={k: [before.get(k), after[k]] for k in after if before.get(k) != after[k]})
    raise web.HTTPSeeOther("/?msg=Saved")


async def pause_post(request):
    sess = full_session(request)
    app = request.app[APP_KEY]
    data = await form(request)
    if not check_csrf(sess, data):
        return page("Bad request", "<p>Stale form; reload the page.</p>", 403)
    paused = data.get("paused") == "1"
    await app.hub.set_paused(paused, f"admin:{client_ip(request)}")
    raise web.HTTPSeeOther("/?msg=" + ("Paused" if paused else "Running again"))


async def logout_post(request):
    app = request.app[APP_KEY]
    sess = app.sessions.get(request)
    if sess and check_csrf(sess, await form(request)):
        app.sessions.drop(sess["sid_hash"])
    resp = web.HTTPSeeOther("/login")
    resp.del_cookie(cookie_name(request), path="/")
    return resp


def make_web_app(app) -> web.Application:
    app.sessions = Sessions(app.db)
    w = web.Application(middlewares=[security], client_max_size=64 * 1024)
    w[APP_KEY] = app
    w.add_routes([web.get("/", dashboard), web.get("/login", login_get), web.post("/login", login_post),
                  web.get("/auth", auth_get), web.post("/auth", auth_post), web.get("/2fa", twofa_get),
                  web.post("/2fa", twofa_post), web.get("/open", open_get),
                  web.post("/settings", settings_post), web.post("/pause", pause_post),
                  web.post("/logout", logout_post)])
    return w


async def start_admin(app) -> web.AppRunner:
    runner = web.AppRunner(make_web_app(app), access_log=None)
    await runner.setup()
    await web.TCPSite(runner, app.env.admin_bind, app.env.admin_port).start()
    log.info("admin page on %s:%s (%s sign-in)", app.env.admin_bind, app.env.admin_port, app.env.admin_auth)
    return runner
