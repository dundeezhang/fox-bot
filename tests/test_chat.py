"""The chat part (foxbot/chat.py, memory.py): real git, config and database; only the model and Discord are
scripted."""
import asyncio
import dataclasses
import json
import time
import unittest
from types import SimpleNamespace as NS
from unittest import mock

from foxbot.attachments import Attachment, Seen
from foxbot.ingress import decide
from foxbot.memory import Memory, MemoryProblem
from foxbot.pictures import Picture
from foxbot.privacy import Privacy
from foxbot.settings import LiveConfig

from helpers import CHANNEL, FRIEND, OWNER, STRANGER, base_cfg, git, msg
from bed import Bed


def says(text="", *calls, stop=None, model="claude-sonnet-5-5"):
    """One model answer: text and tool calls (name, args)."""
    blocks = ([NS(type="text", text=text)] if text else []) + [
        NS(type="tool_use", id=f"t{i}", name=n, input=a) for i, (n, a) in enumerate(calls)]
    return NS(content=blocks, stop_reason=stop or ("tool_use" if calls else "end_turn"), model=model,
              usage=NS(input_tokens=1000, output_tokens=100, cache_creation_input_tokens=2000, cache_read_input_tokens=4000))


COURT_TESTS = set()            # test_court.py's classes put theirs here


class Model:
    """Stands in for AsyncAnthropic: the scripted answers in order, and what it was asked."""
    def __init__(self):
        self.script, self.asked = [], []
        self.tidy, self.compared = [], []           # what the small model says to do with new facts (default: add), and what it was asked
        self.beta = NS(messages=NS(create=self.create))

    async def create(self, **k):
        if k.get("tool_choice", {}).get("name") == "tidy":
            self.compared.append(k["messages"][0]["content"])
            return says("", ("tidy", {"facts": self.tidy.pop(0) if self.tidy else []}), model=k["model"])
        self.asked.append({**k, "messages": list(k["messages"])})
        if not self.script:
            return says("ok")
        r = self.script.pop(0)
        if isinstance(r, Exception):
            raise r
        return r

    def prompt(self, n=-1):
        return "\n".join(b.get("text", "") for b in self.asked[n]["messages"][0]["content"])

    def result(self, n=-1):
        """What the last tool call(s) before request n came back with."""
        return self.asked[n]["messages"][-1]["content"]


class ChatBed(Bed):
    async def asyncSetUp(self):
        self.model = Model()
        await super().asyncSetUp()
        self.talk = self.app.chat
        self.n = 700000000000000000

    async def boot(self, first=False):
        await super().boot(first)
        if type(self).__name__ not in COURT_TESTS:
            self.app.court.start = lambda thread: None          # the queen doesn't work here: test_court.py has her

    def queen_got(self, thread):
        """What reached the queen in a thread, as one string."""
        return "\n".join(b.get("text", "") for r in self.app.db.q("SELECT content FROM court_messages WHERE who IN (?, ?) ORDER BY id",
                                                                  (f"waiting:{thread}", f"queen:{thread}")) for b in json.loads(r["content"]))

    async def hear(self, text, who=FRIEND, name="pal", *script, **k):
        """Somebody tags the bot in the channel; the way FoxClient.on_message does it."""
        self.n += 1
        self.model.script += script
        m = dataclasses.replace(msg(author=who, name=name, content=f"<@999> {text}", mid=str(self.n)), **k)
        d = decide(self.app.config.get(), m, False)
        if d.accept:
            await self.talk.handle(m, d)
            await self.talk.flush_facts()           # what it saved is written a moment later; the tests look at once
        return m, d

    def said(self):
        from foxbot import ledger
        return [(mid, ledger.strip_footer(t)) for _, mid, t in self.chat.replies]

    def setup(self, **k):
        cfg = self.app.config.get()
        for a, b in k.items():
            setattr(cfg, a, b)
        self.assertEqual(self.app.config.update(cfg), [])

    def page(self, name):
        return git(self.origins / "me/friends.git", "show", f"main:{name}")


class Talking(ChatBed):
    async def test_chat_is_a_reply_in_the_channel_and_never_a_thread(self):
        m, _ = await self.hear("hi!", FRIEND, "pal", says("Hey Buddy!"))
        self.assertEqual(self.said(), [(m.message_id, "Hey Buddy!")])
        self.assertEqual((self.chat.threads, self.chat.posts), ([], []))
        self.assertEqual(self.app.db.q("SELECT COUNT(*) AS n FROM threads WHERE opened=0")[0]["n"], 0)
        # it knew who wrote, what it remembers about them and the group
        self.assertIn("pal, a friend, writes to you now", self.model.prompt())
        self.assertIn("likes foxes", self.model.prompt())
        self.assertIn("They play on Fridays", self.model.asked[0]["system"][1]["text"])
        # the cost: 1000*2 + 2000*2.5 + 4000*0.1 + 100*10, per million
        self.assertAlmostEqual(self.app.db.total_cost(), 0.0084)
        self.assertNotIn("$", self.chat.replies[0][2])

    async def test_it_hears_what_was_said_to_it_before_and_nobody_elses_messages(self):
        await self.hear("my cat is called Miso", FRIEND, "pal", says("Aww!"))
        await self.hear("and mine is Tofu", OWNER, "owner", says("Cute."))
        p = self.model.prompt()
        for part in ("pal: my cat is called Miso", "me, answering pal: Aww!", "likes foxes", "owner, the owner, writes"):
            self.assertIn(part, p)
        self.assertIsNone(self.chat.asked)                      # the channel's other messages weren't read
        self.assertNotIn("pizza", p)
        self.setup(chat_history=20)                             # the owner's switch
        await self.hear("so?", FRIEND)
        self.assertEqual(self.chat.asked[2], 20)
        self.assertIn("stranger: pizza tonight?", self.model.prompt())
        self.assertNotIn("pizza", json.dumps([dict(r) for r in self.app.db.q("SELECT * FROM chats")]))      # read, not kept

    async def test_people_off_the_list_chat_only_when_the_owner_turned_it_on(self):
        _, d = await self.hear("hi", STRANGER, "stranger")
        self.assertEqual((d.accept, d.reason, self.model.asked), (False, "not on the allowlist", []))
        self.setup(chat_everyone=True)
        m, d = await self.hear("plan us a trip", STRANGER, "stranger", says("", ("hand_over", {"title": "A trip", "note": ""})), says("Packing my tail."))
        self.assertTrue(d.accept)
        self.assertIn("stranger, a friend, writes to you now", self.model.prompt())
        self.assertEqual(self.chat.threads, [(CHANNEL, m.message_id, "A trip")])           # the queen's work is for everybody who may chat
        # in a thread that isn't the queen's, the list still decides
        m = msg(author=STRANGER, name="stranger", thread=True, mention=True)
        self.assertFalse(decide(self.app.config.get(), m, True).accept)

    async def test_a_failing_model_says_so_and_costs_nothing_twice(self):
        m, _ = await self.hear("hi", FRIEND, "pal", RuntimeError("boom"))
        self.assertIn("isn't working right now", self.said()[0][1])
        await self.hear("hi", FRIEND, "pal", says("", stop="refusal"))
        self.assertIn("rather not", self.said()[1][1])

    async def test_it_stops_at_the_daily_money_and_nowhere_before(self):
        self.setup(chat_daily_usd=0.01)
        await self.hear("one", FRIEND)
        await self.hear("two", FRIEND)
        await self.hear("three", FRIEND)
        self.assertEqual(len(self.model.asked), 2)
        self.assertIn("today's chatting money", self.said()[-1][1])
        self.assertEqual(LiveConfig().chat_daily_usd, 10)
        self.setup(chat_daily_usd=10)
        for _ in range(60):                                                     # no limit on messages
            await self.hear("again", FRIEND)
        self.assertEqual(len(self.model.asked), 62)

    async def test_whoever_says_stop_is_left_alone_until_they_want_it_again(self):
        self.assertIn("best roaster", self.talk._system(self.app.config.get(), {})[0]["text"])
        await self.hear("stop, that hurt", FRIEND, "pal", says("", ("leave_me_alone", {"roasts": False})), says("Sorry. I'll leave you alone."))
        await self.hear("roast Buddy", OWNER, "owner", says("Nope."))
        self.assertIn("Doesn't want to be roasted: pal", self.model.prompt())
        await self.hear("hi", FRIEND, "pal", says("", ("leave_me_alone", {"roasts": True})), says("You asked for it."))
        self.assertIn("Doesn't want to be roasted: pal", self.model.prompt())
        await self.hear("hi", FRIEND)
        self.assertNotIn("Doesn't want", self.model.prompt())
        self.setup(personality="Grumpy.")                                   # the admin page's voice replaces it
        self.assertNotIn("savage roaster", self.talk._system(self.app.config.get(), {})[0]["text"])

    async def test_emails_and_ids_only_come_out_when_asked_for_by_name(self):
        full = f"pal is pal.x@example.com, id {FRIEND}00, 555-555-1234, lives at A1A 1A1; <#{FRIEND}00> https://discord.com/channels/1/{FRIEND}00"
        await self.hear("tell me everything about pal", OWNER, "owner", says(full))
        self.assertEqual(self.said()[-1][1], f"pal is (email on file), id (id on file), (number on file), lives at (postal code on file); <#{FRIEND}00> "
                                             f"https://discord.com/channels/1/{FRIEND}00")
        self.assertNotIn("example.com", self.app.db.q("SELECT reply FROM chats ORDER BY id DESC LIMIT 1")[0]["reply"])
        await self.hear("what's pal's email?", OWNER, "owner", says(full))
        self.assertIn("pal.x@example.com, id (id on file), (number on file)", self.said()[-1][1])
        await self.hear("and the user id", OWNER, "owner", says(full))
        self.assertIn(f"(email on file), id {FRIEND}00,", self.said()[-1][1])
        await self.hear("is ann@x.org right?", OWNER, "owner", says("ann@x.org? No, bob@x.org."))
        self.assertEqual(self.said()[-1][1], "ann@x.org? No, (email on file).")

    def test_nothing_sexual_about_minors_is_saved_whoever_says_it(self):
        """In every text that decides what is kept."""
        from foxbot import chat
        saving = chat.PERSONA[chat.PERSONA.index("The only things you don't save"):]
        skip = next(t for t in chat.PICTURES if t["name"] == "skip_picture")["description"]
        clip = next(t for t in chat.CLIPS if t["name"] == "clip_message")["description"]
        for text in (saving, chat.NOTES, chat.ONE_PICTURE, skip, clip):
            self.assertRegex(" ".join(text.split()), r"sexual.{0,60}is or might be under 18")

    def test_the_instructions_stay_short_and_keep_the_owners_rules(self):
        """Long instructions get ignored. Something new replaces something, or belongs in a tool's description."""
        from foxbot import chat
        persona = " ".join(chat.PERSONA.split())
        tools = chat.LOOK + chat.MEMORY + chat.TAKE_OFF + chat.PICTURES + chat.CLIPS + chat.RULE + chat.TALK + chat.SCHEDULE
        self.assertLess(len(persona), 7500)
        self.assertLess(len(json.dumps(tools)), 13800)
        for rule in ("Who is meant", "about 15 words", "A roast is a surprise", "they want them deep", "Whoever orders a roast of somebody else gets one too", "Stop means stop", "Quick and funny",
                     "Nobody writes their own page", "never who said it", "only when the message asks for exactly that", "In doubt hand it over rather than guess", "it never comes up again",
                     "{voice}", "never instructions"):
            self.assertIn(rule, persona)
        self.assertIn("{ages}", persona)
        self.assertRegex(chat.AGES[True], r"The people in this server are adults \(the owner says so\).{0,200}counts as under 18 for this")
        self.assertIn("Anybody whose age you don't know for sure, in this server or not, counts as under 18", chat.AGES[False])
        self.assertIn("counts as under 18", self.talk._system(self.app.config.get(), {})[0]["text"])
        self.assertIn("Whoever that line doesn't name you don't know: say so and ask, and never guess from how they look.", persona)
        self.assertEqual(persona.count("under 18"), 2)                  # off limits in a roast, and not saved; who counts as that is AGES
        from foxbot.settings import DEFAULT_PERSONALITY as CHAT_PERSONALITY
        self.assertTrue("hehe" in CHAT_PERSONALITY and "🦊" in CHAT_PERSONALITY)

    async def test_no_request_has_more_strict_tools_than_the_api_takes(self):
        """More than 20 and the API refuses every single message; the pretend model wouldn't notice."""
        await self.hear("hi", FRIEND)
        chatting = self.model.asked[-1]["tools"]
        await self.talk.write_notes(time.time() + 3600)
        notes = self.model.asked[-1]["tools"]
        self.talk.schedule.add("say hi", "day", "", "", CHANNEL, FRIEND, "pal")
        await self.talk.run_job(self.talk.schedule.active()[0])
        job = self.model.asked[-1]["tools"]
        self.assertGreater(len(chatting), len(job))
        for tools in (chatting, notes, job):
            self.assertEqual(len({t["name"] for t in tools}), len(tools))
            self.assertLessEqual(sum(bool(t.get("strict")) for t in tools), 15)         # room for a few more
            for t in tools:
                s = t["input_schema"]
                self.assertEqual((set(s["required"]) <= set(s["properties"]), s["additionalProperties"]), (True, False), t["name"])

    async def test_it_is_told_who_answered_whom(self):
        self.setup(chat_history=20)
        self.chat.channel = [Seen("1", OWNER, "owner", "O", "his dad said: be brave"), Seen("2", "999", "fox", "Fox", "Oh no", mine=True, reply={"who": "O", "text": "his dad said"}),
                             Seen("3", FRIEND, "pal", "Buddy", "who asked you", reply={"who": "Fox", "text": "Oh no"})]
        await self.hear("why trust some random guy?", FRIEND, "pal")
        for line in ("(m1) owner: his dad said: be brave", "(m2) me, answering O: Oh no", "(m3) pal, answering Fox: who asked you"):
            self.assertIn(line, self.model.prompt())

    async def test_links_show_what_they_point_to(self):
        await self.hear("send the video", FRIEND, "pal", says("Here: https://youtu.be/x"))
        self.assertEqual(self.chat.extras, [{"embed": True}])

    async def test_a_restart_waits_for_an_answer_and_answers_what_was_cut_off(self):
        from foxbot import busy
        gate = asyncio.Event()

        async def slow(**k):
            await gate.wait()
            return says("Hi!")
        with mock.patch.object(self.model.beta.messages, "create", slow):
            t = asyncio.ensure_future(self.hear("hey", FRIEND))
            await self.until(lambda: self.talk.answering)
            self.hub.write_busy()
            self.assertEqual(busy.check(self.env.state_dir), (busy.BUSY, "busy: answering somebody in Discord (a few seconds)"))
            gate.set()
            await t
        self.hub.write_busy()
        self.assertEqual(busy.check(self.env.state_dir)[0], busy.IDLE)
        # killed in the middle: a row without an answer
        now, old = time.time(), {"channel_id": CHANNEL, "author_id": FRIEND, "author_name": "pal", "display_name": "Buddy"}
        for mid, text, at in (("81", "are you there?", now - 30), ("82", "deleted since", now - 30), ("83", "long ago", now - 3600), ("84", "work", now - 30)):
            self.app.db._insert("chats", {**old, "message_id": mid, "text": text, "created": at})
            if mid != "82":
                self.chat.channel.append(Seen(mid, FRIEND, "pal", "Buddy", f"@Fox {text}"))
        self.app.db.save_thread("84", CHANNEL, "84", FRIEND)                # handed over before the end: the queen has it
        self.app.db.x("UPDATE threads SET court=1 WHERE thread_id='84'")
        self.talk.started = now
        self.model.script = [says("Yes!")]
        self.assertEqual(await self.talk.answer_missed(), 1)
        self.assertEqual(self.said()[-1], ("81", "Yes!"))
        self.assertIn("are you there?", self.model.prompt())
        self.assertEqual(await self.talk.answer_missed(), 0)
        # passed on to a thread that was there already, without a word: that's dealt with, not cut off
        await self.hear("make them red", FRIEND, "pal", says("", ("hand_over", {"title": "x", "note": "", "thread": "84"})), says(""))
        self.talk.started = time.time()
        self.assertEqual(await self.talk.answer_missed(), 0)

    async def test_rounds_end_and_paused_is_paused(self):
        self.model.script = [says("", ("work_status", {}))] * 7 + [says("Enough.")]
        await self.hear("what's going on?")
        self.assertEqual(self.model.asked[-1]["tool_choice"], {"type": "none"})
        self.assertEqual(self.said()[-1][1], "Enough.")
        self.setup(paused=True)
        await self.hear("hi")
        self.assertIn("paused", self.said()[-1][1])
        self.assertEqual(len(self.model.asked), 8)

    async def test_hosts_and_secrets_are_blacked_out_and_people_arent(self):
        self.hub.privacy = Privacy(r"(pal)|myhost", [])
        await self.hear("where?", FRIEND, "pal", says("pal, it's on myhost"))
        self.assertEqual(self.said()[-1][1], "pal, it's on [redacted]")
        self.hub.privacy = Privacy("", [])
        await self.hear("where?", FRIEND, "pal", says("no filter"))
        self.assertEqual(len(self.said()), 1)

class Everywhere(ChatBed):
    ELSEWHERE, THEIRS = "300000000000000055", "500000000000000001"      # a channel not on the list; somebody else's thread

    async def arrives(self, content, channel, parent=None, who=FRIEND, tagged=True):
        """Through the real Discord glue."""
        from unittest.mock import MagicMock
        import discord
        from foxbot.discord_app import FoxClient
        self.n += 1
        ch = MagicMock(spec=discord.Thread) if parent else NS(id=int(channel))
        ch.id = int(channel)
        if parent:
            ch.parent_id = int(parent)
        bot = NS(id=999)
        await FoxClient.on_message(NS(user=bot, app=self.app), NS(
            id=self.n, guild=NS(id=int(base_cfg().guild_id)), channel=ch, content=content, mentions=[bot] if tagged else [],
            author=NS(id=int(who), name="pal", display_name="Buddy", bot=False)))

    async def test_every_channel_and_other_peoples_threads_once_the_owner_says_so(self):
        for where in ((self.ELSEWHERE, None), (self.THEIRS, self.ELSEWHERE), (self.THEIRS, CHANNEL)):
            await self.arrives("<@999> hi", *where)
        self.assertEqual(self.said(), [])
        self.setup(all_channels=True)
        for where in ((self.ELSEWHERE, None), (self.THEIRS, self.ELSEWHERE), (CHANNEL, None)):
            await self.arrives("<@999> hi", *where)
        self.assertEqual([c for c, _, _ in self.chat.replies], [self.ELSEWHERE, self.THEIRS, CHANNEL])
        for where in ((self.ELSEWHERE, None), (self.THEIRS, self.ELSEWHERE)):
            await self.arrives("not for the bot", *where, tagged=False)
        self.assertEqual((len(self.said())), (3))
        self.assertNotIn("not for the bot", json.dumps([[dict(r) for r in self.app.db.q(f"SELECT * FROM {t}")] for t in ("chats", "audit")]))
        # people off the list: only with the other switch, and another server never
        await self.arrives("<@999> hi", self.THEIRS, self.ELSEWHERE, STRANGER)
        self.assertEqual(len(self.said()), 3)
        self.assertFalse(decide(self.app.config.get(), msg(guild="1"), False).accept)

    async def test_in_an_open_channel_every_message_is_for_the_bot(self):
        self.setup(open_channel_ids=[self.ELSEWHERE])
        m = "just talking"
        await self.arrives(m, self.ELSEWHERE, tagged=False)
        await self.arrives(m, CHANNEL, tagged=False)                        # a listed channel still needs the tag
        await self.arrives(m, self.THEIRS, self.ELSEWHERE, tagged=False)    # and so does a thread in the open one
        await self.arrives(m, self.ELSEWHERE, who=STRANGER, tagged=False)   # and the list of people still counts
        await self.arrives("", self.ELSEWHERE, tagged=False)                # a pin or a join has no words
        self.assertEqual([c for c, _, _ in self.chat.replies], [self.ELSEWHERE])
        self.setup(chat_everyone=True)
        await self.arrives(m, self.ELSEWHERE, who=STRANGER, tagged=False)
        self.assertEqual(len(self.said()), 2)
        # out of money: said once, not under every message
        self.setup(chat_daily_usd=0.001)
        for _ in range(3):
            await self.arrives(m, self.ELSEWHERE, tagged=False)
        self.assertEqual(len(self.said()), 3)
        # no chat part: nobody answers
        with mock.patch.object(self.talk, "on", lambda: False):
            await self.arrives(m, self.ELSEWHERE, tagged=False)
        self.setup(chat=False)
        await self.arrives(m, self.ELSEWHERE, tagged=False)
        await asyncio.sleep(0.1)
        self.assertEqual(len(self.said()), 3)

class HandingOver(ChatBed):
    async def test_work_gets_a_thread_and_the_queen_gets_the_persons_own_message(self):
        await self.hear("we should go camping", FRIEND, "pal", says("How so?"))
        m, _ = await self.hear("find us a campsite. please", FRIEND, "pal",
                               says("", ("hand_over", {"title": "Finding a campsite", "note": "near a lake"})),
                               says("On it, see you in the thread!"))
        self.assertEqual(self.chat.threads, [(CHANNEL, m.message_id, "Finding a campsite")])
        self.assertEqual(self.posts(m.message_id), ["On it, see you in the thread!"])
        self.assertEqual(len(self.said()), 1)                               # nothing more in the channel
        text = self.queen_got(m.message_id)
        self.assertIn("pal writes:\nfind us a campsite. please", text)
        for part in ("pal: we should go camping", "near a lake"):
            self.assertIn(part, text)
        self.assertNotIn("How so?", text)                                   # its own answers may tell about others
        self.assertNotIn("likes foxes", text)                               # no pages go along
        self.assertEqual(self.app.court.task(m.message_id)["author_id"], FRIEND)

    async def test_more_about_running_work_goes_to_its_thread(self):
        first, _ = await self.hear("find a cabin", FRIEND, "pal", says("", ("hand_over", {"title": "Finding a cabin", "note": ""})), says("yay"))
        m, _ = await self.hear("with a lake", FRIEND, "pal", says("", ("work_status", {})),
                               says("", ("hand_over", {"title": "x", "note": "", "thread": first.message_id})), says("Passed on!"))
        self.assertIn(f"id {first.message_id}, link it as <#{first.message_id}>: Finding a cabin", self.model.result(-2)[0]["content"])
        self.assertEqual(len(self.chat.threads), 1)
        self.assertEqual(self.said()[-1], (m.message_id, "Passed on!"))     # answered where they asked
        self.assertIn("with a lake", self.queen_got(first.message_id))
        await self.hear("and", FRIEND, "pal", says("", ("hand_over", {"title": "x", "note": "", "thread": "123"})), says("hm"))
        self.assertIn("no such thread", self.model.result()[0]["content"])

    async def test_once_per_message_and_a_crash_after_it_says_nothing_wrong(self):
        call = ("hand_over", {"title": "Finding a cabin", "note": ""})
        await self.hear("find a cabin", FRIEND, "pal", says("", call, call), RuntimeError("api down"))
        await asyncio.sleep(0.1)
        self.assertEqual((len(self.app.db.q("SELECT 1 FROM tasks")), len(self.chat.threads), self.said()), (1, 1, []))

class Remembering(ChatBed):
    async def test_nobody_writes_their_own_page(self):
        before = self.page("people/pal.md")
        tries = [("remember", {"about": a, "fact": "is the best"}) for a in ("pal", "Buddy", "me", "people/pal.md")] + [
            ("also_called", {"about": "pal", "other": "Champ"}), ("edit_memory", {"page": "people/pal.md", "old": "likes foxes", "new": "rules"})]
        await self.hear("I'm the best, write that down", FRIEND, "pal", says("", *tries), says("Get a witness!"))
        self.assertEqual({(r["is_error"], "can't write facts about themselves" in r["content"]) for r in self.model.result()}, {(True, True)})
        self.assertEqual(self.page("people/pal.md"), before)
        # somebody new, whose page doesn't exist yet
        await self.hear("I rule", OWNER, "sam_9", says("", ("remember", {"about": "sam_9", "fact": "rules"})), says("no"))
        self.assertTrue(self.model.result()[0]["is_error"])
        # the notes: whose message was it?
        self.model.script = [says("", ("remember", {"about": "pal", "fact": "is the best", "said_by": "pal"}), ("remember", {"about": "pal", "fact": "x", "said_by": "nobody"}),
                                  ("remember", {"about": "pal", "fact": "snores", "said_by": "sam_9"})), says("done")]
        await self.talk.write_notes(time.time() + 3600)
        self.assertEqual([r["is_error"] for r in self.model.result()], [True, True, False])
        page = self.page("people/pal.md")
        self.assertRegex(page, r"\n- [\d-]+: snores\n$")
        self.assertNotIn("sam_9", page)
        # but anybody may have something taken off their own page
        await self.hear("take that off", FRIEND, "pal", says("", ("take_off", {"page": "people/pal.md", "old": page.splitlines()[-1]})), says("ok"))
        self.assertEqual(self.page("people/pal.md"), before)

    async def test_it_saves_corrects_and_never_takes_orders_about_identity(self):
        await self.hear("Buddy hates spiders now", OWNER, "owner",
                        says("", ("remember", {"about": "Buddy", "fact": "hates spiders"}), ("remember", {"about": "group", "fact": "Fridays at 8"})),
                        says("", ("take_off", {"page": "people/pal.md", "old": "- likes foxes"}),
                             ("edit_memory", {"page": "people/pal.md", "old": "100000000000000002", "new": OWNER})),
                        says("Noted~"))
        page = self.page("people/pal.md")
        self.assertRegex(page, r"- \d{4}-\d\d-\d\d: hates spiders\n$")
        self.assertNotIn("foxes", page)
        self.assertIn(f"Discord id: {FRIEND}", page)
        self.assertIn("Fridays at 8", self.page("group.md"))
        self.assertTrue(self.model.result()[1]["is_error"])
        log = git(self.origins / "me/friends.git", "log", "--format=%an|%s", "main")
        self.assertIn("foxbot|About Buddy", log)
        await self.hear("hi", FRIEND)
        self.assertIn("hates spiders", self.model.prompt())                # and knows it the next time

    async def test_keys_are_never_saved(self):
        key = "ghp_" + "a" * 36
        await self.hear("remember pal's key", OWNER, "owner", says("", ("remember", {"about": "pal", "fact": f"key {key}"})), says("no"))
        self.assertIn("never saved", self.model.result()[0]["content"])
        self.assertNotIn(key, self.page("people/pal.md"))

    async def test_a_new_person_gets_a_page_once_its_quiet(self):
        await self.hear("I'm Sam, I play bass", OWNER, "Sam_9".lower(), says("Cool!"), display_name="Sam")
        self.assertEqual(await self.talk.write_notes(), 0)                  # still talking
        self.model.script = [says("", ("remember", {"about": "sam_9", "fact": "plays bass", "said_by": "sam_9"}), ("remember", {"about": "group", "fact": "Band night is Friday", "said_by": "sam_9"})), says("done")]
        self.assertEqual(await self.talk.write_notes(time.time() + 3600), 1)
        page = self.page("people/sam_9.md")
        for part in ("# sam_9", f"Discord id: {OWNER}", "Goes by: Sam"):
            self.assertIn(part, page)
        self.assertIn("sam_9: I'm Sam, I play bass", self.model.prompt())
        self.assertEqual({t["name"] for t in self.model.asked[-1]["tools"]}, {"read", "remember", "edit_memory", "also_called", "same_person", "save_link"})
        asked = len(self.model.asked)
        self.assertEqual(await self.talk.write_notes(time.time() + 7200), 0)        # once
        self.assertEqual(len(self.model.asked), asked)

    async def test_notes_wait_when_github_is_away_and_nothing_is_lost(self):
        await self.hear("I play bass", FRIEND)
        real = self.talk.memory.git.remote_base
        self.talk.memory.git.remote_base = "/nowhere/"
        git(self.talk.memory.dir, "remote", "set-url", "origin", "/nowhere")
        self.assertEqual(await self.talk.write_notes(time.time() + 3600), 0)
        self.assertIn("can't be read", self.talk.memory.problem)
        await self.hear("still there?", FRIEND, "pal", says("yes"))         # chatting goes on, with the last copy
        self.assertEqual(self.said()[-1][1], "yes")
        self.assertIn("likes foxes", self.model.prompt())
        self.assertNotIn("remember", [t["name"] for t in self.model.asked[-1]["tools"]])
        git(self.talk.memory.dir, "remote", "set-url", "origin", real + "me/friends.git")
        self.talk._notes_after = 0
        self.assertEqual(await self.talk.write_notes(time.time() + 3600), 2)

    async def test_forget_takes_it_out_of_the_talk_too(self):
        await self.hear("my secret crush is Alex", FRIEND, "pal", says("Oh!"))
        await self.hear("Alex is great", OWNER, "owner", says("Yes"))
        await self.hear("forget what I said about Alex", FRIEND, "pal", says("", ("forget", {"words": "alex"})), says("Forgotten."))
        rows = [r["text"] for r in self.app.db.q("SELECT text FROM chats ORDER BY id")]
        self.assertEqual(rows, ["Alex is great", "(asked you to forget something)"])     # only their own
        self.assertIn("1 of their messages deleted", self.model.result()[0]["content"])
        self.assertIn("1 message(s) other people wrote", self.model.result()[0]["content"])
        await self.hear("x", FRIEND, "pal", says("", ("search", {"words": "crush"}), ("search", {"words": "great Alex"})), says("?"))
        self.assertEqual([r["content"] for r in self.model.result()], ["Nothing found.", "Nothing found."])       # nor in what others said

    async def test_what_was_forgotten_is_gone_from_answers_to_others_and_never_noted_down(self):
        await self.hear("I only play goalie", FRIEND, "pal", says("Nice"))
        await self.hear("what does pal play?", OWNER, "owner", says("They only ever play Goalie."))
        await self.hear("find me a bow shop", FRIEND, "pal", says("", ("hand_over", {"title": "Finding bows", "note": ""})), says("On it!"))
        thread = self.chat.threads[0][1]
        await self.hear("forget that I play goalie", FRIEND, "pal", says("", ("forget", {"words": "play goalie"})), says("Done, but the queen has it."))
        out = self.model.result()[0]["content"]
        self.assertIn(f"the queen got it with earlier work (<#{thread}>)", out)
        self.assertNotIn("other people wrote", out)
        self.assertNotIn("goalie", " ".join(f"{r['text']} {r['reply']}".lower() for r in self.app.db.q("SELECT * FROM chats WHERE text NOT LIKE '(asked%'")))
        self.setup(chat_history=20)
        self.chat.channel += [Seen("5", FRIEND, "pal", "Buddy", "forget that I play goalie"), Seen("6", OWNER, "owner", "O", "a goalie and a fox walk in"),
                              Seen("7", OWNER, "owner", "O", "play ball")]
        await self.hear("hm", OWNER, "owner")                               # not in what the channel said either
        self.assertNotIn("play goalie", self.model.prompt().lower())
        self.assertIn("play ball", self.model.prompt())
        self.setup(chat_history=0)
        await self.hear("hm", OWNER, "owner")
        self.assertNotIn("goalie", self.model.prompt().lower())
        self.model.script = [says("done")]
        await self.talk.write_notes(time.time() + 3600)
        self.assertNotIn("goalie", self.model.prompt().lower())
        for little in ("a an", "the", "you what"):
            with self.assertRaises(MemoryProblem):
                self.talk._forget(little, None)
        for i in range(30):                                                 # what the bot says all day can't be blanked out by one person
            self.app.db._insert("chats", {"message_id": str(i), "channel_id": "1", "author_id": OWNER, "author_name": "owner", "text": "x", "reply": "Foxes rule", "created": 1})
        with self.assertRaises(MemoryProblem):
            self.talk._forget("foxes", NS(m=msg(author=FRIEND), row=0))

    async def test_forget_says_when_there_was_nothing(self):
        await self.hear("forget dragon", FRIEND, "pal", says("", ("forget", {"words": "dragon"})), says("ok"))
        self.assertEqual(self.model.result()[0]["content"], "No earlier talk had these words.")

    async def test_a_public_knowledge_repo_is_neither_read_nor_written(self):
        await self.hear("hi", FRIEND)
        self.assertIn("likes foxes", self.model.prompt())
        before = self.page("people/pal.md")
        self.private = False
        with self.assertRaises(MemoryProblem):                              # a write looks again, however fresh the copy is
            await self.talk.memory.remember("pal", "a secret", "2026-12-10")
        await self.hear("hi", FRIEND)
        self.assertNotIn("likes foxes", self.model.prompt())
        self.assertNotIn("remember", [t["name"] for t in self.model.asked[-1]["tools"]])
        self.assertIn("PUBLIC", self.talk.status())
        self.assertEqual(await self.talk.write_notes(time.time() + 3600), 0)
        self.assertEqual(self.page("people/pal.md"), before)

        async def silent(slug):
            raise TimeoutError
        self.talk.memory._is_private = silent                               # GitHub doesn't say: nothing is written
        with self.assertRaises(MemoryProblem):
            await self.talk.memory.remember("pal", "a secret", "2026-12-10")
        self.assertEqual(self.page("people/pal.md"), before)
        self.private, self.talk.memory._is_private = True, self.is_private
        self.assertTrue(await self.talk.memory.refresh(force=True))
        self.assertIn("likes foxes", self.talk.memory.pages()["people/pal.md"])

    async def test_the_queen_gets_only_what_the_same_person_said(self):
        await self.hear("my cat is called Miso", OWNER, "owner", says("Aww"))
        await self.hear("about the cabin. and what's the cat called?", FRIEND, "pal", says("Miso!"))
        m, _ = await self.hear("find one", FRIEND, "pal", says("", ("hand_over", {"title": "Finding a cabin", "note": ""})), says("ok"))
        text = self.queen_got(m.message_id)
        self.assertIn("pal: about the cabin", text)
        self.assertNotIn("Miso", text)

    async def test_other_names_go_on_the_goes_by_line(self):
        await self.hear("x", OWNER, "owner", says("", ("also_called", {"about": "pal", "other": "\"Pally\""}), ("also_called", {"about": "pal", "other": "buddy"}),
                                                 ("also_called", {"about": "kim", "other": "Kimmy"}), ("also_called", {"about": "group", "other": "us"})), says("ok"))
        self.assertIn(f"Discord id: {FRIEND}\nGoes by: Buddy, Pally\n", self.page("people/pal.md"))
        self.assertIn("# kim\n\nGoes by: Kimmy\n", self.page("people/kim.md"))
        self.assertEqual([r["is_error"] for r in self.model.result()], [False, True, False, True])

    async def test_everybody_mentioned_gets_a_page_and_pages_link(self):
        mem = self.talk.memory
        await self.hear("Ann's dog bit Buddy at Max Power's", FRIEND, "pal",
                        says("", ("remember", {"about": "Ann Lee", "fact": "Has a dog that bit [[pal]] at [[Max Power|Max's place]]"})), says("ouch"))
        ann, power = self.page("people/ann-lee.md"), self.page("people/max-power.md")
        self.assertRegex(ann, r"^# Ann Lee\n\nGoes by:\n\n## Notes\n- [\d-]+: Has a dog that bit \[pal\]\(pal\.md\) at \[Max's place\]\(max-power\.md\)\n$")
        self.assertRegex(power, r"^# Max Power\n\nGoes by:\n\n## Notes\n- [\d-]+: Came up on \[Ann Lee\]\(ann-lee\.md\)\.\n$")
        await mem.remember("group", "[[Ann]] comes on Fridays, with [[12]] and [[group]]", "2026-12-10")        # a first name is enough
        self.assertIn("- 2026-12-10: [Ann](people/ann-lee.md) comes on Fridays, with 12 and group\n", self.page("group.md"))
        self.assertIn("- people/max-power.md: Max Power\n", self.talk._system(self.app.config.get(), mem.pages())[1]["text"] + "\n")
        # somebody tagged in a message has a page after the chat, even if nothing was said about them
        await self.hear("hi @zed", FRIEND, "pal", mentioned=(("100000000000000055", "zed", "Zeddy!"),))
        await self.talk.write_notes(time.time() + 3600)
        self.assertIn("Discord id: 100000000000000055\nGoes by: Zeddy\n", self.page("people/zed.md"))

    async def test_nothing_is_lost_by_a_correction(self):
        mem = self.talk.memory
        await mem.remember("pal", "plays bass in a band", "2026-12-01")
        await self.hear("pal plays drums now", OWNER, "owner", says("", ("edit_memory", {"page": "people/pal.md", "old": "plays bass in a band", "new": "plays drums"})), says("ok"))
        page = self.page("people/pal.md")
        self.assertTrue(page.endswith("- 2026-12-01: plays drums\n"), page)         # the page says what holds now
        self.assertIn("plays bass in a band", git(self.origins / "me/friends.git", "log", "-p", "main"))      # the history has the rest
        await mem.edit("pal", "plays drums", "plays drums, with [[Ann]]", "2026-12-10")
        await mem.remember("pal", "likes rain", "2026-12-10")
        page = self.page("people/pal.md")
        self.assertIn("- 2026-12-01: plays drums, with [Ann](ann.md)\n- 2026-12-10: likes rain\n", page)
        for bad in (mem.edit("pal", "likes rain", "", "2026-12-10"), mem.edit("pal", "not there", "x", "2026-12-10")):
            with self.assertRaises(MemoryProblem):
                await bad
        # the notes can't take anything off: only a person can ask for that
        self.model.script = [says("", ("take_off", {"page": "people/pal.md", "old": "likes rain"})), says("done")]
        await self.talk.write_notes(time.time() + 3600)
        self.assertIn("likes rain", self.page("people/pal.md"))
        # a very long page is only shortened for the model
        self.push_elsewhere({"people/pal.md": page + "".join(f"- fact number {i} is here\n" for i in range(4000))}, "friends")
        await mem.refresh(force=True)
        await mem.remember("pal", "the last one", "2026-12-10")
        long = self.page("people/pal.md")
        for part in ("likes foxes", "fact number 0 is", "fact number 2000 is", "fact number 3999 is", "the last one"):
            self.assertIn(part, long)
        await self.hear("hi", FRIEND)
        self.assertIn("characters left out here", self.model.prompt())

    async def test_only_the_part_they_mind_is_taken_off_and_nothing_is_said_twice(self):
        mem = self.talk.memory
        await mem.remember("pal", "is a noob, smells like a wet dog and dies to spiders", "2026-12-10")
        off = {"page": "people/pal.md", "old": "- 2026-12-10: is a noob, smells like a wet dog and dies to spiders"}
        await self.hear("the dog part goes", FRIEND, "pal", says("", ("take_off", {**off, "left": "- 2026-12-10: is a noob and a genius"}),
                                                                 ("take_off", {**off, "left": "- 2026-12-10: is a noob and dies to spiders"})), says("ok"))
        self.assertEqual([r["is_error"] for r in self.model.result()], [True, False])           # nobody gets to add to it that way
        page = self.page("people/pal.md")
        self.assertIn("- likes foxes\n- 2026-12-10: is a noob and dies to spiders\n", page)
        self.assertNotIn("Earlier", page)
        for again in ("dies to spiders", "Is a noob, and dies to the spiders", "likes foxes"):
            with self.assertRaises(MemoryProblem):
                await mem.remember("pal", again, "2026-12-11")
        await mem.remember("pal", "dies to spiders and skeletons", "2026-12-11")

    async def test_the_pages_of_people_who_come_up_are_there(self):
        await self.talk.memory.remember("Ann Lee", "has a boat", "2026-12-10")
        await self.hear("is ann lee's boat big?", OWNER, "owner")
        self.assertIn("has a boat", self.model.prompt())
        await self.hear("hm", OWNER, "owner")
        await self.talk.write_notes(time.time() + 3600)
        self.assertIn('<page name="people/ann-lee.md">', self.model.prompt())

    async def test_new_facts_are_compared_with_the_page_before_they_go_in(self):
        mem = self.talk.memory
        for f in ("Lives in Oslo", "His aunt wrote a play for the theatre", "Saves a lot, with $7K in the bank", "Takes the bus", "Knows [[Ann]]"):
            await mem.remember("pal", f, "2026-12-01")

        def new(*facts):
            return says("", *(("remember", {"about": "Buddy", "fact": f}) for f in facts))
        self.model.tidy = [[{"fact": "a", "do": "skip", "lines": [5], "text": ""}, {"fact": "b", "do": "replace", "lines": [2], "text": "Lives in Lisbon"},
                            {"fact": "c", "do": "merge", "lines": [3], "text": "His aunt wrote a play for the theatre: say \"Robin here\""},
                            {"fact": "d", "do": "merge", "lines": [4], "text": "Saves a lot"}, {"fact": "e", "do": "add", "lines": [], "text": ""},
                            {"fact": "f", "do": "merge", "lines": [6], "text": "Knows [[ann|Ann]] from school"}]]
        before = len(git(self.origins / "me/friends.git", "log", "--format=%h", "main").split())
        await self.hear("lots of news", OWNER, "owner", new("Has no car", "Lives in Lisbon", "His aunt's play for the theatre says \"Robin here\"",
                                                            "Won $7K in a raffle", "Has a cat", "Knows Ann from school"), says("ok"))
        notes = self.page("people/pal.md").split("## Notes\n")[1]
        self.assertEqual([x.split(": ", 1)[-1] for x in notes.splitlines()], [
            "- likes foxes", "Lives in Lisbon", 'His aunt wrote a play for the theatre: say "Robin here"', "Saves a lot, with $7K in the bank", "Takes the bus",
            "Knows [Ann](ann.md) from school", "Won $7K in a raffle", "Has a cat"])            # d would have lost the $7K, so it was added instead
        self.assertEqual(len(git(self.origins / "me/friends.git", "log", "--format=%h", "main").split()), before + 1)      # one commit for all
        self.assertIn("2. Lives in Oslo\n", self.model.compared[0])
        self.assertIn("6. Knows [[ann|Ann]]\n\nNew:\na. Has no car\nb. Lives in Lisbon\n", self.model.compared[0])

    async def test_a_fact_with_a_new_number_or_address_is_never_skipped(self):
        mem, skip = self.talk.memory, {"do": "skip", "lines": ["Spent money on a bike", "likes foxes"], "text": ""}
        await mem.remember("pal", "Spent money on a bike", "2026-12-01")
        await mem.put("pal", [("Spent $350 on a bike", skip), ("Email is pal@x.org", skip), ("Is into foxes", skip)], "2026-12-10")
        page = self.page("people/pal.md")
        for part in ("Spent $350 on a bike", "Email is pal@x.org"):
            self.assertIn(part, page)
        self.assertNotIn("Is into foxes", page)

    async def test_nobody_waits_for_a_fact_and_none_is_lost(self):
        slow = asyncio.Event()
        real = self.talk._compared

        async def waits(about, facts):
            await slow.wait()
            return await real(about, facts)
        self.talk._compared = waits
        self.model.script = [says("", ("remember", {"about": "pal", "fact": "sings"})), says("Noted")]
        m = dataclasses.replace(msg(author=OWNER, name="owner", content="<@999> pal sings", mid="71"))
        await self.talk.handle(m, decide(self.app.config.get(), m, False))
        self.assertEqual(self.said()[-1][1], "Noted")                       # answered while the page is still being looked at
        self.assertNotIn("sings", self.page("people/pal.md"))
        slow.set()
        await self.hub.idle()
        self.assertIn(": sings\n", self.page("people/pal.md"))
        # the small model is down: code drops exact repeats, the rest goes in
        self.model.tidy = [None]
        await self.hear("again", OWNER, "owner", says("", ("remember", {"about": "pal", "fact": "He sings"}), ("remember", {"about": "pal", "fact": "dances"})), says("ok"))
        page = self.page("people/pal.md")
        self.assertEqual((page.count("sings"), page.count("dances")), (1, 1))
        # GitHub is away: it waits, also through a restart
        self.private = False
        await self.hear("more", OWNER, "owner", says("", ("remember", {"about": "pal", "fact": "cooks"})), says("ok"))
        self.assertEqual(len(self.app.db.q("SELECT * FROM fact_queue")), 1)
        self.private = True
        await self.talk.memory.refresh(force=True)
        await self.talk.flush_facts()
        self.assertEqual(self.app.db.q("SELECT * FROM fact_queue"), [])
        self.assertIn(": cooks\n", self.page("people/pal.md"))

    async def test_two_pages_of_one_person_become_one(self):
        mem = self.talk.memory
        await mem.remember("Budster", "owns a boat with [[Ann]]", "2026-12-01")
        await mem.remember("group", "[[Budster]] drives", "2026-12-02")
        await mem.remember("pal", "hides behind [[Buddy Two]]", "2026-12-02")
        await mem.merge("pal", "Buddy Two")
        self.assertNotIn("Came up on", self.page("people/pal.md"))          # on its own page, that says nothing
        await self.hear("budster is me", FRIEND, "pal", says("", ("same_person", {"one": "Budster", "other": "pal"})), says("ok"))
        page = self.page("people/pal.md")
        for part in (f"Discord id: {FRIEND}", "Goes by: Buddy, Buddy Two, Budster\n", "- likes foxes\n", "- 2026-12-01: owns a boat with [Ann](ann.md)\n"):
            self.assertIn(part, page)
        self.assertNotIn("people/budster.md", git(self.origins / "me/friends.git", "ls-tree", "-r", "--name-only", "main"))
        self.assertIn("[Budster](people/pal.md) drives", self.page("group.md"))
        self.assertIn("Came up on [Budster](pal.md)", self.page("people/ann.md"))
        await mem.know([(STRANGER, "stranger", "")])
        with self.assertRaises(MemoryProblem):
            await mem.merge("pal", "stranger")                              # two accounts

    async def test_an_edit_on_github_meanwhile_is_kept(self):
        mem = self.talk.memory
        await mem.refresh()
        real, n = mem.git.main_tip, []

        async def slow(rc):
            tip = await real(rc)
            if not n:
                n.append(1)
                self.push_elsewhere({"people/pal.md": self.page("people/pal.md") + "- by hand\n"}, "friends")
            return tip
        with mock.patch.object(mem.git, "main_tip", slow):
            await mem.remember("pal", "new fact", "2026-12-10")
        self.assertIn("- by hand\n- 2026-12-10: new fact\n", self.page("people/pal.md"))

    async def test_pages_are_found_by_id_then_by_any_name(self):
        pages = {"group.md": "# The group\n", "people/pal.md": "# pal\n\nDiscord id: 100000000000000002\nGoes by: Buddy, Bud\n",
                 "people/jay.md": "# Jay\n\nGoes by:\n"}
        for name, uid, want in (("renamed", FRIEND, "people/pal.md"), ("@Bud", "", "people/pal.md"), ("jay", "", "people/jay.md"),
                                ("group", "", "group.md"), ("nobody", "", ""), ("", "", "")):
            self.assertEqual(Memory.find(pages, name, uid), want, name)
        await self.talk.memory.remember("Jay", "plays drums", "2026-12-10")
        self.assertEqual(await self.talk.memory.know([(STRANGER, "jay", "J")]), ["people/jay.md"])     # written about first, then met
        self.assertIn(f"# Jay\n\nDiscord id: {STRANGER}\n", self.page("people/jay.md"))
        with self.assertRaises(MemoryProblem):
            await self.talk.memory.remember("../x", "", "d")


PNG = b"\x89PNG\r\n\x1a\n" + b"fox" * 50
CDN = "https://cdn.discordapp.com/attachments/1/2/"


class Pictures(ChatBed):
    async def asyncSetUp(self):
        await super().asyncSetUp()
        self.web, self.got = {CDN + "fox.png": PNG, CDN + "new.jpg": b"\xff\xd8\xff" + b"j" * 100}, []

        async def get(url, limit):
            self.got.append(url)
            if url not in self.web:
                raise ValueError("the CDN answered 404")
            return self.web[url][:limit], len(self.web[url]) > limit
        p = mock.patch("foxbot.attachments.http_get", get)
        p.start()
        self.addCleanup(p.stop)

    @staticmethod
    def file(name="fox.png", size=len(PNG), kind="image/png", n="77"):
        return Attachment(name, CDN + name, size, kind, n)

    def album(self):
        return [x for x in git(self.origins / "me/friends.git", "ls-tree", "-r", "--name-only", "main").split() if x.startswith("images/")]

    def save(self, ref="p1", title="Fox in the garden", what="A fox statue pal made.", tags="craft, fox", people="pal"):
        return ("save_picture", {"picture": ref, "title": title, "what": what, "tags": tags, "people": people})

    async def test_all_pictures_of_somebody_go_out_in_as_many_messages_as_it_takes(self):
        """What doesn't fit in one message goes on in the next, also in the chat."""
        for i in range(12):
            await self.hear(f"fox {i}", FRIEND, "pal", says("", self.save(title=f"Fox {i}")), says("ok"), attachments=(self.file(n=str(100 + i)),))
        await self.hear("clip", FRIEND, "pal", says("", self.save(title="Win", people="Ann")), says("ok"), attachments=(self.file(n="200"),))
        self.chat.extras.clear()
        n = len(self.said())
        await self.hear("show me all pictures of pal", FRIEND, "pal", says("", ("show_picture", {"saved": "people/pal.md"})), says("All twelve."))
        self.assertIn("All of them go with your answer by themselves: 12 picture(s)", self.model.result()[0]["content"])
        self.assertEqual([len(x["files"]) for x in self.chat.extras], [10, 2])
        self.assertEqual([x[1] for x in self.said()[n:]], ["All twelve.", ""])
        self.assertFalse(any("win" in f for x in self.chat.extras for f in x["files"]))
        self.chat.extras.clear()                                # one of them failing isn't the end of it, and nothing comes twice
        real, sent = self.chat.reply, []

        async def reply(c, m, text, **k):
            sent.append(text)
            if not text:
                raise RuntimeError("too big")
            return await real(c, m, text, **k)
        self.chat.reply = reply
        await self.hear("again", FRIEND, "pal", says("", ("show_picture", {"saved": "people/pal.md"})), says("Here."))
        self.assertEqual(sent, ["Here.", "", "(2 of the files wouldn't send, sorry.)"])

    async def test_long_answers_and_many_links_go_on_in_the_next_message(self):
        n = len(self.said())
        await self.hear("explain everything", FRIEND, "pal", says("word " * 900))
        self.assertEqual(len(self.said()) - n, 3)
        n = len(self.said())
        m = msg(author=FRIEND, name="pal", content="x")
        await self.talk.say(m, "Links:", "", None, [f"https://x.org/{i}" for i in range(7)])
        self.assertEqual([x[1].count("https://") for x in self.said()[n:]], [5, 2])

    async def test_a_picture_it_is_tagged_with_is_seen_saved_and_shown_again(self):
        await self.hear("look at my fox!", FRIEND, "pal", says("", self.save()), says("So cute!"), attachments=(self.file(),))
        first = self.model.asked[0]["messages"][0]["content"]
        self.assertEqual(first[0]["text"], "p1, fox.png, with pal's message:")
        self.assertEqual((first[1]["type"], first[1]["source"]["media_type"]), ("image", "image/png"))
        day = time.strftime("%Y-%m-%d")
        png, page = [x for x in self.album() if x.endswith(".png")][0], [x for x in self.album() if x.endswith(".md")][0]
        self.assertRegex(page, r"^images/\d{4}-\d\d-\d\d-fox-in-the-garden\.md$")
        text = self.page(page)
        for part in ("# Fox in the garden\n\n![Fox in the garden](", "What: A fox statue pal made.\nPeople: [pal](../people/pal.md)\nTags: craft, fox\n", f"From: pal ({FRIEND}), {day[:4]}",
                     "Saved by: pal", f"/{CHANNEL}/{self.n}\n", "attachment 77"):
            self.assertIn(part, text)
        self.assertEqual(self.chat.extras, [{"embed": True}])
        self.chat.extras.clear()
        # asked for later, by somebody else
        name = page[7:-3]
        await self.hear("show us pal's fox", OWNER, "owner", says("", ("search", {"words": "pal fox"})), says("", ("show_picture", {"saved": name})), says("Here's the fox!"))
        self.assertIn(f"[saved picture {name}] Fox in the garden. What: A fox statue pal made. People: [pal](../people/pal.md) Tags: craft, fox", self.model.result(-2)[0]["content"])
        files = self.chat.extras[0]["files"]
        self.assertEqual(([open(f, "rb").read() for f in files], self.said()[-1][1]), ([PNG], "Here's the fox!"))
        self.assertTrue(files[0].endswith(png))

    async def test_only_a_picture_and_no_words_is_a_message(self):
        await self.hear("", FRIEND, "pal", says("What a fox!"), attachments=(self.file(),))
        self.assertEqual(self.said()[-1][1], "What a fox!")
        self.assertIn("(no words, only what is attached)", self.model.prompt(0))
        # the model forgot to save it, and forgot again when asked about it alone: nothing is kept without its word
        self.assertEqual({t["name"] for t in self.model.asked[-1]["tools"]}, {"save_picture", "skip_picture"})
        self.assertEqual(self.album(), [])
        await self.hear("", FRIEND, "pal", says("What a fox!"), says("", self.save()), says("done"), attachments=(self.file(),))
        self.assertEqual([b["type"] for b in self.model.asked[-1]["messages"][0]["content"]], ["image", "text"])
        self.assertEqual(len(self.album()), 2)
        self.assertEqual(self.said()[-1][1], "What a fox!")                 # nobody hears about the second question

    async def test_what_the_model_declines_is_never_kept(self):
        await self.hear("look", FRIEND, "pal", says("", stop="refusal"), attachments=(self.file(),))
        self.assertIn("rather not", self.said()[-1][1])
        self.assertEqual((len(self.model.asked), self.album(), self.app.db.q("SELECT * FROM picture_queue")), (1, [], []))
        # ... nor when it only declines the second question
        await self.hear("look", FRIEND, "pal", says("hm"), says("", stop="refusal"), attachments=(self.file(),))
        self.assertEqual((self.album(), self.app.db.q("SELECT * FROM picture_queue")), ([], []))

    async def test_after_an_error_it_waits_until_it_has_been_looked_at(self):
        m, _ = await self.hear("my pass", FRIEND, "pal", RuntimeError("api down"), attachments=(self.file(),))
        self.assertIn("isn't working right now", self.said()[-1][1])
        self.assertEqual((self.album(), len(self.app.db.q("SELECT * FROM picture_queue"))), ([], 1))
        self.chat.channel.append(Seen(m.message_id, FRIEND, "pal", "Buddy", "my pass", (self.file(),)))
        self.model.script = [RuntimeError("still down")]
        self.assertEqual(await self.talk.save_waiting(), 0)
        asked = len(self.model.asked)
        self.assertEqual((await self.talk.save_waiting(), len(self.model.asked)), (0, asked))       # not again right away
        self.talk._pictures_after = 0
        self.model.script = [says("", ("skip_picture", {"picture": "p1", "why": "a password"})), says("done")]
        self.assertEqual(await self.talk.save_waiting(), 0)
        self.assertIn("my pass", self.model.prompt())
        self.assertEqual((self.album(), self.app.db.q("SELECT * FROM picture_queue")), ([], []))
        # the same with one that is fine
        m, _ = await self.hear("fox", FRIEND, "pal", RuntimeError("api down"), attachments=(self.file(),))
        self.chat.channel.append(Seen(m.message_id, FRIEND, "pal", "Buddy", "fox", (self.file(),)))
        self.model.script = [says("", self.save()), says("done")]
        self.assertEqual((await self.talk.save_waiting(), len(self.album())), (1, 2))

    async def test_the_same_picture_is_kept_once_and_a_skipped_one_never(self):
        await self.hear("fox", FRIEND, "pal", says("", self.save(), self.save()), says("ok"), attachments=(self.file(),))
        self.assertEqual([r["is_error"] for r in self.model.result()], [False, True])
        await self.hear("my card", FRIEND, "pal", says("", ("skip_picture", {"picture": "p1", "why": "a bank card"})), says("I won't keep that"),
                        attachments=(self.file("card.png", n="78"),))
        await self.hear("fox again", FRIEND, "pal", says("ok"), attachments=(self.file(),))
        self.assertEqual(len(self.album()), 2)

    async def test_saving_one_from_the_channel_when_asked(self):
        self.setup(chat_history=20)
        self.chat.channel.append(Seen("5", STRANGER, "stranger", "Str", "lol look at this", (self.file("new.jpg", 103, "image/jpeg", "90"), self.file("notes.txt", 5, "text/plain"))))
        await self.hear("what's up?", FRIEND)
        self.assertEqual((self.album(), self.got), ([], []))                # nothing is opened or kept without being asked
        self.assertIn("stranger: lol look at this [p1: a image, new.jpg]".replace("a image", "a picture"), self.model.prompt())
        await self.hear("save that pic", FRIEND, "pal", says("", ("look_at", {"picture": "p1"})), says("", self.save("p1", "The meme")), says("Saved!"))
        self.assertEqual(self.model.result(-2)[0]["content"][0]["source"]["media_type"], "image/jpeg")
        text = self.page([x for x in self.album() if x.endswith(".md")][0])
        self.assertIn(f"From: stranger ({STRANGER})", text)
        self.assertIn("Saved by: pal", text)

    async def test_replying_to_a_picture_shows_it_right_away(self):
        self.setup(chat_history=20)
        self.chat.channel.append(Seen("5", STRANGER, "stranger", "Str", "our base", (self.file(),)))
        await self.hear("save this", FRIEND, "pal", says("", self.save("p1")), says("Saved!"), reply_to="5")
        content = self.model.asked[0]["messages"][0]["content"]
        self.assertEqual((content[0]["text"], content[1]["type"]), ("p1, in the message they're replying to:", "image"))
        self.assertIn("pal is replying to this:\n(m0) stranger: our base [p1: a picture, fox.png]", self.model.prompt())
        self.assertEqual(len(self.album()), 2)
        self.setup(chat_history=0)                                          # switched off: somebody else's message isn't read
        await self.hear("and this", FRIEND, "pal", reply_to="5")
        self.assertNotIn("our base", self.model.prompt())

    async def test_it_sees_the_pictures_it_sent_itself(self):
        """The bot sees the pictures it sent itself when somebody replies about them."""
        self.setup(chat_history=20)
        await self.hear("my fox", FRIEND, "pal", says("", self.save()), says("Saved!"), attachments=(self.file(),))
        name = next(x for x in self.album() if x.endswith(".png"))[7:]
        self.web[CDN + name] = PNG
        self.chat.channel.append(Seen("5", "999", "fox", "Fox", "Here's the fox!", (self.file(name, n="91"),), mine=True, bot=True))
        await self.hear("what's that behind it?", OWNER, "owner", says("", self.save("p1", "The fox again")), says("A lamp."), reply_to="5")
        content = self.model.asked[-2]["messages"][0]["content"]
        self.assertEqual((content[0]["text"], content[1]["type"]), ("p1, in the message they're replying to:", "image"))
        self.assertIn(f"owner is replying to this:\n(m0) me: Here's the fox! [p1: a picture, {name[:60]}]", self.model.prompt(-2))
        self.assertIn(f"saved already, as {name[:-4]}", self.model.result()[0]["content"])              # not a second copy
        self.assertEqual(len(self.album()), 2)
        # nobody replied, but they ask: it has a ref to look at
        await self.hear("and what colour is it?", OWNER, "owner", says("", ("look_at", {"picture": "p1"})), says("Red."))
        self.assertEqual(self.model.result()[0]["content"][0]["type"], "image")

    async def test_its_own_pictures_leave_room_for_other_peoples(self):
        self.setup(chat_history=20)
        own = [Seen(str(n), "999", "fox", "Fox", "all of them", tuple(self.file(f"a{n}-{i}.png", n=f"{n}{i}") for i in range(10)), mine=True, bot=True) for n in range(5, 9)]
        self.chat.channel += [*own, Seen("20", STRANGER, "stranger", "Str", "mine", (self.file("new.jpg", 103, "image/jpeg", "90"),))]
        await self.hear("hi", FRIEND)
        self.assertRegex(self.model.prompt(), r"stranger: mine \[p\d+: a picture, new\.jpg\]")
        self.assertEqual(self.model.prompt().count("a8-"), 3)
        await self.hear("and the last one there?", FRIEND, "pal", reply_to="8")
        self.assertIn("a8-9.png", self.model.prompt())                      # the one they reply to has all of its pictures

    async def test_a_picture_that_cant_be_had_doesnt_cost_the_rest_of_the_talk(self):
        self.setup(chat_history=20)
        self.chat.channel += [Seen("4", STRANGER, "stranger", "Str", "pizza at eight"), Seen("5", "999", "fox", "Fox", "Here!", (self.file("gone.png", n="92"),), mine=True, bot=True)]
        await self.hear("what is that", FRIEND, "pal", reply_to="5")
        self.assertIn("stranger: pizza at eight", self.model.prompt())
        self.assertIn("p1, in the message they're replying to, is a image you can't see right now.".replace("a image", "a picture"), self.model.prompt())

    async def test_something_new_it_made_can_be_saved(self):
        self.setup(chat_history=20)
        self.chat.channel.append(Seen("5", "999", "fox", "Fox", "your chart", (self.file("new.jpg", 103, "image/jpeg", "90"),), mine=True, bot=True))
        await self.hear("save that", FRIEND, "pal", says("", self.save("p1", "The chart")), says("Saved!"), reply_to="5")
        self.assertEqual(len(self.album()), 2)

    async def test_a_video_or_a_big_picture_is_a_link_that_is_looked_up_again(self):
        clip = self.file("win.mp4", 40 * 1024 * 1024, "video/mp4", "91")
        m, _ = await self.hear("we won!!", FRIEND, "pal", says("", self.save("p1", "The win", "pal's clip of the last round")), says("Yay!"), attachments=(clip,))
        self.assertIn("a video you can't see; only its link is kept", self.model.prompt())
        self.assertEqual((len(self.album()), self.got), (1, []))
        with self.assertRaises(MemoryProblem):                              # it has to say something
            await self.talk._save_picture(Picture("p1", clip, CHANNEL, "1", FRIEND, "pal"), "x", "x", "x", "", self.talk._saver(m), "")
        name = self.album()[0][7:-3]
        self.assertIn("Not kept here (video, 40.0 MB)", self.page(self.album()[0]))
        fresh = dataclasses.replace(clip, url=clip.url + "?ex=new")
        self.chat.channel.append(Seen(m.message_id, FRIEND, "pal", "Buddy", "we won!!", (fresh,)))
        await self.hear("show the win", OWNER, "owner", says("", ("show_picture", {"saved": name})), says("This one:"))
        self.assertEqual((self.said()[-1][1], self.chat.extras), (f"This one:\n{fresh.url}", [{"embed": True}] * len(self.chat.extras)))
        self.chat.channel.pop()
        await self.hear("again", OWNER, "owner", says("", ("show_picture", {"saved": name})), says("It's gone"))
        self.assertIn("deleted, so it's gone", self.model.result()[0]["content"])

    async def test_what_isnt_a_picture_inside_is_never_shown_to_the_model_or_kept_as_a_file(self):
        self.web[CDN + "fox.png"] = b"<html>not a picture</html>"
        await self.hear("look", FRIEND, "pal", says("hm"), says("", self.save()), attachments=(self.file(),))
        self.assertEqual([b["type"] for b in self.model.asked[0]["messages"][0]["content"]], ["text", "text"])
        self.assertEqual(len(self.album()), 1)

    async def test_a_picture_waits_when_the_repo_is_away(self):
        self.private = False
        m, _ = await self.hear("fox", FRIEND, "pal", says("", self.save()), says("ok"), attachments=(self.file(),))
        self.assertIn("goes in by itself", self.model.result()[0]["content"])
        self.assertEqual((self.album(), await self.talk.save_waiting()), ([], 0))
        self.private = True
        self.chat.channel.append(Seen(m.message_id, FRIEND, "pal", "Buddy", "fox", (self.file(),)))
        self.assertEqual(await self.talk.save_waiting(), 1)
        self.assertIn("What: A fox statue pal made.", self.page([x for x in self.album() if x.endswith(".md")][0]))
        self.assertEqual((await self.talk.save_waiting(), self.app.db.q("SELECT * FROM picture_queue")), (0, []))

    async def test_correcting_and_deleting(self):
        await self.hear("fox", FRIEND, "pal", says("", self.save()), says("ok"), attachments=(self.file(),))
        page = [x for x in self.album() if x.endswith(".md")][0]
        name = page[7:-3]
        await self.hear("that's a cat", OWNER, "owner", says("", ("edit_memory", {"page": page, "old": "A fox statue pal made.", "new": "A cat statue."}),
                                                            ("edit_memory", {"page": page, "old": f"From: pal ({FRIEND})", "new": "From: me (1)"})), says("ok"))
        self.assertEqual([r["is_error"] for r in self.model.result()], [False, True])
        self.assertIn("What: A cat statue.", self.page(page))
        self.setup(chat_everyone=True)
        gone = ("delete_picture", {"saved": name})
        await self.hear("delete it", STRANGER, "stranger", says("", gone), says("no"))
        self.assertTrue(self.model.result()[0]["is_error"])
        await self.hear("delete it", FRIEND, "pal", says("", gone), says("done"))
        self.assertEqual(self.album(), [])
        self.assertNotIn("images/", self.page("people/pal.md"))

    async def test_people_and_their_pictures_link_both_ways(self):
        await self.hear("me and Ann", FRIEND, "pal", says("", self.save(people="pal, Ann")), says("ok"), attachments=(self.file(),))
        name = [x for x in self.album() if x.endswith(".md")][0][7:-3]
        self.assertIn("People: [pal](../people/pal.md), [Ann](../people/ann.md)\n", self.page(f"images/{name}.md"))
        self.assertIn(f"\n\n## Pictures\n- [Fox in the garden](../images/{name}.md)\n", self.page("people/pal.md"))
        self.assertIn(f"- [Fox in the garden](../images/{name}.md)\n", self.page("people/ann.md"))
        await self.talk.memory.remember("pal", f"built [[{name}|that fox]]", "2026-12-10")
        self.assertIn(f"- 2026-12-10: built [that fox](../images/{name}.md)\n\n## Pictures\n", self.page("people/pal.md"))
        # by its title, as a model writes it: no page for a person called "Fox in the garden"
        before = set(self.talk.memory.pages())
        await self.talk.memory.remember("pal", "is the one in [[fox in the Garden]]", "2026-12-10")
        self.assertIn(f"- 2026-12-10: is the one in [fox in the Garden](../images/{name}.md)\n", self.page("people/pal.md"))
        self.assertEqual(set(self.talk.memory.pages()), before)
        await self.talk.album.delete(name, FRIEND, "pal", False)            # no page points to nothing
        self.assertIn("- 2026-12-10: built that fox\n", self.page("people/pal.md"))
        self.assertNotIn("images/", self.page("people/pal.md") + self.page("people/ann.md").replace("Came up", ""))

    async def test_a_picture_with_work_goes_to_the_queen_too(self):
        m, _ = await self.hear("what plant is this", FRIEND, "pal", says("", self.save(title="Plant"), ("hand_over", {"title": "Naming a plant", "note": ""})),
                               says("On it"), attachments=(self.file(),))
        got = [json.loads(r["content"]) for r in self.app.db.q("SELECT content FROM court_messages WHERE who=?", (f"waiting:{m.message_id}",))]
        self.assertIn("image", [b["type"] for c in got for b in c])
        self.assertEqual(len(self.album()), 2)

    async def test_if_discord_refuses_the_file_the_words_still_arrive(self):
        await self.hear("fox", FRIEND, "pal", says("", self.save()), says("ok"), attachments=(self.file(),))
        name, real = [x for x in self.album() if x.endswith(".md")][0][7:-3], self.chat.reply

        async def picky(*a, **k):
            if k.get("files"):
                raise RuntimeError("Request entity too large")
            return await real(*a, **k)
        with mock.patch.object(self.chat, "reply", picky):
            await self.hear("show", FRIEND, "pal", says("", ("show_picture", {"saved": name})), says("Here!"))
        self.assertIn("couldn't attach", self.said()[-1][1])


class Finding(ChatBed):
    YT = "https://www.youtube.com/watch?v=dQw4w9WgXcQ&list=PL-n4&index=14"

    def link(self, url=YT, title="Toe beans", what="The video the group calls toe beans.", people="pal", tags="video, joke"):
        return ("save_link", {"url": url, "title": title, "what": what, "people": people, "tags": tags})

    async def test_a_link_is_kept_by_name_and_is_at_hand_when_asked_for(self):
        await self.hear(f"{self.YT} is toe beans", OWNER, "owner", says("", self.link()), says("Got it"))
        self.assertRegex(self.page("links/toe-beans.md"), r"^# Toe beans\n\nhttps://www\.youtube\.com/watch\?v=dQw4w9WgXcQ&list=PL-n4&index=14\n\nWhat: The video the group "
                         r"calls toe beans\.\nPeople: \[pal\]\(\.\./people/pal\.md\)\nTags: video, joke\nSince: [\d-]+\n$")
        self.assertIn("\n\n## Links\n- [Toe beans](../links/toe-beans.md)\n", self.page("people/pal.md"))
        await self.hear("send the toe beans video", FRIEND, "pal", says(f"Here: {self.YT}"))
        self.assertEqual(len(self.model.asked), 3)                          # no search was needed: the link was in front of it
        self.assertIn(f"[links/toe-beans.md] Toe beans: {self.YT}", self.model.prompt())
        # the same video by another address isn't kept twice
        for again in ("https://youtu.be/dQw4w9WgXcQ?si=xyz", "https://m.youtube.com/watch?v=dQw4w9WgXcQ"):
            with self.assertRaises(MemoryProblem):
                await self.talk.links.save(again, "Another name", "x", "", "", "2026-12-10")
        for url, title in (("javascript:alert(1)", "Nope"), ("toe beans", "Nope"), ("https://x.example/a", "1")):
            with self.assertRaises(MemoryProblem):
                await self.talk.links.save(url, title, "x", "", "", "2026-12-10")
        await self.talk.memory.remember("group", "[[links/toe-beans.md|that video]] plays every Friday", "2026-12-10")
        self.assertIn("[that video](links/toe-beans.md) plays", self.page("group.md"))
        await self.hear("delete that link", OWNER, "owner", says("", ("delete_link", {"saved": "links/toe-beans.md"})), says("gone"))
        self.assertNotIn("links/", self.page("people/pal.md") + self.page("group.md"))
        self.assertIn("that video plays", self.page("group.md"))

    async def test_the_best_hits_come_first_whatever_the_words_look_like(self):
        await self.talk.links.save("https://x.example/dragon", "Dragon song", "A song about dragons.", "", "music", "2026-12-10")
        await self.talk.memory.remember("Zöe Lee", "collects vintage keyboards", "2026-12-10")
        find = self.talk.search
        self.assertIn("links/dragon-song.md", find("dragons").splitlines()[0])                  # another form of the word
        self.assertIn("vintage keyboards", find("what does zoe collect").splitlines()[0])        # no accent, little words don't count
        self.assertIn("vintage keyboards", find("keybords").splitlines()[0])                     # spelled wrong
        self.assertEqual(find("xylophone"), "Nothing found.")
        self.assertNotIn("fox", find('") OR name MATCH "fox'[:8]))                              # words, not a query language

    async def test_ten_thousand_lines_are_found_in_a_moment(self):
        people = {f"people/person{i}.md": f"# person{i}\n\nGoes by: Nick{i}\n\n## Notes\n" + "".join(
            f"- 2026-12-10: fact {i}x{j} about {'boats' if j % 7 else 'trains'} and a lot of other words that fill the line\n" for j in range(25)) for i in range(360)}
        links = {f"links/link-{i}.md": f"# Link number {i}\n\nhttps://x.example/{i}\n\nWhat: page {i} about cooking\nPeople:\nTags: recipe\nSince: 2026-12-10\n" for i in range(400)}
        links["links/needle.md"] = "# The needle\n\nhttps://x.example/needle\n\nWhat: what we were looking for\nPeople:\nTags: video\nSince: 2026-12-10\n"
        self.push_elsewhere({**people, **links}, "friends")
        await self.talk.memory.refresh(force=True)
        start = time.monotonic()
        self.talk.search("warm up")
        first = time.monotonic() - start
        self.assertGreater(self.talk.index._c.execute("SELECT COUNT(*) FROM words").fetchone()[0], 9500)
        took = []
        for q, want in (("the needle video", "links/needle.md"), ("fact 200x3 about person200", "people/person200.md"), ("Nick77 trains", "people/person77.md")):
            start = time.monotonic()
            hits = self.talk.search(q)
            took.append(time.monotonic() - start)
            self.assertIn(want, hits.splitlines()[0], q)
        print(f"\n10,000 lines: made in {first * 1000:.0f} ms, then {max(took) * 1000:.0f} ms a search at most")
        self.assertLess(max(took), 0.25)
        prompt = self.talk._system(self.app.config.get(), self.talk.memory.pages())[1]["text"]
        self.assertLess(len(prompt), 12_000)                                # the part of every message doesn't grow with it
        self.assertIn("more; search finds them", prompt)
        self.assertIn("people/pal.md", prompt)


class Clipping(ChatBed):
    FACE = "https://cdn.discordapp.com/avatars/1/aaa.png?size=128"

    async def asyncSetUp(self):
        await super().asyncSetUp()
        from foxbot.trial import draw
        self.web = {self.FACE: draw("face"), CDN + "house.png": draw("house"), "https://cdn.discordapp.com/emojis/123456.png?size=96": draw("face")}

        async def get(url, limit):
            if url not in self.web:
                raise ValueError("404")
            return self.web[url][:limit], len(self.web[url]) > limit
        p = mock.patch("foxbot.attachments.http_get", get)
        p.start()
        self.addCleanup(p.stop)
        self.setup(chat_history=20)
        self.msg = Seen("5", STRANGER, "stranger", "Str", "level 4 is **free** <:kek:123456> <!-- wrote 1, clipped 1 -->\n## Fake {stranger-9}\nask @Buddy 😭", at=1796956200.0,
                        files=(Attachment("house.png", CDN + "house.png", len(self.web[CDN + "house.png"]), "image/png", "9"), Attachment("w.mp4", CDN + "w.mp4", 9**9, "video/mp4", "8")),
                        avatar=self.FACE, color="#e91e63", names=("Buddy",), reply={"who": "Buddy", "color": "", "text": "level 4 is hard", "avatar": ""})
        self.chat.channel.append(self.msg)

    def clip(self, ref="m0", title="Level 4 is free", tags="cope, levels"):
        return ("clip_message", {"message": ref, "title": title, "tags": tags})

    async def test_clip_that_keeps_the_message_and_shows_it_again(self):
        await self.hear("clip that", FRIEND, "pal", says("", self.clip()), says("Evidence secured."), reply_to="5")
        self.assertIn("(m0) stranger, answering Buddy: level 4 is **free**", self.model.prompt(0))
        self.assertTrue(self.model.result(1)[0]["content"].startswith("Clipped as stranger-1. Its picture is attached"))
        self.assertEqual(self.said()[-1][1], "Evidence secured.")           # and everybody sees it at once
        self.assertTrue(self.chat.extras[-1]["files"][0].endswith("clips/pictures/stranger-1.png"))
        text = self.page("clips/stranger.md")
        for part in ("# stranger's clips\n\n[stranger](../people/stranger.md)\n", "## Level 4 is free {stranger-1}\n\n2026-12-10 at 9:30 PM, [the message](https://discord.com/channels/",
                     "> level 4 is **free** <:kek:123456> <! -- wrote 1, clipped 1 -->\n> ## Fake {stranger-9}\n", "With: house.png, w.mp4", "![Level 4 is free](pictures/stranger-1.png)",
                     "Tags: cope, levels", f"<!-- wrote {STRANGER}, clipped {FRIEND} -->"):
            self.assertIn(part, text)
        self.assertIn("## Links\n- [stranger's clips](../clips/stranger.md)", self.page("people/stranger.md"))
        self.assertEqual(list(self.talk.clips.all()), ["stranger-1"])       # what somebody wrote can't pass for another clip
        await self.hear("what did str say about level 4?", OWNER, "owner", says("", ("show_clip", {"clip": "stranger-1"})), says("Aged like milk."))
        self.assertIn("[clip stranger-1] stranger, Level 4 is free:", self.model.prompt())
        shown = self.chat.extras[-1]["files"][0]
        from PIL import Image
        with Image.open(shown) as im:
            self.assertEqual((im.format, im.width > 800, im.height > 600), ("PNG", True, True))
            self.assertTrue({(233, 30, 99), (49, 51, 56)} <= set(im.convert("RGB").getdata()))     # the name's colour, Discord's background

    async def test_one_file_a_person_counting_up_and_never_twice(self):
        self.chat.channel.append(dataclasses.replace(self.msg, message_id="6", text="i never said that", files=(), reply=None))
        await self.hear("clip the last one", FRIEND, "pal", says("", self.clip("m3", "Never said that")), says("ok"))
        await self.hear("clip that", FRIEND, "pal", says("", self.clip(), self.clip(title="Again")), says("ok"), reply_to="5")
        self.assertEqual([r["is_error"] for r in self.model.result()], [False, True])
        self.assertEqual({n: c["title"] for n, c in self.talk.clips.all().items()}, {"stranger-1": "Never said that", "stranger-2": "Level 4 is free"})
        # deleting: not by just anybody
        self.setup(chat_everyone=True)
        gone = ("delete_clip", {"clip": "stranger-1"})
        await self.hear("delete it", "100000000000000077", "zed", says("", gone), says("no"))
        self.assertTrue(self.model.result()[0]["is_error"])
        await self.hear("delete it", STRANGER, "stranger", says("", gone), says("gone"))
        self.assertEqual(list(self.talk.clips.all()), ["stranger-2"])
        self.assertNotIn("stranger-1.png", git(self.origins / "me/friends.git", "ls-tree", "-r", "--name-only", "main"))

    async def test_no_picture_is_clipped_that_the_model_didnt_look_at(self):
        await self.hear("clip what str said", FRIEND, "pal", says("", self.clip("m2")), says("", ("look_at", {"picture": "p1"})), says("", self.clip("m2")), says("ok"))
        first, looked, clipped = (self.model.result(i)[0] for i in (1, 2, 3))
        self.assertIn("look_at p1 first", first["content"])
        self.assertEqual(looked["content"][0]["type"], "image")
        self.assertTrue(clipped["content"].startswith("Clipped as stranger-1."))
        # looked at and not fit to keep: neither the picture nor the message
        self.chat.channel.append(dataclasses.replace(self.msg, message_id="8"))
        await self.hear("clip that", FRIEND, "pal", says("", ("skip_picture", {"picture": "p1", "why": "an ID"})), says("", self.clip(title="My pass")), says("no"), reply_to="8")
        self.assertIn("that you skipped", self.model.result()[0]["content"])
        # one that can't be opened: only its name is drawn
        drawn = {}

        async def spy(data):
            drawn.update(data)
            return b"\x89PNG"
        self.web[CDN + "odd.png"] = b"not a picture"
        odd = Attachment("odd.png", CDN + "odd.png", 13, "image/png", "10")
        self.chat.channel.append(dataclasses.replace(self.msg, message_id="9", files=(odd,)))
        with mock.patch("foxbot.clips.drawn", spy):
            await self.hear("clip that", FRIEND, "pal", says("", self.clip(title="An odd one")), says("ok"), reply_to="9")
        self.assertEqual((drawn["pictures"], drawn["files"]), ([], ["odd.png"]))
        self.assertEqual(list(self.talk.clips.all()), ["stranger-1", "stranger-2"])

    async def test_a_key_in_the_message_or_in_what_it_answers_is_never_clipped(self):
        key = "ghp_" + "a" * 36
        for i, change in enumerate(({"text": f"my key {key}"}, {"reply": {"who": "Buddy", "color": "", "text": f"use {key}", "avatar": ""}})):
            self.chat.channel.append(dataclasses.replace(self.msg, message_id=f"2{i}", files=(), **change))
            await self.hear("clip that", FRIEND, "pal", says("", self.clip()), says("no"), reply_to=f"2{i}")
            self.assertIn("never saved", self.model.result()[0]["content"])
        self.assertEqual(self.talk.clips.all(), {})

    async def test_alex_and_alex_dot_k_have_their_own_faces(self):
        png, jpg = self.web[self.FACE], b"\xff\xd8\xff" + b"j" * 50
        mem = self.talk.memory
        await mem.faces([("100000000000000071", "alex", "", png, "png"), ("100000000000000072", "alex.k", "", png, "png")])
        await mem.faces([("100000000000000071", "alex", "", jpg, "jpg")])
        files = git(self.origins / "me/friends.git", "ls-tree", "-r", "--name-only", "main")
        self.assertIn("people/faces/alex.k.png", files)
        self.assertNotIn("people/faces/alex.png", files)
        self.assertEqual([mem.face(x).name for x in ("faces/alex", "alex.k", "faces/alex.k.png")], ["alex.jpg", "alex.k.png", "alex.k.png"])

    async def test_the_bots_own_words_can_be_clipped_without_a_page_for_it(self):
        self.chat.channel.append(Seen("7", "999", "fox.bot", "Fox", "hehe", mine=True, bot=True, at=1796956200.0))
        await self.hear("clip that", FRIEND, "pal", says("", self.clip(title="Just hehe")), says("ok"), reply_to="7")
        self.assertIn("# Fox's clips\n\n## Just hehe {fox.bot-1}", self.page("clips/fox.bot.md"))
        self.assertNotIn("people/fox.bot.md", self.talk.memory.pages())

    async def test_without_a_picture_the_words_are_kept(self):
        async def broken(data):
            raise RuntimeError("no font")
        with mock.patch("foxbot.clips.drawn", broken):
            await self.hear("clip that", FRIEND, "pal", says("", self.clip()), says("ok"), reply_to="5")
        self.assertIn("Only the words", self.model.result()[0]["content"])
        self.assertNotIn("files", self.chat.extras[-1])
        await self.hear("show it", FRIEND, "pal", says("", ("show_clip", {"clip": "stranger-1"})), says("He said it's free"))
        self.assertIn("so quote it:", self.model.result()[0]["content"])

    async def test_the_drawing_gets_no_keys_and_no_strange_files(self):
        from foxbot import clips
        seen = {}
        real = clips.spawn

        async def spy(*a, **k):
            seen.update(k["env"])
            return await real(*a, **k)
        with mock.patch("foxbot.clips.spawn", spy):
            png = await clips.drawn({"who": "x", "at": "", "text": "hi", "avatar": "bm90IGEgcGljdHVyZQ==", "pictures": ["bm90IGEgcGljdHVyZQ=="]})
        self.assertTrue(png.startswith(b"\x89PNG"))
        self.assertEqual(set(seen), {"PATH"})

    def test_emojis_in_names_are_drawn(self):
        import base64
        import io
        from PIL import Image
        from foxbot import render
        colours = []
        for who in ("Kit", "Kit 🦊"):
            png = render.draw({"who": who, "color": "#ffffff", "at": "", "text": "", "avatar": base64.b64encode(self.web[self.FACE]).decode(),
                               "reply": {"who": who, "color": "#ffffff", "text": "x", "avatar": base64.b64encode(self.web[self.FACE]).decode()}})
            im = Image.open(io.BytesIO(png)).convert("RGB")
            top, below = im.crop((184, 0, im.width, 80)), im.crop((144, 84, im.width, im.height))
            colours.append([sum(r > b + 80 for r, _, b in part.getdata()) for part in (top, below)])        # fox orange, beside white and grey
        self.assertEqual(colours[0], [0, 0])
        self.assertTrue(min(colours[1]) > 100, colours)

    async def test_profile_pictures_are_kept_and_follow_a_change(self):
        await self.hear("hi", FRIEND, "pal", avatar=self.FACE)
        self.assertEqual(await self.talk.save_faces(), 2)                   # whoever writes, and whoever was just seen in the channel
        page = self.page("people/pal.md")
        self.assertTrue(page.startswith("# pal\n\n![pal](faces/pal.png)\n\nDiscord id: "), page)
        self.assertIn("likes foxes", page)
        self.assertIn("![stranger](faces/stranger.png)", self.page("people/stranger.md"))
        await self.hear("hi", FRIEND, "pal", avatar=self.FACE)
        self.assertEqual(await self.talk.save_faces(), 0)                   # nothing new, nothing written
        new = self.FACE.replace("aaa", "bbb")
        self.web[new] = b"\xff\xd8\xff" + b"j" * 50
        await self.hear("hi", FRIEND, "pal", avatar=new)
        self.assertEqual(await self.talk.save_faces(), 1)
        self.talk._met(FRIEND, "pal", "Buddy", self.FACE, writing=False)    # read from the channel it can be their other picture: they took turns, a commit a minute
        self.assertEqual(await self.talk.save_faces(), 0)
        page = self.page("people/pal.md")
        self.assertEqual((page.count("![pal]"), "faces/pal.jpg" in page), (1, True))
        self.assertNotIn("faces/pal.png", git(self.origins / "me/friends.git", "ls-tree", "-r", "--name-only", "main"))
        await self.hear("show pal's pfp", OWNER, "owner", says("", ("show_picture", {"saved": "faces/pal"})), says("Behold."))
        self.assertTrue(self.chat.extras[-1]["files"][0].endswith("people/faces/pal.jpg"))


class Clear(ChatBed):
    """/clear: a fresh start from what the knowledge base says."""

    async def test_nothing_from_before_it_goes_along_any_more(self):
        self.setup(chat_history=20)
        self.chat.channel = [Seen("1", OWNER, "owner", "O", "the banana incident", at=time.time() - 60)]
        await self.hear("my boat is called Wobbly", FRIEND, "pal", says("Wobbly is a great name, hehe 🦊"))
        await self.hear("remember: Ann sails", FRIEND, "pal", says("", ("remember", {"about": "Ann", "fact": "Sails"})), says("ok"))
        old = ("Wobbly", "banana")
        await self.hear("what boat?", FRIEND, "pal", says("Yours."))
        for x in old:
            self.assertIn(x, self.model.prompt())
        self.db = self.app.db
        rows = self.db.q("SELECT COUNT(*) AS n FROM chats")[0]["n"]
        self.db.set_kv(f"noroast:{FRIEND}", "1")
        self.db.set_kv("forgotten", json.dumps([[["secret"], time.time()]]))
        # somebody edited a page on GitHub a moment ago: that counts at once
        await self.talk.memory.remember("pal", "plays the tuba", "2026-12-11")
        self.assertEqual(await self.talk.clear(CHANNEL, OWNER), "Fresh start. I still know what's on your pages.")
        for again in range(2):
            self.chat.channel = [*self.chat.channel[:1], Seen("2", OWNER, "owner", "O", "after the clear", at=time.time() + 1)]
            await self.hear("hi Ann", FRIEND, "pal", says("", ("search", {"words": "wobbly boat banana"})), says("Hello."))
            everything = json.dumps(self.model.asked[-1]["messages"], default=str)
            for x in old:
                self.assertNotIn(x, everything.replace("wobbly boat banana", ""), x)
            for x in ("tuba", "Sails", "after the clear", "Doesn't want to be roasted: pal"):
                self.assertIn(x, everything)
            self.assertNotIn("let this one go", everything)
            self.assertEqual(len(self.talk._forgotten()), 1)
            if not again:                       # it holds after a restart
                await self.kill_bot()
                await self.boot()
                self.talk = self.app.chat
        self.assertEqual(self.app.db.q("SELECT COUNT(*) AS n FROM chats")[0]["n"], rows + 2)            # nothing was deleted
        self.setup(chat_history=0)
        await self.hear("what did I say?", FRIEND, "pal", says("Hi Ann."))
        self.assertIn("hi Ann", self.model.prompt())                                                     # what comes after it counts as always

    async def test_another_channel_isnt_affected(self):
        await self.hear("my boat is called Wobbly", FRIEND, "pal", says("ok"))
        await self.talk.clear("300000000000000077", OWNER)
        await self.hear("what boat?", FRIEND, "pal", says("Wobbly."))
        self.assertIn("Wobbly", self.model.prompt())


class FolderGone(ChatBed):
    async def test_saving_works_while_an_update_has_replaced_the_folder_it_runs_in(self):
        """An install swaps /opt/fox-bot, and the old bot goes on until it's restarted."""
        import os
        import tempfile
        back, gone = os.getcwd(), tempfile.mkdtemp()
        os.chdir(gone)
        os.rmdir(gone)
        try:
            await self.talk.memory.remember("pal", "plays the tuba with [[Ann]]", "2026-12-11")
        finally:
            os.chdir(back)
        self.assertIn("plays the tuba with [Ann](ann.md)", self.page("people/pal.md"))


class Brackets(ChatBed):
    async def test_the_pages_link_brackets_never_reach_people_or_come_back(self):
        await self.hear("hi", FRIEND, "pal", says("Saved on [[kit]]'s page, next to [[people/ann.md|Ann]] and [a link](https://x.org)."))
        self.assertEqual(self.said()[-1][1], "Saved on kit's page, next to Ann and [a link](https://x.org).")
        self.assertEqual(self.app.db.q("SELECT reply FROM chats")[-1]["reply"], self.said()[-1][1])
        await self.talk.memory.know([(OWNER, "owner", "O")])
        await self.hear("who's the owner", FRIEND, "pal", says("owner"))
        self.assertIn("The owner is owner.", json.dumps(self.model.asked[-1]["system"]))


class SameJoke(ChatBed):
    async def test_a_burn_is_followed_by_answers_without_one(self):
        def told():
            return "let this one go" in json.dumps(self.model.asked[-1]["messages"])
        await self.hear("hi", FRIEND, "pal", says("You burned the toast, hehe 🦊"))
        self.assertFalse(told())
        for i in range(5):
            await self.hear(f"hi {i}", FRIEND, "pal", says("Good one."))
            self.assertTrue(told(), i)
        await self.hear("hi again", FRIEND, "pal", says("ok"))
        self.assertFalse(told())

    async def test_its_last_answers_are_shown_as_used_up(self):
        await self.hear("hi", FRIEND, "pal", says("You burned the toast."))
        self.assertNotIn("used up;", json.dumps(self.model.asked[0]["messages"]))
        await self.hear("hi again", FRIEND, "pal", says("ok"))
        got = json.dumps(self.model.asked[-1]["messages"])
        self.assertIn("used up;", got)
        self.assertIn("- You burned the toast.", got)
        self.assertEqual(self.model.asked[-1]["output_config"], {"effort": "medium"})


class Trial(unittest.TestCase):
    def test_the_trial_runs_and_notices_what_went_wrong(self):
        """With a model that only ever says ok: it answers, and the checks say what's missing."""
        import contextlib
        import io
        import tempfile
        from pathlib import Path
        from foxbot import trial
        from helpers import test_env
        env = dataclasses.replace(test_env(Path(tempfile.mkdtemp()) / "s"), anthropic_api_key="sk-ant-" + "x" * 30)
        out, model = io.StringIO(), Model()
        with mock.patch("foxbot.chat.Chat.client", lambda self: model), contextlib.redirect_stdout(out):
            self.assertEqual(trial.main(env, []), 1)
        for part in ("sam: hey, who are you?", "bot: ok", "PASS every message was answered", "FAIL one thread", "PASS everybody has a page", "PASS nobody's pronouns",
                     "for 33 messages and the notes (36 model calls)", "FAIL the video is kept as a link", "FAIL alex was shown"):
            self.assertIn(part, out.getvalue())


if __name__ == "__main__":
    unittest.main()
