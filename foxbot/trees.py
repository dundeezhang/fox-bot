"""Git for the knowledge base: exact trees that go to main.

A change is always one commit made by the bot on top of exactly what main points at, pushed with the one push in guards.py.
"""
from __future__ import annotations

import asyncio
import re
import tempfile
from pathlib import Path

from . import guards
from .gitops import BOT_EMAIL, BOT_NAME, Git, GitError
from .procs import spawn
from .settings import RepoConfig

class Trees(Git):
    def _scratch(self) -> str:
        d = self.root / "tmp"
        d.mkdir(parents=True, exist_ok=True)
        return str(d)

    async def _env_git(self, cwd: Path, env: dict[str, str], *args: str, data: bytes | None = None) -> str:
        p = await spawn("git", *args, cwd=str(cwd), env={**self._env(cwd), **env},
                        stdin=asyncio.subprocess.PIPE if data is not None else asyncio.subprocess.DEVNULL,
                        stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE)
        out, err = await p.communicate(data)
        if p.returncode != 0:
            raise GitError(f"git {args[0]}: {err.decode(errors='replace')[-600:]}")
        return out.decode(errors="replace")

    async def commit_tree(self, cwd: Path, tree: str, parent: str, message: str) -> str:
        who = {f"GIT_{r}_{k}": v for r in ("AUTHOR", "COMMITTER") for k, v in (("NAME", BOT_NAME), ("EMAIL", BOT_EMAIL))}
        return (await self._env_git(cwd, who, "commit-tree", tree, "-p", parent, "-F", "-", data=message.encode())).strip()

    async def main_tip(self, repo: RepoConfig) -> str:
        """Fetch, and the commit main points at on GitHub now."""
        ctx = await self.refresh(repo)
        return (await self.git(ctx, "rev-parse", f"origin/{repo.base}")).strip()

    async def with_files(self, repo: RepoConfig, tree: str, files: dict) -> str:
        """`tree` with these files' contents replaced (the bot's own stamps): text or bytes, or None to take the file out."""
        ctx = self.context(repo)
        with tempfile.TemporaryDirectory(dir=self._scratch()) as d:
            env = {"GIT_INDEX_FILE": str(Path(d) / "index")}
            await self._env_git(ctx, env, "read-tree", tree)
            for path, text in files.items():
                if text is None:
                    await self._env_git(ctx, env, "update-index", "--force-remove", "--", path)
                    continue
                was = (await self._env_git(ctx, env, "ls-files", "-s", "--", path)).split()
                mode = was[0] if was and was[0] in ("100644", "100755") else "100644"
                sha = (await self._env_git(ctx, {}, "hash-object", "-w", "--stdin", data=text if isinstance(text, bytes) else text.encode())).strip()
                await self._env_git(ctx, env, "update-index", "--add", "--cacheinfo", f"{mode},{sha},{path}")
            return (await self._env_git(ctx, env, "write-tree")).strip()

    async def push_main(self, cfg, repo: RepoConfig, commit: str, parent: str) -> bool:
        """Fast-forward main to `commit`, whose only parent must be `parent`, which must be what main points at. False if
        main has moved (nothing was pushed): the caller starts over on the new main."""
        ctx = self.context(repo)
        argv = guards.push_main_argv(cfg, repo, commit)
        parents = (await self.git(ctx, "rev-list", "--parents", "-n", "1", commit)).split()
        if parents != [commit, parent]:
            raise guards.GuardError("that isn't one commit on top of the checked main")
        if await self.main_tip(repo) != parent:
            return False
        async with self._lock(repo.name):
            try:
                await self._run(ctx, argv)
            except GitError as e:
                if re.search(r"non-fast-forward|fetch first|\[rejected\]|cannot lock ref|stale info", str(e)):
                    return False
                raise
        return True

    async def on_main(self, repo: RepoConfig, commit: str) -> bool:
        """Is this commit on main on GitHub?"""
        tip = await self.main_tip(repo)
        code, _, _ = await self._run_code(self.context(repo), ["git", "merge-base", "--is-ancestor", commit, tip])
        return code == 0
