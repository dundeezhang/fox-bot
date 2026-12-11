"""The cost ledger, and what /cost says. Every call to the Claude API books its own cost in the ``costs`` table
(db.record_cost) as soon as it returns; /cost is a plain SUM over the table. No model sees, writes or estimates the number."""
from __future__ import annotations

import re

from .db import DB

FOOTER_RE = re.compile(r"^[ \t]*-#[^\n]*spent all time in tokens[ \t]*$\n?", re.M | re.I)

CHAT = ("chat", "chat_notes")       # what the day's limit counts
JOBS = ("chat_job",)                # scheduled jobs have no limit of their own in dollars
COURT = ("queen", "knight")         # general work (court.py)


def report(db: DB, midnight: float, chat_cap: float, work_cap: float) -> str:
    """The answer to /cost: chat, scheduled jobs and general work, today and since the beginning."""
    got = {r["kind"]: (r["today"], r["total"]) for r in db.q(
        "SELECT kind, SUM(CASE WHEN ts>=? THEN cost_usd ELSE 0 END) AS today, SUM(cost_usd) AS total FROM costs GROUP BY kind", (midnight,))}

    def add(kinds) -> tuple[float, float]:
        return sum(got[k][0] for k in kinds if k in got), sum(got[k][1] for k in kinds if k in got)
    chat, jobs, court, other = add(CHAT), add(JOBS), add(COURT), add([k for k in got if k not in CHAT + JOBS + COURT])
    rows = [("Chat", chat, f" of ${chat_cap:,.2f}"), ("Scheduled jobs", jobs, ""), ("General work", court, f" of ${work_cap:,.2f}" if work_cap else "")]
    if other[1]:
        rows.append(("Other", other, ""))
    return "\n".join(f"{name}: **${today:,.2f}**{of} today, ${total:,.2f} all time" for name, (today, total), of in rows) + \
        f"\n**Total: ${sum(x[1][0] for x in rows):,.2f} today, ${sum(x[1][1] for x in rows):,.2f} all time**"


def strip_footer(text: str) -> str:
    """An old cost line under messages: taken out of what the model reads and writes."""
    return FOOTER_RE.sub("", text).rstrip()
