"""python -m foxbot <command>

  run                   run the bot (Discord + admin page)
  doctor                check the install without printing secrets
  totp-setup [--write]  make a TOTP secret for the admin page; --write puts it into the env file and prints only
                        the authenticator setup (QR code if `qrencode` is installed)
  set-secret NAME       read a secret from stdin (never argv) and save it in the env file; only ANTHROPIC_API_KEY
  admin-link            print a one-time admin page link (local mode; `foxbotctl admin` opens it)
  busy                  is the bot in the middle of something? (exit 0 idle, 1 busy, 2 can't tell)
  chat-trial [MODEL]    made-up messages and pretend files to the real chat model, with pretend people, memory and Discord (a few cents)
  work-trial [PART]     the queen and her knights for real: who takes which message ("routes", a few cents), then three jobs ("work", a dollar or two)
  check                 load the env and config and print what would run (no network)

On a Mac the env file ~/.config/foxbot/foxbot.env is loaded automatically; on Linux the systemd unit and foxbotctl
set FOXBOT_ENV_FILE=/etc/foxbot/foxbot.env.
"""
from __future__ import annotations

import asyncio
import logging
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path


def _write_env_value(path: Path, key: str, value: str, force: bool) -> bool:
    """Set KEY=value in the env file in place (keeps its mode). False if KEY already has a value and not force."""
    lines = path.read_text().splitlines() if path.exists() else []
    pat = re.compile(rf"^\s*{re.escape(key)}\s*=(.*)$")
    for i, line in enumerate(lines):
        m = pat.match(line)
        if m:
            if m.group(1).strip() and not force:
                return False
            lines[i] = f"{key}={value}"
            break
    else:
        lines.append(f"{key}={value}")
    tmp = path.with_name(f".{path.name}.tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as f:
        f.write("\n".join(lines) + "\n")
    os.replace(tmp, path)
    return True


def totp_setup(argv: list[str]) -> int:
    from . import totp
    from .settings import default_env_file
    s = totp.new_secret()
    account = next((a for a in argv[2:] if not a.startswith("--")), "owner")
    uri = totp.otpauth_uri(s, account)
    if "--write" not in argv:
        print(f"FOXBOT_TOTP_SECRET={s}\n\nAdd that line to the env file, then scan this in Google Authenticator\n"
              f"(or paste it into a QR generator you trust, offline):\n{uri}")
        return 0
    path = Path(os.environ.get("FOXBOT_ENV_FILE") or default_env_file() or "")
    if not path.name or not path.exists():
        print("no env file found; make it first (README.md, step 3), or set FOXBOT_ENV_FILE")
        return 1
    if not _write_env_value(path, "FOXBOT_TOTP_SECRET", s, "--force" in argv):
        print(f"{path} already has a FOXBOT_TOTP_SECRET. Use --write --force to replace it (your authenticator's "
              f"old entry stops working).")
        return 1
    print(f"Saved a new TOTP secret in {path}.\n\nIn Google Authenticator: + > Scan a QR code:\n")
    qr = shutil.which("qrencode")
    if qr:
        subprocess.run([qr, "-t", "ANSIUTF8", uri], check=False)
    else:
        grouped = " ".join(s[i:i + 4] for i in range(0, len(s), 4))
        print(f"(no QR: `brew install qrencode` and run this again with --force, or choose 'Enter a setup key':\n"
              f"  account: foxbot admin\n  key: {grouped}\n  type: time based)")
    print("\nRestart the bot afterwards so it reads the new secret.")
    return 0


SETTABLE = {"ANTHROPIC_API_KEY": re.compile(r"^sk-ant-[A-Za-z0-9_-]{20,300}$")}


def set_secret(argv: list[str]) -> int:
    """Save a secret read from stdin into the env file. Prints nothing about the value."""
    from .settings import default_env_file
    name = argv[2] if len(argv) > 2 else ""
    if name not in SETTABLE:
        print(f"set-secret only takes {', '.join(SETTABLE)}", file=sys.stderr)
        return 64
    value = sys.stdin.read().strip()
    if not SETTABLE[name].match(value):
        print(f"that doesn't look like an {name} (nothing saved)", file=sys.stderr)
        return 1
    path = Path(os.environ.get("FOXBOT_ENV_FILE") or default_env_file() or "")
    if not path.name or not path.exists():
        print("no env file found; make it first (README.md, step 3)", file=sys.stderr)
        return 1
    _write_env_value(path, name, value, force=True)
    print(f"saved {name} in {path}")
    return 0


def main(argv: list[str]) -> int:
    cmd = argv[1] if len(argv) > 1 else "run"
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    from .settings import EnvFileError, apply_env_file
    try:
        apply_env_file()
    except EnvFileError as e:
        print(f"env file problem: {e}", file=sys.stderr)
        return 1
    if cmd == "totp-setup":
        return totp_setup(argv)
    if cmd == "set-secret":
        return set_secret(argv)
    from .settings import Env
    if cmd == "busy":              # exit 0 idle, 1 busy, 2 can't tell (foxbotctl restart refuses unless idle)
        from . import busy
        code, line = busy.check(Env.from_environ(require_secrets=False).state_dir)
        print(line)
        return code
    if cmd == "doctor":
        logging.getLogger().setLevel(logging.WARNING)
        from . import doctor
        return doctor.run(argv)
    if cmd in ("chat-trial", "work-trial"):
        logging.getLogger().setLevel(logging.WARNING)
        from . import trial
        return (trial.main if cmd == "chat-trial" else trial.main_work)(Env.from_environ(require_secrets=False), argv[2:])
    if cmd == "admin-link":
        from .admin import make_local_link
        from .db import DB
        env = Env.from_environ(require_secrets=False)
        if env.admin_auth != "local":
            print("admin-link is for local sign-in (FOXBOT_ADMIN_AUTH=local); this install signs in by email + TOTP", file=sys.stderr)
            return 1
        print(make_local_link(DB(env.state_dir / "state" / "foxbot.sqlite3"), env.admin_port))
        return 0
    if cmd == "check":
        from .app import App
        env = Env.from_environ(require_secrets=False)
        a = App(env, allow_no_privacy=True, check_env=False)
        print(a.privacy.describe())
        print("env problems:", "; ".join(env.problems()) or "none")
        print(a.status_text())
        print("errors:", a.config.get().validate() or "none")
        return 0
    if cmd == "run":
        from .app import App
        from .settings import drop_secrets_from_environ
        env = Env.from_environ()
        drop_secrets_from_environ()           # Env has them; no child process can inherit them by accident
        env.state_dir.mkdir(parents=True, exist_ok=True)
        os.chdir(env.state_dir)               # a folder that stays: an install deletes the one it was started in, minutes before the restart sometimes
        asyncio.run(App(env).run())
        return 0
    print(__doc__)
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv))
