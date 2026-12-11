#!/usr/bin/env python3
"""All tests, side by side: python3 tests/run.py [-j N] [words...]

Most of the time goes into real git repos, one test after the other on one core. Here every core takes the next test as soon as it's free, the ones that took
longest last time first. `words`: only tests whose name has one of them. `python3 -m unittest discover -s tests` still does the same, only slower."""
from __future__ import annotations

import argparse
import json
import multiprocessing as mp
import os
import sys
import tempfile
import time
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
TIMES = Path(tempfile.gettempdir()) / f"foxbot-test-times-{os.getuid()}.json"


def tests() -> dict[str, unittest.TestCase]:
    sys.path[:0] = [str(HERE), str(HERE.parent)]
    out: dict[str, unittest.TestCase] = {}

    def walk(s) -> None:
        for t in s:
            walk(t) if isinstance(t, unittest.TestSuite) else out.setdefault(t.id(), t)
    walk(unittest.TestLoader().discover(str(HERE)))
    return out


def work(todo, done) -> None:
    have = tests()
    while (name := todo.get()) is not None:
        r, start = unittest.TestResult(), time.monotonic()
        r.buffer = True
        unittest.TestSuite([have[name]]).run(r)
        bad = [text for _, text in [*r.failures, *r.errors]] + [f"{t}: unexpected success" for t in r.unexpectedSuccesses]
        done.put((name, time.monotonic() - start, "\n".join(bad), bool(r.skipped)))


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("-j", type=int, default=os.cpu_count() or 4)
    ap.add_argument("words", nargs="*")
    a = ap.parse_args()
    start = time.monotonic()
    names = [n for n in tests() if not a.words or any(w in n for w in a.words)]
    try:
        took = json.loads(TIMES.read_text())
    except (OSError, ValueError):
        took = {}
    names.sort(key=lambda n: -took.get(n, 1.0))
    ctx = mp.get_context("spawn")
    todo, done = ctx.Queue(), ctx.Queue()
    for n in names:
        todo.put(n)
    workers = [ctx.Process(target=work, args=(todo, done), daemon=True) for _ in range(min(a.j, len(names)))]
    for p in workers:
        todo.put(None)
        p.start()
    left, failed, skipped = set(names), [], 0
    while left:
        try:
            name, s, bad, skip = done.get(timeout=5)
        except Exception:
            if not any(p.is_alive() for p in workers):         # a test took its whole process down
                failed += [(n, "never came back") for n in sorted(left)]
                break
            continue
        left.discard(name)
        took[name] = round(s, 2)
        skipped += skip
        if bad:
            failed.append((name, bad))
            print(f"FAIL: {name}\n{bad}", flush=True)
    for p in workers:
        p.join(5)
    try:
        TIMES.write_text(json.dumps(took))
    except OSError:
        pass
    print(f"Ran {len(names)} tests in {time.monotonic() - start:.1f}s on {len(workers)} processes")
    print(f"FAILED ({len(failed)})\n" + "\n".join(n for n, _ in failed) if failed else f"OK ({skipped} skipped)")
    return 1 if failed or not names else 0


if __name__ == "__main__":
    sys.exit(main())
