"""Shared test fixtures: a fake Discord, local git origins."""
from __future__ import annotations

import json
import os
import subprocess
import tempfile
from pathlib import Path

import unittest

from foxbot.attachments import Seen
from foxbot.ingress import Incoming
from foxbot.settings import Env, LiveConfig

OWNER, FRIEND, STRANGER = "100000000000000001", "100000000000000002", "100000000000000003"
GUILD, CHANNEL = "200000000000000001", "300000000000000001"


class FakeChat:
    def __init__(self):
        self.posts: list[tuple[str, str]] = []
        self.reactions: list[tuple[str, str, str]] = []
        self.names: list[tuple[str, str]] = []
        self.replies, self.threads, self.asked = [], [], None
        self.edits: list[tuple[str, str, str]] = []
        self.channel = [Seen("1", STRANGER, "stranger", "Str", "pizza tonight?")]     # what stands in the channel
        self.extras: list[dict] = []                # files and such, one per message that had any
        self.n = 900000000000000000

    async def post(self, thread_id: str, text: str, **extra) -> str:
        self.extras += [extra] if extra else []
        self.n += 1
        self.posts.append((thread_id, text))
        return str(self.n)

    async def react(self, thread_id: str, message_id: str, emoji: str) -> None:
        self.reactions.append((thread_id, message_id, emoji))

    async def edit(self, channel_id: str, message_id: str, text: str) -> None:
        self.edits.append((channel_id, message_id, text))

    async def rename(self, thread_id: str, name: str) -> None:
        self.names.append((thread_id, name))

    replies: list[tuple[str, str, str]]
    threads: list[tuple[str, str, str]]

    async def reply(self, channel_id: str, message_id: str, text: str, **extra) -> str:
        self.extras += [extra] if extra else []
        self.n += 1
        self.replies.append((channel_id, message_id, text))
        return str(self.n)

    async def open_thread(self, channel_id: str, message_id: str, name: str) -> str:
        self.threads.append((channel_id, message_id, name))
        return message_id

    async def typing(self, channel_id: str) -> None:
        pass

    async def recent(self, channel_id: str, before: str, n: int) -> list[Seen]:
        self.asked = (channel_id, before, n)
        return [s for s in self.channel if int(s.message_id) < int(before)][-n:]

    async def message(self, channel_id: str, message_id: str) -> Seen | None:
        return next((s for s in self.channel if s.message_id == message_id), None)

    def bodies(self) -> list[tuple[str, str]]:
        """The posts without the spend footer (what the voice rules apply to)."""
        from foxbot import ledger
        return [(t, ledger.strip_footer(x)) for t, x in self.posts]

    def text(self) -> str:
        return "\n".join(t for _, t in self.posts)


def base_cfg(**over) -> LiveConfig:
    cfg = LiveConfig(guild_id=GUILD, channel_ids=[CHANNEL], owner_ids=[OWNER], allow_ids=[FRIEND], timezone="America/New_York")
    for k, v in over.items():
        setattr(cfg, k, v)
    return cfg


def msg(author=OWNER, name="owner", content="<@999> hello", thread=False, known=False, guild=GUILD, channel=CHANNEL,
        bot=False, mention=True, mid="400000000000000001") -> Incoming:
    return Incoming(message_id=mid, guild_id=guild, channel_id="500000000000000001" if thread else channel,
                    parent_channel_id=channel if thread else None, is_thread=thread, author_id=author,
                    author_name=name, author_is_bot=bot, content=content, mentions_bot=mention)


def git(cwd, *args):
    return subprocess.run(["git", *args], cwd=cwd, check=True, capture_output=True, text=True).stdout


def make_origin(root: Path, slug: str, files: dict[str, str]) -> Path:
    """A bare repo at root/<slug>.git with one commit on main."""
    bare = root / f"{slug}.git"
    bare.parent.mkdir(parents=True, exist_ok=True)
    git(root, "init", "-q", "--bare", "-b", "main", str(bare))
    seed = Path(tempfile.mkdtemp())
    git(seed, "init", "-q", "-b", "main")
    for p, c in files.items():
        (seed / p).parent.mkdir(parents=True, exist_ok=True)
        (seed / p).write_text(c)
    git(seed, "add", "-A")
    git(seed, "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-q", "-m", "seed")
    git(seed, "push", "-q", str(bare), "main")
    return bare


def test_env(state: Path) -> Env:
    state.mkdir(parents=True, exist_ok=True)
    pat = state / "forbidden.regex"
    pat.write_text("myhost|otherhost\n")
    return Env(state_dir=state, github_token="ghp_" + "x" * 36, discord_token="", session_secret="s" * 32,
               privacy_regex_file=str(pat), totp_secret="JBSWY3DPEHPK3PXP",
               admin_email="owner@example.com", admin_url="https://admin.example.test", dev_insecure_http=False)
