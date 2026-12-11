"""Is the bot in the middle of something a restart would cut off? An answer in the chat or a slash command is; the queen's work isn't,
because it goes on after a restart where it was. Hub.busy writes run/busy.json every couple of seconds; `foxbotctl restart` reads it
here and refuses while anything is in flight."""
from __future__ import annotations

import json
import os
import time
from pathlib import Path

STALE_S = 15.0
IDLE, BUSY, UNKNOWN = 0, 1, 2


def _alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


def check(state_dir: Path, now: float | None = None) -> tuple[int, str]:
    """(IDLE | BUSY | UNKNOWN, one line for a person)."""
    f = Path(state_dir) / "run" / "busy.json"
    try:
        d = json.loads(f.read_text())
        pid, at = int(d["pid"]), float(d["at"])
    except FileNotFoundError:
        return IDLE, "idle: the bot isn't running (no busy file)"
    except (OSError, ValueError, KeyError, TypeError) as e:
        return UNKNOWN, f"can't tell: {f.name} is unreadable ({type(e).__name__})"
    if not _alive(pid):
        return IDLE, "idle: the bot isn't running"
    age = (now or time.time()) - at
    if age > STALE_S:
        return UNKNOWN, f"can't tell: the bot (pid {pid}) last wrote {f.name} {int(age)} s ago"
    parts = []
    if d.get("answering"):
        parts.append("answering somebody in Discord (a few seconds)")
    if parts:
        return BUSY, "busy: " + "; ".join(parts)
    return IDLE, "idle: nothing running"
