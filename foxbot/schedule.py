"""Things the chat part does at a set time.

A job is a request with a clock on it. When it's due, the request is answered as if the person who made it had just written it: with their
rights as they are then, in the channel it was made in. Times are wall-clock times on the server's clock (the admin page's time zone), also after the clock changes. All of it is in
the database; `next` is moved on before a job runs, so a crash in the middle never does it twice."""
from __future__ import annotations

import re
import time
from datetime import date, datetime, timedelta
from .settings import zone

from .db import DB
from .memory import MemoryProblem

DAYS = ("monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday")
EVERY = ("once", "hour", "day", "weekdays", "week", "month")
PER_PERSON, ALL = 10, 60
DEFAULT_AT = "10:00"


def clock(at: str) -> tuple[int, int]:
    m = re.fullmatch(r"(\d{1,2}):(\d\d)", at.strip())
    if not m or int(m.group(1)) > 23 or int(m.group(2)) > 59:
        raise MemoryProblem("`at` must be a time like 17:30, or empty")
    return int(m.group(1)), int(m.group(2))


def weekdays(on: str) -> list[int]:
    got = []
    for w in re.findall(r"[a-z]+", on.lower()):
        if w in ("and", "on", "every"):
            continue
        hit = [i for i, d in enumerate(DAYS) if len(w) > 2 and d.startswith(w.removesuffix("s") if w not in DAYS else w)]
        if len(hit) != 1:
            raise MemoryProblem(f"{w!r} isn't a day of the week")
        got.append(hit[0])
    return sorted(set(got))


def normal(every: str, at: str, on: str, now: float) -> tuple[str, str, str]:
    """(every, at, on) with nothing left open: no time means 10:00, a week without a day is today's weekday, a month today's date."""
    every, today = every.strip().lower(), datetime.fromtimestamp(now, zone())
    if every not in EVERY:
        raise MemoryProblem(f"`every` must be one of {', '.join(EVERY)}")
    h, m = clock(at or DEFAULT_AT)
    if every == "week":
        on = ",".join(str(i) for i in (weekdays(on) if on.strip() else [today.weekday()]))
    elif every == "month":
        n = re.sub(r"\D", "", on) or str(today.day)
        if not 1 <= int(n) <= 31:
            raise MemoryProblem("the day of the month is 1 to 31")
        on = str(int(n))
    elif every == "once":
        if on.strip():
            try:
                on = date.fromisoformat(on.strip()).isoformat()
            except ValueError:
                raise MemoryProblem("for something that happens once, `on` is a date like 2026-12-24") from None
        else:           # today if the time is still ahead, else tomorrow
            on = (today.date() + timedelta(days=(h, m) <= (today.hour, today.minute))).isoformat()
    else:
        on = ""
    return every, f"{h:02d}:{m:02d}", on


def due_after(every: str, at: str, on: str, after: float) -> float | None:
    """The first time after `after`; None if there is none (a date that has passed)."""
    h, m = clock(at)
    start = datetime.fromtimestamp(after, zone())
    if every == "hour":
        t = start.replace(minute=m, second=0, microsecond=0).timestamp()
        return t if t > after else t + 3600
    if every == "once":
        d = date.fromisoformat(on)
        t = datetime(d.year, d.month, d.day, h, m, tzinfo=zone()).timestamp()
        return t if t > after else None
    for i in range(0, 64):
        d = start.date() + timedelta(days=i)
        last = (d.replace(day=28) + timedelta(days=4)).replace(day=1) - timedelta(days=1)
        if every == "weekdays" and d.weekday() > 4 or every == "week" and str(d.weekday()) not in on.split(",") or \
                every == "month" and d.day != min(int(on), last.day):           # the 31st is the last day of a shorter month
            continue
        t = datetime(d.year, d.month, d.day, h, m, tzinfo=zone()).timestamp()
        if t > after:
            return t
    return None


def when(ts: float) -> str:
    t = datetime.fromtimestamp(ts, zone())
    return f"{t:%A, %B} {t.day}, at {t.hour % 12 or 12}:{t:%M} {'AM' if t.hour < 12 else 'PM'}"


def words(r) -> str:
    h, m = clock(r["at"])
    at = f"{h % 12 or 12}:{m:02d} {'AM' if h < 12 else 'PM'}"
    if r["every"] == "week":
        return f"every {' and '.join(DAYS[int(i)].title() for i in r['on_'].split(','))} at {at}"
    return {"once": "once", "hour": f"every hour, {m:02d} minutes past", "day": f"every day at {at}", "weekdays": f"Monday to Friday at {at}",
            "month": f"every month on day {r['on_']} at {at}"}[r["every"]]


class Schedule:
    def __init__(self, db: DB):
        self.db = db

    def add(self, what: str, every: str, at: str, on: str, channel_id: str, author_id: str, author_name: str, now: float | None = None,
            ping: bool = False) -> str:
        now = now or time.time()
        what = " ".join(what.split())[:1000]
        if len(what) < 3:
            raise MemoryProblem("say what should be done")
        if len(self.active(author_id)) >= PER_PERSON or len(self.active()) >= ALL:
            raise MemoryProblem(f"that's too many: {PER_PERSON} jobs a person, {ALL} in all. One has to be cancelled first")
        if every.strip().lower() == "hour" and any(r["every"] == "hour" for r in self.active(author_id)):
            raise MemoryProblem("one hourly job a person; they have one already")
        open_ = [x for x, gave in (("no time was given, so 10 AM", at.strip()), ("no day was given, so today's weekday", every != "week" or on.strip())) if not gave]
        every, at, on = normal(every, at, on, now)
        due = due_after(every, at, on, now)
        if due is None:
            raise MemoryProblem("that time has passed already")
        n = self.db._insert("schedules", {"channel_id": channel_id, "author_id": author_id, "author_name": author_name, "what": what, "every": every,
                                          "at": at, "on_": on, "ping": int(ping), "next": due, "status": "on", "created": now, "fails": 0})
        r = self.db.q("SELECT * FROM schedules WHERE id=?", (n,))[0]
        return f"Job {n}: {words(r)}. Next: {when(due)}." + (f" ({'; '.join(open_)}: tell them)" if open_ and every != "hour" else "")

    def active(self, author_id: str = "") -> list:
        return self.db.q("SELECT * FROM schedules WHERE status='on' AND (?='' OR author_id=?) ORDER BY next", (author_id, author_id))

    def listing(self) -> str:
        return "\n".join(f"- job {r['id']}, {r['author_name']}'s, in <#{r['channel_id']}>, {words(r)}, next {when(r['next'])}: {r['what']}"
                         for r in self.active()) or "Nothing is scheduled."

    def cancel(self, number: str, author_id: str, owner: bool) -> str:
        r = next((r for r in self.active() if str(r["id"]) == re.sub(r"\D", "", number)), None)
        if r is None:
            raise MemoryProblem("there is no such job; look at the list")
        if not owner and r["author_id"] != author_id:
            raise MemoryProblem(f"only {r['author_name']} or the owner can cancel that one")
        self.db.x("UPDATE schedules SET status='cancelled' WHERE id=?", (r["id"],))
        return f"Job {r['id']} is cancelled: {r['what']}"

    def take_due(self, now: float | None = None) -> list:
        """Jobs that are due, each already moved on to its next time. Whatever was missed while the bot was off comes once."""
        now, out = now or time.time(), []
        for r in self.db.q("SELECT * FROM schedules WHERE status='on' AND next<=? ORDER BY next", (now,)):
            due = due_after(r["every"], r["at"], r["on_"], now) if r["every"] != "once" else None
            self.db.x("UPDATE schedules SET next=COALESCE(?, next), last=?, status=? WHERE id=?", (due, now, "on" if due else "done", r["id"]))
            out.append(r)
        return out

    def failed(self, r, now: float | None = None) -> None:
        """Once more in ten minutes, twice at most; then it waits for its next time."""
        if r["fails"] < 2:
            self.db.x("UPDATE schedules SET next=MIN(?, CASE WHEN status='on' THEN next ELSE 9e12 END), status='on', fails=fails+1 WHERE id=?",
                      ((now or time.time()) + 600, r["id"]))
        else:
            self.db.x("UPDATE schedules SET fails=0 WHERE id=?", (r["id"],))

    def went_well(self, r) -> None:
        self.db.x("UPDATE schedules SET fails=0 WHERE id=?", (r["id"],))
