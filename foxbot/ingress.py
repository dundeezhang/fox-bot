"""Turn a raw Discord event into a typed request and decide, fail-closed, whether the bot may act on it.

Pure functions only (no discord.py imports) so every rule is unit-tested. The Discord glue builds an
``Incoming`` from a message and asks ``decide``; nothing reaches a model unless the answer is ``accept``.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, replace

from .settings import LiveConfig


@dataclass(frozen=True)
class Incoming:
    message_id: str
    guild_id: str | None          # None for DMs
    channel_id: str               # the channel or thread the message is in
    parent_channel_id: str | None  # for a thread: its parent channel
    is_thread: bool
    author_id: str
    author_name: str              # unique username (lower case)
    author_is_bot: bool
    content: str
    mentions_bot: bool
    attachments: tuple = ()       # attachments.Attachment, read only after the message is accepted
    display_name: str = ""        # what people see in Discord; anyone can change theirs, so nothing is decided by it
    reply_to: str = ""            # the message this one replies to
    avatar: str = ""              # where their profile picture is
    ping: bool = False            # ... and its maker wants to be notified
    timed: bool = False           # nobody wrote it now: a scheduled job is due (schedule.py)
    mentioned: tuple = ()         # other people tagged in it: (id, username, name in the server)


@dataclass(frozen=True)
class Decision:
    accept: bool
    reason: str
    is_owner: bool = False
    text: str = ""
    may_work: bool = True         # on the allowlist: can have something done, not only chat


MENTION = re.compile(r"<@!?\d+>")


def plain_name(name: str) -> str:
    """A name people choose themselves, with nothing left in it that could pass for markup or an attribute."""
    return " ".join(re.sub(r"[^\w .'-]", "", name).split())[:40]


def name_mentions(content: str, people: dict[str, str]) -> str:
    """Mentions of people (id -> username) as @username. The bot's own mention isn't in `people` and is dropped later."""
    return re.sub(r"<@!?(\d+)>", lambda m: f"@{people[m.group(1)]}" if m.group(1) in people else m.group(0), content)


def is_owner(cfg: LiveConfig, user_id: str) -> bool:
    return user_id in cfg.owner_ids


def is_allowed(cfg: LiveConfig, user_id: str, username: str) -> bool:
    return is_owner(cfg, user_id) or user_id in cfg.allow_ids or username.lower() in cfg.allow_usernames


def in_open_channel(cfg: LiveConfig, m: Incoming) -> bool:
    """Right in a channel where the owner said every message is for the bot. Threads in it still need a tag."""
    return cfg.chat and not m.is_thread and m.channel_id in cfg.open_channel_ids


def decide(cfg: LiveConfig, m: Incoming, known_thread: bool, general: bool = False) -> Decision:
    """What the bot acts on: any message in a thread the bot started (known_thread), tagged or not,
    messages that @mention it in its channel, and every message in an open channel. `general`: the thread is the queen's, where
    everybody who may chat may write. Everything else, untagged messages in the channel or in any
    other thread, is dropped first, before anything is stored or logged; overheard() is the one thing that still looks at it. ``mentions_bot`` means the bot's user is
    in the message's user mentions; @everyone, @here and role mentions don't count."""
    opened = in_open_channel(cfg, m)
    if not m.mentions_bot and not (m.is_thread and known_thread) and not opened:
        return Decision(False, "no mention")
    if m.author_is_bot:
        return Decision(False, "bot author")
    if m.guild_id is None:
        return Decision(False, "direct message")
    if not cfg.guild_id or m.guild_id != cfg.guild_id:
        return Decision(False, "other server")
    home = m.parent_channel_id if m.is_thread else m.channel_id
    if not cfg.all_channels and home not in cfg.channel_ids and home not in cfg.open_channel_ids:
        return Decision(False, "other channel")
    may_work = is_allowed(cfg, m.author_id, m.author_name)
    if not may_work and not (cfg.chat and cfg.chat_everyone and (general or not known_thread)):      # the owner's switch, off by default
        return Decision(False, "not on the allowlist")
    if m.is_thread and not known_thread and not (cfg.all_channels and cfg.chat):      # somebody else's thread is a channel like any other
        return Decision(False, "thread the bot didn't start")
    text = MENTION.sub("", m.content).strip()
    if not text and not m.attachments:      # only a picture is a message too
        return Decision(False, "empty")
    if len(text) > 6000:
        text = text[:6000]
    return Decision(True, "ok", is_owner(cfg, m.author_id), text, may_work)


def overheard(cfg: LiveConfig, m: Incoming, known_thread: bool) -> str:
    """The text of a message that isn't for the bot, to be compared with the phrases in rules.md and nothing else; "" if not even that. Every other condition is decide()'s:
    the owner's server and its channels, no bots, who may chat. Never in a thread the bot started: people are working there."""
    if known_thread or not cfg.chat or decide(cfg, m, known_thread).reason != "no mention":
        return ""
    d = decide(cfg, replace(m, mentions_bot=True), known_thread)
    return d.text if d.accept else ""
