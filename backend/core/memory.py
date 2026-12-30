"""
Asrār — Conversation Memory
backend/core/memory.py

Persistent, multi-conversation memory backed by SQLite.
Replaces the old behavior where chat history only lived in the
frontend's React state (and vanished on refresh/restart).

Schema:
    conversations(id, title, created_at, updated_at)
    messages(id, conversation_id, role, content, model, task_type, tool_calls, created_at)

Public API:
    init_db()
    create_conversation(title=None) -> str
    list_conversations() -> list[dict]
    get_conversation(conversation_id) -> dict | None
    get_messages(conversation_id) -> list[Message]          # for feeding the agent loop
    get_messages_full(conversation_id) -> list[dict]         # for the frontend (includes model/tool metadata)
    add_message(conversation_id, role, content, model=None, task_type=None, tool_calls=None) -> int
    rename_conversation(conversation_id, title) -> bool
    delete_conversation(conversation_id) -> bool
    touch_conversation(conversation_id) -> None
    auto_title(first_message) -> str
"""

from __future__ import annotations

import json
import logging
import sqlite3
import uuid
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path

import sys
ROOT = Path(__file__).parent.parent.parent
sys.path.insert(0, str(ROOT / "backend"))

from providers.base import Message

logger = logging.getLogger(__name__)

DB_PATH = ROOT / "data" / "asrar.db"


@contextmanager
def _conn():
    DB_PATH.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    try:
        yield conn
        conn.commit()
    finally:
        conn.close()


def init_db() -> None:
    with _conn() as c:
        c.execute("""
            CREATE TABLE IF NOT EXISTS conversations (
                id          TEXT PRIMARY KEY,
                title       TEXT NOT NULL,
                created_at  TEXT NOT NULL,
                updated_at  TEXT NOT NULL
            )
        """)
        c.execute("""
            CREATE TABLE IF NOT EXISTS messages (
                id              INTEGER PRIMARY KEY AUTOINCREMENT,
                conversation_id TEXT NOT NULL REFERENCES conversations(id) ON DELETE CASCADE,
                role            TEXT NOT NULL,
                content         TEXT NOT NULL,
                model           TEXT,
                task_type       TEXT,
                tool_calls      TEXT,
                created_at      TEXT NOT NULL
            )
        """)
        c.execute("CREATE INDEX IF NOT EXISTS idx_messages_conv ON messages(conversation_id)")
        c.execute("""
            CREATE TABLE IF NOT EXISTS runtime_sessions (
                conversation_id TEXT PRIMARY KEY REFERENCES conversations(id) ON DELETE CASCADE,
                runtime TEXT NOT NULL,
                thread_id TEXT,
                workspace TEXT,
                account_scope TEXT
            )
        """)

        # Supervisor state: one row per conversation, tracks whether the
        # last assistant turn was an unresolved clarifying question, and
        # if so, which model asked it (so the next message stays sticky).
        c.execute("""
            CREATE TABLE IF NOT EXISTS conversation_state (
                conversation_id        TEXT PRIMARY KEY REFERENCES conversations(id) ON DELETE CASCADE,
                awaiting_clarification INTEGER NOT NULL DEFAULT 0,
                pending_model_key      TEXT,
                pending_provider       TEXT,
                pending_display_name   TEXT,
                task_type              TEXT,
                updated_at             TEXT NOT NULL
            )
        """)

        # Supervisor execution log: a row per routing decision / tool call /
        # state transition, so a conversation's behavior is inspectable.
        c.execute("""
            CREATE TABLE IF NOT EXISTS execution_log (
                id              INTEGER PRIMARY KEY AUTOINCREMENT,
                conversation_id TEXT NOT NULL REFERENCES conversations(id) ON DELETE CASCADE,
                event           TEXT NOT NULL,
                model           TEXT,
                detail          TEXT,
                created_at      TEXT NOT NULL
            )
        """)
        c.execute("CREATE INDEX IF NOT EXISTS idx_exec_log_conv ON execution_log(conversation_id)")

        # Plan — the agent's current checklist for this conversation
        # (mirrors Claude Code's TodoWrite). One row, overwritten on each update_plan call.
        c.execute("""
            CREATE TABLE IF NOT EXISTS plans (
                conversation_id TEXT PRIMARY KEY REFERENCES conversations(id) ON DELETE CASCADE,
                items           TEXT NOT NULL,
                updated_at      TEXT NOT NULL
            )
        """)

        # Plan checkpoints — snapshots of plan state for rollback after tool failure
        c.execute("""
            CREATE TABLE IF NOT EXISTS plan_checkpoints (
                id              INTEGER PRIMARY KEY AUTOINCREMENT,
                conversation_id TEXT NOT NULL REFERENCES conversations(id) ON DELETE CASCADE,
                label           TEXT,
                items           TEXT NOT NULL,
                created_at      TEXT NOT NULL
            )
        """)
        c.execute("CREATE INDEX IF NOT EXISTS idx_plan_ckpt_conv ON plan_checkpoints(conversation_id)")

        c.execute("""
            CREATE TABLE IF NOT EXISTS conversation_summaries (
                conversation_id TEXT PRIMARY KEY REFERENCES conversations(id) ON DELETE CASCADE,
                summary         TEXT NOT NULL,
                up_to_count     INTEGER NOT NULL DEFAULT 0,
                updated_at      TEXT NOT NULL
            )
        """)


        # Verification state — tracks whether code files were changed since
        # the last run_tests/execute_code call, so the agent loop can nudge
        # the model to verify its own work before declaring a turn done
        # instead of trusting that a successful write_file/edit_file means
        # the code actually works.
        c.execute("""
            CREATE TABLE IF NOT EXISTS verification_state (
                conversation_id TEXT PRIMARY KEY REFERENCES conversations(id) ON DELETE CASCADE,
                dirty           INTEGER NOT NULL DEFAULT 0,
                dirty_files     TEXT,
                last_result     TEXT,
                nudged          INTEGER NOT NULL DEFAULT 0,
                updated_at      TEXT NOT NULL
            )
        """)

        # Full canonical transcript of each API-runtime turn (assistant tool
        # calls and tool results included), replayed into the next turn.
        c.execute("""
            CREATE TABLE IF NOT EXISTS transcript (
                id              INTEGER PRIMARY KEY AUTOINCREMENT,
                conversation_id TEXT NOT NULL REFERENCES conversations(id) ON DELETE CASCADE,
                user_message_id INTEGER NOT NULL,
                seq             INTEGER NOT NULL,
                message         TEXT NOT NULL,
                created_at      TEXT NOT NULL
            )
        """)
        c.execute("CREATE INDEX IF NOT EXISTS idx_transcript_conv ON transcript(conversation_id, user_message_id, seq)")

        # Resumability of the most recent turn. Written as a turn runs so that a
        # crash, quit, or hit limit leaves a record to resume from. status:
        # "running" (in flight — a crash leaves it here), "complete",
        # "incomplete_soft" (ran out of room: tool-round cap or reply-length
        # budget — safe to auto-continue), "incomplete_failure" (the model or
        # connection failed after doing work — resume on the user's say-so).
        c.execute("""
            CREATE TABLE IF NOT EXISTS turn_status (
                conversation_id TEXT PRIMARY KEY REFERENCES conversations(id) ON DELETE CASCADE,
                user_message_id INTEGER NOT NULL,
                status          TEXT NOT NULL,
                reason          TEXT,
                model_key       TEXT,
                updated_at      TEXT NOT NULL
            )
        """)
        # Added after turn_status shipped: give resume the model the turn ran on.
        try:
            c.execute("ALTER TABLE turn_status ADD COLUMN model_key TEXT")
        except sqlite3.OperationalError:
            pass  # column already present

        # Added later: the folder each chat works in, so chats keep their own
        # folder when the default workspace changes.
        try:
            c.execute("ALTER TABLE conversations ADD COLUMN workspace TEXT")
        except sqlite3.OperationalError:
            pass  # column already present
        # Folders chats have worked in, so the folder menu still offers one after
        # its last chat moves elsewhere.
        c.execute("""
            CREATE TABLE IF NOT EXISTS folders_used (
                folder  TEXT PRIMARY KEY,
                used_at TEXT NOT NULL
            )
        """)

        # Per-conversation settings: the model pinned for automatic routing.
        c.execute("""
            CREATE TABLE IF NOT EXISTS conversation_settings (
                conversation_id  TEXT PRIMARY KEY REFERENCES conversations(id) ON DELETE CASCADE,
                pinned_model_key TEXT,
                updated_at       TEXT NOT NULL
            )
        """)

        # Workspace checkpoints (shadow git commits) for undoing agent turns.
        c.execute("""
            CREATE TABLE IF NOT EXISTS checkpoints (
                id              INTEGER PRIMARY KEY AUTOINCREMENT,
                conversation_id TEXT NOT NULL REFERENCES conversations(id) ON DELETE CASCADE,
                workspace       TEXT NOT NULL,
                commit_sha      TEXT NOT NULL,
                label           TEXT,
                user_message_id INTEGER,
                created_at      TEXT NOT NULL,
                restored_at     TEXT
            )
        """)
        c.execute("CREATE INDEX IF NOT EXISTS idx_checkpoints_conv ON checkpoints(conversation_id)")

        # Pending actions — human-gated approval for destructive commands.
        # A PreToolUse block on run_command creates a row here instead of
        # trusting the model's self-reported confirmed=true flag. Only a
        # real /chat/approve call tied to this exact id executes the exact
        # stored command — the model can't manufacture approval on its own.
        c.execute("""
            CREATE TABLE IF NOT EXISTS pending_actions (
                id              TEXT PRIMARY KEY,
                conversation_id TEXT NOT NULL REFERENCES conversations(id) ON DELETE CASCADE,
                tool            TEXT NOT NULL,
                args            TEXT NOT NULL,
                reason          TEXT,
                status          TEXT NOT NULL DEFAULT 'pending',
                created_at      TEXT NOT NULL,
                resolved_at     TEXT
            )
        """)


def _now() -> str:
    return datetime.now().isoformat()


def auto_title(first_message: str, max_len: int = 48) -> str:
    text = " ".join((first_message or "New chat").split())
    return text[:max_len] + ("…" if len(text) > max_len else "")


def create_conversation(title: str | None = None) -> str:
    conv_id = uuid.uuid4().hex[:12]
    ts = _now()
    with _conn() as c:
        c.execute(
            "INSERT INTO conversations (id, title, created_at, updated_at) VALUES (?, ?, ?, ?)",
            (conv_id, title or "New chat", ts, ts),
        )
    return conv_id


def list_conversations() -> list[dict]:
    """Chats, newest first. ``workspace`` is the folder each one works in, as
    get_chat_folder gives it, or None for the default workspace."""
    with _conn() as c:
        rows = c.execute("""
            SELECT conv.id, conv.title, conv.created_at, conv.updated_at,
                   (SELECT COUNT(*) FROM messages m WHERE m.conversation_id = conv.id) AS message_count,
                   conv.workspace AS own, rs.workspace AS session
            FROM conversations conv LEFT JOIN runtime_sessions rs ON rs.conversation_id = conv.id
            ORDER BY conv.updated_at DESC
        """).fetchall()
    exists: dict[str, bool] = {}
    result = []
    for row in rows:
        item = dict(row)
        own, session = item.pop("own"), item.pop("session")
        item["workspace"] = None
        for folder in (own, session):
            if folder and exists.setdefault(folder, Path(folder).is_dir()):
                item["workspace"] = folder
                break
        result.append(item)
    return result


def get_conversation(conversation_id: str) -> dict | None:
    with _conn() as c:
        row = c.execute(
            "SELECT id, title, created_at, updated_at FROM conversations WHERE id = ?",
            (conversation_id,),
        ).fetchone()
    return dict(row) if row else None


def get_chat_folder(conversation_id: str) -> str | None:
    """The folder a chat works in, if it still exists: the one set for the chat,
    else the one its account session (Claude, Codex, Kimi, Muse) started in."""
    with _conn() as c:
        row = c.execute("""
            SELECT conv.workspace AS own, rs.workspace AS session
            FROM conversations conv LEFT JOIN runtime_sessions rs ON rs.conversation_id = conv.id
            WHERE conv.id = ?
        """, (conversation_id,)).fetchone()
    for folder in (row["own"], row["session"]) if row else ():
        if folder and Path(folder).is_dir():
            return folder
    return None


def set_chat_folder(conversation_id: str, folder: str) -> None:
    """Keep ``folder`` as the chat's folder (without moving the chat up the list)."""
    with _conn() as c:
        c.execute("UPDATE conversations SET workspace = ? WHERE id = ? AND workspace IS NOT ?",
                  (folder, conversation_id, folder))
        c.execute("INSERT INTO folders_used (folder, used_at) VALUES (?, ?) "
                  "ON CONFLICT(folder) DO UPDATE SET used_at = excluded.used_at", (folder, _now()))


def recent_folders(limit: int = 8) -> list[str]:
    """Folders chats worked in most recently, newest first, that still exist."""
    with _conn() as c:
        rows = c.execute("""
            SELECT folder FROM (
                SELECT folder, used_at AS at FROM folders_used
                UNION ALL
                SELECT workspace, updated_at FROM conversations WHERE workspace IS NOT NULL
                UNION ALL
                SELECT rs.workspace, conv.updated_at FROM runtime_sessions rs
                JOIN conversations conv ON conv.id = rs.conversation_id WHERE rs.workspace IS NOT NULL
            ) ORDER BY at DESC
        """).fetchall()
    folders: list[str] = []
    for row in rows:
        folder = row["folder"]
        if folder not in folders and Path(folder).is_dir():
            folders.append(folder)
            if len(folders) == limit:
                break
    return folders


def get_messages(conversation_id: str) -> list[Message]:
    """History in the simple {role, content} form the agent loop expects."""
    with _conn() as c:
        rows = c.execute(
            "SELECT role, content FROM messages WHERE conversation_id = ? ORDER BY id ASC",
            (conversation_id,),
        ).fetchall()
    return [Message(role=r["role"], content=r["content"]) for r in rows]


def get_messages_full(conversation_id: str) -> list[dict]:
    """History with model/task_type/tool_calls metadata, for re-hydrating the frontend UI."""
    with _conn() as c:
        rows = c.execute(
            """SELECT id, role, content, model, task_type, tool_calls, created_at
               FROM messages WHERE conversation_id = ? ORDER BY id ASC""",
            (conversation_id,),
        ).fetchall()
    out = []
    for r in rows:
        d = dict(r)
        try:
            d["tool_calls"] = json.loads(d["tool_calls"]) if d["tool_calls"] else []
        except (json.JSONDecodeError, TypeError):
            d["tool_calls"] = []
        out.append(d)
    return out


def add_message(
    conversation_id: str,
    role: str,
    content: str,
    model: str | None = None,
    task_type: str | None = None,
    tool_calls: list | None = None,
) -> int:
    with _conn() as c:
        cur = c.execute(
            """INSERT INTO messages (conversation_id, role, content, model, task_type, tool_calls, created_at)
               VALUES (?, ?, ?, ?, ?, ?, ?)""",
            (
                conversation_id, role, content, model, task_type,
                json.dumps(tool_calls) if tool_calls else None,
                _now(),
            ),
        )
        c.execute("UPDATE conversations SET updated_at = ? WHERE id = ?", (_now(), conversation_id))
        return cur.lastrowid


def touch_conversation(conversation_id: str) -> None:
    with _conn() as c:
        c.execute("UPDATE conversations SET updated_at = ? WHERE id = ?", (_now(), conversation_id))


def rename_conversation(conversation_id: str, title: str) -> bool:
    with _conn() as c:
        cur = c.execute(
            "UPDATE conversations SET title = ?, updated_at = ? WHERE id = ?",
            (title, _now(), conversation_id),
        )
        return cur.rowcount > 0


def delete_conversation(conversation_id: str) -> bool:
    with _conn() as c:
        cur = c.execute("DELETE FROM conversations WHERE id = ?", (conversation_id,))
        return cur.rowcount > 0


# ─────────────────────────────────────────────────────────────
# Supervisor state — sticky routing across an open clarification
# ─────────────────────────────────────────────────────────────

def get_state(conversation_id: str) -> dict | None:
    with _conn() as c:
        row = c.execute(
            "SELECT * FROM conversation_state WHERE conversation_id = ?",
            (conversation_id,),
        ).fetchone()
    if not row:
        return None
    d = dict(row)
    d["awaiting_clarification"] = bool(d["awaiting_clarification"])
    return d


def set_awaiting(
    conversation_id: str,
    model_key: str,
    provider: str,
    display_name: str,
    task_type: str | None,
) -> None:
    with _conn() as c:
        c.execute(
            """INSERT INTO conversation_state
                   (conversation_id, awaiting_clarification, pending_model_key,
                    pending_provider, pending_display_name, task_type, updated_at)
               VALUES (?, 1, ?, ?, ?, ?, ?)
               ON CONFLICT(conversation_id) DO UPDATE SET
                   awaiting_clarification = 1,
                   pending_model_key      = excluded.pending_model_key,
                   pending_provider       = excluded.pending_provider,
                   pending_display_name   = excluded.pending_display_name,
                   task_type              = excluded.task_type,
                   updated_at             = excluded.updated_at""",
            (conversation_id, model_key, provider, display_name, task_type, _now()),
        )


def clear_awaiting(conversation_id: str) -> None:
    with _conn() as c:
        c.execute(
            """INSERT INTO conversation_state (conversation_id, awaiting_clarification, updated_at)
               VALUES (?, 0, ?)
               ON CONFLICT(conversation_id) DO UPDATE SET
                   awaiting_clarification = 0,
                   updated_at = excluded.updated_at""",
            (conversation_id, _now()),
        )


# ─────────────────────────────────────────────────────────────
# Execution log — visibility into every routing/tool decision
# ─────────────────────────────────────────────────────────────

def log_event(conversation_id: str, event: str, detail: dict | None = None, model: str | None = None) -> None:
    with _conn() as c:
        c.execute(
            "INSERT INTO execution_log (conversation_id, event, model, detail, created_at) VALUES (?, ?, ?, ?, ?)",
            (conversation_id, event, model, json.dumps(detail) if detail else None, _now()),
        )


def get_log(conversation_id: str, limit: int = 200) -> list[dict]:
    with _conn() as c:
        rows = c.execute(
            """SELECT event, model, detail, created_at FROM execution_log
               WHERE conversation_id = ? ORDER BY id ASC LIMIT ?""",
            (conversation_id, limit),
        ).fetchall()
    out = []
    for r in rows:
        d = dict(r)
        try:
            d["detail"] = json.loads(d["detail"]) if d["detail"] else {}
        except (json.JSONDecodeError, TypeError):
            d["detail"] = {}
        out.append(d)
    return out


# ─────────────────────────────────────────────────────────────
# Plan — the agent's current step-by-step checklist for this
# conversation (mirrors Claude Code's TodoWrite tool). One row
# per conversation; each update_plan tool call overwrites it.
# ─────────────────────────────────────────────────────────────

def set_plan(conversation_id: str, items: list[dict]) -> None:
    with _conn() as c:
        c.execute(
            """INSERT INTO plans (conversation_id, items, updated_at)
               VALUES (?, ?, ?)
               ON CONFLICT(conversation_id) DO UPDATE SET
                   items = excluded.items,
                   updated_at = excluded.updated_at""",
            (conversation_id, json.dumps(items), _now()),
        )


def get_plan(conversation_id: str) -> list[dict]:
    with _conn() as c:
        row = c.execute(
            "SELECT items FROM plans WHERE conversation_id = ?",
            (conversation_id,),
        ).fetchone()
    if not row:
        return []
    try:
        return json.loads(row["items"])
    except (json.JSONDecodeError, TypeError):
        return []


# ─────────────────────────────────────────────────────────────
# Plan checkpoints — save / list / restore for rollback
# ─────────────────────────────────────────────────────────────

def save_plan_checkpoint(conversation_id: str, label: str | None = None) -> int:
    """Snapshot current plan items. Returns checkpoint id."""
    items = get_plan(conversation_id)
    with _conn() as c:
        cur = c.execute(
            """INSERT INTO plan_checkpoints (conversation_id, label, items, created_at)
               VALUES (?, ?, ?, ?)""",
            (conversation_id, label or "", json.dumps(items), _now()),
        )
        return int(cur.lastrowid)


def list_plan_checkpoints(conversation_id: str, limit: int = 10) -> list[dict]:
    with _conn() as c:
        rows = c.execute(
            """SELECT id, label, items, created_at FROM plan_checkpoints
               WHERE conversation_id = ?
               ORDER BY id DESC LIMIT ?""",
            (conversation_id, limit),
        ).fetchall()
    out = []
    for r in rows:
        d = dict(r)
        try:
            d["items"] = json.loads(d["items"])
        except (json.JSONDecodeError, TypeError):
            d["items"] = []
        out.append(d)
    return out


def restore_plan_checkpoint(conversation_id: str, checkpoint_id: int) -> bool:
    """Restore plan items from a checkpoint. Returns True if found."""
    with _conn() as c:
        row = c.execute(
            """SELECT items FROM plan_checkpoints
               WHERE id = ? AND conversation_id = ?""",
            (checkpoint_id, conversation_id),
        ).fetchone()
    if not row:
        return False
    try:
        items = json.loads(row["items"])
    except (json.JSONDecodeError, TypeError):
        return False
    set_plan(conversation_id, items)
    return True


def clear_old_checkpoints(conversation_id: str, keep: int = 5) -> None:
    """Keep only the newest N checkpoints per conversation."""
    with _conn() as c:
        c.execute(
            """DELETE FROM plan_checkpoints WHERE conversation_id = ?
               AND id NOT IN (
                   SELECT id FROM plan_checkpoints
                   WHERE conversation_id = ?
                   ORDER BY id DESC LIMIT ?
               )""",
            (conversation_id, conversation_id, keep),
        )


# ─────────────────────────────────────────────────────────────
# Verification state — has code changed since the last test run?
# Lets the agent loop enforce "verify before you say you're done"
# instead of just hoping the model remembers to check its work.
# ─────────────────────────────────────────────────────────────

def mark_dirty(conversation_id: str, file_path: str) -> None:
    """Record that a code file was written/edited and hasn't been verified
    since. Resets `nudged` so a fresh change earns a fresh chance to prompt
    the model to check it, even within the same turn."""
    with _conn() as c:
        row = c.execute(
            "SELECT dirty_files FROM verification_state WHERE conversation_id = ?",
            (conversation_id,),
        ).fetchone()
        files: list[str] = []
        if row and row["dirty_files"]:
            try:
                files = json.loads(row["dirty_files"])
            except (json.JSONDecodeError, TypeError):
                files = []
        if file_path not in files:
            files.append(file_path)
        c.execute(
            """INSERT INTO verification_state
                   (conversation_id, dirty, dirty_files, nudged, updated_at)
               VALUES (?, 1, ?, 0, ?)
               ON CONFLICT(conversation_id) DO UPDATE SET
                   dirty       = 1,
                   dirty_files = excluded.dirty_files,
                   nudged      = 0,
                   updated_at  = excluded.updated_at""",
            (conversation_id, json.dumps(files), _now()),
        )


def mark_verified(conversation_id: str, result: dict | None = None) -> None:
    """Clear the dirty flag after a run_tests/execute_code call, regardless
    of whether that check passed — the point is that verification happened,
    not that it succeeded (a failed check should surface in the response,
    not loop forever)."""
    with _conn() as c:
        c.execute(
            """INSERT INTO verification_state
                   (conversation_id, dirty, dirty_files, last_result, nudged, updated_at)
               VALUES (?, 0, '[]', ?, 0, ?)
               ON CONFLICT(conversation_id) DO UPDATE SET
                   dirty       = 0,
                   dirty_files = '[]',
                   last_result = excluded.last_result,
                   nudged      = 0,
                   updated_at  = excluded.updated_at""",
            (conversation_id, json.dumps(result) if result else None, _now()),
        )


def set_nudged(conversation_id: str) -> None:
    with _conn() as c:
        c.execute(
            """INSERT INTO verification_state (conversation_id, dirty, nudged, updated_at)
               VALUES (?, 1, 1, ?)
               ON CONFLICT(conversation_id) DO UPDATE SET
                   nudged     = 1,
                   updated_at = excluded.updated_at""",
            (conversation_id, _now()),
        )


def get_verification_state(conversation_id: str) -> dict:
    with _conn() as c:
        row = c.execute(
            "SELECT * FROM verification_state WHERE conversation_id = ?",
            (conversation_id,),
        ).fetchone()
    if not row:
        return {"dirty": False, "dirty_files": [], "last_result": None, "nudged": False}
    d = dict(row)
    d["dirty"] = bool(d["dirty"])
    d["nudged"] = bool(d["nudged"])
    try:
        d["dirty_files"] = json.loads(d["dirty_files"]) if d["dirty_files"] else []
    except (json.JSONDecodeError, TypeError):
        d["dirty_files"] = []
    try:
        d["last_result"] = json.loads(d["last_result"]) if d["last_result"] else None
    except (json.JSONDecodeError, TypeError):
        d["last_result"] = None
    return d


# ─────────────────────────────────────────────────────────────
# Pending actions — human-gated approval, decoupled from the model's
# self-reported confirmed=true. See pending_actions table comment above.
# ─────────────────────────────────────────────────────────────

def create_pending_action(conversation_id: str, tool: str, args: dict, reason: str = "") -> str:
    action_id = uuid.uuid4().hex[:12]
    with _conn() as c:
        c.execute(
            """INSERT INTO pending_actions
                   (id, conversation_id, tool, args, reason, status, created_at)
               VALUES (?, ?, ?, ?, ?, 'pending', ?)""",
            (action_id, conversation_id, tool, json.dumps(args), reason, _now()),
        )
    return action_id


def get_pending_action(action_id: str) -> dict | None:
    with _conn() as c:
        row = c.execute("SELECT * FROM pending_actions WHERE id = ?", (action_id,)).fetchone()
    if not row:
        return None
    d = dict(row)
    try:
        d["args"] = json.loads(d["args"]) if d["args"] else {}
    except (json.JSONDecodeError, TypeError):
        d["args"] = {}
    return d


def get_latest_pending_action(conversation_id: str, tool: str | None = None) -> dict | None:
    """Most recent still-pending action for a conversation — used to attach
    a structured approval_required event to a hook block that already
    happened, without changing _call_tool's return type."""
    with _conn() as c:
        if tool:
            row = c.execute(
                """SELECT * FROM pending_actions
                   WHERE conversation_id = ? AND tool = ? AND status = 'pending'
                   ORDER BY created_at DESC LIMIT 1""",
                (conversation_id, tool),
            ).fetchone()
        else:
            row = c.execute(
                """SELECT * FROM pending_actions
                   WHERE conversation_id = ? AND status = 'pending'
                   ORDER BY created_at DESC LIMIT 1""",
                (conversation_id,),
            ).fetchone()
    if not row:
        return None
    d = dict(row)
    try:
        d["args"] = json.loads(d["args"]) if d["args"] else {}
    except (json.JSONDecodeError, TypeError):
        d["args"] = {}
    return d


def resolve_pending_action(action_id: str, status: str) -> bool:
    """status: 'approved' or 'denied'. Returns False if the action didn't
    exist or was already resolved (so a double-click can't run something twice)."""
    with _conn() as c:
        cur = c.execute(
            """UPDATE pending_actions SET status = ?, resolved_at = ?
               WHERE id = ? AND status = 'pending'""",
            (status, _now(), action_id),
        )
        return cur.rowcount > 0


# Initialize on import so every module that touches memory gets the schema.
init_db()


# ─────────────────────────────────────────────────────────────
# Full turn transcripts (API runtime)
# ─────────────────────────────────────────────────────────────

MAX_STORED_TOOL_CHARS = 100_000  # matches the largest result the context manager sends,
# so a replayed turn is byte-identical (prompt cache and thinking blocks stay valid)
STEER_TASK_TYPE = "steer"
# Marks the user row that stands in for "continue the unfinished task". The UI
# renders it as a subtle divider, not a message the user typed.
RESUME_TASK_TYPE = "resume"


def remove_steer_messages(conversation_id: str, texts: list[str]) -> int:
    """Delete stored steering notes that never reached the model.

    /chat/steer saves a note when it is queued; a note that arrives after the
    run's last step is returned to the user instead, so it must not stay in
    the chat looking as if the agent had read it."""
    removed = 0
    try:
        with _conn() as c:
            for text in texts:
                row = c.execute(
                    """SELECT id FROM messages WHERE conversation_id = ? AND role = 'user'
                       AND task_type = ? AND content = ? ORDER BY id DESC LIMIT 1""",
                    (conversation_id, STEER_TASK_TYPE, text),
                ).fetchone()
                if row:
                    c.execute("DELETE FROM messages WHERE id = ?", (row["id"],))
                    removed += 1
    except sqlite3.Error:
        return removed
    return removed


def _storable(message: dict) -> dict:
    """JSON-safe copy of a canonical message with oversized tool output clipped."""
    item = {key: value for key, value in message.items() if value is not None}
    content = item.get("content")
    if item.get("role") == "tool" and isinstance(content, str) and len(content) > MAX_STORED_TOOL_CHARS:
        half = MAX_STORED_TOOL_CHARS // 2
        item["content"] = (content[:half] + f"\n…[{len(content)} characters; middle not stored]…\n"
                           + content[-half:])
    return item


def save_transcript(conversation_id: str, user_message_id: int, messages: list[dict]) -> None:
    """Store one turn's canonical messages, replacing any earlier copy."""
    now = _now()
    rows = [(conversation_id, user_message_id, index, json.dumps(_storable(message), ensure_ascii=False, default=str), now)
            for index, message in enumerate(messages)]
    with _conn() as c:
        c.execute("DELETE FROM transcript WHERE conversation_id = ? AND user_message_id = ?",
                  (conversation_id, user_message_id))
        c.executemany(
            "INSERT INTO transcript (conversation_id, user_message_id, seq, message, created_at) VALUES (?, ?, ?, ?, ?)",
            rows,
        )


# Statuses that mean the most recent turn stopped before it was done.
RESUMABLE_STATUSES = ("running", "incomplete_soft", "incomplete_failure")
# Soft stops are safe to continue automatically; everything else waits for a tap.
SOFT_RESUME_STATUS = "incomplete_soft"


def set_turn_status(conversation_id: str, user_message_id: int, status: str,
                    reason: str = "", model_key: str | None = None) -> None:
    """Record how the latest turn is doing, so it can be resumed after a crash,
    a quit, or a hit limit. One row per conversation (the latest turn wins).
    ``model_key`` is the model the turn ran on; passing None keeps the stored one,
    so resume can re-use the same model the interrupted turn was using."""
    if not conversation_id or not user_message_id:
        return
    try:
        with _conn() as c:
            c.execute(
                "INSERT INTO turn_status (conversation_id, user_message_id, status, reason, model_key, updated_at) "
                "VALUES (?, ?, ?, ?, ?, ?) ON CONFLICT(conversation_id) DO UPDATE SET "
                "user_message_id=excluded.user_message_id, status=excluded.status, "
                "reason=excluded.reason, model_key=COALESCE(excluded.model_key, turn_status.model_key), "
                "updated_at=excluded.updated_at",
                (conversation_id, user_message_id, status, reason or "", model_key, _now()),
            )
    except sqlite3.Error:
        logger.warning("could not record turn status", exc_info=True)


def get_turn_status(conversation_id: str) -> dict | None:
    """The latest turn's status, or None if nothing is recorded."""
    try:
        with _conn() as c:
            row = c.execute(
                "SELECT user_message_id, status, reason, model_key FROM turn_status WHERE conversation_id = ?",
                (conversation_id,),
            ).fetchone()
    except sqlite3.Error:
        return None
    if not row:
        return None
    return {"user_message_id": row["user_message_id"], "status": row["status"],
            "reason": row["reason"] or "", "model_key": row["model_key"]}


def get_resumable(conversation_id: str) -> dict | None:
    """The latest turn when it is unfinished and worth resuming, else None.

    Returns ``{"user_message_id", "status", "reason", "soft"}`` where ``soft`` is
    True for a stop that is safe to continue automatically (ran out of room)."""
    status = get_turn_status(conversation_id)
    if not status or status["status"] not in RESUMABLE_STATUSES:
        return None
    return {**status, "soft": status["status"] == SOFT_RESUME_STATUS}


def get_history(conversation_id: str) -> list[dict]:
    """Conversation history for the agent: full transcripts where stored.

    Turns saved before transcripts existed (or by subscription runtimes)
    fall back to their plain user and assistant messages.
    """
    try:
        with _conn() as c:
            rows = c.execute(
                "SELECT id, role, content, task_type FROM messages WHERE conversation_id = ? ORDER BY id ASC",
                (conversation_id,),
            ).fetchall()
            stored = c.execute(
                "SELECT user_message_id, message FROM transcript WHERE conversation_id = ? ORDER BY user_message_id, seq",
                (conversation_id,),
            ).fetchall()
    except sqlite3.Error:
        return []
    turns: dict[int, list[dict]] = {}
    for row in stored:
        try:
            turns.setdefault(row["user_message_id"], []).append(json.loads(row["message"]))
        except (json.JSONDecodeError, TypeError):
            continue
    history: list[dict] = []
    index = 0
    while index < len(rows):
        row = rows[index]
        if row["role"] == "user" and row["id"] in turns:
            history.extend(turns[row["id"]])
            index += 1
            # The transcript already holds this turn's steering and answer.
            while index < len(rows) and (rows[index]["role"] != "user" or rows[index]["task_type"] == STEER_TASK_TYPE):
                index += 1
            continue
        history.append({"role": row["role"], "content": row["content"]})
        index += 1
    return history


# ─────────────────────────────────────────────────────────────
# Per-conversation settings
# ─────────────────────────────────────────────────────────────

def get_pinned_model(conversation_id: str) -> str | None:
    try:
        with _conn() as c:
            row = c.execute("SELECT pinned_model_key FROM conversation_settings WHERE conversation_id = ?",
                            (conversation_id,)).fetchone()
    except sqlite3.Error:
        return None
    return row["pinned_model_key"] if row else None


def set_pinned_model(conversation_id: str, model_key: str | None) -> None:
    try:
        with _conn() as c:
            c.execute(
                """INSERT INTO conversation_settings (conversation_id, pinned_model_key, updated_at)
                   VALUES (?, ?, ?) ON CONFLICT(conversation_id) DO UPDATE SET
                   pinned_model_key = excluded.pinned_model_key, updated_at = excluded.updated_at""",
                (conversation_id, model_key, _now()),
            )
    except sqlite3.Error:
        pass  # unknown conversation (e.g. deleted mid-turn)


# ─────────────────────────────────────────────────────────────
# Workspace checkpoints
# ─────────────────────────────────────────────────────────────

def _checkpoint_row(row) -> dict:
    return {"id": row["id"], "conversation_id": row["conversation_id"], "workspace": row["workspace"],
            "commit": row["commit_sha"], "label": row["label"], "user_message_id": row["user_message_id"],
            "created_at": row["created_at"], "restored_at": row["restored_at"]}


def add_checkpoint(conversation_id: str, workspace: str, commit: str, label: str,
                   user_message_id: int | None) -> int:
    with _conn() as c:
        cur = c.execute(
            """INSERT INTO checkpoints (conversation_id, workspace, commit_sha, label, user_message_id, created_at)
               VALUES (?, ?, ?, ?, ?, ?)""",
            (conversation_id, workspace, commit, label, user_message_id, _now()),
        )
        return cur.lastrowid


def get_checkpoint(checkpoint_id: int) -> dict | None:
    with _conn() as c:
        row = c.execute("SELECT * FROM checkpoints WHERE id = ?", (checkpoint_id,)).fetchone()
    return _checkpoint_row(row) if row else None


def list_checkpoints(conversation_id: str) -> list[dict]:
    with _conn() as c:
        rows = c.execute("SELECT * FROM checkpoints WHERE conversation_id = ? ORDER BY id ASC",
                         (conversation_id,)).fetchall()
    return [_checkpoint_row(row) for row in rows]


def mark_checkpoint_restored(checkpoint_id: int) -> None:
    with _conn() as c:
        c.execute("UPDATE checkpoints SET restored_at = ? WHERE id = ?", (_now(), checkpoint_id))


def clear_checkpoint_restored(checkpoint_id: int) -> None:
    with _conn() as c:
        c.execute("UPDATE checkpoints SET restored_at = NULL WHERE id = ?", (checkpoint_id,))
