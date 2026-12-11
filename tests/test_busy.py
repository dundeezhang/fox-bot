"""Is the bot busy? `foxbotctl restart` waits for what a restart would cut off; the queen's work goes on by itself."""
import asyncio
import json
import os
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from types import SimpleNamespace as NS
from unittest import mock

import discord
from discord import app_commands

from foxbot import busy
from foxbot.discord_app import FoxClient

from bed import Bed


class Check(unittest.TestCase):
    def test_busy_check(self):
        sd = Path(tempfile.mkdtemp())

        def write(**d):
            (sd / "run").mkdir(exist_ok=True)
            (sd / "run" / "busy.json").write_text(json.dumps({"pid": os.getpid(), "at": time.time(), **d}))
        self.assertEqual(busy.check(sd)[0], busy.IDLE)                        # no file: the bot isn't running
        write(answering=0, working=2)
        self.assertEqual(busy.check(sd), (busy.IDLE, "idle: nothing running"))
        write(answering=1, working=0)
        code, line = busy.check(sd)
        self.assertEqual(code, busy.BUSY)
        self.assertIn("answering somebody", line)
        self.assertEqual(busy.check(sd, now=time.time() + 60)[0], busy.UNKNOWN)   # a stale file from a live pid
        dead = subprocess.Popen([sys.executable, "-c", "pass"])
        dead.wait()
        write(pid=dead.pid, answering=1)
        self.assertEqual(busy.check(sd)[0], busy.IDLE)                        # the bot is gone: nothing to cut off


class Bot(Bed):
    async def test_a_slash_command_is_work_and_in_the_last_seconds_none_starts(self):
        """A restart right after a slash command would leave Discord showing "is thinking..." for good."""
        client = FoxClient(self.app)
        client.loop = asyncio.get_running_loop()
        seen, said = [], []

        async def run(tree, inter):
            self.hub.write_busy()
            seen.append(busy.check(self.env.state_dir)[1])
            if inter.type is discord.InteractionType.application_command:
                raise app_commands.AppCommandError("x")

        async def say(text, **k):
            said.append((text, k))
        command, typing = (NS(type=t, response=NS(send_message=say)) for t in (discord.InteractionType.application_command, discord.InteractionType.autocomplete))
        with mock.patch.object(app_commands.CommandTree, "_call", run):
            with mock.patch.object(client.tree, "_dispatch_error", mock.AsyncMock()):
                client.tree._from_interaction(command)                         # the way discord.py starts one
                await self.until(lambda: seen)
            self.assertEqual(seen.pop(), "busy: answering somebody in Discord (a few seconds)")
            await self.until(lambda: not self.app.chat.answering)              # also when it failed
            (self.env.state_dir / "run" / "closing").write_text("")
            await client.tree._call(command)
            await client.tree._call(typing)
        self.assertEqual((seen, said), (["idle: nothing running"], [("I'm restarting right now. Try again in ten seconds.", {"ephemeral": True})]))
        os.utime(self.env.state_dir / "run" / "closing", (1, 1))
        self.assertFalse(self.hub.closing())


if __name__ == "__main__":
    unittest.main()
