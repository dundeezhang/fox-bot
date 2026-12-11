"""What the chat part and the queen share: the way out to Discord, background tasks, the kill switch, and "is the bot busy".

Every message the bot sends goes through `_deliver`: final text in, split for Discord's limit, files on the last part."""
from __future__ import annotations

import asyncio
import json
import logging
import os
import re
import time
from pathlib import Path
from typing import Protocol

from . import attachments, ledger
from .db import DB
from .ingress import Incoming
from .privacy import Privacy
from .settings import ConfigStore, Env

log = logging.getLogger("foxbot.hub")
DISCORD_LIMIT = 1900


class Chat(Protocol):
    async def post(self, thread_id: str, text: str, files: tuple = (), embed: bool = False, ping: str = "") -> str: ...
    async def react(self, channel_id: str, message_id: str, emoji: str) -> None: ...
    async def rename(self, thread_id: str, name: str) -> None: ...
    async def edit(self, channel_id: str, message_id: str, text: str) -> None: ...
    async def reply(self, channel_id: str, message_id: str, text: str, files: tuple = (), embed: bool = False) -> str: ...
    async def open_thread(self, channel_id: str, message_id: str, name: str) -> str: ...
    async def typing(self, channel_id: str) -> None: ...
    async def recent(self, channel_id: str, before: str, n: int) -> list[attachments.Seen]: ...
    async def message(self, channel_id: str, message_id: str) -> attachments.Seen | None: ...


FENCE = "```"


def chunks(text: str, n: int = DISCORD_LIMIT) -> list[str]:
    """Split for Discord's message limit, at line breaks where possible. A code block cut in two is closed at the
    end of one part and reopened at the start of the next, so each part renders on its own."""
    out, text, n = [], text.strip(), n - 2 * (len(FENCE) + 1)
    while len(text) > n:
        cut = text.rfind("\n", 0, n)
        cut = cut if cut > n // 2 else n
        part, text = text[:cut], text[cut:].lstrip("\n")
        if part.count(FENCE) % 2:
            part, text = f"{part}\n{FENCE}", f"{FENCE}\n{text}"
        out.append(part)
    if text:
        out.append(text)
    return out


def batches(files, most: int = 10, size: int = 9_000_000) -> list[tuple]:
    """Files in groups that one Discord message takes: ten at most, and not too big together."""
    out: list[list] = []
    room = 0
    for f in files:
        n = os.path.getsize(f) if os.path.exists(f) else 0
        if not out or len(out[-1]) >= most or n > room:
            out.append([])
            room = size
        out[-1].append(f)
        room -= n
    return [tuple(g) for g in out]


class Hub:
    def __init__(self, env: Env, config: ConfigStore, db: DB, chat: Chat | None, privacy: Privacy):
        self.env, self.config, self.db, self.chat, self.privacy = env, config, db, chat, privacy
        self._tasks: set[asyncio.Task] = set()
        self.chatting = lambda: 0               # how many people the chat part is answering (chat.py)
        self.working = lambda: 0                # how many threads the queen is working in (court.py)

    # ------------------------------------------------------------------ small things
    def spawn(self, coro) -> asyncio.Task:
        t = asyncio.ensure_future(coro)
        self._tasks.add(t)

        def done(t: asyncio.Task) -> None:
            self._tasks.discard(t)
            if not t.cancelled() and t.exception() is not None:
                log.error("background task failed", exc_info=t.exception())
        t.add_done_callback(done)
        return t

    async def idle(self, timeout: float = 30) -> None:
        """Tests: wait until nothing runs in the background."""
        end = time.monotonic() + timeout
        while (live := [t for t in self._tasks if not t.done()]) and time.monotonic() < end:
            await asyncio.wait(live, timeout=0.2)

    @property
    def paused(self) -> bool:
        return self.config.get().paused

    async def set_paused(self, paused: bool, actor: str) -> None:
        """The kill switch: the chat stops answering and the queen stops at her next step. Work goes on when it's turned off."""
        cfg = self.config.get()
        cfg.paused = paused
        self.config.update(cfg)
        self.db.audit("pause" if paused else "resume", actor)

    async def fetch_attachments(self, m: Incoming, where: Path, shared: bool = False) -> None:
        got = await attachments.fetch(
            list(m.attachments), m.message_id, where,
            rate_ok=lambda: self.db.hit(f"attach:{m.author_id}", 3600, 40) and self.db.hit("attach-all", 3600, 200),
            group_read=shared)
        self.db.audit("attachments", m.author_id, message=m.message_id,
                      files=[(e["name"], e["size"], e["kind"], e["note"]) for e in got])

    def spend_total(self) -> float | None:
        try:
            return self.db.total_cost()
        except Exception as e:
            log.warning("cost ledger: total: %s", e)
            return None

    # ------------------------------------------------------------------ the bot -> people
    async def send(self, thread_id: str, text: str, **extra) -> str:
        """To a thread, or as replies in the channel as long as there is none."""
        t = self.db.thread(thread_id)
        if t is not None and not t["opened"]:
            mid = await self.send_reply(t["channel_id"], t["root_message_id"], text, **extra)
            self.db.add_reply(t["root_message_id"], text)
            return mid
        return await self._deliver(text, lambda part, **k: self.chat.post(thread_id, part, **k), **extra)

    async def send_reply(self, channel_id: str, message_id: str, text: str, **extra) -> str:
        return await self._deliver(text, lambda part, **k: self.chat.reply(channel_id, message_id, part, **k), **extra)

    async def send_channel(self, channel_id: str, text: str, **extra) -> str:
        """On its own in a channel, under nobody's message (a scheduled job)."""
        return await self._deliver(text, lambda part, **k: self.chat.post(channel_id, part, **k), **extra)

    async def _deliver(self, text: str, post, **extra) -> str:
        """Every message goes out here. What doesn't fit in one message, words or files, goes on in the next."""
        groups = batches(extra.pop("files", ()))
        parts = chunks(ledger.strip_footer(text), DISCORD_LIMIT) or ([""] if groups else [])
        mid = ""
        for i, part in enumerate(parts):
            last = i == len(parts) - 1
            mid = await post(part, **(extra if last else {}), **({"files": groups[0]} if last and groups else {}))
        lost = 0
        for g in groups[1:]:
            try:
                mid = await post("", files=g)
            except Exception as e:              # the words and the first ones are out already, so nothing is sent twice
                log.warning("sending more files: %s", e)
                lost += len(g)
        if lost:
            await post(f"({lost} of the files wouldn't send, sorry.)")
        return mid

    async def say(self, thread_id: str, text: str) -> None:
        """The bot's own words (no model)."""
        await self.send(thread_id, self.privacy.redact(text))
        self.db.audit("say", "bot", thread=thread_id, text=text[:2000])

    async def open_thread(self, thread_id: str, title: str) -> bool:
        """Work starts: the message it came from gets its thread, and everything after goes there. If Discord refuses (the
        message was deleted, say), answers stay in the channel and the work goes on."""
        t = self.db.thread(thread_id)
        if t is None or t["opened"]:
            return True
        name = self.privacy.redact(t["title"] or title)[:100]
        try:
            got = await self.chat.open_thread(t["channel_id"], t["root_message_id"], name)
            if got != thread_id:
                raise RuntimeError(f"Discord gave the thread another id ({got})")
        except Exception as e:
            log.warning("opening a thread on %s: %s", thread_id, e)
            self.db.audit("thread_refused", "bot", thread=thread_id, why=str(e)[:200])
            return False
        self.db.x("UPDATE threads SET opened=1, title=?, title_at=?, name=? WHERE thread_id=?",
                  (t["title"] or title, time.time(), name, thread_id))
        self.db.audit("thread_opened", "bot", thread=thread_id, name=name)
        return True

    # ------------------------------------------------------------------ busy (foxbotctl restart waits for it)
    def busy(self) -> dict:
        """What a bot restart would interrupt."""
        return {"answering": self.chatting(), "working": self.working()}

    DRAIN_S = 1800

    def draining(self) -> bool:
        """`foxbotctl restart --soon` is waiting: what runs finishes, and nothing new starts."""
        try:
            return time.time() - (self.env.state_dir / "run" / "drain").stat().st_mtime < self.DRAIN_S
        except OSError:
            return False

    def closing(self) -> bool:
        """The last seconds before that restart: a command that came now would be cut off."""
        try:
            return time.time() - (self.env.state_dir / "run" / "closing").stat().st_mtime < 30
        except OSError:
            return False

    def write_busy(self) -> None:
        f = self.env.state_dir / "run" / "busy.json"
        f.parent.mkdir(parents=True, exist_ok=True)
        tmp = f.with_suffix(".tmp")
        tmp.write_text(json.dumps({"pid": os.getpid(), "at": time.time(), **self.busy()}))
        os.replace(tmp, f)

    async def busy_loop(self) -> None:
        while True:
            try:
                self.write_busy()
            except OSError as e:
                log.warning("busy file: %s", e)
            await asyncio.sleep(2)


def no_channel_tags(text: str) -> str:
    """Nobody can fake a channel message inside a message."""
    return re.sub(r"<\s*/?\s*channel\b[^>]*>", lambda m: m.group(0).replace("<", "‹").replace(">", "›"), text, flags=re.I)
