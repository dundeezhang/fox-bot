"""Scheduled jobs (foxbot/schedule.py, and chat.py's jobs)."""
import time
import unittest
from datetime import datetime

from foxbot.memory import MemoryProblem
from foxbot.settings import ZoneInfo
from foxbot.schedule import due_after, normal, weekdays, when

TZ = ZoneInfo("America/New_York")

from helpers import CHANNEL, FRIEND, OWNER, STRANGER
from test_chat import ChatBed, says


def at(*a):
    return datetime(*a, tzinfo=TZ).timestamp()


THURSDAY = at(2026, 12, 10, 21, 30)


class Times(unittest.TestCase):
    def setUp(self):
        from foxbot import settings
        before, settings._ZONE[0] = settings._ZONE[0], TZ
        self.addCleanup(settings._ZONE.__setitem__, 0, before)

    def due(self, every, t="", on="", now=THURSDAY):
        return when(due_after(*normal(every, t, on, now), now))

    def test_what_people_leave_out(self):
        for args, want in ((("day",), "Friday, December 11, at 10:00 AM"), (("day", "22:15"), "Thursday, December 10, at 10:15 PM"),
                           (("week",), "Thursday, December 17, at 10:00 AM"), (("week", "17:00", "Fridays"), "Friday, December 11, at 5:00 PM"),
                           (("week", "", "tue and sat"), "Saturday, December 12, at 10:00 AM"), (("weekdays", "9:05", "", at(2026, 12, 11, 10)), "Monday, December 14, at 9:05 AM"),
                           (("month", "", "31", at(2027, 2, 2)), "Sunday, February 28, at 10:00 AM"), (("month",), "Sunday, January 10, at 10:00 AM"),
                           (("once", "", ""), "Friday, December 11, at 10:00 AM"), (("once", "23:00", ""), "Thursday, December 10, at 11:00 PM"),
                           (("once", "0:30", "2026-12-24"), "Thursday, December 24, at 12:30 AM"), (("hour", "00:15"), "Thursday, December 10, at 10:15 PM")):
            self.assertEqual(self.due(*args), want, args)
        self.assertIsNone(due_after(*normal("once", "", "2026-12-01", THURSDAY), THURSDAY))
        for bad in (("minute",), ("day", "25:00"), ("day", "5pm"), ("week", "", "someday"), ("month", "", "32"), ("once", "", "tomorrow")):
            with self.assertRaises(MemoryProblem, msg=bad):
                normal(*(bad + ("",) * (3 - len(bad))), THURSDAY)
        self.assertEqual(weekdays("Mondays, weds and every Sunday"), [0, 2, 6])

    def test_ten_stays_ten_when_the_clocks_change(self):
        for before, after in ((at(2027, 3, 13, 12), at(2027, 3, 14, 10)), (at(2026, 10, 31, 12), at(2026, 11, 1, 10))):
            got = due_after("day", "10:00", "", before)
            self.assertEqual((got, datetime.fromtimestamp(got, TZ).hour), (after, 10))
        self.assertEqual(at(2027, 3, 14, 10) - at(2027, 3, 13, 10), 23 * 3600)


class Jobs(ChatBed):
    def job(self, what="post a fox fact", every="day", t="", on="", ping=False):
        return ("schedule", {"what": what, "every": every, "at": t, "on": on, "ping": ping})

    def rows(self):
        return [dict(r) for r in self.app.db.q("SELECT * FROM schedules ORDER BY id")]

    def make_due(self, n=1, ago=5):
        self.app.db.x("UPDATE schedules SET next=? WHERE id=?", (time.time() - ago, n))

    async def run_due(self):
        return [await self.talk.run_job(r) for r in self.talk.schedule.take_due()]

    async def test_a_job_runs_in_its_channel_by_itself(self):
        await self.hear("post a fox fact every day", FRIEND, "pal", says("", self.job()), says("Every day at 10!"))
        said = self.model.result()[0]["content"]
        self.assertRegex(said, r"^Job 1: every day at 10:00 AM\. Next: \w+, \w+ \d+, at 10:00 AM\. \(no time was given, so 10 AM: tell them\)$")
        self.assertEqual(await self.run_due(), [])
        self.make_due()
        self.model.script = [says("Foxes hear a watch tick 40 yards away.")]
        self.assertEqual(await self.run_due(), [True])
        self.assertEqual(self.chat.posts[-1], (CHANNEL, "Foxes hear a watch tick 40 yards away."))      # under nobody's message
        p = self.model.prompt()
        self.assertIn("time for a scheduled job", p)
        self.assertIn("post a fox fact", p)
        self.assertNotIn("schedule", [t["name"] for t in self.model.asked[-1]["tools"]])            # a job makes no jobs
        self.assertGreater(self.rows()[0]["next"], time.time())
        self.assertEqual(await self.run_due(), [])
        self.assertEqual(await self.talk.write_notes(time.time() + 3600), 1)                        # only what pal said is noted

    async def test_missed_while_off_comes_once(self):
        self.talk.schedule.add("say hi", "hour", "00:00", "", CHANNEL, FRIEND, "pal", time.time() - 3 * 86400)
        await self.kill_bot()
        await self.boot()
        self.talk = self.app.chat
        self.assertEqual(await self.run_due(), [True])
        self.assertEqual((len(self.chat.posts), await self.run_due()), (1, []))

    async def test_list_cancel_and_limits(self):
        self.setup(chat_everyone=True)
        await self.hear("daily fact", FRIEND, "pal", says("", self.job()), says("ok"))
        await self.hear("what's scheduled? stop it", STRANGER, "stranger", says("", ("schedules", {}), ("cancel_schedule", {"job": "1"})), says("no"))
        listed, refused = self.model.result()
        self.assertIn("- job 1, pal's, in <#", listed["content"])
        self.assertIn("only pal or the owner", refused["content"])
        await self.hear("stop it", OWNER, "owner", says("", ("cancel_schedule", {"job": "job 1"})), says("gone"))
        self.make_due()
        self.assertEqual((await self.run_due(), self.talk.schedule.listing()), ([], "Nothing is scheduled."))
        self.talk.schedule.add("say hi", "hour", "", "", CHANNEL, STRANGER, "stranger")
        with self.assertRaises(MemoryProblem):
            self.talk.schedule.add("say ho", "hour", "", "", CHANNEL, STRANGER, "stranger")
        for _ in range(10):
            self.talk.schedule.add("say hi", "day", "", "", CHANNEL, FRIEND, "pal")
        with self.assertRaises(MemoryProblem):
            self.talk.schedule.add("say hi", "day", "", "", CHANNEL, FRIEND, "pal")

    async def test_a_failure_is_tried_again_quietly_and_only_a_pause_skips_a_job(self):
        self.talk.schedule.add("say hi", "day", "", "", CHANNEL, FRIEND, "pal")
        for want in (1, 2, 0):
            self.make_due()
            self.model.script = [RuntimeError("api down")]
            self.assertEqual(await self.run_due(), [False])
            self.assertEqual(self.rows()[0]["fails"], want)
        self.assertEqual(self.chat.posts + self.chat.replies, [])           # nobody asked, so nobody hears about it
        self.setup(chat_daily_usd=1)
        self.app.db.record_cost("chat_job", 5)                              # what jobs cost isn't chat money
        self.assertEqual(self.talk.spent_today(), 0)
        await self.hear("hi", FRIEND)
        self.assertEqual(self.said()[-1][1], "ok")
        self.app.db.record_cost("chat", 5)                                  # and when that is used up, jobs still run
        await self.hear("hi", FRIEND)
        self.assertIn("today's chatting money", self.said()[-1][1])
        self.make_due()
        self.assertEqual((await self.run_due(), self.chat.posts[-1][1]), ([True], "ok"))
        self.assertEqual(self.app.db.q("SELECT kind FROM costs ORDER BY id DESC LIMIT 1")[0]["kind"], "chat_job")
        self.chat.replies.clear()
        self.chat.posts.clear()
        asked = len(self.model.asked)
        self.setup(chat_daily_usd=10, paused=True)
        self.make_due()
        await self.run_due()
        self.assertEqual((len(self.model.asked), self.chat.posts + self.chat.replies), (asked, []))

    async def test_once_is_over_after_it_ran(self):
        await self.hear("remind me tomorrow to call Ann", FRIEND, "pal", says("", self.job("remind pal to call Ann", "once", ping=True)), says("ok"))
        self.make_due()
        self.model.script = [says("pal, call Ann!")]
        self.assertIn("Job 1: once. Next: ", self.model.result(1)[0]["content"])
        self.assertEqual(await self.run_due(), [True])
        self.assertEqual((self.chat.posts[-1][1], self.chat.extras[-1]), (f"<@{FRIEND}> pal, call Ann!", {"embed": True, "ping": FRIEND}))
        self.assertEqual((self.rows()[0]["status"], self.talk.schedule.active()), ("done", []))


del ChatBed             # its own tests run in test_chat

if __name__ == "__main__":
    unittest.main()
