"""Hard limits on what reaches GitHub. The token can do far more than this; these checks are the protection.

Every push goes through here (one kind: a fast-forward of main, trees.push_main). The functions raise ``GuardError`` instead of returning booleans so a caller
can't forget to check.
"""
from __future__ import annotations

import re

from .settings import LiveConfig, RepoConfig



class GuardError(Exception):
    pass


def check_repo(cfg: LiveConfig, name: str) -> RepoConfig:
    r = cfg.repo(name)
    if r is None:
        raise GuardError(f"repo {name!r} is not on the bot's repo list")
    return r


SHA = re.compile(r"^[0-9a-f]{40}$")


def push_main_argv(cfg: LiveConfig, repo: RepoConfig, sha: str) -> list[str]:
    """The only push: one commit, fast-forward, to the base branch of a repo on the bot's
    list. A plain push: GitHub refuses anything that isn't a fast-forward. No force, no +refspec, no tags, no deletes,
    no other ref; the caller has checked that the commit's only parent is what the branch points at."""
    if cfg.repo(repo.name) != repo:
        raise GuardError(f"repo {repo.name!r} is not on the bot's repo list as given")
    if repo.base not in ("main", "master"):
        raise GuardError(f"{repo.base!r} isn't a main branch")
    if not SHA.match(sha or ""):
        raise GuardError("not a commit")
    argv = ["git", "push", "--no-verify", "--porcelain", "origin", f"{sha}:refs/heads/{repo.base}"]
    _assert_safe_push(argv, repo.base)
    return argv


def check_modes(entries: list[tuple[str, str, str]]) -> None:
    """(new mode, link target, path) of every changed file: plain files and links that stay inside the repo only. No
    submodules: a repository made inside the worktree would go in as one."""
    import posixpath
    for mode, target, path in entries:
        if mode in ("100644", "100755", "000000"):
            continue
        if mode != "120000":
            raise GuardError(f"{path} isn't a plain file (mode {mode}); a git repository inside the worktree?")
        dest = posixpath.normpath(posixpath.join(posixpath.dirname(path), target))
        if target.startswith("/") or dest.startswith("../") or dest == "..":
            raise GuardError(f"{path} is a link that leaves the repository")


def _assert_safe_push(argv: list[str], branch: str) -> None:
    for a in argv:
        if a.startswith("+") or a in ("-f", "--force", "--force-with-lease", "--mirror", "--all", "--tags",
                                      "--delete", "-d", "--prune"):
            raise GuardError(f"refused push argument {a!r}")
    dests = [a.split(":", 1)[1] for a in argv if ":" in a]
    if dests != [f"refs/heads/{branch}"]:
        raise GuardError(f"refused push destination {dests}")


def check_paths(repo: RepoConfig, changed: list[str]) -> None:
    """Refuse changes to protected paths (CI workflows, build scripts) and anything that escapes the repo.

    A pushed branch with a changed workflow or build script would run on GitHub Actions / Vercel with the repo's
    secrets, so those paths stay owner-only.
    """
    bad = []
    for p in changed:
        if p.startswith("/") or ".." in p.split("/") or p.startswith(".git/") or p == ".git":
            bad.append(p)
            continue
        for prot in repo.protected:
            if p == prot.rstrip("/") or p.startswith(prot):
                bad.append(p)
    if bad:
        raise GuardError("the change touches protected paths: " + ", ".join(sorted(set(bad))[:10]))


HIDING_ATTRS = re.compile(r"(?:^|\s)(?:[-!](?:diff|text)|binary|diff=\S+)(?=\s|$)", re.I)


def check_gitattributes(path: str, old: str, new: str) -> None:
    """A bot change may not add .gitattributes lines that unset diff/text (or set a diff driver) on any path: those
    turn a file's diff into "Binary files differ", which is what the scans read."""
    before = set(old.splitlines())
    for line in new.splitlines():
        stripped = line.split("#", 1)[0].strip()
        if line not in before and stripped and HIDING_ATTRS.search(stripped):
            raise GuardError(f"{path} would hide files from diffs ({stripped[:80]!r}), so I didn't push it")


def conflict_markers(text: str, size: int = 7) -> bool:
    """Unresolved merge conflict markers left in a file, at the file's marker width (git's conflict-marker-size
    attribute; 7 by default). Exactly `size` characters, so Markdown's ===== underlines never count."""
    n = max(1, int(size))
    return bool(re.search(rf"^(?:<{{{n}}}(?!<)|>{{{n}}}(?!>))(?:[ \t]|$)", text, re.M))


BINARY_SUFFIXES = (".jar", ".zip", ".class", ".dll", ".so", ".dylib", ".exe", ".bin")
MAX_FILE_BYTES = 5 * 1024 * 1024
