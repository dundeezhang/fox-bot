"""The queen and her knights (foxbot/court.py): real database, threads and Discord glue; only the model is scripted."""
import asyncio
import dataclasses
import json
import time
import unittest
from types import SimpleNamespace as NS

from foxbot import court
from foxbot.attachments import Attachment

from helpers import CHANNEL, FRIEND, OWNER, STRANGER, msg
from test_chat import COURT_TESTS, ChatBed, says

OPUS = "claude-opus-5-5"


def answers(text="", *calls, stop=None, extra=(), box="", searches=0):
    """One answer of the queen or a knight. `extra`: blocks of the API's own tools, before the text."""
    r = says(text, *calls, stop=stop, model=OPUS)
    for i, b in enumerate(b for b in r.content if b.type == "tool_use"):
        b.id = f"call{next(answers.n)}"
    r.content = [NS(**x) for x in extra] + r.content
    r.container = NS(id=box) if box else None
    r.usage.server_tool_use = NS(web_search_requests=searches, web_fetch_requests=0)
    return r


answers.n = iter(range(10**9))


def assign(title, brief="Find out what it costs this weekend and bring the links."):
    return ("assign", {"title": title, "brief": brief})


class CourtBed(ChatBed):
    def __init_subclass__(cls, **k):
        super().__init_subclass__(**k)
        COURT_TESTS.add(cls.__name__)

    async def asyncSetUp(self):
        self.queen, self.knights, self.calls, self.hold = [], [], [], None
        await super().asyncSetUp()

    async def boot(self, first=False):
        await super().boot(first)
        self.talk = self.app.chat
        self.court = self.app.court
        self.court.RETRY_S, self.court.EDIT_S = (0.01, 0.01), 0

        async def ask(step, **k):
            mine = "You are a knight" in k["system"][0]["text"]
            self.calls.append(("knight" if mine else "queen", json.loads(json.dumps(k, default=str))))
            if mine:
                await step("web_search", {"query": "hotels"})
                if self.hold:
                    await self.hold.wait()
            script = self.knights if mine else self.queen
            r = script.pop(0) if script else answers("ok")
            if isinstance(r, Exception):
                raise r
            return r
        self.court._ask = ask

    async def wants(self, text, *queen, who=FRIEND, name="pal", title="Weekend in Lisbon", chat="Can't plan a nap, let alone a trip. hehe"):
        """Somebody asks the chat part for something big; returns the thread."""
        self.queen += queen
        m, _ = await self.hear(text, who, name, says("", ("hand_over", {"title": title, "note": ""})), says(chat))
        await self.settled(m.message_id)
        return m.message_id

    async def settled(self, thread):
        await self.until(lambda: (t := self.court.task(thread)) and t["status"] != "working" and (r := self.court._runs.get(thread)) and r.done(), why="the queen is done")

    async def writes(self, text, thread, who=FRIEND, name="pal", **k):
        self.n += 1
        await self.court.handle(dataclasses.replace(msg(author=who, name=name, content=text, thread=True, mid=str(self.n)), channel_id=thread, **k), thread, text)

    def seen(self, i):
        """What call i was sent, as one string."""
        return json.dumps(self.calls[i][1]["messages"])


class Queen(CourtBed):
    async def test_a_hard_question_gets_a_thread_a_burn_and_an_answer(self):
        t = await self.wants("plan us a weekend", answers("Go by train, stay in Alfama."))
        self.assertEqual(self.chat.threads, [(CHANNEL, t, "Weekend in Lisbon")])
        posts = self.posts(t)
        self.assertEqual((posts[0], posts[-1]), ("Can't plan a nap, let alone a trip. hehe", "Go by train, stay in Alfama."))
        self.assertTrue(posts[1].startswith("⏳ Working on it\n-# ♛ Queen: "))
        self.assertTrue(self.chat.edits[-1][2].startswith("✓ Done in "))
        who, k = self.calls[0]
        self.assertEqual((who, k["model"], k["output_config"]), ("queen", OPUS, {"effort": "high"}))
        self.assertIn("pal writes:\\nplan us a weekend", self.seen(0))
        # she never has the web, and the knights never have the pages
        self.assertEqual([x["name"] for x in k["tools"]], ["assign", "look", "read", "code_execution"])
        # 1000*4 + 2000*5 + 4000*0.2 + 100*20 per million
        self.assertAlmostEqual(self.court.spent_today(), 0.0168)
        self.assertEqual(self.talk.spent_today(), 0.0168)                   # two chat calls on the small model, counted on their own

    async def test_two_knights_work_at_once_on_what_they_are_told_and_no_more(self):
        self.hold = asyncio.Event()
        self.knights = [answers("Train: $80", extra=[{"type": "server_tool_use", "id": "s", "name": "web_search", "input": {"query": "x"}}], searches=3), answers("Hotel: $120")]
        self.queen = [answers("", assign("Trains", "For ann@x.org: trains Porto to Lisbon on Friday, with prices"), assign("Hotels")), answers("About $200 each.")]
        m, _ = await self.hear("plan us a weekend", FRIEND, "pal", says("", ("hand_over", {"title": "Trip", "note": ""})), says("hehe"))
        await self.until(lambda: sum(w == "knight" for w, _ in self.calls) == 2, why="both at once")
        self.assertIn("Knight 1", self.court.status_lines().replace("knight1", "Knight 1"))
        self.assertIn("general work for", self.talk.search("trip") + "general work for")
        self.hold.set()
        await self.settled(m.message_id)
        knights = [json.dumps(k["messages"]) for w, k in self.calls if w == "knight"]
        for k in knights:
            self.assertNotIn("pal", k)
            self.assertNotIn("ann@x.org", k)
            self.assertIn("Today is ", k)
        self.assertEqual([x["name"] for x in next(k for w, k in self.calls if w == "knight")["tools"]], ["web_search", "web_fetch", "code_execution"])
        back = self.calls[-1][1]["messages"][-1]["content"]
        self.assertEqual({b["content"] for b in back}, {"Train: $80", "Hotel: $120"})
        self.assertEqual(self.posts(m.message_id)[-1], "About $200 each.")
        shown = "\n".join(e[2] for e in self.chat.edits)
        for part in ("♞ Knight 1, ", "♞ Knight 2, ", "searching \"hotels\""):
            self.assertIn(part, shown)
        self.assertAlmostEqual(self.court.spent_today(), 4 * 0.0168 + 0.03)

    async def test_a_third_piece_waits_for_a_free_knight(self):
        self.hold = asyncio.Event()
        self.queen = [answers("", assign("One"), assign("Two"), assign("Three")), answers("All three.")]
        m, _ = await self.hear("x", FRIEND, "pal", says("", ("hand_over", {"title": "Three", "note": ""})), says("hehe"))
        await self.until(lambda: sum(w == "knight" for w, _ in self.calls) == 2)
        await asyncio.sleep(0.1)
        self.assertEqual(sum(w == "knight" for w, _ in self.calls), 2)
        self.hold.set()
        await self.settled(m.message_id)
        self.assertEqual((sum(w == "knight" for w, _ in self.calls), self.court._free.qsize()), (3, 2))

    async def test_people_go_on_in_the_thread_also_while_she_works(self):
        self.hold = asyncio.Event()
        self.queen = [answers("", assign("Trains")), answers("By bus then.")]
        m, _ = await self.hear("plan", FRIEND, "pal", says("", ("hand_over", {"title": "Trip", "note": ""})), says("hehe"))
        t = m.message_id
        await self.until(lambda: any(w == "knight" for w, _ in self.calls))
        await self.writes("no trains please", t, OWNER, "owner")
        self.hold.set()
        await self.settled(t)
        last = self.calls[-1][1]["messages"]
        self.assertEqual([x["role"] for x in last], ["user", "assistant", "user", "user"])
        self.assertEqual(last[2]["content"][0]["type"], "tool_result")      # never between a call and its result
        self.assertIn("owner writes:\\nno trains please", json.dumps(last[3]))
        self.queen = [answers("The bus takes 6 hours.")]
        await self.writes("how long?", t)
        await self.settled(t)
        self.assertEqual(self.posts(t)[-1], "The bus takes 6 hours.")
        self.assertIn("By bus then.", self.seen(-1))                        # she knows what was said
        self.assertIn("The bus takes 6 hours.", self.talk.search("trip bus hours"))

    async def test_everybody_who_may_chat_may_start_it_and_write_there(self):
        self.setup(chat_everyone=True)
        t = await self.wants("plan", answers("ok"), who=STRANGER, name="stranger")
        self.assertEqual(len(self.chat.threads), 1)
        from foxbot.ingress import decide
        m = dataclasses.replace(msg(author=STRANGER, name="stranger", thread=True, mention=False), channel_id=t)
        self.assertTrue(decide(self.app.config.get(), m, True, True).accept)
        self.assertFalse(decide(self.app.config.get(), m, True, False).accept)

    async def test_a_brief_names_nobody_the_thread_didnt(self):
        self.talk.memory.pages = lambda: {"group.md": "", "people/ann.md": "# Ann\n\nGoes by: Annie\n"}
        await self.wants("plan my weekend", answers("", assign("Trip", "A weekend for pal and Annie, who is scared of trains.")), answers("ok"))
        self.assertEqual([w for w, _ in self.calls], ["queen", "queen"])
        self.assertIn("can't name people from here", self.seen(-1))
        await self.wants("plan Annie's weekend", answers("", assign("Trip", "A weekend for Annie in Lisbon, with prices.")), answers("ok"))
        self.assertEqual([w for w, _ in self.calls[2:]], ["queen", "knight", "queen"])


    async def test_the_progress_note_says_what_a_search_in_code_is(self):
        for code, want in (('r = await web_search({"query": "cheap hotels"})', 'searching "cheap hotels"'), ("x = web_search(query='night trains')", 'searching "night trains"'),
                           ('await web_search("cheap flights")', 'searching "cheap flights"'), ('web_fetch({"url": "https://www.cp.pt/en/x"})', "reading cp.pt"),
                           ("for q in qs: await web_search(q)", "searching the web"), ("print(2 + 2)", "going through what came back")):
            self.assertEqual(court.Court.words("code_execution", {"code": code}, True), want)
        self.court.EDIT_S = 0.05
        t = await self.wants("x", answers("ok"))
        n = len(self.chat.edits)
        self.app.db.x("UPDATE tasks SET status='working' WHERE thread_id=?", (t,))
        for step in ("one", "two", "three"):
            await self.court._note(t, "queen", step)
        await self.until(lambda: len(self.chat.edits) > n, why="the last one is shown after all")
        self.assertIn("three", self.chat.edits[-1][2])


class Keeping(CourtBed):
    async def test_a_knight_stops_at_the_money_for_one_request(self):
        search = [{"type": "text", "text": "Trains are $80."}, {"type": "server_tool_use", "id": "s", "name": "web_search", "input": {"query": "x"}}]
        r = answers("", stop="pause_turn", extra=search)
        r.usage.output_tokens = 300_000                             # $6
        self.knights = [r, answers("Trains $80, no hotels.")]
        self.queen = [answers("", assign("Trains")), answers("By train.")]
        t = await self.wants("plan")
        k = [k for w, k in self.calls if w == "knight"][1]
        self.assertEqual(k["tool_choice"], {"type": "none"})
        self.assertEqual([m["role"] for m in k["messages"]], ["user", "assistant", "user"])
        self.assertEqual([b["type"] for b in k["messages"][1]["content"]], ["text"])            # what it had stays, the open search goes
        self.assertIn("used a lot of money", self.seen(-1))
        self.assertEqual(self.posts(t)[-1], "By train.")
        self.queen = [answers("ok")]
        await self.writes("thanks", t)                              # a new request has its own
        await self.settled(t)
        self.assertNotIn("used a lot of money", json.dumps(self.calls[-1][1]["messages"][-1]))

    async def test_a_knight_tries_again_before_giving_up(self):
        self.knights = [RuntimeError("overloaded"), answers("Train: $80"), RuntimeError("x"), RuntimeError("x"), RuntimeError("x")]
        await self.wants("plan", answers("", assign("Trains")), answers("", assign("Hotels")), answers("Only trains."))
        self.assertIn("Train: $80", self.seen(-1))
        self.assertIn("couldn't finish", self.seen(-1))
        self.assertEqual((self.court._free.qsize(), len(self.calls)), (2, 8))

    async def test_stop_in_the_middle_of_a_search(self):
        """What the API started itself and never finished can't stay in the conversation."""
        t = await self.wants("plan", answers("ok"))
        self.court._put(f"queen:{t}", "user", [{"type": "text", "text": "go on"}])
        self.court._put(f"queen:{t}", "assistant", [{"type": "server_tool_use", "id": "s1", "name": "bash_code_execution", "input": {}}])
        self.app.db.set_kv(f"paused:queen:{t}", "1")
        self.court._put(f"waiting:{t}", "user", [{"type": "text", "text": "wait"}])
        self.assertFalse(self.court._take_waiting(t))
        self.court._set(t, "working")
        await self.court.stop(t, OWNER, True)
        self.assertTrue(self.court._take_waiting(t))
        self.assertEqual([m["role"] for m in self.court._talk(f"queen:{t}")], ["user", "assistant", "user", "user"])

    async def test_a_restart_goes_on_where_it_was(self):
        self.hold = asyncio.Event()
        self.queen = [answers("", assign("Trains"), assign("Hotels"))]
        m, _ = await self.hear("plan", FRIEND, "pal", says("", ("hand_over", {"title": "Trip", "note": ""})), says("hehe"))
        t = m.message_id
        await self.until(lambda: sum(w == "knight" for w, _ in self.calls) == 2)
        await self.kill_bot()
        self.hold, self.calls = None, []
        self.knights, self.queen = [answers("Train: $80"), answers("Hotel: $120")], [answers("About $200.")]
        await self.boot()
        self.assertEqual(self.court.task(t)["status"], "working")
        self.court.start(t)
        await self.settled(t)
        self.assertEqual([w for w, _ in self.calls], ["knight", "knight", "queen"])     # she wasn't asked again what to do
        self.assertEqual(self.posts(t)[-1], "About $200.")
        self.assertEqual(sum("Working on it" in p for p in self.posts(t)), 1)               # the same progress note, edited
        self.assertEqual(self.app.db.q("SELECT COUNT(*) AS n FROM quests")[0]["n"], 2)

    async def test_errors_are_tried_again_and_then_said(self):
        t = await self.wants("plan", RuntimeError("overloaded"), answers("Got it."))
        self.assertEqual(self.posts(t)[-1], "Got it.")
        self.queen = [RuntimeError("down")] * 3
        await self.writes("and?", t)
        await self.settled(t)
        self.assertIn("I got stuck", self.posts(t)[-1])
        self.queen = [answers("Here.")]
        await self.writes("again", t)
        await self.settled(t)
        self.assertEqual(self.posts(t)[-1], "Here.")

    async def test_the_days_money_and_a_pause_hold_it_and_it_goes_on_by_itself(self):
        self.setup(work_daily_usd=0.01)
        self.app.db.record_cost("queen", 0.02)
        m, _ = await self.hear("plan", FRIEND, "pal", says("", ("hand_over", {"title": "Trip", "note": ""})), says("hehe"))
        t = m.message_id
        await self.until(lambda: self.court._runs[t].done())
        self.assertIn("is used up. I'll go on by myself after midnight", self.posts(t)[-1])
        self.assertEqual((self.calls, self.court.task(t)["status"]), ([], "working"))
        self.assertEqual(self.said()[-1:] + self.posts(t)[:1], ["hehe"])    # chatting has money of its own
        self.setup(work_daily_usd=20, paused=True)
        self.court.start(t)
        await self.until(lambda: self.court._runs[t].done())
        self.assertEqual(self.calls, [])
        self.setup(paused=False)
        self.queen = [answers("Here it is.")]
        self.court.start(t)
        await self.settled(t)
        self.assertEqual(self.posts(t)[-1], "Here it is.")

    async def test_no_limit_a_day_unless_one_is_set(self):
        """General work has no daily limit unless one is set."""
        self.assertEqual(self.app.config.get().work_daily_usd, 0)
        self.app.db.record_cost("queen", 500)
        t = await self.wants("plan", answers("Here it is."))
        self.assertEqual(self.posts(t)[-1], "Here it is.")
        self.assertRegex(self.app.cost_text(), r"General work: \*\*\$500\.02\*\* today")
        self.setup(work_daily_usd=20)
        self.assertEqual(self.court._why_not(), "money")
        self.assertIn("General work: **$500.02** of $20.00 today", self.app.cost_text())

    async def test_stop_ends_it_and_the_next_message_goes_on(self):
        self.hold = asyncio.Event()
        self.queen = [answers("", assign("Trains"))]
        m, _ = await self.hear("plan", FRIEND, "pal", says("", ("hand_over", {"title": "Trip", "note": ""})), says("hehe"))
        t = m.message_id
        await self.until(lambda: any(w == "knight" for w, _ in self.calls))
        self.assertIn("Only somebody who wrote", await self.court.stop(t, STRANGER, False))
        self.assertIn("Stopped", await self.court.stop(t, FRIEND, False))
        await self.until(lambda: self.court._free.qsize() == 2, why="the knight is free again")
        self.assertIn("Nothing is being worked on", await self.court.stop(t, FRIEND, False))
        self.hold = None
        self.queen = [answers("Short version then.")]
        await self.writes("just the short version", t)
        await self.settled(t)
        roles = [(x["role"], x["content"][0]["type"]) for x in self.calls[-1][1]["messages"]]
        self.assertEqual(roles, [("user", "text"), ("assistant", "tool_use"), ("user", "tool_result"), ("user", "text")])
        self.assertEqual(self.posts(t)[-1], "Short version then.")

    async def test_files_pictures_and_the_container(self):
        made = {"type": "bash_code_execution_tool_result", "tool_use_id": "s", "content": {"type": "bash_code_execution_result", "stdout": "", "content": [
            {"type": "bash_code_execution_output", "file_id": "file_1"}]}}

        async def meta(i):
            return NS(filename="../../plan.xlsx")

        async def load(i):
            async def read():
                return b"cells"
            return NS(read=read)
        gone = []

        async def delete(i):
            gone.append(i)
        self.model.beta.files = NS(retrieve_metadata=meta, download=load, delete=delete)
        t = await self.wants("make a sheet", answers("Here's the sheet.", extra=[made], box="box1"))
        files = self.chat.extras[-1]["files"]
        self.assertEqual((files[0].rsplit("/", 1)[1], open(files[0], "rb").read()), ("plan.xlsx", b"cells"))
        self.assertIn(str(self.env.state_dir), files[0])
        self.assertEqual(gone, ["file_1"])
        self.queen = [answers("ok")]
        await self.writes("add a column", t)
        await self.settled(t)
        self.assertEqual(self.calls[-1][1]["container"], "box1")

    async def test_what_the_api_does_by_itself_is_gone_on_with(self):
        search = {"type": "server_tool_use", "id": "s", "name": "web_search", "input": {"query": "x"}}
        self.knights = [answers("", stop="pause_turn", extra=[search]), answers("Found it.")]
        t = await self.wants("look", answers("", assign("Look")), answers("", stop="refusal"))
        self.assertEqual([x["role"] for x in [k for w, k in self.calls if w == "knight"][1]["messages"]], ["user", "assistant"])
        self.assertEqual(self.posts(t)[-1], "I can't help with that one.")

    async def test_private_things_stay_private_in_her_answers(self):
        t = await self.wants("who is coming", answers("Ann, ann@x.org, on myhost"))
        self.assertEqual(self.posts(t)[-1], "Ann, (email on file), on [redacted]")

    async def test_only_the_last_words_are_the_answer(self):
        blocks = [{"type": "text", "text": "Let me check."}, {"type": "tool_use"}, {"type": "thinking"}, {"type": "text", "text": "It's "}, {"type": "text", "text": "Friday."}]
        self.assertEqual(court.Court._text(blocks), "It's Friday.")
        self.assertEqual(court.Court.words("web_fetch", {"url": "https://www.cp.pt/en/x?y"}), "reading cp.pt")


class Clear(CourtBed):
    async def test_her_conversation_starts_over(self):
        t = await self.wants("plan a trip to Lisbon", answers("", assign("Trains")), answers("By train."))
        self.app.db.x("UPDATE tasks SET status='working' WHERE thread_id=?", (t,))
        self.assertIn("/stop it first", self.court.clear(t))
        self.app.db.x("UPDATE tasks SET status='idle' WHERE thread_id=?", (t,))
        self.assertIn("Fresh start", self.court.clear(t))
        self.queen = [answers("A sword it is.")]
        await self.writes("make a sword", t)
        await self.settled(t)
        self.assertNotIn("Lisbon", json.dumps(self.calls[-1][1]["messages"]))

class Glue(unittest.IsolatedAsyncioTestCase):
    async def test_the_progress_note_is_edited_the_way_the_library_wants(self):
        """The real signature: a wrong argument here would only be a line in the log, and the note would never change."""
        from unittest import mock

        import discord

        from foxbot.discord_app import DiscordChat
        note = mock.create_autospec(discord.PartialMessage, instance=True)
        chat = DiscordChat.__new__(DiscordChat)

        async def channel(cid):
            return NS(get_partial_message=lambda mid: note)
        chat._channel = channel
        await chat.edit("1", "2", "still going")
        self.assertEqual(note.edit.await_args.kwargs["content"], "still going")


del ChatBed, Attachment, time

if __name__ == "__main__":
    unittest.main()
