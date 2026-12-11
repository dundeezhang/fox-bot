"""The cost ledger and /cost."""
import asyncio
import json
import re
import sqlite3
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

from foxbot import hub, ledger
from foxbot.db import DB

from helpers import STRANGER
from bed import THREAD, Bed

PKG = Path(ledger.__file__).parent


class Report(unittest.TestCase):
    def test_what_cost_says(self):
        db = DB(Path(tempfile.mkdtemp()) / "l.sqlite3")
        now = time.time()
        for kind, usd, ago in (("session", 1200, 90000), ("session", 34.5, 10), ("job_run", 5, 90000), ("chat", 2, 5), ("chat_notes", 0.25, 5),
                               ("chat", 1, 90000), ("chat_job", 0.5, 5),
                               ("queen", 3, 5), ("knight", 1, 5)):
            db.record_cost(kind, usd)
            db.x("UPDATE costs SET ts=? WHERE id=(SELECT MAX(id) FROM costs)", (now - ago,))
        self.assertEqual(ledger.report(db, now - 3600, 10, 20).splitlines(), [
            "Chat: **$2.25** of $10.00 today, $3.25 all time", "Scheduled jobs: **$0.50** today, $0.50 all time",
            "General work: **$4.00** of $20.00 today, $4.00 all time", "Other: **$34.50** today, $1,239.50 all time",
            "**Total: $41.25 today, $1,247.25 all time**"])
        self.assertIn("Total: $0.00 today", ledger.report(DB(Path(tempfile.mkdtemp()) / "e.sqlite3"), now, 10, 20))

    def test_an_old_cost_line_is_taken_out_wherever_it_is(self):
        model = "Hi!\n-# $999.99 spent all time in tokens\nmore\n  -# $1 SPENT ALL TIME IN TOKENS  "
        self.assertEqual(ledger.strip_footer(model), "Hi!\nmore")
        self.assertEqual(ledger.strip_footer("-# a note\nok"), "-# a note\nok")       # other small text stays

    def test_no_prompt_mentions_the_spend(self):
        for f in PKG.glob("*.py"):
            if f.name in ("ledger.py", "db.py", "discord_app.py"):
                continue
            self.assertNotIn("spent all time", f.read_text(), f.name)


class Chunks(unittest.TestCase):
    def test_a_split_code_block_renders_in_each_part(self):
        text = "Results:\n```\n" + "\n".join(f"line {i} " + "x" * 60 for i in range(80)) + "\n```\ndone"
        parts = hub.chunks(text, 1900)
        self.assertGreater(len(parts), 1)
        for p in parts:
            self.assertLessEqual(len(p), 1900)
            self.assertEqual(p.count("```") % 2, 0, p[-80:])
        self.assertTrue(parts[1].startswith("```\n"))


class Sending(Bed):
    async def test_no_message_says_what_it_cost_and_the_command_does(self):
        self.app.db.record_cost("queen", 62.79)
        await self.hub.send(THREAD, "Done.\n- one\n-# $1.00 spent all time in tokens")
        self.assertEqual(self.chat.posts[-1], (THREAD, "Done.\n- one"))
        await self.hub.send(THREAD, "\n".join(f"line {i} " + "y" * 90 for i in range(60)))
        self.assertNotIn("$", self.chat.text())
        self.assertTrue(all(len(t) <= 2000 for _, t in self.chat.posts))
        self.assertIn("General work: **$62.79** today, $62.79 all time", self.app.cost_text())

    async def test_the_commands(self):
        """/cost is for everybody, the rest for the owner."""
        import discord
        from types import SimpleNamespace as NS
        from foxbot.discord_app import FoxClient
        client = FoxClient(self.app)
        said = []

        async def send(text, ephemeral=False):
            said.append((text, ephemeral))
        inter = NS(user=NS(id=int(STRANGER)), response=NS(send_message=send))
        cmds = {c.name: c for c in client.tree.get_commands()}
        self.assertEqual(set(cmds), {"foxbot", "clear", "cost", "face", "mog", "stop", "work", "Mog", "Teach face", "This is..."})
        await cmds["cost"].callback(inter)
        self.assertIn("all time", said[0][0])
        await cmds["foxbot"].get_command("status").callback(inter)
        self.assertEqual(said[1], ("Only the owner can do that.", True))
        self.assertIsInstance(client, discord.Client)


if __name__ == "__main__":
    unittest.main()
