"""كل التعامل مع SQLite: الجلسات، الرسائل، الحصص اليومية، القواطع، السجل."""
from __future__ import annotations

import json
import sqlite3
import threading
import uuid
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path
from typing import Any, Callable, Iterator, Optional

SCHEMA = """
CREATE TABLE IF NOT EXISTS sessions (
    id            TEXT PRIMARY KEY,
    title         TEXT,
    system_prompt TEXT,
    created_at    TEXT NOT NULL,
    updated_at    TEXT NOT NULL,
    last_provider TEXT,
    turns         INTEGER NOT NULL DEFAULT 0
);

CREATE TABLE IF NOT EXISTS messages (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    session_id TEXT NOT NULL REFERENCES sessions(id) ON DELETE CASCADE,
    seq        INTEGER NOT NULL,
    role       TEXT NOT NULL,
    content    TEXT NOT NULL,
    provider   TEXT,
    model      TEXT,
    note       TEXT,
    tokens_in  INTEGER DEFAULT 0,
    tokens_out INTEGER DEFAULT 0,
    created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_messages_session ON messages(session_id, seq);

CREATE TABLE IF NOT EXISTS usage_daily (
    provider   TEXT NOT NULL,
    day        TEXT NOT NULL,
    requests   INTEGER NOT NULL DEFAULT 0,
    tokens_in  INTEGER NOT NULL DEFAULT 0,
    tokens_out INTEGER NOT NULL DEFAULT 0,
    exhausted  INTEGER NOT NULL DEFAULT 0,
    reason     TEXT,
    updated_at TEXT,
    PRIMARY KEY (provider, day)
);

CREATE TABLE IF NOT EXISTS breakers (
    provider     TEXT PRIMARY KEY,
    state        TEXT NOT NULL DEFAULT 'closed',
    failures     INTEGER NOT NULL DEFAULT 0,
    opened_at    TEXT,
    next_probe   TEXT,
    last_error   TEXT,
    updated_at   TEXT
);

CREATE TABLE IF NOT EXISTS events (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    ts         TEXT NOT NULL,
    kind       TEXT NOT NULL,
    provider   TEXT,
    session_id TEXT,
    detail     TEXT
);
CREATE INDEX IF NOT EXISTS idx_events_ts ON events(ts);
"""


def make_store(settings, now_fn):
    """لو فيه إعدادات Turso نستخدمه (ذاكرة ثابتة)، وإلا SQLite محلي."""
    if getattr(settings, "turso_url", "") and getattr(settings, "turso_token", ""):
        from .turso_store import TursoStore  # استيراد متأخر لتجنب الدوران
        return TursoStore(settings.turso_url, settings.turso_token, now_fn)
    return Store(settings.db_path, now_fn)


class Store:
    """مخزن SQLite آمن للخيوط (اتصال لكل عملية + قفل)."""

    def __init__(self, path: str | Path, now_fn: Callable[[], datetime]):
        self.path = str(path)
        self._now = now_fn
        self._lock = threading.RLock()
        if self.path != ":memory:":
            Path(self.path).parent.mkdir(parents=True, exist_ok=True)
        self._memory_conn: Optional[sqlite3.Connection] = None
        if self.path == ":memory:":
            # اتصال واحد مشترك لقواعد البيانات في الذاكرة (الاختبارات)
            self._memory_conn = self._connect()
        with self._db() as conn:
            conn.executescript(SCHEMA)
            try:  # ترقية قاعدة قديمة
                conn.execute("ALTER TABLE messages ADD COLUMN note TEXT")
            except Exception:
                pass

    # ---------- اتصال ----------
    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self.path, timeout=15, check_same_thread=False)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("PRAGMA foreign_keys=ON")
        conn.execute("PRAGMA busy_timeout=5000")
        return conn

    @contextmanager
    def _db(self) -> Iterator[sqlite3.Connection]:
        with self._lock:
            conn = self._memory_conn or self._connect()
            try:
                yield conn
                conn.commit()
            finally:
                if self._memory_conn is None:
                    conn.close()

    def close(self) -> None:
        with self._lock:
            if self._memory_conn is not None:
                self._memory_conn.close()
                self._memory_conn = None

    def _ts(self) -> str:
        return self._now().isoformat()

    # ---------- الجلسات ----------
    def create_session(self, session_id: Optional[str] = None, title: Optional[str] = None,
                       system_prompt: Optional[str] = None) -> dict[str, Any]:
        sid = session_id or uuid.uuid4().hex[:16]
        ts = self._ts()
        with self._db() as conn:
            conn.execute(
                "INSERT OR IGNORE INTO sessions(id, title, system_prompt, created_at, updated_at, turns)"
                " VALUES (?,?,?,?,?,0)",
                (sid, title or "محادثة جديدة", system_prompt, ts, ts),
            )
        return self.get_session(sid) or {}

    def get_session(self, session_id: str) -> Optional[dict[str, Any]]:
        with self._db() as conn:
            row = conn.execute("SELECT * FROM sessions WHERE id=?", (session_id,)).fetchone()
        return dict(row) if row else None

    def list_sessions(self, limit: int = 50) -> list[dict[str, Any]]:
        with self._db() as conn:
            rows = conn.execute(
                "SELECT s.*, (SELECT COUNT(*) FROM messages m WHERE m.session_id=s.id) AS message_count,"
                " (SELECT m.content FROM messages m WHERE m.session_id=s.id ORDER BY m.seq DESC LIMIT 1) AS last_message"
                " FROM sessions s ORDER BY s.updated_at DESC LIMIT ?",
                (limit,),
            ).fetchall()
        return [dict(r) for r in rows]

    def delete_session(self, session_id: str) -> bool:
        with self._db() as conn:
            cur = conn.execute("DELETE FROM sessions WHERE id=?", (session_id,))
            conn.execute("DELETE FROM messages WHERE session_id=?", (session_id,))
        return cur.rowcount > 0

    def touch_session(self, session_id: str, provider: Optional[str] = None) -> None:
        with self._db() as conn:
            conn.execute(
                "UPDATE sessions SET updated_at=?, last_provider=COALESCE(?, last_provider),"
                " turns=turns+1 WHERE id=?",
                (self._ts(), provider, session_id),
            )

    # ---------- الرسائل ----------
    def add_message(self, session_id: str, role: str, content: str,
                    provider: Optional[str] = None, model: Optional[str] = None,
                    tokens_in: int = 0, tokens_out: int = 0,
                    note: Optional[str] = None) -> int:
        with self._db() as conn:
            row = conn.execute(
                "SELECT COALESCE(MAX(seq),0)+1 AS next FROM messages WHERE session_id=?", (session_id,)
            ).fetchone()
            seq = int(row["next"])
            cur = conn.execute(
                "INSERT INTO messages(session_id, seq, role, content, provider, model, note,"
                " tokens_in, tokens_out, created_at) VALUES (?,?,?,?,?,?,?,?,?,?)",
                (session_id, seq, role, content, provider, model, note,
                 tokens_in, tokens_out, self._ts()),
            )
            conn.execute("UPDATE sessions SET updated_at=? WHERE id=?", (self._ts(), session_id))
            return int(cur.lastrowid)

    def messages(self, session_id: str, limit: Optional[int] = None) -> list[dict[str, Any]]:
        with self._db() as conn:
            if limit and limit > 0:
                rows = conn.execute(
                    "SELECT * FROM messages WHERE session_id=? ORDER BY seq DESC LIMIT ?",
                    (session_id, limit),
                ).fetchall()
                rows = list(reversed(rows))
            else:
                rows = conn.execute(
                    "SELECT * FROM messages WHERE session_id=? ORDER BY seq ASC", (session_id,)
                ).fetchall()
        return [dict(r) for r in rows]

    def message_count(self, session_id: str) -> int:
        with self._db() as conn:
            row = conn.execute("SELECT COUNT(*) AS n FROM messages WHERE session_id=?", (session_id,)).fetchone()
        return int(row["n"])

    # ---------- الحصص اليومية ----------
    def usage(self, provider: str, day: str) -> dict[str, Any]:
        with self._db() as conn:
            row = conn.execute(
                "SELECT * FROM usage_daily WHERE provider=? AND day=?", (provider, day)
            ).fetchone()
        if not row:
            return {"provider": provider, "day": day, "requests": 0, "tokens_in": 0,
                    "tokens_out": 0, "exhausted": 0, "reason": None}
        return dict(row)

    def usage_day(self, day: str) -> dict[str, dict[str, Any]]:
        with self._db() as conn:
            rows = conn.execute("SELECT * FROM usage_daily WHERE day=?", (day,)).fetchall()
        return {r["provider"]: dict(r) for r in rows}

    def usage_add(self, provider: str, day: str, tokens_in: int = 0, tokens_out: int = 0) -> None:
        with self._db() as conn:
            conn.execute(
                "INSERT INTO usage_daily(provider, day, requests, tokens_in, tokens_out, exhausted, updated_at)"
                " VALUES (?,?,1,?,?,0,?)"
                " ON CONFLICT(provider, day) DO UPDATE SET"
                " requests=requests+1, tokens_in=tokens_in+excluded.tokens_in,"
                " tokens_out=tokens_out+excluded.tokens_out, updated_at=excluded.updated_at",
                (provider, day, tokens_in, tokens_out, self._ts()),
            )

    def usage_exhaust(self, provider: str, day: str, reason: str) -> None:
        with self._db() as conn:
            conn.execute(
                "INSERT INTO usage_daily(provider, day, requests, tokens_in, tokens_out, exhausted, reason, updated_at)"
                " VALUES (?,?,0,0,0,1,?,?)"
                " ON CONFLICT(provider, day) DO UPDATE SET exhausted=1, reason=excluded.reason,"
                " updated_at=excluded.updated_at",
                (provider, day, reason, self._ts()),
            )

    def usage_prune(self, before_day: str) -> int:
        with self._db() as conn:
            cur = conn.execute("DELETE FROM usage_daily WHERE day < ?", (before_day,))
        return cur.rowcount

    # ---------- القواطع ----------
    def breaker(self, provider: str) -> dict[str, Any]:
        with self._db() as conn:
            row = conn.execute("SELECT * FROM breakers WHERE provider=?", (provider,)).fetchone()
        if not row:
            return {"provider": provider, "state": "closed", "failures": 0,
                    "opened_at": None, "next_probe": None, "last_error": None}
        return dict(row)

    def breaker_save(self, provider: str, state: str, failures: int,
                     opened_at: Optional[str], next_probe: Optional[str],
                     last_error: Optional[str]) -> None:
        with self._db() as conn:
            conn.execute(
                "INSERT INTO breakers(provider, state, failures, opened_at, next_probe, last_error, updated_at)"
                " VALUES (?,?,?,?,?,?,?)"
                " ON CONFLICT(provider) DO UPDATE SET state=excluded.state, failures=excluded.failures,"
                " opened_at=excluded.opened_at, next_probe=excluded.next_probe,"
                " last_error=excluded.last_error, updated_at=excluded.updated_at",
                (provider, state, failures, opened_at, next_probe, last_error, self._ts()),
            )

    # ---------- السجل ----------
    def event(self, kind: str, provider: Optional[str] = None,
              session_id: Optional[str] = None, detail: Any = None) -> None:
        if detail is not None and not isinstance(detail, str):
            detail = json.dumps(detail, ensure_ascii=False)
        with self._db() as conn:
            conn.execute(
                "INSERT INTO events(ts, kind, provider, session_id, detail) VALUES (?,?,?,?,?)",
                (self._ts(), kind, provider, session_id, detail),
            )

    def events(self, limit: int = 50) -> list[dict[str, Any]]:
        with self._db() as conn:
            rows = conn.execute("SELECT * FROM events ORDER BY id DESC LIMIT ?", (limit,)).fetchall()
        return [dict(r) for r in rows]
