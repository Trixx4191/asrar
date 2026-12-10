"""What the brain injected, what was actually used, and what each turn cost — the evidence for
ranking (used notes rise, ignored ones sink) and for the Brain Health report."""
from __future__ import annotations

import sqlite3
import time
from contextlib import closing

from . import config

_SCHEMA = """
CREATE TABLE IF NOT EXISTS injections (session TEXT, note TEXT, kind TEXT, ts REAL);
CREATE TABLE IF NOT EXISTS uses (session TEXT, note TEXT, kind TEXT, ts REAL);
CREATE TABLE IF NOT EXISTS turns (session TEXT, runtime TEXT, brain INTEGER, injected INTEGER, tool_calls INTEGER,
    failed_calls INTEGER, num_turns INTEGER, input_tokens INTEGER, output_tokens INTEGER, cache_read INTEGER,
    duration_ms INTEGER, ts REAL);
CREATE TABLE IF NOT EXISTS kv (key TEXT PRIMARY KEY, value TEXT);
CREATE TABLE IF NOT EXISTS distilled (conversation TEXT PRIMARY KEY, last_message INTEGER, ts REAL);
CREATE INDEX IF NOT EXISTS injections_note ON injections(note);
CREATE INDEX IF NOT EXISTS uses_note ON uses(note);
"""
_ready: set[str] = set()
_stats_cache: dict = {"at": 0.0, "db": None, "value": {}}


def _db() -> sqlite3.Connection:
    path = config.db_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(path, timeout=5)
    if str(path) not in _ready:
        conn.executescript(_SCHEMA)
        _ready.add(str(path))
    return conn


def _write(sql: str, rows) -> None:
    try:
        with closing(_db()) as conn, conn:
            conn.executemany(sql, rows)
    except sqlite3.Error:
        pass  # telemetry must never break a turn
    _stats_cache["at"] = 0.0


def record_injection(session: str, notes: list[str], kind: str) -> None:
    now = time.time()
    _write("INSERT INTO injections VALUES (?, ?, ?, ?)", [(session, note, kind, now) for note in notes])


def record_use(session: str, note: str, kind: str = "read") -> None:
    _write("INSERT INTO uses VALUES (?, ?, ?, ?)", [(session, note, kind, time.time())])


def record_turn(session: str, runtime: str, *, injected: int, tool_calls: int, failed_calls: int = 0,
                num_turns: int = 0, usage: dict | None = None, duration_ms: int = 0) -> None:
    usage = usage or {}
    _write("INSERT INTO turns VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)", [(
        session, runtime, int(config.enabled()), injected, tool_calls, failed_calls, num_turns,
        int(usage.get("input_tokens") or 0), int(usage.get("output_tokens") or 0),
        int(usage.get("cache_read_input_tokens") or usage.get("cache_read_tokens") or 0),
        int(duration_ms or 0), time.time())])


def note_stats() -> dict[str, tuple[int, int]]:
    """note rel-path → (times injected, times used). Cached for a minute."""
    if time.time() - _stats_cache["at"] < 60 and _stats_cache["db"] == config.db_path():
        return _stats_cache["value"]
    stats: dict[str, list[int]] = {}
    try:
        with closing(_db()) as conn:
            for note, count in conn.execute("SELECT note, COUNT(*) FROM injections GROUP BY note"):
                stats.setdefault(note, [0, 0])[0] = count
            for note, count in conn.execute("SELECT note, COUNT(DISTINCT session) FROM uses GROUP BY note"):
                stats.setdefault(note, [0, 0])[1] = count
    except sqlite3.Error:
        pass
    value = {note: (pair[0], pair[1]) for note, pair in stats.items()}
    _stats_cache.update(at=time.time(), db=config.db_path(), value=value)
    return value


def query(sql: str, args=()) -> list[tuple]:
    try:
        with closing(_db()) as conn:
            return conn.execute(sql, args).fetchall()
    except sqlite3.Error:
        return []


def get(key: str, default: str | None = None) -> str | None:
    rows = query("SELECT value FROM kv WHERE key = ?", (key,))
    return rows[0][0] if rows else default


def put(key: str, value: str) -> None:
    _write("INSERT INTO kv VALUES (?, ?) ON CONFLICT(key) DO UPDATE SET value = excluded.value", [(key, value)])


def distilled_upto(conversation: str) -> int:
    rows = query("SELECT last_message FROM distilled WHERE conversation = ?", (conversation,))
    return rows[0][0] if rows else 0


def mark_distilled(conversation: str, last_message: int) -> None:
    _write("INSERT INTO distilled VALUES (?, ?, ?) ON CONFLICT(conversation) DO UPDATE SET "
           "last_message = excluded.last_message, ts = excluded.ts", [(conversation, last_message, time.time())])
