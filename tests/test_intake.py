"""Saving the API key, and mention-only intake."""
import asyncio
import json
import os
import shutil
import stat
import subprocess
import sys
import tempfile
import unittest
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

import discord

from foxbot import settings
from foxbot.__main__ import main as cli_main
from foxbot.app import App
from foxbot.discord_app import FoxClient, DiscordChat
from foxbot.settings import Env, LiveConfig, load_env_file

from helpers import CHANNEL, FRIEND, GUILD, OWNER, FakeChat, base_cfg, test_env

KEY = "sk-ant-api03-" + "Ab1_-" * 18


class SetSecret(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.envf = self.tmp / "foxbot.env"
        self.envf.write_text("FOXBOT_GITHUB_TOKEN=\nANTHROPIC_API_KEY=sk-ant-old-" + "o" * 30 + "\n")
        os.chmod(self.envf, 0o600)

    def run_cli(self, name, stdin):
        out = []
        with mock.patch.dict(os.environ, {"FOXBOT_ENV_FILE": str(self.envf)}), \
                mock.patch("sys.stdin", SimpleNamespace(read=lambda: stdin)), \
                mock.patch("builtins.print", lambda *a, **k: out.append(" ".join(map(str, a)))):
            code = cli_main(["foxbot", "set-secret", name])
        return code, "\n".join(out)

    def test_saves_from_stdin_replaces_and_never_prints_it(self):
        code, out = self.run_cli("ANTHROPIC_API_KEY", KEY + "\n")
        self.assertEqual(code, 0)
        self.assertNotIn(KEY, out)
        self.assertNotIn(KEY[:12], out)
        self.assertEqual(load_env_file(self.envf)["ANTHROPIC_API_KEY"], KEY)
        self.assertEqual(stat.S_IMODE(self.envf.stat().st_mode), 0o600)
        self.assertEqual(self.envf.read_text().count("ANTHROPIC_API_KEY="), 1)

    def test_refuses_other_names_and_bad_values(self):
        self.assertNotEqual(self.run_cli("FOXBOT_GITHUB_TOKEN", "ghp_x")[0], 0)
        self.assertNotEqual(self.run_cli("ANTHROPIC_API_KEY", "sk-ant-$(id)" + "x" * 30)[0], 0)
        self.assertNotIn("$(id)", self.envf.read_text())


class MentionOnly(unittest.IsolatedAsyncioTestCase):
    """The Discord glue with fake gateway objects: untagged messages, in the bot's own thread too, are dropped
    before anything is stored, logged or sent to a model."""
    async def asyncSetUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.app = App(test_env(self.tmp / "s"), FakeChat())
        self.app.config.update(base_cfg())
        self.thread_id = "600000000000000001"
        self.app.db.save_thread(self.thread_id, CHANNEL, "400000000000000001", OWNER)
        self.app.db.x("UPDATE threads SET court=1 WHERE thread_id=?", (self.thread_id,))       # the queen's
        self.bot = SimpleNamespace(id=999)
        self.client = SimpleNamespace(user=self.bot, app=self.app)
        self.handled = []
        self.app.court.handle = mock.AsyncMock(side_effect=lambda *a: self.handled.append(a))

    async def asyncTearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def message(self, content, mentions, mid=500000000000000001):
        thread = mock.MagicMock(spec=discord.Thread)
        thread.id, thread.parent_id = int(self.thread_id), int(CHANNEL)
        return SimpleNamespace(id=mid, guild=SimpleNamespace(id=int(GUILD)), channel=thread, content=content,
                               mentions=mentions, author=SimpleNamespace(id=int(FRIEND), name="Friend", display_name="Pal", bot=False))

    def stored_text(self):
        rows = [dict(r) for t in ("audit", "chats") for r in self.app.db.q(f"SELECT * FROM {t}")]
        return json.dumps(rows)

    def channel_message(self, content, mentions, thread_id=None):
        m = self.message(content, mentions)
        if thread_id is None:                      # a plain message in the bot's channel
            m.channel = mock.MagicMock(spec=discord.TextChannel)
            m.channel.id = int(CHANNEL)
        else:
            m.channel.id = int(thread_id)
        return m

    async def test_untagged_follow_up_in_bot_thread_is_handled(self):
        await FoxClient.on_message(self.client, self.message("and what about level 6?", []))
        self.assertEqual(len(self.handled), 1)
        self.assertEqual(self.handled[0][2], "and what about level 6?")

    async def test_untagged_elsewhere_is_ignored_and_not_stored(self):
        await FoxClient.on_message(self.client, self.channel_message("secret plans in the channel", []))
        await FoxClient.on_message(self.client, self.channel_message("secret plans in another thread", [],
                                                                         thread_id="600000000000000999"))
        # a role or @everyone mention isn't the bot's user, so it doesn't count either
        await FoxClient.on_message(self.client, self.channel_message("@everyone secret plans", [SimpleNamespace(id=12345, name="x")]))
        self.assertEqual(self.handled, [])
        self.assertNotIn("secret plans", self.stored_text())

    async def test_tagged_message_in_bot_thread_is_handled(self):
        await FoxClient.on_message(self.client, self.message("<@999> please look", [self.bot]))
        self.assertEqual(len(self.handled), 1)
        self.assertEqual(self.handled[0][2], "please look")

    async def test_it_sees_who_writes_and_who_is_meant(self):
        await FoxClient.on_message(self.client, self.message("<@999> give <@12345> a hug", [self.bot, SimpleNamespace(id=12345, name="ann.k")]))
        m, _, text = self.handled[0]
        self.assertEqual((m.author_name, m.display_name, text), ("friend", "Pal", "give @ann.k a hug"))

    async def test_rename_edits_the_thread(self):
        thread = mock.AsyncMock()
        await DiscordChat(SimpleNamespace(get_channel=lambda i: thread)).rename(self.thread_id, "Adding hats")
        thread.edit.assert_awaited_once_with(name="Adding hats")

    def test_intent_is_on(self):
        with mock.patch.object(discord.Client, "__init__", lambda self, **kw: setattr(self, "_kw", kw)), \
                mock.patch.object(FoxClient, "_register_commands", lambda self: None), \
                mock.patch("foxbot.discord_app.Tree", lambda c: None):
            c = FoxClient(self.app)
        intents = c._kw["intents"]
        self.assertTrue(intents.message_content)
        self.assertFalse(intents.guild_reactions or intents.members or intents.dm_messages)      # no more than it needs
        self.assertTrue(intents.guild_messages and intents.guilds)


if __name__ == "__main__":
    unittest.main()
