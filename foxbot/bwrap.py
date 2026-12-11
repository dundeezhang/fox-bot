"""The Linux sandbox for the processes that open pictures anybody may have sent (faces.py): bubblewrap.

The bot's user ``foxbot`` can read the Discord and GitHub tokens and the database, so the profile is an ALLOWLIST: the
sandbox starts from an empty root and gets only the system folders, the few /etc files Python needs, and the folders
named by the caller. Nothing else exists in there:

* no /etc/foxbot, no home folder (an empty one), no ~/.ssh or ~/.config/foxbot, no bot state, no /run, no other user's home;
* its own process list, so the bot's /proc/<pid>/environ can't be read;
* its own network namespace: nothing outside is reachable, the machine's own loopback (the admin page) included;
* writes only in the caller's folders, a scratch /tmp on disk that is deleted afterwards and the empty home; the
  rest is read-only; no capabilities, and no new user namespaces inside.

It fails closed. ``problem()`` starts the real profile once with ``true``; if bubblewrap is missing or can't start,
the caller doesn't run the step at all. Nothing falls back to running without it.
"""
from __future__ import annotations

import glob
import os
import subprocess
from dataclasses import dataclass, field
from pathlib import Path

BWRAP = "/usr/bin/bwrap"
USERNS_SYSCTL = Path("/proc/sys/kernel/apparmor_restrict_unprivileged_userns")
# read-only, when present: what python and its libraries read outside /usr
ETC = ("ld.so.cache", "ld.so.conf", "ld.so.conf.d", "alternatives", "ssl", "ca-certificates", "ca-certificates.conf",
       "java", "java-*", "localtime", "timezone", "nsswitch.conf", "hosts", "host.conf", "passwd", "group",
       "python3*", "mime.types", "fonts", "os-release", "protocols", "services")
NET_ETC = ("resolv.conf", "gai.conf", "npmrc")     # only for the steps with a network (see `profile`)


class ProfileError(Exception):
    """The folders asked for would open something the sandbox must hide."""


def protected(home: Path, state_dir: Path, extra: list[Path] | tuple = ()) -> list[Path]:
    """Folders no bind may contain or sit inside."""
    return [home / ".ssh", home / ".config", home / ".claude", home / ".codex", home / ".gnupg", home / ".aws",
            home / "secrets", state_dir / "state", state_dir / "run", Path("/etc/foxbot"),
            Path("/root"), Path("/run"), Path("/proc"), *extra]


def _inside(child: Path, parent: Path) -> bool:
    return child == parent or parent in child.parents


def checked(p: Path | str, hidden: list[Path]) -> Path:
    """A folder to bind, or ProfileError. Symlinks anywhere in the path are refused for the caller's own folders by
    `profile`; here: it must exist and not touch a hidden folder."""
    real = Path(os.path.realpath(p))
    if not real.exists():
        raise ProfileError(f"{p} doesn't exist")
    for h in hidden:
        hr = Path(os.path.realpath(h))
        if _inside(real, hr) or _inside(hr, real):
            raise ProfileError(f"{real} would open {h}")
    return real


@dataclass(frozen=True)
class Profile:
    args: tuple[str, ...]                    # namespaces and system folders
    binds: tuple[str, ...]                   # the empty home and the caller's folders; after the scratch /tmp, so one under /tmp shows
    scratch_root: Path                       # a disk folder, not memory
    env: dict[str, str] = field(default_factory=dict)

    def argv(self, cmd: list[str], cwd: Path, scratch: Path) -> list[str]:
        setenv = [x for k, v in {"TMPDIR": "/tmp", **self.env}.items() for x in ("--setenv", k, v)]
        return [BWRAP, *self.args, "--bind", str(scratch), "/tmp", *self.binds, "--remount-ro", "/", *setenv, "--chdir", str(cwd), "--", *cmd]


def profile(home: Path, state_dir: Path, writable: list[Path] | tuple, readable: list[Path] | tuple,
            env: dict[str, str] | None = None, hide: list[Path] | tuple = (), network: bool = False) -> Profile:
    """`writable` and `readable` are the only folders besides the system's. `network` is for the two
    steps that download: the owner's one-time `sandbox-setup` and a repo's own setup (`npm ci --ignore-scripts`)."""
    hidden = protected(home, state_dir, hide)
    a = ["--unshare-user", "--unshare-pid", "--unshare-ipc", "--unshare-uts", "--unshare-cgroup-try",
         *([] if network else ["--unshare-net"]),
         "--die-with-parent", "--cap-drop", "ALL", "--disable-userns"]
    # (no --new-session: run_step already starts the step in its own session, so there is no terminal to reach, and
    # staying in its process group lets stop_group end everything.)
    a += ["--ro-bind", "/usr", "/usr"]
    for d in ("/bin", "/sbin", "/lib", "/lib32", "/lib64", "/libx32"):
        p = Path(d)
        if p.is_symlink():
            a += ["--symlink", os.readlink(p), d]
        elif p.is_dir():
            a += ["--ro-bind", d, d]
    for name in ETC + (NET_ETC if network else ()):
        for p in sorted(glob.glob(f"/etc/{name}")):
            a += ["--ro-bind-try", os.path.realpath(p), p]
    a += ["--proc", "/proc", "--dev", "/dev"]
    b = ["--perms", "0700", "--size", str(256 << 20), "--tmpfs", str(home)]
    for p in dict.fromkeys(str(r) for r in readable):
        if not Path(p).exists() or _inside(Path(os.path.realpath(p)), Path("/usr")):
            continue                    # an optional tool folder that isn't here, or already part of /usr
        b += ["--ro-bind", str(checked(p, hidden)), p]
    for w in writable:
        real = checked(w, hidden)
        if str(real) != os.path.abspath(w):
            raise ProfileError(f"{w} goes through a symlink")       # never follow one
        b += ["--bind", str(real), str(real)]
    return Profile(tuple(a), tuple(b), state_dir / "tmp" / "sandbox", {"HOME": str(home), **(env or {})})


_ok: set[str] = set()


def problem(p: Profile | None = None) -> str:
    """"" if the sandbox starts here, else why not and what to do. A success is remembered for the process."""
    if not os.access(BWRAP, os.X_OK):
        return f"{BWRAP} is missing (sudo apt install bubblewrap)"
    if p is None:
        p = Profile(("--unshare-user", "--unshare-pid", "--unshare-net", "--die-with-parent", "--cap-drop", "ALL",
                     "--disable-userns", "--ro-bind", "/", "/", "--proc", "/proc", "--dev", "/dev"), (), Path("/tmp"))
    key = "net" if "--unshare-net" in p.args else "shared"
    if key in _ok:
        return ""
    p.scratch_root.mkdir(parents=True, exist_ok=True)
    try:
        out = subprocess.run(p.argv(["/usr/bin/true"], Path("/"), p.scratch_root), capture_output=True, text=True,
                             timeout=30, env={"PATH": "/usr/bin:/bin"})
    except (OSError, subprocess.SubprocessError) as e:
        return f"bubblewrap didn't start ({type(e).__name__})"
    if out.returncode == 0:
        _ok.add(key)
        return ""
    why = (out.stderr.strip().splitlines() or [f"exit {out.returncode}"])[-1][:200]
    hint = ""
    try:
        if USERNS_SYSCTL.read_text().strip() == "1":
            hint = ("; Ubuntu's AppArmor blocks unprivileged user namespaces: install the bwrap profile "
                    "(sudo bash deploy/install.sh --apparmor-bwrap)")
    except OSError:
        pass
    return f"bubblewrap can't start a sandbox ({why}){hint}"
