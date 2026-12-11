"""Starting child processes without the Python 3.12 hang.

In 3.12 (Ubuntu 24.04's Python) a task cancelled while ``asyncio.create_subprocess_exec`` is still connecting the pipes
waits for the child inside asyncio, and if the child has already exited, nothing ever wakes it: the task, and the job it
belongs to, hang for good. ``spawn`` lets the creation finish in a task of its own,
so a cancellation goes through at once, and ends a child that nobody is left to wait for."""
from __future__ import annotations

import asyncio
import os
import signal


async def spawn(*argv: str, **kwargs) -> asyncio.subprocess.Process:
    """asyncio.create_subprocess_exec, safe to cancel."""
    made = asyncio.ensure_future(asyncio.create_subprocess_exec(*argv, **kwargs))
    try:
        return await asyncio.shield(made)
    except asyncio.CancelledError:
        made.add_done_callback(lambda t: _abandon(t, bool(kwargs.get("start_new_session"))))
        raise


def _abandon(made: asyncio.Future, group: bool) -> None:
    if made.cancelled() or made.exception() is not None:
        return
    p = made.result()
    try:
        os.killpg(p.pid, signal.SIGKILL) if group else p.kill()
    except (ProcessLookupError, PermissionError):
        pass
    _reaping.add(t := asyncio.ensure_future(p.wait()))
    t.add_done_callback(_reaping.discard)


_reaping: set = set()
