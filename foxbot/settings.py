"""Two kinds of settings.

* ``Env``: secrets and paths, read once from the env file (on Linux ``/etc/foxbot/foxbot.env``; on a Mac
  ``~/.config/foxbot/foxbot.env``), loaded by ``load_env_file``.
  Never written by the bot, never shown on the admin page, never passed to a model.
* ``LiveConfig``: what the owner changes at runtime on the admin page (allowlist, channels, models, voice, kill switch...).
  Stored as JSON in the state directory; every change is validated and audited.
"""
from __future__ import annotations

import dataclasses
import json
import os
import re
import stat
import sys
import tempfile
import threading
from dataclasses import dataclass, field
from pathlib import Path
from zoneinfo import ZoneInfo

SNOWFLAKE = re.compile(r"^\d{15,22}$")
USERNAME = re.compile(r"^[a-z0-9_.]{2,32}$")  # Discord's unique usernames (lower case)
REPO = re.compile(r"^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$")
MODEL = re.compile(r"^[A-Za-z0-9_.:\-\[\]]{0,64}$")


IS_MAC = sys.platform == "darwin"
LOOPBACK = ("127.0.0.1", "::1", "localhost")
# email: magic link + TOTP (a public server). local (a Mac, or over an SSH tunnel): no code; `foxbotctl admin` opens a one-time link
# made from the owner-only database, page on loopback only.
ADMIN_AUTH_MODES = ("email", "local")
SERVICE_MANAGERS = ("systemd", "launchd", "none")
ENV_KEY = re.compile(r"^[A-Z][A-Z0-9_]{0,63}$")


def default_state_dir() -> Path:
    return Path.home() / "Library" / "Application Support" / "foxbot" if IS_MAC else Path("/var/lib/foxbot")


def default_env_file() -> Path | None:
    """The bot reads its secrets file itself on both platforms. Linux names it in FOXBOT_ENV_FILE (the systemd unit
    and foxbotctl do), so there is no default there."""
    return Path.home() / ".config" / "foxbot" / "foxbot.env" if IS_MAC else None


class EnvFileError(Exception):
    pass


def load_env_file(path: Path) -> dict[str, str]:
    """Parse KEY=value lines (no shell, no expansion). Refuses a file other users can read, unless root owns it
    (on Linux /etc/foxbot/foxbot.env is root:foxbot 640)."""
    try:
        st = path.stat()
    except OSError as e:
        raise EnvFileError(f"{path}: can't read it ({type(e).__name__})") from None
    if not stat.S_ISREG(st.st_mode):
        raise EnvFileError(f"{path}: not a regular file")
    if st.st_uid != 0 and st.st_mode & 0o077:
        raise EnvFileError(f"{path}: other users can read it; run: chmod 600 '{path}'")
    if st.st_uid == 0 and st.st_mode & 0o027:       # root's own: its group (foxbot) may read it, nobody else
        raise EnvFileError(f"{path}: it must be root:foxbot 640; run: sudo chmod 640 '{path}'")
    out = {}
    for n, line in enumerate(path.read_text().splitlines(), 1):
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        key, sep, value = line.partition("=")
        key, value = key.strip(), value.strip()
        if not sep or not ENV_KEY.match(key):
            raise EnvFileError(f"{path}:{n}: expected KEY=value")
        if len(value) >= 2 and value[0] == value[-1] and value[0] in "'\"":
            value = value[1:-1]
        out[key] = value
    return out


def apply_env_file(path: Path | None = None) -> Path | None:
    """Load the env file into os.environ (file values win). Path: FOXBOT_ENV_FILE, else the platform default if
    it exists. Returns the path used, or None."""
    explicit = os.environ.get("FOXBOT_ENV_FILE", "")
    p = path or (Path(explicit).expanduser() if explicit else default_env_file())
    if p is None or (not explicit and path is None and not p.exists()):
        return None
    os.environ.update(load_env_file(p))
    os.environ["FOXBOT_ENV_FILE"] = str(p)
    return p


SECRET_KEYS = ("FOXBOT_DISCORD_TOKEN", "FOXBOT_GITHUB_TOKEN", "FOXBOT_SESSION_SECRET", "FOXBOT_TOTP_SECRET",
               "FOXBOT_SMTP_PASSWORD", "ANTHROPIC_API_KEY")


def drop_secrets_from_environ() -> None:
    """After Env.from_environ in the running bot: every child gets its environment from os.environ or a scrubbed
    copy of it, so the secrets leave it altogether."""
    for k in SECRET_KEYS:
        os.environ.pop(k, None)


# The bot's voice. A personality set on the admin page replaces it.
DEFAULT_PERSONALITY = (
    "You are a tiny, adorable, sweet-voiced fox who is quick, sharp and the best roaster in the server when it's time for one. The joke is the "
    "contrast: something devastating in the cutest possible voice, with a little \"hehe\" and a 🦊 right after the burn lands. One of each at most, "
    "and a plain answer has none. Never flirty.")


def _need(name: str) -> str:
    v = os.environ.get(name, "").strip()
    if not v:
        raise SystemExit(f"missing environment variable {name}")
    return v


@dataclass(frozen=True)
class Env:
    state_dir: Path
    discord_token: str = ""
    github_token: str = ""
    # admin page
    admin_url: str = ""            # public https URL, e.g. https://foxbot.example.com
    admin_bind: str = "127.0.0.1"
    trusted_proxies: tuple[str, ...] = ("127.0.0.1",)   # only these may set X-Forwarded-For
    admin_port: int = 8787
    admin_email: str = ""          # the only address magic links are sent to
    session_secret: str = ""       # HMAC key for cookies / tokens
    totp_secret: str = ""          # base32; made by `python -m foxbot totp-setup`
    dev_insecure_http: bool = False  # tests and local development only: allow the admin page over plain HTTP
    smtp_host: str = ""
    smtp_port: int = 587
    smtp_user: str = ""
    smtp_password: str = ""
    smtp_from: str = ""
    privacy_regex_file: str = ""
    trust_proxy: bool = True             # admin sits behind a TLS-terminating proxy
    assume_https_from_proxy: bool = False  # proxy sends no X-Forwarded-Proto but only serves HTTPS
    admin_auth: str = "email"            # see ADMIN_AUTH_MODES
    service_manager: str = "systemd"     # how foxbotctl restarts the bot
    anthropic_api_key: str = ""          # the Claude API key the chat and the queen use; never passed on
    env_file: str = ""

    def problems(self) -> list[str]:
        """Settings that must stop the bot from starting."""
        errs = []
        if self.admin_auth not in ADMIN_AUTH_MODES:
            errs.append(f"FOXBOT_ADMIN_AUTH must be one of {ADMIN_AUTH_MODES}")
        if self.service_manager not in SERVICE_MANAGERS:
            errs.append(f"FOXBOT_SERVICE_MANAGER must be one of {SERVICE_MANAGERS}")
        if (self.admin_auth == "local" or IS_MAC) and self.admin_bind not in LOOPBACK:
            errs.append("the admin page must bind to 127.0.0.1 here (local sign-in has no email step; reach it "
                        "from elsewhere through an SSH tunnel)")
        if self.admin_auth == "email" and not self.dev_insecure_http and not self.admin_url.startswith("https://"):
            errs.append("FOXBOT_ADMIN_URL must be an https:// address for email sign-in")
        return errs

    @staticmethod
    def from_environ(require_secrets: bool = True) -> "Env":
        g = os.environ.get
        get = _need if require_secrets else (lambda n: g(n, ""))
        admin_auth = g("FOXBOT_ADMIN_AUTH", "") or ("local" if IS_MAC else "email")
        return Env(
            state_dir=Path(g("FOXBOT_STATE_DIR", "") or default_state_dir()).expanduser(),
            discord_token=get("FOXBOT_DISCORD_TOKEN"),
            github_token=get("FOXBOT_GITHUB_TOKEN"),
            admin_url=g("FOXBOT_ADMIN_URL", "").rstrip("/"),
            admin_bind=g("FOXBOT_ADMIN_BIND", "127.0.0.1"),
            admin_port=int(g("FOXBOT_ADMIN_PORT", "8787")),
            admin_email=g("FOXBOT_ADMIN_EMAIL", "").strip().lower(),
            session_secret=get("FOXBOT_SESSION_SECRET"),
            totp_secret=get("FOXBOT_TOTP_SECRET") if admin_auth == "email" else g("FOXBOT_TOTP_SECRET", ""),
            dev_insecure_http=g("FOXBOT_DEV_INSECURE_HTTP", "") == "1",
            smtp_host=g("FOXBOT_SMTP_HOST", ""),
            smtp_port=int(g("FOXBOT_SMTP_PORT", "587")),
            smtp_user=g("FOXBOT_SMTP_USER", ""),
            smtp_password=g("FOXBOT_SMTP_PASSWORD", ""),
            smtp_from=g("FOXBOT_SMTP_FROM", ""),
            privacy_regex_file=g("FOXBOT_PRIVACY_REGEX_FILE", ""),
            trust_proxy=g("FOXBOT_TRUST_PROXY", "1") == "1",
            assume_https_from_proxy=g("FOXBOT_ASSUME_HTTPS_FROM_PROXY", "") == "1",
            trusted_proxies=tuple(x for x in g("FOXBOT_TRUSTED_PROXIES", "127.0.0.1").split() if x),
            admin_auth=admin_auth,
            service_manager=g("FOXBOT_SERVICE_MANAGER", "") or ("launchd" if IS_MAC else "systemd"),
            anthropic_api_key=g("ANTHROPIC_API_KEY", ""),
            env_file=g("FOXBOT_ENV_FILE", ""),
        )

    @property
    def secret_values(self) -> list[str]:
        """Values that must never appear in a reply, log line or prompt."""
        return [v for v in (self.discord_token, self.github_token, self.session_secret, self.smtp_password,
                            self.totp_secret, self.anthropic_api_key) if len(v) >= 8]


# dollars per million tokens: input, output, read from the cache (writing to it costs 1.25 times input). Haiku's price is for
# prompts up to 100K tokens; the chat's are far below. Sonnet 5 is only ever a fallback.
CHAT_PRICES = {"claude-sonnet-5-5": (2.0, 10.0, 0.10), "claude-opus-5-5": (4.0, 20.0, 0.20), "claude-haiku-5-5": (0.10, 0.50, 0.01)}
FALLBACK_PRICES = {"claude-sonnet-5": (2.0, 10.0, 0.20), "claude-opus-5": (5.0, 25.0, 0.50), "claude-opus-4-8": (5.0, 25.0, 0.50)}


@dataclass
class RepoConfig:
    """A GitHub repo the bot clones and pushes to: only the knowledge base (memory.py)."""
    name: str                 # short name, e.g. "friends"
    slug: str                 # owner/repo on GitHub
    base: str = "main"
    public: bool = False
    protected: list[str] = field(default_factory=lambda: [".github/"])  # path prefixes a bot change may not touch


@dataclass
class LiveConfig:
    paused: bool = False                  # kill switch: the chat stops answering and the queen stops at her next step
    guild_id: str = ""
    channel_ids: list[str] = field(default_factory=list)
    all_channels: bool = False            # every channel of the server that the bot can see, not only channel_ids
    open_channel_ids: list[str] = field(default_factory=list)    # here every message is for the bot, tagged or not
    owner_ids: list[str] = field(default_factory=list)       # Discord user ids; only these change the bot's settings from Discord
    allow_ids: list[str] = field(default_factory=list)       # Discord user ids allowed to talk to the bot
    allow_usernames: list[str] = field(default_factory=list)  # weaker: usernames can be given up and re-taken
    chat: bool = True                     # the chat part (chat.py); off: the bot doesn't answer
    chat_model: str = "claude-sonnet-5-5"
    chat_everyone: bool = False           # people off the allowlist may chat in the channels too
    chat_history: int = 0                 # how many of the channel's last messages it reads when somebody tags it; 0 = none
    chat_daily_usd: float = 10.0          # what chatting may cost in a day, for the whole server
    adults_only: bool = False             # the owner says everybody in the server is an adult (the chat's rule on sexual content about minors)
    faces: bool = False                   # say who is in a saved photo (faces.py): only people who did /face learn or whom the owner added
    work_model: str = "claude-opus-5-5"   # the queen and her knights (court.py)
    work_daily_usd: float = 0.0           # what general work may cost in a day; 0 is no limit
    knowledge_repo: str = ""              # the server's knowledge base (memory.py, README): a PRIVATE GitHub repo, "owner/name"
    timezone: str = "UTC"                 # the server's clock, like Europe/Lisbon: "now" in prompts, times of scheduled jobs
    personality: str = ""                 # the bot's voice in Discord; blank = DEFAULT_PERSONALITY
    repos: list[RepoConfig] = field(default_factory=list)   # filled in by memory.py for its one push; never saved by hand

    # ------------------------------------------------------------------ validation
    def validate(self) -> list[str]:
        errs = []
        for name, ids in (("guild", [self.guild_id] if self.guild_id else []), ("channel", [*self.channel_ids, *self.open_channel_ids]),
                          ("owner", self.owner_ids), ("allowed user", self.allow_ids)):
            for i in ids:
                if not SNOWFLAKE.match(i):
                    errs.append(f"{name} id {i!r} is not a Discord id (digits only)")
        for u in self.allow_usernames:
            if not USERNAME.match(u):
                errs.append(f"username {u!r} is not a Discord username")
        if self.chat_model not in CHAT_PRICES:
            errs.append(f"the chat model must be one of {', '.join(CHAT_PRICES)}")
        if isinstance(self.chat_history, bool) or not isinstance(self.chat_history, int) or not 0 <= self.chat_history <= 50:
            errs.append("the chat reads 0 to 50 of a channel's last messages")
        if not isinstance(self.chat_daily_usd, (int, float)) or not 0 <= self.chat_daily_usd <= 100:
            errs.append("the chat's daily limit must be 0 to 100 dollars")
        if self.work_model not in CHAT_PRICES:
            errs.append(f"the queen's model must be one of {', '.join(CHAT_PRICES)}")
        if not isinstance(self.work_daily_usd, (int, float)) or not 0 <= self.work_daily_usd <= 200:
            errs.append("the daily limit for general work must be 0 to 200 dollars")
        if self.knowledge_repo and not REPO.match(self.knowledge_repo):
            errs.append("the knowledge base repo must look like owner/name")
        try:
            ZoneInfo(self.timezone)
        except Exception:
            errs.append(f"{self.timezone!r} isn't a time zone (like Europe/Lisbon or Europe/Berlin)")
        if len(self.personality) > 800 or "\x00" in self.personality:
            errs.append("the personality is too long (800 characters at most)")
        return errs

    def chat_voice(self) -> str:
        return self.personality or DEFAULT_PERSONALITY

    @property
    def zone(self):
        return ZoneInfo(self.timezone)

    def repo(self, name: str) -> RepoConfig | None:
        return next((r for r in self.repos if r.name == name), None)

    def to_json(self) -> dict:
        return dataclasses.asdict(self)

    @staticmethod
    def from_json(d: dict) -> "LiveConfig":
        d = dict(d)
        d.pop("repos", None)
        known = {f.name for f in dataclasses.fields(LiveConfig)}
        return LiveConfig(**{k: v for k, v in d.items() if k in known})


_ZONE = [ZoneInfo("UTC")]


def zone() -> ZoneInfo:
    """The server's clock, as the saved settings say (ConfigStore keeps it current)."""
    return _ZONE[0]


class ConfigStore:
    """Thread-safe load/save of LiveConfig with atomic writes."""

    def __init__(self, path: Path):
        self.path = path
        self._lock = threading.Lock()
        self._cfg = self._load()

    def _load(self) -> LiveConfig:
        if self.path.exists():
            cfg = LiveConfig.from_json(json.loads(self.path.read_text()))
        else:
            cfg = LiveConfig()
        errs = cfg.validate()
        if errs:
            raise SystemExit(f"{self.path}: " + "; ".join(errs))
        _ZONE[0] = cfg.zone
        return cfg

    def get(self) -> LiveConfig:
        with self._lock:
            return LiveConfig.from_json(self._cfg.to_json())  # a copy; callers can't mutate the live one

    def update(self, cfg: LiveConfig) -> list[str]:
        errs = cfg.validate()
        if errs:
            return errs
        with self._lock:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            fd, tmp = tempfile.mkstemp(dir=self.path.parent, prefix=".config-")
            with os.fdopen(fd, "w") as f:
                json.dump(cfg.to_json(), f, indent=2)
            os.chmod(tmp, 0o600)
            os.replace(tmp, self.path)
            self._cfg = LiveConfig.from_json(cfg.to_json())
            _ZONE[0] = cfg.zone
        return []
