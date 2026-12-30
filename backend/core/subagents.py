"""Live subagent runs: what each one is doing, and the controls to steer or stop it.

A run starts when the main agent calls spawn_agent. Its events stream into the
parent's chat as ``{"subagent": {...}}`` (through ``SINK``, a queue the parent
turn drains while its tools run), and every event is kept on the run so the
UI can open the full transcript later, also after a reload (runs are saved as
JSON next to the database).

Controls, all keyed by run id:
  steer(id, text)   a note the agent reads at its next step
  stop(id)          cancels the run; the parent gets the partial result
  apply / discard   for runs isolated in a git worktree: bring the change into
                    the workspace, or throw it away

Budgets: rounds (maxTurns), minutes (maxMinutes), and at most PARALLEL_LIMIT
runs at once per parent task, so a fan-out can't multiply cost unbounded.
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import shutil
import subprocess
import time
import uuid
from contextvars import ContextVar
from dataclasses import dataclass, field
from pathlib import Path

from core import memory

logger = logging.getLogger(__name__)

# The parent turn's queue for live subagent events (None: nobody is watching).
SINK: ContextVar[asyncio.Queue | None] = ContextVar("asrar_subagent_sink", default=None)
# The parent's spawn_agent tool call id, so the UI can attach the run to its step.
CALL_ID: ContextVar[str | None] = ContextVar("asrar_subagent_call", default=None)

PARALLEL_LIMIT = max(1, int(os.getenv("ASRAR_SUBAGENT_PARALLEL", "3") or 3))
DEFAULT_MINUTES = 15
MAX_EVENTS = 4000          # per run; older token events are merged first
MAX_TEXT = 60_000

# Events from the child's stream that are worth forwarding and keeping.
_KEPT = {"meta", "tool_start", "tool_result", "diff", "steer", "notice", "plan", "nudge"}


@dataclass
class Run:
    id: str
    agent: str
    label: str
    task: str
    conversation_id: str | None
    tool_call_id: str | None
    color: str = "gray"
    model: str | None = None
    status: str = "starting"          # starting | running | done | failed | stopped
    started: float = field(default_factory=time.time)
    finished: float | None = None
    text: str = ""
    events: list[dict] = field(default_factory=list)
    steering: list[str] = field(default_factory=list)
    result: str = ""
    error: str = ""
    stop_reason: str = ""
    isolation: dict | None = None     # {"path", "branch", "base", "diff", "stat", "state"}
    budget: dict = field(default_factory=dict)
    usage: dict = field(default_factory=dict)
    _task: asyncio.Task | None = None

    def public(self, *, full: bool = False) -> dict:
        data = {
            "id": self.id, "agent": self.agent, "label": self.label, "color": self.color,
            "task": self.task if full else self.task[:400], "conversation_id": self.conversation_id,
            "tool_call_id": self.tool_call_id, "model": self.model, "status": self.status,
            "started": self.started, "finished": self.finished, "error": self.error,
            "stop_reason": self.stop_reason, "budget": self.budget, "usage": self.usage,
            "steps": sum(1 for event in self.events if event.get("tool_start")),
            "isolation": _isolation_public(self.isolation, full=full),
        }
        if full:
            data.update({"text": self.text, "events": self.events, "result": self.result,
                         "steering": self.steering})
        return data


_runs: dict[str, Run] = {}
_semaphores: dict[int, asyncio.Semaphore] = {}


def _isolation_public(isolation: dict | None, *, full: bool) -> dict | None:
    if not isolation:
        return None
    data = {key: isolation.get(key) for key in ("branch", "state", "stat", "path", "error")}
    if full:
        data["diff"] = isolation.get("diff", "")
    return data


# ─────────────────────────────────────────────────────────────
# Persistence
# ─────────────────────────────────────────────────────────────

def _store() -> Path:
    return Path(memory.DB_PATH).parent / "agent_runs"


def _path(run_id: str) -> Path:
    return _store() / f"{run_id}.json"


def save(run: Run) -> None:
    try:
        _store().mkdir(parents=True, exist_ok=True)
        target = _path(run.id)
        tmp = target.with_suffix(".tmp")
        data = run.public(full=True)
        data["isolation"] = run.isolation  # all of it, so a later apply or discard can find the worktree
        tmp.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
        tmp.replace(target)
    except OSError:
        logger.warning("could not save agent run %s", run.id, exc_info=True)


def _load(run_id: str) -> dict | None:
    if not run_id.replace("-", "").isalnum():
        return None
    try:
        return json.loads(_path(run_id).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def get(run_id: str) -> Run | None:
    return _runs.get(run_id)


def describe(run_id: str) -> dict | None:
    run = _runs.get(run_id)
    if run is not None:
        return run.public(full=True)
    return _load(run_id)


def list_for(conversation_id: str) -> list[dict]:
    found: dict[str, dict] = {}
    store = _store()
    if store.is_dir():
        for path in store.glob("*.json"):
            try:
                data = json.loads(path.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                continue
            if data.get("conversation_id") == conversation_id:
                data.pop("events", None)
                data.pop("text", None)
                found[data["id"]] = data
    for run in _runs.values():
        if run.conversation_id == conversation_id:
            found[run.id] = run.public()
    return sorted(found.values(), key=lambda item: item.get("started") or 0)


def delete_for(conversation_id: str) -> None:
    for item in list_for(conversation_id):
        run = _runs.pop(item["id"], None)
        if run is not None and run._task is not None and not run._task.done():
            run._task.cancel()
        saved = _load(item["id"]) or {}
        _discard_worktree(saved.get("isolation") or {})
        _path(item["id"]).unlink(missing_ok=True)


# ─────────────────────────────────────────────────────────────
# Lifecycle
# ─────────────────────────────────────────────────────────────

def new_run(*, agent: str, label: str, task: str, conversation_id: str | None, color: str,
            budget: dict) -> Run:
    run = Run(id=uuid.uuid4().hex[:12], agent=agent, label=label, task=task,
              conversation_id=conversation_id, tool_call_id=CALL_ID.get(), color=color, budget=budget)
    _runs[run.id] = run
    return run


def semaphore(parent) -> asyncio.Semaphore:
    key = id(parent)
    if key not in _semaphores:
        _semaphores[key] = asyncio.Semaphore(PARALLEL_LIMIT)
    return _semaphores[key]


def release_parent(parent) -> None:
    _semaphores.pop(id(parent), None)


def emit(run: Run, event: dict | None = None, *, top_level: dict | None = None) -> None:
    """Send a run update to the parent's stream, if one is listening."""
    sink = SINK.get()
    if sink is None:
        return
    if top_level is not None:
        sink.put_nowait({**top_level, "agent_run": run.id, "agent": run.agent, "agent_label": run.label})
        return
    payload = {"id": run.id, "agent": run.agent, "label": run.label, "color": run.color,
               "status": run.status, "model": run.model, "tool_call_id": run.tool_call_id,
               "started": run.started, "finished": run.finished}
    if event is not None:
        payload["event"] = event
    if run.isolation:
        payload["isolation"] = _isolation_public(run.isolation, full=False)
    sink.put_nowait({"subagent": payload})


def record(run: Run, event: dict) -> None:
    """Keep one child event on the run and forward it."""
    if event.get("token"):
        run.text = (run.text + event["token"])[-MAX_TEXT:]
        emit(run, {"token": event["token"]})
        return
    if event.get("meta"):
        run.model = event.get("model")
        if run.status == "starting":
            run.status = "running"
    kept = {key: value for key, value in event.items() if key != "usage"}
    if kept.get("tool_result") and isinstance(kept.get("preview"), str):
        kept["preview"] = kept["preview"][:600]
    if not any(key in kept for key in _KEPT):
        return
    # A new model round starts fresh text, as in the main chat.
    if kept.get("tool_start") and run.text:
        run.events.append({"text": run.text[-8000:]})
        run.text = ""
    run.events.append(kept)
    if len(run.events) > MAX_EVENTS:
        run.events = run.events[-MAX_EVENTS:]
    emit(run, kept)


def take_steering(run_id: str) -> list[str]:
    run = _runs.get(run_id)
    if run is None or not run.steering:
        return []
    queued, run.steering = run.steering, []
    return queued


def steer(run_id: str, message: str) -> bool:
    run = _runs.get(run_id)
    message = (message or "").strip()
    if run is None or run.status not in {"starting", "running"} or not message:
        return False
    if len(run.steering) >= 20:
        return False
    run.steering.append(message[:8000])
    run.events.append({"steer_queued": message[:8000]})
    emit(run, {"steer_queued": message[:8000]})
    return True


def stop(run_id: str, reason: str = "Stopped by the user.") -> bool:
    run = _runs.get(run_id)
    if run is None or run.status not in {"starting", "running"} or run._task is None:
        return False
    run.stop_reason = reason
    run._task.cancel()
    return True


def finish(run: Run, status: str, *, result: str = "", error: str = "") -> None:
    if run.text:
        run.events.append({"text": run.text[-8000:]})
    run.status = status
    run.finished = time.time()
    run.result = result
    run.error = error
    emit(run, {"finished": status})
    save(run)


# ─────────────────────────────────────────────────────────────
# Worktree isolation
# ─────────────────────────────────────────────────────────────

def _git(args: list[str], cwd: str | Path, timeout: int = 60) -> subprocess.CompletedProcess:
    return subprocess.run(["git", *args], cwd=str(cwd), capture_output=True, text=True, timeout=timeout)


def git_root(path: str | Path) -> Path | None:
    try:
        out = _git(["rev-parse", "--show-toplevel"], path, timeout=10)
    except (OSError, subprocess.SubprocessError):
        return None
    return Path(out.stdout.strip()) if out.returncode == 0 and out.stdout.strip() else None


def make_worktree(run: Run, workspace_path: str) -> str | None:
    """A git worktree on a new branch from HEAD; returns the folder to work in
    (the same subfolder of the worktree as the workspace is of the repo)."""
    root = git_root(workspace_path)
    if root is None:
        run.isolation = {"state": "unavailable", "error": "The workspace is not a git repository."}
        return None
    base = _git(["rev-parse", "HEAD"], root, timeout=10).stdout.strip()
    if not base:
        run.isolation = {"state": "unavailable", "error": "The repository has no commits yet."}
        return None
    folder = Path(memory.DB_PATH).parent / "worktrees" / run.id
    branch = f"asrar/agent-{run.agent}-{run.id[:6]}"
    folder.parent.mkdir(parents=True, exist_ok=True)
    made = _git(["worktree", "add", "-b", branch, str(folder), base], root, timeout=120)
    if made.returncode != 0:
        run.isolation = {"state": "unavailable", "error": made.stderr.strip()[:400]}
        return None
    relative = Path(workspace_path).resolve().relative_to(root.resolve()) if Path(workspace_path).resolve() != root.resolve() else Path(".")
    run.isolation = {"path": str(folder), "branch": branch, "base": base, "repo": str(root),
                     "state": "working", "relative": str(relative)}
    return str(folder / relative)


def collect_worktree(run: Run) -> None:
    """Record the worktree's change as a diff against its base commit."""
    iso = run.isolation
    if not iso or iso.get("state") != "working":
        return
    folder = iso["path"]
    try:
        _git(["add", "-A"], folder)
        diff = _git(["diff", "--cached", "--binary", iso["base"]], folder, timeout=120).stdout
        stat = _git(["diff", "--cached", "--shortstat", iso["base"]], folder).stdout.strip()
    except (OSError, subprocess.SubprocessError) as error:
        iso.update(state="error", error=str(error))
        return
    iso.update(diff=diff[:2_000_000], stat=stat or "No changes", state="review" if diff.strip() else "empty")


def apply_worktree(run_id: str) -> dict:
    data = describe(run_id)
    iso = (data or {}).get("isolation") or {}
    run = _runs.get(run_id)
    full = run.isolation if run is not None else (_load(run_id) or {}).get("isolation") or {}
    if not data or iso.get("state") != "review":
        raise ValueError("This run has no change waiting for review.")
    repo = full.get("repo") or (git_root(full.get("path", "")) if full.get("path") else None)
    if not repo:
        raise ValueError("The repository for this run is gone.")
    patch = full.get("diff") or ""
    check = subprocess.run(["git", "apply", "--3way", "--whitespace=nowarn", "-"], cwd=str(repo),
                           input=patch, capture_output=True, text=True, timeout=120)
    if check.returncode != 0:
        raise ValueError("The change no longer applies cleanly: " + (check.stderr.strip()[:600] or "conflict"))
    # git apply --3way stages what it applied; leave the result unstaged like any edit.
    subprocess.run(["git", "reset", "-q"], cwd=str(repo), capture_output=True, timeout=60)
    full["state"] = "applied"
    _discard_worktree(full)
    _update_saved(run_id, full)
    return {"state": "applied", "stat": full.get("stat")}


def discard_worktree(run_id: str) -> dict:
    run = _runs.get(run_id)
    full = run.isolation if run is not None else (_load(run_id) or {}).get("isolation") or {}
    if not full or full.get("state") not in {"review", "empty", "working", "error"}:
        raise ValueError("Nothing to discard for this run.")
    full["state"] = "discarded"
    _discard_worktree(full)
    _update_saved(run_id, full)
    return {"state": "discarded"}


def _discard_worktree(iso: dict) -> None:
    path, branch, repo = iso.get("path"), iso.get("branch"), iso.get("repo")
    if not path:
        return
    try:
        if repo:
            _git(["worktree", "remove", "--force", path], repo)
            if branch:
                _git(["branch", "-D", branch], repo)
    except (OSError, subprocess.SubprocessError):
        logger.warning("could not remove worktree %s", path, exc_info=True)
    if Path(path).exists():
        shutil.rmtree(path, ignore_errors=True)


def _update_saved(run_id: str, isolation: dict) -> None:
    run = _runs.get(run_id)
    if run is not None:
        run.isolation = isolation
        save(run)
        return
    data = _load(run_id)
    if data is not None:
        data["isolation"] = isolation
        try:
            _path(run_id).write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
        except OSError:
            pass


def reset_for_tests() -> None:
    _runs.clear()
    _semaphores.clear()



async def drain(queue: asyncio.Queue, job: asyncio.Future):
    """Yield queued updates until ``job`` is done and the queue is empty."""
    getter: asyncio.Future | None = None
    try:
        while True:
            if job.done():
                while not queue.empty():
                    yield queue.get_nowait()
                return
            getter = asyncio.ensure_future(queue.get())
            done, _ = await asyncio.wait({getter, job}, return_when=asyncio.FIRST_COMPLETED)
            if getter in done:
                item = getter.result()
                getter = None
                yield item
            else:
                getter.cancel()
                getter = None
    finally:
        if getter is not None:
            getter.cancel()
