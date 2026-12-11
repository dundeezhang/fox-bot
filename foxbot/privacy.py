"""Redact private details (hostnames, paths, secrets) before text leaves the bot.

The pattern itself is yours and private (README.md, step 4); it is read from a file named in the env, never committed. Known
secret values from the env are always redacted too.

People's names may be the pattern's first group: ``(name1|name2)|host|/path``. ``hits`` finds them, but nothing said in
Discord blacks them out (``redact``). It is a plain group, not a named one, so other tools (JavaScript) can read the same file.
"""
from __future__ import annotations

import re
from collections import Counter
from pathlib import Path

GENERIC = [
    re.compile(r"gh[pousr]_[A-Za-z0-9]{20,}"),                 # GitHub tokens
    re.compile(r"github_pat_[A-Za-z0-9_]{20,}"),
    re.compile(r"sk-ant-[A-Za-z0-9_\-]{20,}"),                 # Anthropic keys / OAuth tokens
    re.compile(r"sk-[A-Za-z0-9_\-]{20,}"),                     # OpenAI keys
    re.compile(r"[MN][A-Za-z\d]{23,}\.[\w-]{6}\.[\w-]{27,}"),  # Discord bot tokens
    re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----"),
]


class PrivacyNotConfigured(Exception):
    pass


class Privacy:
    """``active`` is False when there is no private pattern. The bot then refuses to start, and as a second line of
    defence the orchestrator refuses to post replies or push to public repos (fail closed)."""

    def __init__(self, pattern: str = "", secrets: list[str] | None = None):
        self.private = re.compile(pattern, re.I) if pattern else None
        self.secrets = [s for s in (secrets or []) if len(s) >= 8]

    @property
    def active(self) -> bool:
        return self.private is not None

    @property
    def knows_people(self) -> bool:
        """The pattern says which of its entries are people. Without that their names are blacked out like a host."""
        return self.private is not None and self.private.groups > 0

    @staticmethod
    def from_file(path: str, secrets: list[str]) -> "Privacy":
        """Load the private pattern. Raises PrivacyNotConfigured if it isn't configured, can't be read, is empty or
        doesn't compile."""
        if not path:
            raise PrivacyNotConfigured("FOXBOT_PRIVACY_REGEX_FILE is not set")
        try:
            pat = Path(path).read_text().strip()
        except OSError as e:
            raise PrivacyNotConfigured(f"privacy pattern file can't be read ({type(e).__name__})") from None
        if not pat:
            raise PrivacyNotConfigured("privacy pattern file is empty")
        try:
            return Privacy(pat, secrets)
        except re.error as e:
            raise PrivacyNotConfigured(f"privacy pattern doesn't compile: {e.msg}") from None

    def describe(self) -> str:
        """For the startup log: never the pattern itself."""
        return (f"privacy filter active ({len(self.private.pattern)}-char pattern, {len(self.secrets)} secret values; "
                f"people's names {'shown in Discord' if self.knows_people else 'BLACKED OUT in Discord too: no group for them'})"
                if self.active else "privacy filter NOT active")

    def hits(self, text: str) -> list[str]:
        found = []
        for s in self.secrets:
            if s in text:
                found.append("<secret>")
        for g in GENERIC:
            if g.search(text):
                found.append("<token>")
        if self.private:
            found += sorted({m.group(0) for m in self.private.finditer(text)})
        return found

    def counts(self, text: str) -> Counter:
        """Every hit with how often it occurs ("<secret>", "<token>" or the matched private text)."""
        c: Counter = Counter()
        for s in self.secrets:
            c["<secret>"] += text.count(s)
        for g in GENERIC:
            c["<token>"] += len(g.findall(text))
        if self.private:
            c.update(m.group(0) for m in self.private.finditer(text))
        return +c

    def distinct(self, text: str) -> set[tuple[str, str]]:
        """Every distinct hit: which secret, which token, which private string."""
        found = {("<secret>", s) for s in self.secrets if s in text}
        for g in GENERIC:
            found |= {("<token>", m.group(0)) for m in g.finditer(text)}
        if self.private:
            found |= {(m.group(0), m.group(0)) for m in self.private.finditer(text)}
        return found

    def added_hits(self, new: str, old: str) -> list[str]:
        """Hits the new text has that the old one didn't: more occurrences, or a value that wasn't there before
        (so replacing one token with another, same count, still counts)."""
        more = set((self.counts(new) - self.counts(old)).keys())
        fresh = {label for label, _ in self.distinct(new) - self.distinct(old)}
        return sorted(more | fresh)

    def redact(self, text: str) -> str:
        """For Discord: secrets, hosts and paths go, people's names stay."""
        for s in self.secrets:
            text = text.replace(s, "[redacted]")
        for g in GENERIC:
            text = g.sub("[redacted]", text)
        if self.private:
            people = self.knows_people
            text = self.private.sub(lambda m: m.group(0) if people and m.group(1) else "[redacted]", text)
        return text
