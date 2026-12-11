"""python -m foxbot doctor: check a bot install without printing any secret.

Checks the env file, that the tokens are present, the privacy filter (fails closed), drawing clips, face recognition, the
admin page's bind address, the Discord token (GET /users/@me), the API key (one free call that lists models), the GitHub
token's reach on the knowledge base (read, private, and push rights via the smart-HTTP receive-pack check, which changes
nothing), and the service.
"""
from __future__ import annotations

import asyncio
import base64
import json
import os
import shutil
import stat
import subprocess
import sys
import urllib.error
import urllib.request
from pathlib import Path

from .privacy import Privacy, PrivacyNotConfigured
from .settings import IS_MAC, LOOPBACK, ConfigStore, Env, RepoConfig

UA = {"User-Agent": "fox-bot-doctor"}


class Report:
    def __init__(self):
        self.fails = 0
        self.warns = 0

    def ok(self, what: str, detail: str = "") -> None:
        print(f"  OK    {what}" + (f": {detail}" if detail else ""))

    def warn(self, what: str, detail: str = "") -> None:
        self.warns += 1
        print(f"  WARN  {what}" + (f": {detail}" if detail else ""))

    def fail(self, what: str, detail: str = "") -> None:
        self.fails += 1
        print(f"  FAIL  {what}" + (f": {detail}" if detail else ""))

    def section(self, name: str) -> None:
        print(f"\n{name}")


def _http(url: str, headers: dict, timeout: int = 15) -> tuple[int, dict, bytes]:
    req = urllib.request.Request(url, headers={**UA, **headers})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return r.status, dict(r.headers), r.read()
    except urllib.error.HTTPError as e:
        return e.code, dict(e.headers), e.read()
    except (urllib.error.URLError, OSError) as e:
        return 0, {}, str(getattr(e, "reason", e)).encode()


def check_env_file(r: Report, env: Env) -> None:
    r.section("Env file")
    if not env.env_file:
        if IS_MAC:
            r.fail("env file", "none loaded: create ~/.config/foxbot/foxbot.env (README.md, step 3)")
        else:
            r.fail("env file", "none loaded: set FOXBOT_ENV_FILE=/etc/foxbot/foxbot.env (foxbotctl and the "
                               "systemd unit do)")
        return
    p = Path(env.env_file)
    st = p.stat()
    mode = stat.S_IMODE(st.st_mode)
    if st.st_uid == 0:
        r.ok("env file", f"{p} (root-owned, mode {mode:o})")
    elif mode & 0o077:
        r.fail("env file", f"{p} is mode {mode:o}; run: chmod 600 '{p}'")
    elif st.st_uid != os.getuid():
        r.fail("env file", f"{p} belongs to another user")
    else:
        r.ok("env file", f"{p} (mode {mode:o})")
    d = p.parent
    if stat.S_IMODE(d.stat().st_mode) & 0o077 and d.stat().st_uid != 0:
        r.warn("env folder", f"{d} is readable by others; run: chmod 700 '{d}'")


def check_secrets(r: Report, env: Env) -> None:
    r.section("Secrets (values never printed)")
    for name, val, need in (("FOXBOT_DISCORD_TOKEN", env.discord_token, True),
                            ("FOXBOT_GITHUB_TOKEN", env.github_token, True),
                            ("FOXBOT_SESSION_SECRET", env.session_secret, True)):
        if val:
            r.ok(name, f"set ({len(val)} characters)")
        else:
            (r.fail if need else r.warn)(name, "missing")
    if env.admin_auth == "local":
        r.ok("admin sign-in", "local mode: no code; `foxbotctl admin` makes a one-time link, loopback only"
                              + ("" if IS_MAC else " (from elsewhere: through an SSH tunnel)"))
    elif env.totp_secret:
        r.ok("FOXBOT_TOTP_SECRET", f"set ({len(env.totp_secret)} characters)")
    else:
        r.fail("FOXBOT_TOTP_SECRET", "missing (python -m foxbot totp-setup)")
    if len(env.session_secret) and len(env.session_secret) < 32:
        r.fail("FOXBOT_SESSION_SECRET", "shorter than 32 characters")
    (r.ok("ANTHROPIC_API_KEY", "saved") if env.anthropic_api_key else r.fail("ANTHROPIC_API_KEY", "missing: the chat and the queen can't answer without it"))
    if env.admin_auth == "email":
        for name, val in (("FOXBOT_ADMIN_EMAIL", env.admin_email), ("FOXBOT_SMTP_PASSWORD", env.smtp_password)):
            (r.ok(name, "set") if val else r.fail(name, "missing (needed for email sign-in)"))


def check_privacy(r: Report, env: Env) -> None:
    r.section("Privacy filter")
    try:
        p = Privacy.from_file(env.privacy_regex_file, env.secret_values)
    except PrivacyNotConfigured as e:
        r.fail("privacy filter", f"{e}; the bot refuses to start without it")
        return
    (r.ok if p.knows_people else r.warn)("privacy filter", p.describe())
    if IS_MAC and str(Path.home() / "Documents") in str(Path(env.privacy_regex_file).resolve()):
        r.warn("privacy file", "it is under ~/Documents, which macOS may block for a launchd job; copy it to "
                               "~/.config/foxbot/forbidden.regex")


def check_render(r: Report) -> None:
    r.section("Clips")
    p = subprocess.run([sys.executable, "-m", "foxbot.render", "--check"], capture_output=True, text=True, timeout=60,
                       cwd=str(Path(__file__).resolve().parent.parent), env={"PATH": "/usr/bin:/bin"})
    said = (p.stdout or p.stderr).strip().splitlines()[-1:] or ["no answer"]
    (r.ok if p.returncode == 0 else r.warn)("drawing messages", said[0] if p.returncode == 0 else
                                            f"{said[0]}; clips keep only the words until: apt install fonts-noto-core fonts-noto-mono fonts-noto-color-emoji fonts-noto-cjk")


def check_faces(r: Report, env: Env) -> None:
    r.section("Faces")
    try:
        from . import faces
        out = asyncio.run(faces.Faces(env.state_dir)._run(b"", "--check")).decode().strip()
    except Exception as e:
        out = str(e)[:200] or type(e).__name__
    (r.ok if out == "ok" else r.warn)("recognising faces", out if out == "ok" else f"{out}; photos are saved without names until then (README.md, faces)")


def check_admin(r: Report, env: Env) -> None:
    r.section("Admin page")
    for e in env.problems():
        r.fail("settings", e)
    if env.admin_bind in LOOPBACK:
        r.ok("bind", f"{env.admin_bind}:{env.admin_port} (this computer only), {env.admin_auth} sign-in")
    else:
        r.ok("bind", f"{env.admin_bind}:{env.admin_port}, {env.admin_auth} sign-in, behind {env.admin_url or '?'}")
    if shutil.which("lsof"):
        out = subprocess.run(["lsof", "-nP", f"-iTCP:{env.admin_port}", "-sTCP:LISTEN"], capture_output=True, text=True)
        lines = [ln for ln in out.stdout.splitlines()[1:] if ln.strip()]
        if not lines:
            r.ok("listening", "nothing on that port right now (bot not running?)")
        elif all(("127.0.0.1:" in ln or "[::1]:" in ln or "localhost:" in ln) for ln in lines):
            r.ok("listening", "loopback only")
        elif env.admin_bind in LOOPBACK:
            r.fail("listening", "something listens on that port beyond loopback:\n        " + "\n        ".join(lines))


def check_discord(r: Report, env: Env) -> None:
    r.section("Discord")
    if not env.discord_token:
        r.fail("token", "missing")
        return
    code, _, body = _http("https://discord.com/api/v10/users/@me", {"Authorization": f"Bot {env.discord_token}"})
    if code != 200:
        r.fail("token", f"Discord said {code or body.decode(errors='replace')[:80]}")
        return
    me = json.loads(body)
    r.ok("token", f"valid: bot {me.get('username')} ({me.get('id')})")
    code, _, body = _http("https://discord.com/api/v10/applications/@me", {"Authorization": f"Bot {env.discord_token}"})
    if code == 200:
        flags = json.loads(body).get("flags", 0)
        if flags & ((1 << 18) | (1 << 19)):
            r.ok("Message Content intent", "on (untagged follow-ups in the bot's threads need it)")
        else:
            r.fail("Message Content intent", "off: turn it on in the Developer Portal (Bot page); without it the "
                                             "bot can't read untagged follow-ups in its own threads")


def check_github(r: Report, env: Env, store: ConfigStore) -> None:
    r.section("GitHub token")
    if not env.github_token:
        r.fail("token", "missing")
        return
    auth = {"Authorization": f"Bearer {env.github_token}", "Accept": "application/vnd.github+json"}
    code, headers, body = _http("https://api.github.com/user", auth)
    if code != 200:
        r.fail("token", f"GitHub said {code or body.decode(errors='replace')[:80]}")
        return
    scopes = {k.lower(): v for k, v in headers.items()}.get("x-oauth-scopes")
    if scopes is not None:
        r.warn("token type", f"classic token (scopes: {scopes or 'none'}); a fine-grained token limited to the "
                             "knowledge base is safer")
    else:
        r.ok("token type", "fine-grained")
    basic = base64.b64encode(f"x-access-token:{env.github_token}".encode()).decode()
    cfg = store.get()
    memory = RepoConfig("friends", cfg.knowledge_repo) if cfg.knowledge_repo else None
    if memory is None:
        r.warn("knowledge base", "none set: the chat remembers nothing until it is (admin page, README.md step 2)")
    for rc in [memory] if memory else []:
        code, _, body = _http(f"https://api.github.com/repos/{rc.slug}", auth)
        if code != 200:
            # without its memory the chat still works, and so does everything else
            (r.warn if rc is memory else r.fail)(rc.slug, f"can't read it ({code})" + ("; the chat remembers nothing until the "
                                                 "token is allowed to read and write it" if rc is memory else ""))
            continue
        if rc is memory and b'"private":true' not in body.replace(b'": ', b'":'):
            r.fail(rc.slug, "the knowledge base is PUBLIC; make it private on GitHub")
        push, _, _ = _http(f"https://github.com/{rc.slug}.git/info/refs?service=git-receive-pack",
                           {"Authorization": f"Basic {basic}"})
        rules, _, body = _http(f"https://api.github.com/repos/{rc.slug}/rules/branches/{rc.base}", auth)
        try:       # a rule that wants pull requests or reviews would refuse the bot's fast-forward pushes
            kinds = sorted({x.get("type") for x in json.loads(body)} & {"pull_request", "required_status_checks", "update"}) if rules == 200 else []
        except (ValueError, AttributeError, TypeError):
            kinds = []
        (r.ok if push == 200 and not kinds else r.fail)(
            rc.slug, f"read ok, push {'allowed' if push == 200 else f'NOT allowed ({push})'}"
                     + (f"; but {rc.base} has rules that refuse a direct push: {', '.join(kinds)}" if kinds else f", straight to {rc.base}"))


def check_api(r: Report, env: Env) -> None:
    r.section("Claude API")
    if not env.anthropic_api_key:
        r.fail("API key", "missing")
        return
    code, _, body = _http("https://api.anthropic.com/v1/models?limit=1", {"x-api-key": env.anthropic_api_key, "anthropic-version": "2023-06-01"})
    (r.ok("API key", "works") if code == 200 else r.fail("API key", f"Anthropic said {code or body.decode(errors='replace')[:80]}"))


def check_services(r: Report, env: Env) -> None:
    r.section("Service")
    if env.service_manager == "launchd":
        out = subprocess.run(["launchctl", "print", f"gui/{os.getuid()}/local.foxbot.bot"], capture_output=True, text=True)
        (r.ok("local.foxbot.bot", "loaded") if out.returncode == 0 else r.warn("local.foxbot.bot", "not loaded (deploy/macos/install.sh)"))
    elif env.service_manager == "systemd":
        out = subprocess.run(["systemctl", "is-active", "foxbot.service"], capture_output=True, text=True)
        (r.ok if out.stdout.strip() == "active" else r.warn)("foxbot.service", out.stdout.strip() or "unknown")


def run(argv: list[str]) -> int:
    env = Env.from_environ(require_secrets=False)
    r = Report()
    print(f"foxbot doctor ({'macOS' if IS_MAC else sys.platform}), state dir {env.state_dir}")
    check_env_file(r, env)
    check_secrets(r, env)
    check_privacy(r, env)
    check_render(r)
    check_faces(r, env)
    check_admin(r, env)
    store = ConfigStore(env.state_dir / "state" / "config.json")
    check_discord(r, env)
    check_api(r, env)
    check_github(r, env, store)
    check_services(r, env)
    print(f"\n{r.fails} failure(s), {r.warns} warning(s)")
    return 1 if r.fails else 0
