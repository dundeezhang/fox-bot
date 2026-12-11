"""Git for the bot: the base trees.py builds on.

Layout under the state directory:
  context/<repo>        one clone per repo, kept at origin/main (only the knowledge base)

The GitHub token is passed to git per command as an HTTP header in the process environment
(GIT_CONFIG_COUNT/KEY/VALUE), so it is never written to disk or into a remote URL. Every bot git command turns hooks
and fsmonitor off, and pins GIT_DIR, so nothing in a clone's files can make git run a command.
"""
from __future__ import annotations

import asyncio
import base64
import os
from pathlib import Path

from .procs import spawn
from .settings import RepoConfig

BOT_NAME, BOT_EMAIL = "foxbot", "fox-bot@users.noreply.github.com"


class GitError(Exception):
    pass


class Git:
    def __init__(self, state_dir: Path, token: str, remote_base: str = "https://github.com/"):
        self.root = state_dir
        self.token = token
        self.remote_base = remote_base   # tests point this at a local directory of bare repos
        self._locks: dict[str, asyncio.Lock] = {}

    def context(self, repo: RepoConfig) -> Path:
        return self.root / "context" / repo.name

    def _env(self, cwd: Path | None = None) -> dict[str, str]:
        env = {k: v for k, v in os.environ.items() if k in ("PATH", "HOME", "LANG", "USER", "TMPDIR")}
        env["GIT_TERMINAL_PROMPT"] = "0"
        cfg = [("core.hooksPath", "/dev/null"), ("core.fsmonitor", "false")]   # command-line scope: beats repo config
        if self.token and self.remote_base.startswith("https://"):
            basic = base64.b64encode(f"x-access-token:{self.token}".encode()).decode()
            cfg.append((f"http.{self.remote_base}.extraheader", f"AUTHORIZATION: basic {basic}"))
        env["GIT_CONFIG_COUNT"] = str(len(cfg))
        for i, (k, v) in enumerate(cfg):
            env[f"GIT_CONFIG_KEY_{i}"], env[f"GIT_CONFIG_VALUE_{i}"] = k, v
        if cwd is not None and (cwd / ".git").is_dir():
            env["GIT_DIR"] = str(cwd / ".git")         # never a .git file that points somewhere else
        return env

    async def git(self, cwd: Path, *args: str, check: bool = True) -> str:
        if args and args[0] == "push":
            raise GitError("pushes go through Trees.push_main")
        return await self._run(cwd, ["git", *args], check)

    async def _run(self, cwd: Path, argv: list[str], check: bool = True) -> str:
        p = await spawn(*argv, cwd=str(cwd), env=self._env(cwd),
                                                 stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE)
        out, err = await p.communicate()
        if check and p.returncode != 0:
            msg = (err or out).decode(errors="replace").strip()
            raise GitError(f"{' '.join(argv[:3])}: {msg.replace(self.token, '[token]') if self.token else msg}"[-1500:])
        return out.decode(errors="replace")

    def _lock(self, name: str) -> asyncio.Lock:
        return self._locks.setdefault(name, asyncio.Lock())

    async def refresh(self, repo: RepoConfig) -> Path:
        """Clone or fast-forward the context checkout to origin/<base>."""
        d = self.context(repo)
        async with self._lock(repo.name):
            if not (d / ".git").exists():
                d.parent.mkdir(parents=True, exist_ok=True)
                await self._run(d.parent, ["git", "clone", "--quiet", "--branch", repo.base,
                                           f"{self.remote_base}{repo.slug}.git", d.name])
            else:
                await self.git(d, "fetch", "--quiet", "--prune", "origin", repo.base)
                await self.git(d, "checkout", "--quiet", "--detach", f"origin/{repo.base}")
                await self.git(d, "reset", "--quiet", "--hard", f"origin/{repo.base}")
                await self.git(d, "clean", "-fdq")
        return d

    async def _run_code(self, cwd: Path, argv: list[str]) -> tuple[int, str, str]:
        if argv[1:2] == ["push"]:
            raise GitError("pushes go through Trees.push_main")
        p = await spawn(*argv, cwd=str(cwd), env=self._env(cwd),
                                                 stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE)
        out, err = await p.communicate()
        e = err.decode(errors="replace")
        return p.returncode, out.decode(errors="replace"), e.replace(self.token, "[token]") if self.token else e
