"""Rules: "send this whenever somebody says pickle" (foxbot/rules.py), over the real memory repo; only the model is scripted."""
import asyncio
import io
import json
import logging
import time
import unittest
from types import SimpleNamespace as NS
from unittest import mock

import discord

from foxbot import rules
from foxbot.discord_app import FoxClient
from foxbot.memory import MemoryProblem

from helpers import CHANNEL, FRIEND, OWNER, STRANGER, base_cfg
from test_chat import Pictures, git, says


class Matching(unittest.TestCase):
    def rules(self, *lines):
        class M:
            rules = staticmethod(lambda: rules.HEAD + "\n".join(lines) + "\n")
        return rules.Rules(M())

    def test_words_not_letters(self):
        r = self.rules('- "pickle" -> [Pickle pic](images/2026-12-10-pickle.md) (pal, 2026-12-10)', '- "robin sneeze", "the sneeze" -> says: oh no (again)',
                       '- "José" -> [x](links/jose.md)')
        self.assertEqual([(x.to, x.says, x.by) for x in r.all()], [("images/2026-12-10-pickle.md", "", "pal, 2026-12-10"), ("", "oh no", "again"), ("links/jose.md", "", "")])

        def hit(text):
            return [(x.phrases[0], alone) for x, alone in r.match(text)]
        self.assertEqual(hit("Pickle!!"), [("pickle", True)])
        for text in ("what's pickle's backpack", "PICKLES bag", "is that pickle?"):
            self.assertEqual(hit(text), [("pickle", False)], text)
        for text in ("pickleball", "pickling", "robin has a sneeze", "", "🦊"):
            self.assertEqual(hit(text), [], text)
        self.assertEqual(hit("Robin’s sneeze"), [("robin sneeze", True)])
        self.assertEqual(hit("jose and pickle"), [("José", False), ("pickle", False)])
        r = self.rules('- "gg", "the", "of the" -> says: gg')
        for text in ("gg", "GG!", "the", "of the"):
            self.assertEqual(len(r.match(text)), 1, text)
        for text in ("gg everyone", "the end", "end of the day"):           # inside a sentence that would be all the time
            self.assertEqual(r.match(text), [], text)

    def test_thousands_of_rules_take_no_time(self):
        r = self.rules(*(f'- "word{i} thing{i}" -> [x](images/a-{i}.md)' for i in range(2000)))
        r.match("warm up")
        text = "a long message about nothing much " * 10 + "word1999 thing1999"
        t = time.perf_counter()
        for _ in range(100):
            self.assertEqual(len(r.match(text)), 1)
        self.assertLess((time.perf_counter() - t) / 100, 0.002)


class Said(Pictures):
    async def rule(self, phrases="pickle, pickle pic", show="", text="use it whenever pickle is mentioned"):
        await self.hear(text, FRIEND, "pal", says("", ("set_rule", {"phrases": phrases, "show": show or self.name})), says("Noted."))
        return self.model.result()[0]

    async def picture(self, title, n):
        await self.hear("keep this", FRIEND, "pal", says("", self.save(title=title)), says("ok"), attachments=(self.file(n=n),))
        return next(x for x in self.talk.album.all() if x.endswith(title.lower().replace(" ", "-")))

    def file_md(self):
        return git(self.origins / "me/friends.git", "show", "main:rules.md")

    async def test_the_phrase_alone_sends_it_at_once_without_a_model(self):
        self.name = await self.picture("Pickle pic", "1")
        got = await self.rule()
        self.assertFalse(got["is_error"], got)
        self.assertIn(f'- "pickle", "pickle pic" -> [Pickle pic](images/{self.name}.md) (pal, {time.strftime("%Y-%m-%d")})\n', self.file_md())
        asked, n = len(self.model.asked), len(self.said())
        self.chat.extras.clear()
        for _ in range(2):                      # each time, however soon
            await self.hear("Pickle", OWNER, "owner")
        self.assertEqual((len(self.model.asked), [x[1] for x in self.said()[n:]]), (asked, ["", ""]))
        self.assertEqual([len(x["files"]) for x in self.chat.extras], [1, 1])
        self.app.db.record_cost("chat", 500)    # it's free, so it also works when the day's money is gone
        await self.hear("pickle", FRIEND, "pal")
        self.assertEqual(len(self.chat.extras), 3)

    async def test_in_a_sentence_it_comes_with_the_answer_but_not_every_time(self):
        self.name = await self.picture("Pickle pic", "1")
        await self.rule()
        self.chat.extras.clear()
        await self.hear("what's pickles backpack like", OWNER, "owner", says("Black with a pink zipper."))
        self.assertEqual((self.said()[-1][1], len(self.chat.extras[-1]["files"])), ("Black with a pink zipper.", 1))
        self.assertIn("because of a rule: Pickle pic.", json.dumps(self.model.asked[-1]["messages"]))
        await self.hear("and pickle's shoes", OWNER, "owner", says("No idea."))
        self.assertNotIn("files", self.chat.extras[-1])
        self.assertNotIn("because of a rule", json.dumps(self.model.asked[-1]["messages"]))

    async def test_a_phrase_has_one_rule_and_it_can_be_taken_away(self):
        self.name = await self.picture("Pickle pic", "1")
        await self.rule()
        other = await self.picture("Pickle snap", "2")
        self.chat.extras.clear()
        await self.rule("pickle", other, "use the snap for pickle now")
        self.assertNotIn("files", self.chat.extras[-1])                     # talking about the rule doesn't set it off
        self.assertEqual([(r.phrases, r.to) for r in self.talk.rules.all()], [(("pickle pic",), f"images/{self.name}.md"), (("pickle",), f"images/{other}.md")])
        await self.rule("the girl", other, "also when somebody says the girl")
        self.assertEqual(self.talk.rules.all()[-1].phrases, ("pickle", "the girl"))
        await self.hear("stop that", FRIEND, "pal", says("", ("drop_rule", {"phrase": "Pickle"})), says("ok"))
        self.assertEqual([r.phrases for r in self.talk.rules.all()], [("pickle pic",)])
        self.assertTrue(self.file_md().startswith("# Rules\n"))
        await self.hear("what rules are there", FRIEND, "pal", says("", ("read", {"page": "rules.md"})), says("one"))
        self.assertIn("pickle pic", self.model.result()[0]["content"])

    async def test_words_links_and_what_is_gone(self):
        self.assertFalse((await self.rule("good night", "says: sleep tight losers"))["is_error"])
        await self.hear("good night!", OWNER, "owner")
        self.assertEqual(self.said()[-1][1], "sleep tight losers")
        await self.rule("reaching pal", "says: it's pal@x.org")
        await self.hear("reaching pal", OWNER, "owner")
        self.assertNotIn("pal@x.org", self.said()[-1][1])
        await self.talk.links.save("https://youtu.be/abc", "Toe beans", "a video", "", "", "2026-12-10")
        await self.rule("toe beans", "toe-beans")
        await self.hear("toe beans", OWNER, "owner")
        self.assertEqual(self.said()[-1][1], "https://youtu.be/abc")
        self.name = await self.picture("Pickle pic", "1")
        await self.rule()
        await self.talk.album.delete(self.name, FRIEND, "pal", False)
        await self.hear("pickle", OWNER, "owner", says("Who?"))              # the picture was deleted, so it's a message like any other
        self.assertEqual(self.said()[-1][1], "Who?")
        for phrases, show in (("a", "says: x"), ("", "says: x"), ("pickle", "no-such-picture"), ("pickle", "says: my key sk-ant-api03-" + "a" * 90)):
            self.assertTrue((await self.rule(phrases, show))["is_error"], (phrases, show))
        with self.assertRaises(MemoryProblem):
            await self.talk.rules.drop("nothing like it")


class Overheard(Said):
    """A rule's phrase works without a tag too. The text of such a
    message is compared in memory and goes nowhere else."""
    THEIRS = "600000000000000077"

    async def asyncSetUp(self):
        await super().asyncSetUp()
        self.setup(all_channels=True, chat_everyone=True, chat_history=20)
        self.name = await self.picture("Pickle pic", "1")
        await self.rule("pickle, gg")
        await asyncio.sleep(0.1)
        self.chat.extras.clear()
        self.before, self.asked, self.heard = self.everything(), len(self.model.asked), io.StringIO()
        h = logging.StreamHandler(self.heard)
        logging.getLogger().addHandler(h)
        self.addCleanup(logging.getLogger().removeHandler, h)
        self.level = logging.getLogger().level
        logging.getLogger().setLevel(logging.DEBUG)
        self.addCleanup(logging.getLogger().setLevel, self.level)

    def everything(self) -> str:
        """Every row of every table, but the times a rule went off."""
        db = self.app.db
        return json.dumps([[dict(r) for r in db.q(f"SELECT * FROM {t['name']}")] for t in db.q("SELECT name FROM sqlite_master WHERE type='table' AND name!='rate'")], default=str)

    async def overhears(self, content, channel=CHANNEL, parent=None, who=FRIEND, guild=None, bot=False):
        self.n += 1
        ch = mock.MagicMock(spec=discord.Thread) if parent else NS(id=int(channel))
        ch.id = int(channel)
        if parent:
            ch.parent_id = int(parent)
        n, me = len(self.chat.extras), NS(id=999)
        await FoxClient.on_message(NS(user=me, app=self.app), NS(id=self.n, guild=NS(id=int(guild or base_cfg().guild_id)), channel=ch, content=content, mentions=[],
                                                                     author=NS(id=int(who), name="zoe", display_name="Zoe Q", bot=bot)))
        await asyncio.sleep(0.05)
        return len(self.chat.extras) - n

    async def test_it_sends_what_the_rule_says_and_keeps_nothing(self):
        self.assertEqual(await self.overhears("that xylophone pickle had"), 1)
        self.assertEqual(len(self.chat.extras[-1]["files"]), 1)
        self.assertEqual(self.said()[-1], (str(self.n), ""))                    # under that message, without a word of its own
        self.assertEqual(await self.overhears("another xylophone"), 0)
        self.assertEqual(len(self.model.asked), self.asked)
        now = self.everything()
        for text in (now, self.heard.getvalue()):
            for word in ("xylophone", "zoe", "Zoe Q"):
                self.assertNotIn(word, text)
        fired = [json.loads(r["data"]) for r in self.app.db.q("SELECT data FROM audit WHERE kind='rule_fired'")]
        self.assertEqual(fired, [{"channel": CHANNEL, "rule": f"images/{self.name}.md"}])
        self.assertEqual(self.app.db.q("SELECT COUNT(*) AS n FROM chats WHERE text LIKE '%xylo%'")[0]["n"], 0)

    async def test_without_a_match_it_leaves_nothing_at_all(self):
        await self.overhears("a xylophone and pickleball, gg everyone")
        self.assertEqual((self.everything(), self.heard.getvalue().count("xylophone")), (self.before, 0))

    async def test_who_and_where_are_the_same_as_for_a_tag(self):
        self.app.db.save_thread("84", CHANNEL, "84", FRIEND)                    # a thread that isn't the queen's
        self.app.db.save_thread("85", CHANNEL, "85", FRIEND)                    # one of the queen's
        self.app.db.x("UPDATE threads SET court=1 WHERE thread_id='85'")
        self.assertEqual(await self.overhears("pickle", bot=True), 0)
        self.assertEqual(await self.overhears("pickle", guild="999999999999999999"), 0)
        with mock.patch.object(self.app.court, "handle", mock.AsyncMock()):
            for thread in ("84", "85"):
                self.assertEqual(await self.overhears("pickle", thread, CHANNEL), 0, thread)
        self.setup(paused=True)
        self.assertEqual(await self.overhears("pickle"), 0)
        self.setup(paused=False, chat_everyone=False)
        self.assertEqual(await self.overhears("pickle", who=STRANGER), 0)
        self.setup(chat_everyone=True, all_channels=False)
        self.assertEqual(await self.overhears("pickle", "300000000000000077"), 0)
        self.setup(all_channels=True)
        self.assertEqual(await self.overhears("pickle", "300000000000000077", who=STRANGER), 1)
        self.assertEqual(await self.overhears("pickle", self.THEIRS, CHANNEL), 1)                # somebody else's thread is a channel like any other

    async def test_not_too_often(self):
        self.assertEqual([await self.overhears(x) for x in ("pickle", "pickle", "about pickle", "GG")], [1, 0, 0, 0])
        self.assertEqual(await self.overhears("pickle", "300000000000000077"), 1)                # each channel on its own
        self.app.db.x("UPDATE rate SET ts=ts-61")
        self.assertEqual([await self.overhears(x) for x in ("about pickle", "gg")], [0, 1])      # in a sentence only after ten minutes
        self.app.db.x("UPDATE rate SET ts=ts-601")
        self.assertEqual(await self.overhears("about pickle"), 1)
        await self.hear("pickle", FRIEND, "pal")                                 # with a tag it always works
        self.assertEqual(len(self.chat.extras[-1]["files"]), 1)


for name in [n for n in dir(Said) if n.startswith("test_")]:
    setattr(Overheard, name, None)
for name in [n for n in dir(Pictures) if n.startswith("test_")]:
    setattr(Said, name, None)           # those run in test_chat
del Pictures

if __name__ == "__main__":
    unittest.main()
