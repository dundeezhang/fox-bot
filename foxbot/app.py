"""Wires everything together: Discord, the chat part, the queen and her knights, and the admin page, in one process."""
from __future__ import annotations

import asyncio
import logging
import os

from . import ledger
from .chat import Chat
from .court import Court
from .db import DB
from .hub import Hub
from .memory import Memory
from .privacy import Privacy, PrivacyNotConfigured
from .settings import ConfigStore, Env

log = logging.getLogger("foxbot")


class App:
    def __init__(self, env: Env, chat=None, allow_no_privacy: bool = False, check_env: bool = True):
        self.env = env
        if check_env and env.problems():
            raise SystemExit("refusing to start: " + "; ".join(env.problems()))
        os.umask(0o022)
        st = env.state_dir / "state"
        st.mkdir(parents=True, exist_ok=True)
        os.chmod(st, 0o700)        # config, database: bot only
        self.config = ConfigStore(st / "config.json")
        self.db = DB(st / "foxbot.sqlite3")
        try:
            self.privacy = Privacy.from_file(env.privacy_regex_file, env.secret_values)
        except PrivacyNotConfigured as e:
            if not allow_no_privacy:
                raise SystemExit(f"refusing to start: {e} (see README.md, step 4)") from None
            self.privacy = Privacy("", env.secret_values)   # tests only; replies still fail closed
        log.info("%s", self.privacy.describe())
        self.hub = Hub(env, self.config, self.db, chat, self.privacy)
        self.chat = Chat(env, self.config, self.db, self.hub, Memory(env.state_dir, env.github_token, self.config))
        self.court = self.chat.court = Court(env, self.config, self.db, self.hub, self.chat)
        self._loops: list[asyncio.Task] = []

    async def start(self, chat=None) -> None:
        """Everything but Discord and the admin page."""
        if chat is not None:
            self.hub.chat = chat
        self._loops = [asyncio.create_task(self.hub.busy_loop()), asyncio.create_task(self.chat.notes_loop()),
                       asyncio.create_task(self.chat.jobs_loop()), asyncio.create_task(self.court.loop())]

    async def stop(self) -> None:
        for t in self._loops:
            t.cancel()

    def cost_text(self) -> str:
        return ledger.report(self.db, self.chat.midnight(), self.config.get().chat_daily_usd, self.config.get().work_daily_usd)

    def status_text(self) -> str:
        cfg = self.config.get()
        return f"{'PAUSED' if cfg.paused else 'running'}\n{self.chat.status()}\n{self.court.status()}"

    async def run(self) -> None:
        from .admin import start_admin
        from .discord_app import FoxClient, DiscordChat
        client = FoxClient(self)
        await self.start(DiscordChat(client))
        runner = await start_admin(self)
        try:
            await client.start(self.env.discord_token)
        finally:
            await runner.cleanup()
            await self.stop()
