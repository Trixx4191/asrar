"""Routines: saved prompts that Asrār runs by itself, on a schedule or when
something calls their web trigger.

Each run is an ordinary chat turn (the same code path as the chat window),
saved in its own conversation so the user can open it and see what happened.
Nobody is watching a run, so:

* it uses the routine's own permission mode (workspace write by default);
* a step that needs approval pauses the run as "needs you" until the user
  answers in that chat, and the time limit keeps counting;
* every run has a time limit, and a routine never overlaps itself;
* a run cannot create or start routines, so routines can't multiply.
"""
from __future__ import annotations

import asyncio
import contextvars
import hmac
import json
import logging
import re
import secrets
import uuid
from contextlib import aclosing
from dataclasses import dataclass, field
from datetime import datetime, timedelta

from core import memory

logger = logging.getLogger(__name__)

TICK_SECONDS = 20
MIN_INTERVAL_MINUTES = 1
DEFAULT_MAX_MINUTES = 30
MAX_MAX_MINUTES = 24 * 60
PERMISSION_MODES = ("read-only", "ask", "workspace-write", "full-access")
RUNTIMES = ("api", "codex", "claude", "kimi", "muse")
MODEL_KEYS = ("force_model", "codex_model", "reasoning_effort", "claude_model", "claude_effort",
              "kimi_model", "muse_model", "muse_effort")
DAY_NAMES = ("mon", "tue", "wed", "thu", "fri", "sat", "sun")

# Set while a routine runs, so a run cannot create or start routines.
in_routine: contextvars.ContextVar[str | None] = contextvars.ContextVar("asrar_in_routine", default=None)


class RoutineError(ValueError):
    pass


# ─────────────────────────────────────────────────────────────
# Storage
# ─────────────────────────────────────────────────────────────

def init_tables() -> None:
    with memory._conn() as c:
        c.execute("""
            CREATE TABLE IF NOT EXISTS routines (
                id             TEXT PRIMARY KEY,
                name           TEXT NOT NULL,
                prompt         TEXT NOT NULL,
                workspace      TEXT NOT NULL,
                runtime        TEXT NOT NULL DEFAULT 'api',
                models         TEXT NOT NULL DEFAULT '{}',
                permission_mode TEXT NOT NULL DEFAULT 'workspace-write',
                trigger        TEXT NOT NULL,
                enabled        INTEGER NOT NULL DEFAULT 1,
                catch_up       INTEGER NOT NULL DEFAULT 1,
                max_minutes    INTEGER NOT NULL DEFAULT 30,
                webhook_token  TEXT NOT NULL,
                next_run_at    TEXT,
                last_run_at    TEXT,
                created_at     TEXT NOT NULL,
                updated_at     TEXT NOT NULL
            )
        """)
        c.execute("""
            CREATE TABLE IF NOT EXISTS routine_runs (
                id              INTEGER PRIMARY KEY AUTOINCREMENT,
                routine_id      TEXT NOT NULL REFERENCES routines(id) ON DELETE CASCADE,
                conversation_id TEXT,
                trigger_kind    TEXT NOT NULL,
                status          TEXT NOT NULL,
                started_at      TEXT NOT NULL,
                finished_at     TEXT,
                summary         TEXT,
                error           TEXT
            )
        """)
        c.execute("CREATE INDEX IF NOT EXISTS idx_routine_runs ON routine_runs(routine_id, id)")


def _now() -> datetime:
    return datetime.now().replace(microsecond=0)


def _iso(value: datetime | None) -> str | None:
    return value.isoformat() if value else None


def _row(row) -> dict:
    item = dict(row)
    item["models"] = json.loads(item.get("models") or "{}")
    item["trigger"] = json.loads(item["trigger"])
    item["enabled"] = bool(item["enabled"])
    item["catch_up"] = bool(item["catch_up"])
    return item


def public(routine: dict) -> dict:
    """A routine as the app shows it, with its live state."""
    item = {key: value for key, value in routine.items() if key != "webhook_token"}
    item["webhook_path"] = f"/routines/hook/{routine['webhook_token']}"
    item["schedule"] = describe_trigger(routine["trigger"])
    active = _active.get(routine["id"])
    item["active"] = active.state() if active else None
    return item


def get(routine_id: str) -> dict | None:
    with memory._conn() as c:
        row = c.execute("SELECT * FROM routines WHERE id=?", (routine_id,)).fetchone()
    return _row(row) if row else None


def by_token(token: str) -> dict | None:
    if not token or not re.fullmatch(r"[A-Za-z0-9_-]{20,80}", token):
        return None
    with memory._conn() as c:
        rows = c.execute("SELECT * FROM routines").fetchall()
    for row in rows:  # constant-time comparison for every candidate
        if hmac.compare_digest(row["webhook_token"], token):
            return _row(row)
    return None


def all_routines() -> list[dict]:
    with memory._conn() as c:
        rows = c.execute("SELECT * FROM routines ORDER BY created_at").fetchall()
    return [_row(row) for row in rows]


def runs(routine_id: str, limit: int = 20) -> list[dict]:
    with memory._conn() as c:
        rows = c.execute("SELECT * FROM routine_runs WHERE routine_id=? ORDER BY id DESC LIMIT ?",
                         (routine_id, max(1, min(limit, 200)))).fetchall()
    return [dict(row) for row in rows]


def recent_runs(since_id: int = 0, limit: int = 50) -> list[dict]:
    with memory._conn() as c:
        rows = c.execute("""SELECT r.*, t.name AS routine_name FROM routine_runs r JOIN routines t ON t.id = r.routine_id
                            WHERE r.id > ? ORDER BY r.id DESC LIMIT ?""", (since_id, limit)).fetchall()
    return [dict(row) for row in rows]


def _clean(data: dict, existing: dict | None = None) -> dict:
    """Validate the fields a caller may set and return them normalized."""
    from core.preferences import load_preferences
    out: dict = {}
    if "name" in data or existing is None:
        name = " ".join(str(data.get("name") or "").split())[:80]
        if not name:
            raise RoutineError("Give the routine a name.")
        out["name"] = name
    if "prompt" in data or existing is None:
        prompt = str(data.get("prompt") or "").strip()
        if not prompt:
            raise RoutineError("Say what the routine should do.")
        if len(prompt) > 20000:
            raise RoutineError("The routine's instructions are too long (20,000 characters at most).")
        out["prompt"] = prompt
    if "workspace" in data or existing is None:
        from pathlib import Path
        folder = Path(str(data.get("workspace") or load_preferences().workspace)).expanduser().resolve()
        if not folder.is_dir():
            raise RoutineError(f"The folder {folder} does not exist.")
        out["workspace"] = str(folder)
    if "runtime" in data or existing is None:
        runtime = data.get("runtime") or "api"
        if runtime not in RUNTIMES:
            raise RoutineError(f"Unknown connection {runtime!r}.")
        out["runtime"] = runtime
    if "models" in data:
        models = data.get("models") or {}
        if not isinstance(models, dict):
            raise RoutineError("models must be an object.")
        out["models"] = {key: (str(value)[:160] if value else None) for key, value in models.items() if key in MODEL_KEYS}
    if "permission_mode" in data or existing is None:
        mode = data.get("permission_mode") or "workspace-write"
        if mode not in PERMISSION_MODES:
            raise RoutineError(f"Unknown permission mode {mode!r}.")
        out["permission_mode"] = mode
    if "trigger" in data or existing is None:
        out["trigger"] = normalize_trigger(data.get("trigger") or {"kind": "manual"})
    for key in ("enabled", "catch_up"):
        if key in data:
            out[key] = bool(data[key])
    if "max_minutes" in data:
        try:
            minutes = int(data["max_minutes"])
        except (TypeError, ValueError):
            raise RoutineError("max_minutes must be a number.")
        out["max_minutes"] = max(1, min(minutes, MAX_MAX_MINUTES))
    return out


def create(data: dict) -> dict:
    if in_routine.get():
        raise RoutineError("A routine run cannot create routines.")
    values = _clean(data)
    now = _now()
    routine = {
        "id": uuid.uuid4().hex[:12], "models": {}, "enabled": True, "catch_up": True,
        "max_minutes": DEFAULT_MAX_MINUTES, **values,
        "webhook_token": secrets.token_urlsafe(24), "created_at": _iso(now), "updated_at": _iso(now),
        "last_run_at": None,
    }
    routine["next_run_at"] = _iso(next_run(routine["trigger"], now)) if routine["enabled"] else None
    with memory._conn() as c:
        c.execute("""INSERT INTO routines (id, name, prompt, workspace, runtime, models, permission_mode, trigger, enabled,
                     catch_up, max_minutes, webhook_token, next_run_at, last_run_at, created_at, updated_at)
                     VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                  (routine["id"], routine["name"], routine["prompt"], routine["workspace"], routine["runtime"],
                   json.dumps(routine["models"]), routine["permission_mode"], json.dumps(routine["trigger"]),
                   int(routine["enabled"]), int(routine["catch_up"]), routine["max_minutes"], routine["webhook_token"],
                   routine["next_run_at"], None, routine["created_at"], routine["updated_at"]))
    _wake()
    return get(routine["id"])


def update(routine_id: str, data: dict) -> dict:
    existing = get(routine_id)
    if not existing:
        raise RoutineError("No such routine.")
    values = _clean(data, existing)
    if not values:
        return existing
    merged = {**existing, **values}
    if "trigger" in values or "enabled" in values:
        merged["next_run_at"] = _iso(next_run(merged["trigger"], _now())) if merged["enabled"] else None
    merged["updated_at"] = _iso(_now())
    _save(merged)
    _wake()
    return get(routine_id)


def _save(routine: dict) -> None:
    with memory._conn() as c:
        c.execute("""UPDATE routines SET name=?, prompt=?, workspace=?, runtime=?, models=?, permission_mode=?, trigger=?,
                     enabled=?, catch_up=?, max_minutes=?, webhook_token=?, next_run_at=?, last_run_at=?, updated_at=?
                     WHERE id=?""",
                  (routine["name"], routine["prompt"], routine["workspace"], routine["runtime"], json.dumps(routine["models"]),
                   routine["permission_mode"], json.dumps(routine["trigger"]), int(routine["enabled"]),
                   int(routine["catch_up"]), routine["max_minutes"], routine["webhook_token"], routine["next_run_at"],
                   routine["last_run_at"], routine["updated_at"], routine["id"]))


def rotate_token(routine_id: str) -> dict:
    routine = get(routine_id)
    if not routine:
        raise RoutineError("No such routine.")
    routine["webhook_token"] = secrets.token_urlsafe(24)
    routine["updated_at"] = _iso(_now())
    _save(routine)
    return get(routine_id)


async def delete(routine_id: str) -> bool:
    await stop(routine_id)
    with memory._conn() as c:
        c.execute("DELETE FROM routine_runs WHERE routine_id=?", (routine_id,))
        deleted = c.execute("DELETE FROM routines WHERE id=?", (routine_id,)).rowcount
    return bool(deleted)


# ─────────────────────────────────────────────────────────────
# Schedules
# ─────────────────────────────────────────────────────────────

def _days(value) -> list[int]:
    if not value:
        return list(range(7))
    if isinstance(value, str):
        lowered = value.lower().strip()
        if lowered in ("weekdays", "workdays"):
            return [0, 1, 2, 3, 4]
        if lowered in ("weekends", "weekend"):
            return [5, 6]
        if lowered in ("daily", "every day", "everyday"):
            return list(range(7))
        value = re.split(r"[,\s]+", lowered)
    days = set()
    for item in value:
        if isinstance(item, int) and 0 <= item <= 6:
            days.add(item)
        elif isinstance(item, str) and item[:3].lower() in DAY_NAMES:
            days.add(DAY_NAMES.index(item[:3].lower()))
        elif isinstance(item, str) and item:
            raise RoutineError(f"Unknown day {item!r}; use mon, tue, wed, thu, fri, sat or sun.")
    if not days:
        raise RoutineError("Pick at least one day.")
    return sorted(days)


def normalize_trigger(trigger: dict) -> dict:
    if not isinstance(trigger, dict):
        raise RoutineError("trigger must be an object.")
    kind = trigger.get("kind") or "manual"
    if kind == "manual":
        return {"kind": "manual"}
    if kind == "interval":
        try:
            minutes = int(trigger.get("minutes") or 0)
        except (TypeError, ValueError):
            raise RoutineError("Give the interval in whole minutes.")
        if minutes < MIN_INTERVAL_MINUTES:
            raise RoutineError(f"The interval must be at least {MIN_INTERVAL_MINUTES} minute.")
        return {"kind": "interval", "minutes": min(minutes, 60 * 24 * 31)}
    if kind == "daily":
        time = str(trigger.get("time") or "")
        match = re.fullmatch(r"(\d{1,2}):(\d{2})", time.strip())
        if not match or int(match.group(1)) > 23 or int(match.group(2)) > 59:
            raise RoutineError("Give the time as HH:MM, for example 08:30.")
        return {"kind": "daily", "time": f"{int(match.group(1)):02d}:{match.group(2)}", "days": _days(trigger.get("days"))}
    if kind == "once":
        try:
            at = datetime.fromisoformat(str(trigger.get("at") or "")).replace(tzinfo=None, microsecond=0)
        except ValueError:
            raise RoutineError("Give the time as an ISO date and time, for example 2026-12-24T09:00.")
        return {"kind": "once", "at": at.isoformat()}
    raise RoutineError(f"Unknown trigger {kind!r}; use manual, interval, daily or once.")


def next_run(trigger: dict, after: datetime) -> datetime | None:
    """The first time after ``after`` that the trigger fires (local time)."""
    kind = trigger.get("kind")
    if kind == "interval":
        return after + timedelta(minutes=trigger["minutes"])
    if kind == "daily":
        hour, minute = map(int, trigger["time"].split(":"))
        days = trigger.get("days") or list(range(7))
        for offset in range(8):
            day = (after + timedelta(days=offset)).replace(hour=hour, minute=minute, second=0, microsecond=0)
            if day > after and day.weekday() in days:
                return day
        return None
    if kind == "once":
        at = datetime.fromisoformat(trigger["at"])
        return at if at > after else None
    return None


def describe_trigger(trigger: dict) -> str:
    kind = trigger.get("kind")
    if kind == "interval":
        minutes = trigger["minutes"]
        if minutes % 1440 == 0:
            return "Every day" if minutes == 1440 else f"Every {minutes // 1440} days"
        if minutes % 60 == 0:
            return "Every hour" if minutes == 60 else f"Every {minutes // 60} hours"
        return "Every minute" if minutes == 1 else f"Every {minutes} minutes"
    if kind == "daily":
        days = trigger.get("days") or list(range(7))
        if days == list(range(7)):
            when = "Every day"
        elif days == [0, 1, 2, 3, 4]:
            when = "Weekdays"
        elif days == [5, 6]:
            when = "Weekends"
        else:
            when = ", ".join(DAY_NAMES[day].title() for day in days)
        return f"{when} at {trigger['time']}"
    if kind == "once":
        return "Once, " + datetime.fromisoformat(trigger["at"]).strftime("%b %d %Y at %H:%M")
    return "Only when started"


# ─────────────────────────────────────────────────────────────
# Runs
# ─────────────────────────────────────────────────────────────

@dataclass
class ActiveRun:
    routine_id: str
    run_id: int
    conversation_id: str
    status: str = "running"
    started: datetime = field(default_factory=_now)
    task: asyncio.Task | None = None

    def state(self) -> dict:
        return {"run_id": self.run_id, "conversation_id": self.conversation_id, "status": self.status,
                "started_at": _iso(self.started)}


_active: dict[str, ActiveRun] = {}
_wake_event: asyncio.Event | None = None
_scheduler: asyncio.Task | None = None


def active_runs() -> list[dict]:
    out = []
    for run in _active.values():
        routine = get(run.routine_id)
        out.append({"routine_id": run.routine_id, "name": routine["name"] if routine else "", **run.state()})
    return out


def _set_run(run_id: int, **values) -> None:
    if not values:
        return
    columns = ", ".join(f"{key}=?" for key in values)
    with memory._conn() as c:
        c.execute(f"UPDATE routine_runs SET {columns} WHERE id=?", (*values.values(), run_id))


UNATTENDED_NOTE = (
    "[Routine “{name}”, started {how}. Nobody is watching this run: work on your own, don't ask questions, "
    "and finish with a short report of what you did and found. Steps that need approval will wait for the user.]"
)


def _request(routine: dict, message: str):
    from api.routes.chat import ChatRequest
    models = routine.get("models") or {}
    return ChatRequest(message=message, runtime=routine["runtime"], permission_mode=routine["permission_mode"],
                       **{key: models.get(key) for key in MODEL_KEYS})


async def start(routine_id: str, trigger_kind: str = "manual", trigger_input: str | None = None) -> dict:
    """Start a run in the background. Returns the run's state."""
    if in_routine.get():
        raise RoutineError("A routine run cannot start routines.")
    routine = get(routine_id)
    if not routine:
        raise RoutineError("No such routine.")
    if routine_id in _active:
        raise RoutineError(f"“{routine['name']}” is already running.")
    stamp = _now()
    how = {"schedule": "on its schedule", "catch_up": "to catch up on a missed run",
           "webhook": "by its web trigger"}.get(trigger_kind, "by the user")
    message = UNATTENDED_NOTE.format(name=routine["name"], how=how) + "\n\n" + routine["prompt"]
    if trigger_input:
        message += "\n\nInput sent with the trigger:\n" + trigger_input[:20000]
    conversation_id = memory.create_conversation(title=f"{routine['name']} · {stamp.strftime('%b %d, %H:%M')}")
    with memory._conn() as c:
        run_id = c.execute("INSERT INTO routine_runs (routine_id, conversation_id, trigger_kind, status, started_at) VALUES (?,?,?,?,?)",
                           (routine_id, conversation_id, trigger_kind, "running", _iso(stamp))).lastrowid
        c.execute("UPDATE routines SET last_run_at=? WHERE id=?", (_iso(stamp), routine_id))
    run = ActiveRun(routine_id, run_id, conversation_id)
    _active[routine_id] = run
    run.task = asyncio.create_task(_execute(run, routine, message), name=f"routine-{routine_id}")
    return run.state()


async def _execute(run: ActiveRun, routine: dict, message: str) -> None:
    from api.routes.chat import turn_events
    token = in_routine.set(routine["id"])
    status, summary, error = "failed", None, None
    final = ""
    try:
        request = _request(routine, message)
        async with asyncio.timeout(routine["max_minutes"] * 60):
            async with aclosing(turn_events(request, run.conversation_id, routine["workspace"])) as events:
                async for event in events:
                    if event.get("question_required"):
                        run.status = "needs_you"
                        _set_run(run.run_id, status="needs_you")
                    elif event.get("approval_resolved") or event.get("answers_resolved"):
                        run.status = "running"
                        _set_run(run.run_id, status="running")
                    if event.get("token"):
                        final += event["token"]
                    if event.get("error"):
                        error = str(event["error"])[:1000]
                    if event.get("done"):
                        final = event.get("response") or final
                        status = "incomplete" if event.get("incomplete") else "done"
        if error and status == "failed":
            summary = None
        elif status == "failed" and final:
            status = "done"
    except TimeoutError:
        status, error = "timed_out", f"Stopped after the {routine['max_minutes']}-minute limit."
    except asyncio.CancelledError:
        status, error = "stopped", "Stopped."
    except Exception as exc:  # a broken run must never take the scheduler down
        logger.exception("routine run failed")
        status, error = "failed", f"{type(exc).__name__}: {exc}"[:1000]
    finally:
        in_routine.reset(token)
        summary = " ".join(final.split())[:400] or None
        _set_run(run.run_id, status=status, finished_at=_iso(_now()), summary=summary, error=error)
        if _active.get(routine["id"]) is run:
            _active.pop(routine["id"], None)


async def stop(routine_id: str) -> bool:
    run = _active.get(routine_id)
    if not run or not run.task:
        return False
    run.task.cancel()
    try:
        await run.task
    except (asyncio.CancelledError, Exception):
        pass
    if _active.get(routine_id) is run:
        # Cancelled before the run began, so its own cleanup never ran.
        _active.pop(routine_id, None)
        _set_run(run.run_id, status="stopped", finished_at=_iso(_now()), error="Stopped.")
    return True


# ─────────────────────────────────────────────────────────────
# Scheduler
# ─────────────────────────────────────────────────────────────

def _wake() -> None:
    if _wake_event is not None:
        _wake_event.set()


async def tick(now: datetime | None = None, *, startup: bool = False) -> list[str]:
    """Start every due routine; return the ids started. On startup, a run
    missed while Asrār was off is caught up once or skipped, per routine."""
    now = now or _now()
    started = []
    for routine in all_routines():
        if not routine["enabled"] or not routine["next_run_at"]:
            continue
        due = datetime.fromisoformat(routine["next_run_at"])
        if due > now:
            continue
        missed = startup or (now - due).total_seconds() > TICK_SECONDS * 3
        upcoming = next_run(routine["trigger"], now)
        routine["next_run_at"] = _iso(upcoming)
        if routine["trigger"]["kind"] == "once":
            routine["enabled"] = False
        _save(routine)
        if missed and not routine["catch_up"]:
            continue
        if routine["id"] in _active:
            continue  # never overlap a routine with itself
        try:
            await start(routine["id"], "catch_up" if missed else "schedule")
            started.append(routine["id"])
        except RoutineError as exc:
            logger.warning("routine %s not started: %s", routine["id"], exc)
    return started


async def _loop() -> None:
    global _wake_event
    _wake_event = asyncio.Event()
    first = True
    while True:
        try:
            await tick(startup=first)
        except Exception:
            logger.exception("routine scheduler tick failed")
        first = False
        _wake_event.clear()
        try:
            await asyncio.wait_for(_wake_event.wait(), TICK_SECONDS)
        except TimeoutError:
            pass


def start_scheduler() -> None:
    global _scheduler
    init_tables()
    if _scheduler is None or _scheduler.done():
        _scheduler = asyncio.create_task(_loop(), name="routine-scheduler")


async def stop_scheduler() -> None:
    global _scheduler
    if _scheduler is not None:
        _scheduler.cancel()
        try:
            await _scheduler
        except (asyncio.CancelledError, Exception):
            pass
        _scheduler = None
    for routine_id in list(_active):
        await stop(routine_id)
