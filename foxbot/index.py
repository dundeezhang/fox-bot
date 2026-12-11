"""Finds things fast in everything the chat part can know.

One full-text index in memory (SQLite's FTS5, nothing to install), in parts: the knowledge base's pages, the queen's work, and what was said to
the bot. A part is only made again when its source changed: the pages by their commit, the rest by what's in the database.
Word forms count as the same word, beginnings of words match, and if nothing is found it looks again for words spelled roughly like it."""
from __future__ import annotations

import re
import sqlite3
import threading

SKIP = set("a an and are as at be but by can did do does for from get give had has have he her him his how i if in is it its me my no not of on or our "
           "out please say send she show so tell that the their them then there they this to up us was we what what's whats when where which who "
           "who's whos why will with would you your".split())
# what a hit is worth, by where it is: what people wrote down on purpose before talk
WORTH = {"link": 1.6, "person": 1.5, "group": 1.5, "clip": 1.5, "picture": 1.4, "work": 0.9, "said": 0.6}


def terms(text: str) -> list[str]:
    got = [w.strip("'.-") for w in re.findall(r"[\w][\w.'-]*", text.lower())]
    words = list(dict.fromkeys(re.sub(r"'s$", "", w) for w in got if len(w) > 1))
    return ([w for w in words if w not in SKIP] or words)[:16]


class Index:
    def __init__(self) -> None:
        self._c = sqlite3.connect(":memory:", check_same_thread=False)
        self._c.execute("CREATE VIRTUAL TABLE words USING fts5(name, body, part UNINDEXED, kind UNINDEXED, place UNINDEXED, "
                        "tokenize='porter unicode61 remove_diacritics 2')")
        self._c.execute("CREATE VIRTUAL TABLE bits USING fts5(name, body, part UNINDEXED, kind UNINDEXED, place UNINDEXED, tokenize='trigram')")
        self._lock = threading.Lock()
        self._made: dict[str, object] = {}

    def fill(self, part: str, stamp, rows) -> bool:
        """`rows()` gives (kind, place, name, text). Only called when `stamp` isn't the one this part was made from."""
        if self._made.get(part) == stamp:
            return False
        got = [(name, text, part, kind, place) for kind, place, name, text in rows() if text.strip()]
        with self._lock:
            self._c.execute("BEGIN")
            for table in ("words", "bits"):
                self._c.execute(f"DELETE FROM {table} WHERE part=?", (part,))
                if table == "words" or part == "pages":         # rough spelling only matters for names and what people saved
                    self._c.executemany(f"INSERT INTO {table} VALUES (?,?,?,?,?)", got)
            self._c.execute("COMMIT")
        self._made[part] = stamp
        return True

    def find(self, text: str, limit: int = 30, kinds: tuple[str, ...] = ()) -> list[tuple[str, str, str]]:
        """(kind, place, text), best first."""
        want = terms(text)
        if not want:
            return []
        quoted = [w.replace('"', "") for w in want]
        hits = self._ask("words", " OR ".join(f'"{w}"*' if len(w) > 2 else f'"{w}"' for w in quoted), limit, kinds)
        if not hits:
            bits = {w[i:i + 3] for w in quoted if len(w) > 3 for i in range(len(w) - 2)}
            need = max(2, len(bits) // 2)
            hits = [h for h in self._ask("bits", " OR ".join(f'"{b}"' for b in sorted(bits)), limit, kinds)
                    if sum(b in f"{h[1]} {h[2]}".lower() for b in bits) >= need] if bits else []
        return hits

    def _ask(self, table: str, query: str, limit: int, kinds: tuple[str, ...]) -> list[tuple[str, str, str]]:
        worth = " ".join(f"WHEN '{k}' THEN {v}" for k, v in WORTH.items())
        only = f" AND kind IN ({','.join('?' * len(kinds))})" if kinds else ""
        with self._lock:
            return self._c.execute(f"SELECT kind, place, body FROM {table} WHERE {table} MATCH ?{only} "
                                   f"ORDER BY bm25({table}, 4.0, 1.0) * CASE kind {worth} ELSE 1 END LIMIT ?", (query, *kinds, limit)).fetchall()
