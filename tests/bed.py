"""The test bed: the whole bot with real git, config, database and Discord glue; only Discord itself and the model are faked."""
from __future__ import annotations

import asyncio
import shutil
import tempfile
import unittest
from pathlib import Path

from foxbot.app import App
from foxbot.memory import Memory
from foxbot.privacy import Privacy

from helpers import OWNER, FakeChat, base_cfg, git, make_origin, test_env

THREAD, OTHER = "600000000000000001", "600000000000000002"      # threads the bot made earlier


class Bed(unittest.IsolatedAsyncioTestCase):
    """The bot with everything around it faked, and nothing inside it."""
    private = True              # what GitHub says about the knowledge base

    async def is_private(self, slug):
        return self.private

    model = None                # the pretend model; None: there's no API key, so the chat is off

    async def asyncSetUp(self):
        asyncio.get_running_loop().slow_callback_duration = 5
        self.tmp = Path(tempfile.mkdtemp(dir="/tmp")).resolve()
        self.origins = self.tmp / "o"
        self.make_origins()
        self.env = test_env(self.tmp / "s")
        self.chat = FakeChat()
        self.apps = []
        await self.boot(first=True)

    def make_origins(self):
        make_origin(self.origins, "me/friends", {"README.md": "ours\n", "group.md": "# The group\n- They play on Fridays.\n",
                                                 "people/pal.md": "# pal\n\nDiscord id: 100000000000000002\nGoes by: Buddy\n\n## Notes\n- likes foxes\n"})

    async def boot(self, first=False):
        """Start the bot (again): the same state folder, a new process's worth of memory."""
        self.app = App(self.env, self.chat)
        self.apps.append(self.app)
        self.hub = self.app.hub
        self.hub.privacy = self.app.privacy = Privacy(r"myhost|otherhost", self.env.secret_values)
        self.app.chat.memory = Memory(self.env.state_dir, "", self.app.config, remote_base=str(self.origins) + "/", is_private=self.is_private)
        self.app.chat._client = self.model
        if first:
            self.assertEqual(self.app.config.update(base_cfg(knowledge_repo="me/friends")), [])
            for th in (THREAD, OTHER):
                self.app.db.save_thread(th, "300000000000000001", "400000000000000001", OWNER)
        await self.app.start()

    async def kill_bot(self):
        """The bot process dies: nothing is finished, nothing is cleaned up."""
        await self.app.stop()
        for task in list(self.hub._tasks):
            task.cancel()
        await asyncio.sleep(0.05)

    async def asyncTearDown(self):
        await self.kill_bot()
        shutil.rmtree(self.tmp, ignore_errors=True)

    async def until(self, what, timeout=25, why=""):
        end = asyncio.get_running_loop().time() + timeout
        while asyncio.get_running_loop().time() < end:
            if got := what():
                return got
            await asyncio.sleep(0.03)
        self.fail(f"never happened: {why or what}")

    def posts(self, thread=THREAD):
        return [t for th, t in self.chat.bodies() if th == thread]

    def push_elsewhere(self, files, repo="friends", message="somebody else"):
        """Somebody else pushes to main (an edit on GitHub, say)."""
        d = Path(tempfile.mkdtemp(dir=self.tmp))
        git(self.tmp, "clone", "-q", str(self.origins / f"me/{repo}.git"), str(d))
        for p, c in files.items():
            (d / p).parent.mkdir(parents=True, exist_ok=True)
            (d / p).write_text(c)
        git(d, "add", "-A")
        git(d, "-c", "user.name=x", "-c", "user.email=x@x", "commit", "-q", "-m", message)
        git(d, "push", "-q", "origin", "HEAD:main")
