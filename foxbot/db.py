"""SQLite store: audit log, threads, what was said, the queen's work, costs, admin login state. One file, survives restarts."""
from __future__ import annotations

import json
import sqlite3
import threading
import time
from pathlib import Path

SCHEMA = """
CREATE TABLE IF NOT EXISTS threads (
    thread_id TEXT PRIMARY KEY, channel_id TEXT, root_message_id TEXT, author_id TEXT, created REAL, updated REAL,
    last_message_id TEXT, last_author_id TEXT, last_at REAL,
    title TEXT, title_at REAL, name TEXT,
    court INTEGER NOT NULL DEFAULT 0,       -- 1: the queen works here
    -- 0: no thread yet, answers go to the channel as replies to the root message. A thread made from a message has
    -- that message's id, so thread_id is right from the start.
    opened INTEGER NOT NULL DEFAULT 1);
CREATE TABLE IF NOT EXISTS audit (
    id INTEGER PRIMARY KEY AUTOINCREMENT, ts REAL, kind TEXT, actor TEXT, data TEXT);
CREATE TABLE IF NOT EXISTS magic_links (
    token_hash TEXT PRIMARY KEY, created REAL, expires REAL, used REAL, ip TEXT);
CREATE TABLE IF NOT EXISTS sessions (
    sid_hash TEXT PRIMARY KEY, stage TEXT, created REAL, expires REAL, csrf TEXT, ip TEXT,
    totp_failures INTEGER DEFAULT 0);
CREATE TABLE IF NOT EXISTS rate (
    key TEXT, ts REAL);
CREATE INDEX IF NOT EXISTS rate_key ON rate(key, ts);
CREATE TABLE IF NOT EXISTS kv (k TEXT PRIMARY KEY, v TEXT);
CREATE TABLE IF NOT EXISTS costs (
    id INTEGER PRIMARY KEY AUTOINCREMENT, ts REAL, kind TEXT, job INTEGER, thread TEXT, backend TEXT,
    cost_usd REAL NOT NULL, session_id TEXT, missing INTEGER NOT NULL DEFAULT 0, note TEXT, audit_id INTEGER UNIQUE);
-- what people said to the chat part and what it answered (chat.py); noted = its memory has been brought up to date with it
CREATE TABLE IF NOT EXISTS chats (
    id INTEGER PRIMARY KEY AUTOINCREMENT, message_id TEXT, channel_id TEXT, author_id TEXT, author_name TEXT, display_name TEXT,
    text TEXT, reply TEXT, created REAL, noted REAL, mentioned TEXT, timed INTEGER);
CREATE INDEX IF NOT EXISTS chats_channel ON chats(channel_id, id);
-- what the chat part does at a set time (schedule.py)
CREATE TABLE IF NOT EXISTS schedules (
    id INTEGER PRIMARY KEY AUTOINCREMENT, channel_id TEXT, author_id TEXT, author_name TEXT, what TEXT, every TEXT, at TEXT, on_ TEXT,
    ping INTEGER NOT NULL DEFAULT 0, next REAL, last REAL, status TEXT, fails INTEGER NOT NULL DEFAULT 0, created REAL);
-- the queen's general work (court.py): one task a thread, the pieces she gave to the knights, and what each of them said and did so far
CREATE TABLE IF NOT EXISTS tasks (
    thread_id TEXT PRIMARY KEY, title TEXT, status TEXT, author_id TEXT, author_name TEXT, message_id TEXT, asked TEXT, result TEXT,
    cost REAL NOT NULL DEFAULT 0, since REAL, created REAL, updated REAL);
CREATE TABLE IF NOT EXISTS quests (
    call TEXT PRIMARY KEY, thread_id TEXT, title TEXT, knight TEXT, report TEXT, created REAL, done REAL);
CREATE TABLE IF NOT EXISTS court_messages (
    id INTEGER PRIMARY KEY AUTOINCREMENT, who TEXT, role TEXT, content TEXT, created REAL);
CREATE INDEX IF NOT EXISTS court_who ON court_messages(who, id);
-- facts the chat part wants on somebody's page, until they're there (chat.py, flush_facts)
CREATE TABLE IF NOT EXISTS fact_queue (
    id INTEGER PRIMARY KEY AUTOINCREMENT, about TEXT, fact TEXT, day TEXT, created REAL);
-- pictures for the album that couldn't be saved yet (chat.py): tried again until they are
CREATE TABLE IF NOT EXISTS picture_queue (
    id INTEGER PRIMARY KEY AUTOINCREMENT, data TEXT, created REAL);
-- /mog (mog.py): messages that show two people's photos (closes: an open vote's end, else 0), the votes of open ones, and the boards
CREATE TABLE IF NOT EXISTS mog_posts (
    id INTEGER PRIMARY KEY AUTOINCREMENT, channel_id TEXT, message_id TEXT, a TEXT, b TEXT, title TEXT, closes REAL, created REAL, used TEXT);
CREATE TABLE IF NOT EXISTS mog_votes (post INTEGER, user_id TEXT, side TEXT, PRIMARY KEY (post, user_id));
CREATE TABLE IF NOT EXISTS mog_scores (title TEXT, user_id TEXT, rating REAL, won INTEGER, votes INTEGER, PRIMARY KEY (title, user_id));
"""

class DB:
    def __init__(self, path: Path):
        path.parent.mkdir(parents=True, exist_ok=True)
        self._c = sqlite3.connect(str(path), check_same_thread=False, isolation_level=None)
        self._c.row_factory = sqlite3.Row
        self._c.execute("PRAGMA journal_mode=WAL")
        self._lock = threading.Lock()
        with self._lock:
            self._c.executescript(SCHEMA)

    def q(self, sql: str, args: tuple = ()) -> list[sqlite3.Row]:
        with self._lock:
            return self._c.execute(sql, args).fetchall()

    def x(self, sql: str, args: tuple = ()) -> int:
        """Execute; returns the new row id for an INSERT, else the number of rows changed."""
        with self._lock:
            cur = self._c.execute(sql, args)
            return cur.lastrowid if sql.lstrip().upper().startswith("INSERT") else cur.rowcount

    # ---------------------------------------------------------------- audit
    def audit(self, kind: str, actor: str, **data) -> None:
        self.x("INSERT INTO audit(ts, kind, actor, data) VALUES (?,?,?,?)",
               (time.time(), kind, actor, json.dumps(data, default=str)[:20000]))

    def recent_audit(self, n: int = 100) -> list[sqlite3.Row]:
        return self.q("SELECT * FROM audit ORDER BY id DESC LIMIT ?", (n,))

    # ---------------------------------------------------------------- cost ledger (see ledger.py)
    def record_cost(self, kind: str, cost_usd: float | None, *, backend: str = "", job: int | None = None,
                    thread: str | None = None, session_id: str | None = None, note: str = "") -> None:
        """One model run's cost, from the run's own result. None (not reported) is stored as 0 and flagged."""
        missing = cost_usd is None or not isinstance(cost_usd, (int, float)) or cost_usd != cost_usd or cost_usd < 0
        self.x("INSERT INTO costs(ts, kind, job, thread, backend, cost_usd, session_id, missing, note) "
               "VALUES (?,?,?,?,?,?,?,?,?)",
               (time.time(), kind, job, thread, backend, 0.0 if missing else float(cost_usd), session_id,
                int(missing), note[:300]))

    def total_cost(self) -> float:
        return float(self.q("SELECT COALESCE(SUM(cost_usd), 0) AS t FROM costs")[0]["t"])

    # ---------------------------------------------------------------- threads
    def thread(self, thread_id: str) -> sqlite3.Row | None:
        r = self.q("SELECT * FROM threads WHERE thread_id=?", (thread_id,))
        return r[0] if r else None

    def save_thread(self, thread_id: str, channel_id: str, root_message_id: str, author_id: str, opened: bool = True) -> None:
        now = time.time()
        self.x("INSERT OR IGNORE INTO threads(thread_id, channel_id, root_message_id, author_id, created, updated, opened)"
               " VALUES (?,?,?,?,?,?,?)", (thread_id, channel_id, root_message_id, author_id, now, now, int(opened)))

    def add_reply(self, message_id: str, text: str) -> None:
        """What was answered in the channel to a message the chat part heard, by it or by the queen."""
        self.x("UPDATE chats SET reply=CASE WHEN COALESCE(reply, '')='' THEN ? ELSE reply || char(10) || ? END WHERE message_id=?",
               (text, text, message_id))

    def set_last_message(self, thread_id: str, message_id: str, author_id: str) -> None:
        """The newest accepted message in a thread."""
        self.x("UPDATE threads SET last_message_id=?, last_author_id=?, last_at=?, updated=? WHERE thread_id=?",
               (message_id, author_id, time.time(), time.time(), thread_id))

    def _insert(self, table: str, f: dict) -> int:
        return self.x(f"INSERT INTO {table}({', '.join(f)}) VALUES ({', '.join('?' * len(f))})", tuple(f.values()))

    # ---------------------------------------------------------------- rate limiting
    def hit(self, key: str, window_s: float, limit: int) -> bool:
        """Record one attempt for key. Returns False if this attempt is over the limit."""
        now = time.time()
        with self._lock:
            self._c.execute("DELETE FROM rate WHERE ts < ?", (now - 86400,))
            n = self._c.execute("SELECT COUNT(*) FROM rate WHERE key=? AND ts>=?", (key, now - window_s)).fetchone()[0]
            if n >= limit:
                return False
            self._c.execute("INSERT INTO rate(key, ts) VALUES (?,?)", (key, now))
            return True

    # ---------------------------------------------------------------- kv
    def get_kv(self, k: str, default: str | None = None) -> str | None:
        r = self.q("SELECT v FROM kv WHERE k=?", (k,))
        return r[0]["v"] if r else default

    def set_kv(self, k: str, v: str) -> None:
        self.x("INSERT INTO kv(k, v) VALUES (?,?) ON CONFLICT(k) DO UPDATE SET v=excluded.v", (k, v))
