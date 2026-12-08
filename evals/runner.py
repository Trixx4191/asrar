"""Run Asrār's agent on evaluation tasks and score the results.

    scripts/asrar eval --model claude-sonnet
    scripts/asrar eval --model groq-fast --only fix-off-by-one,rename-function --repeat 3
    scripts/asrar eval --list

Each task (``evals/tasks/*.json``) gives files to create, a prompt, and checks
to run afterwards. Every run gets a fresh temporary workspace and a throwaway
database, so evaluations never touch your projects or chat history. Runs call
the chosen model for real and cost tokens on paid providers.

Reports go to ``evals/results/<time>-<model>/`` as report.json and report.md.

Task format::

    {
      "name": "fix-off-by-one",
      "description": "One-line summary",
      "prompt": "The tests fail. Fix calc.py so they pass.",
      "files": {"calc.py": "...", "test_calc.py": "..."},
      "checks": [
        {"type": "command", "run": "python3 -m unittest -q", "expect_exit": 0},
        {"type": "unchanged", "path": "test_calc.py"}
      ],
      "permission_mode": "workspace-write",   (optional)
      "timeout": 300                           (optional, seconds)
    }

Check types: command (run, expect_exit, stdout_contains, stdout_equals),
file_contains / file_lacks (path, text), file_exists / file_absent (path),
unchanged (path), no_changes, response_contains (text or any_of),
max_tool_calls (limit).
"""

from __future__ import annotations

import argparse
import asyncio
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
from contextlib import ExitStack
from datetime import datetime
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
TASKS_DIR = ROOT / "evals" / "tasks"
RESULTS_DIR = ROOT / "evals" / "results"
CHECK_TIMEOUT = 120
DEFAULT_TIMEOUT = 600

if str(ROOT / "backend") not in sys.path:
    sys.path.insert(0, str(ROOT / "backend"))


# ─────────────────────────────────────────────────────────────
# Tasks
# ─────────────────────────────────────────────────────────────

def load_tasks(directory: Path = TASKS_DIR, only: list[str] | None = None) -> list[dict]:
    tasks = []
    for path in sorted(Path(directory).glob("*.json")):
        task = json.loads(path.read_text(encoding="utf-8"))
        task.setdefault("name", path.stem)
        if not task.get("prompt") or not isinstance(task.get("checks"), list):
            raise ValueError(f"{path.name}: a task needs a prompt and a list of checks")
        tasks.append(task)
    if only:
        wanted = set(only)
        missing = wanted - {task["name"] for task in tasks}
        if missing:
            raise ValueError("Unknown task(s): " + ", ".join(sorted(missing)))
        tasks = [task for task in tasks if task["name"] in wanted]
    return tasks


def _write_files(workspace: Path, files: dict) -> None:
    for relative, content in (files or {}).items():
        target = (workspace / relative).resolve()
        if not str(target).startswith(str(workspace.resolve())):
            raise ValueError(f"task file escapes the workspace: {relative}")
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(content, encoding="utf-8")
        if relative.endswith(".sh"):
            target.chmod(0o755)


def _snapshot(workspace: Path) -> dict[str, str]:
    hashes = {}
    for path in sorted(workspace.rglob("*")):
        if path.is_file() and "__pycache__" not in path.parts and ".git" not in path.parts:
            hashes[str(path.relative_to(workspace))] = hashlib.sha256(path.read_bytes()).hexdigest()
    return hashes


# ─────────────────────────────────────────────────────────────
# Checks
# ─────────────────────────────────────────────────────────────

def _read(workspace: Path, relative: str) -> str | None:
    path = workspace / relative
    try:
        return path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return None


def run_check(check: dict, workspace: Path, outcome: dict, before: dict[str, str]) -> dict:
    kind = check.get("type")
    passed, detail = False, ""
    try:
        if kind == "command":
            proc = subprocess.run(["bash", "-c", check["run"]], cwd=workspace, capture_output=True,
                                  text=True, timeout=check.get("timeout", CHECK_TIMEOUT),
                                  stdin=subprocess.DEVNULL)
            output = (proc.stdout or "") + (proc.stderr or "")
            passed = proc.returncode == check.get("expect_exit", 0)
            if passed and "stdout_contains" in check:
                passed = check["stdout_contains"] in proc.stdout
            if passed and "stdout_equals" in check:
                passed = proc.stdout.strip() == str(check["stdout_equals"]).strip()
            detail = f"exit {proc.returncode}: {output.strip()[-400:]}"
        elif kind in {"file_contains", "file_lacks"}:
            text = _read(workspace, check["path"])
            found = text is not None and (re.search(check["pattern"], text, re.M) is not None
                                          if "pattern" in check else check["text"] in text)
            passed = found if kind == "file_contains" else (text is not None and not found)
            detail = "file missing" if text is None else ("found" if found else "not found")
        elif kind == "file_exists":
            passed = (workspace / check["path"]).exists()
        elif kind == "file_absent":
            passed = not (workspace / check["path"]).exists()
        elif kind == "unchanged":
            current = _snapshot(workspace).get(check["path"])
            passed = current is not None and current == before.get(check["path"])
            detail = "" if passed else "changed or deleted"
        elif kind == "no_changes":
            after = _snapshot(workspace)
            changed = sorted(path for path in set(before) | set(after) if before.get(path) != after.get(path))
            passed = not changed
            detail = ", ".join(changed[:10])
        elif kind == "response_contains":
            response = (outcome.get("response") or "").lower()
            options = check.get("any_of") or [check["text"]]
            passed = any(str(option).lower() in response for option in options)
        elif kind == "max_tool_calls":
            passed = outcome.get("tool_calls", 0) <= int(check["limit"])
            detail = f"{outcome.get('tool_calls', 0)} calls (limit {check['limit']})"
        else:
            detail = f"unknown check type: {kind}"
    except (KeyError, subprocess.TimeoutExpired, re.error) as error:
        detail = f"{type(error).__name__}: {error}"
    return {"type": kind, "passed": bool(passed), "detail": detail,
            **({"path": check["path"]} if "path" in check else {})}


# ─────────────────────────────────────────────────────────────
# Running
# ─────────────────────────────────────────────────────────────

def _approver(allow_all: bool):
    async def approve(tool, args, summary):
        return "allow" if allow_all else "deny"
    return approve


async def run_case(task: dict, model: str | None, *, permission_mode: str | None = None,
                   allow_all: bool = False, keep_dir: Path | None = None) -> dict:
    """One task in a fresh workspace; returns the scored outcome.

    The run happens inside a throwaway conversation (call this through
    ``run_suite``, which points the database at a temporary file), so the
    engine behaves as in the app: transcript, verification nudge, pinning.
    """
    from core import agent, memory
    from tools import bash_session

    with tempfile.TemporaryDirectory(prefix="asrar-eval-") as temp:
        workspace = Path(temp) / "workspace"
        workspace.mkdir()
        _write_files(workspace, task.get("files", {}))
        before = _snapshot(workspace)
        options = agent.TaskOptions(
            workspace=str(workspace),
            permission_mode=task.get("permission_mode") or permission_mode or "workspace-write",
            approver=_approver(allow_all),
        )
        conversation_id = memory.create_conversation(f"eval: {task['name']}")
        options.user_message_id = memory.add_message(conversation_id, "user", task["prompt"])
        outcome = {"task": task["name"], "model": model, "response": "", "tool_calls": 0, "tools": [],
                   "error": None, "incomplete": False, "notices": []}
        started = time.perf_counter()
        events = agent.run_task_stream(task["prompt"], None, force_model=model, conversation_id=conversation_id,
                                       options=options)
        try:
            async with asyncio.timeout(float(task.get("timeout", DEFAULT_TIMEOUT))):
                async for event in events:
                    if "tool_start" in event:
                        outcome["tools"].append(event["tool_start"])
                    elif event.get("notice"):  # retries after rate limits, context compaction
                        outcome["notices"].append(str(event["notice"]))
                    elif event.get("done"):
                        outcome.update({
                            "response": event.get("response") or "",
                            "incomplete": bool(event.get("incomplete")),
                            "model_used": event.get("model_used"),
                            "usage": event.get("usage") or {},
                        })
                    elif event.get("error"):
                        outcome["error"] = str(event["error"])
                        outcome["usage"] = event.get("usage") or {}
        except TimeoutError:
            outcome["error"] = f"timed out after {task.get('timeout', DEFAULT_TIMEOUT)}s"
        finally:
            await events.aclose()
            await bash_session.close_sessions(conversation_id)
        outcome["seconds"] = round(time.perf_counter() - started, 2)
        outcome["tool_calls"] = len(outcome["tools"])
        outcome["checks"] = [run_check(check, workspace, outcome, before) for check in task["checks"]]
        outcome["passed"] = (outcome["error"] is None and not outcome["incomplete"]
                             and all(check["passed"] for check in outcome["checks"]))
        if keep_dir is not None:
            shutil.copytree(workspace, keep_dir, dirs_exist_ok=True, ignore=shutil.ignore_patterns("__pycache__"))
        return outcome


async def run_suite(tasks: list[dict], model: str | None, *, repeat: int = 1, permission_mode: str | None = None,
                    allow_all: bool = False, out_dir: Path | None = None, keep: bool = False,
                    progress=None) -> dict:
    """Run every task ``repeat`` times with an isolated database and log."""
    from core import agent, memory
    from providers import transport

    results = []
    with tempfile.TemporaryDirectory(prefix="asrar-eval-db-") as data, ExitStack() as stack:
        stack.enter_context(patch.object(memory, "DB_PATH", Path(data) / "eval.db"))
        stack.enter_context(patch.object(agent, "LOG_PATH", Path(data) / "actions.log"))
        stack.enter_context(patch.dict(os.environ, {"ASRAR_CHECKPOINTS": "0"}))
        memory.init_db()
        async with transport.provider_client_pool():
            for task in tasks:
                for attempt in range(repeat):
                    keep_dir = (out_dir / "workspaces" / f"{task['name']}-{attempt + 1}") if keep and out_dir else None
                    outcome = await run_case(task, model, permission_mode=permission_mode,
                                             allow_all=allow_all, keep_dir=keep_dir)
                    outcome["attempt"] = attempt + 1
                    results.append(outcome)
                    if progress:
                        progress(outcome)
    return summarize(results, model)


def summarize(results: list[dict], model: str | None) -> dict:
    by_task: dict[str, list[dict]] = {}
    for result in results:
        by_task.setdefault(result["task"], []).append(result)
    total = lambda key: sum(int((result.get("usage") or {}).get(key, 0) or 0) for result in results)  # noqa: E731
    return {
        "model": model,
        "created_at": datetime.now().isoformat(timespec="seconds"),
        "runs": len(results),
        "passed": sum(result["passed"] for result in results),
        "pass_rate": round(sum(result["passed"] for result in results) / len(results), 3) if results else 0.0,
        "tasks": {name: {"runs": len(items), "passed": sum(item["passed"] for item in items)}
                  for name, items in by_task.items()},
        "input_tokens": total("input_tokens"),
        "output_tokens": total("output_tokens"),
        "cache_read_tokens": total("cache_read_tokens"),
        "seconds": round(sum(result.get("seconds", 0) for result in results), 2),
        "results": results,
    }


def markdown_report(report: dict) -> str:
    lines = [
        f"# Asrār eval: {report['model'] or 'router default'}",
        "",
        f"{report['created_at']} · {report['passed']}/{report['runs']} runs passed "
        f"({report['pass_rate']:.0%}) · {report['input_tokens']:,} input tokens "
        f"({report['cache_read_tokens']:,} from cache) · {report['output_tokens']:,} output tokens "
        f"· {report['seconds']:.0f}s",
        "",
        "| Task | Run | Result | Tool calls | Tokens in/out | Time | Failed checks |",
        "|---|---|---|---|---|---|---|",
    ]
    for result in report["results"]:
        usage = result.get("usage") or {}
        failed = [f"{check['type']}{' ' + check['path'] if check.get('path') else ''}: {check['detail'][:80]}"
                  for check in result.get("checks", []) if not check["passed"]]
        if result.get("error"):
            failed.insert(0, f"error: {result['error'][:120]}")
        elif result.get("incomplete"):
            failed.insert(0, "engine reported the task incomplete")
        lines.append(
            f"| {result['task']} | {result.get('attempt', 1)} | {'pass' if result['passed'] else 'FAIL'} "
            f"| {result['tool_calls']} | {usage.get('input_tokens', 0):,}/{usage.get('output_tokens', 0):,} "
            f"| {result.get('seconds', 0):.0f}s | {'; '.join(failed).replace('|', '/') or '–'} |"
        )
    noted = [result for result in report["results"] if result.get("notices")]
    if noted:
        lines += ["", "Notices:", ""]
        lines += [f"- {result['task']} #{result.get('attempt', 1)}: {notice}"
                  for result in noted for notice in result["notices"]]
    return "\n".join(lines) + "\n"


def write_report(report: dict, out_dir: Path) -> tuple[Path, Path]:
    out_dir.mkdir(parents=True, exist_ok=True)
    json_path, md_path = out_dir / "report.json", out_dir / "report.md"
    json_path.write_text(json.dumps(report, indent=2, ensure_ascii=False, default=str), encoding="utf-8")
    md_path.write_text(markdown_report(report), encoding="utf-8")
    return json_path, md_path


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="asrar eval", description="Score Asrār's agent on evaluation tasks.")
    parser.add_argument("-m", "--model", help="registered model key to evaluate (required unless --list)")
    parser.add_argument("--tasks", default=str(TASKS_DIR), help="folder of task .json files")
    parser.add_argument("--only", help="comma-separated task names")
    parser.add_argument("--repeat", type=int, default=1, help="runs per task (for flakiness / pass@k)")
    parser.add_argument("-p", "--permission-mode", default="workspace-write",
                        help="mode for tasks that do not set one (default workspace-write)")
    parser.add_argument("--allow-all", action="store_true",
                        help="approve actions the mode would ask about (default: deny them)")
    parser.add_argument("--out", help="report folder (default evals/results/<time>-<model>)")
    parser.add_argument("--keep", action="store_true", help="copy each final workspace into the report folder")
    parser.add_argument("--list", action="store_true", help="list tasks and exit")
    args = parser.parse_args(argv)

    from dotenv import load_dotenv
    load_dotenv(ROOT / ".env")

    tasks = load_tasks(Path(args.tasks), [name.strip() for name in args.only.split(",")] if args.only else None)
    if args.list:
        for task in tasks:
            print(f"{task['name']:<28} {task.get('description', '')}")
        return 0
    if not args.model:
        parser.error("--model is required (see: scripts/asrar models)")
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    out_dir = Path(args.out) if args.out else RESULTS_DIR / f"{stamp}-{re.sub(r'[^A-Za-z0-9._-]', '_', args.model)}"
    print(f"Running {len(tasks)} task(s) × {args.repeat} on {args.model} (this calls the model and may cost tokens)",
          file=sys.stderr)

    def progress(outcome: dict) -> None:
        mark = "pass" if outcome["passed"] else "FAIL"
        print(f"  {mark}  {outcome['task']} #{outcome['attempt']}  ({outcome['tool_calls']} tool calls, "
              f"{outcome.get('seconds', 0):.0f}s)" + (f"  {outcome['error']}" if outcome.get("error") else ""),
              file=sys.stderr)

    report = asyncio.run(run_suite(tasks, args.model, repeat=max(1, args.repeat),
                                   permission_mode=args.permission_mode, allow_all=args.allow_all,
                                   out_dir=out_dir, keep=args.keep, progress=progress))
    json_path, md_path = write_report(report, out_dir)
    print(f"{report['passed']}/{report['runs']} passed · report: {md_path}", file=sys.stderr)
    return 0 if report["passed"] == report["runs"] else 1


if __name__ == "__main__":
    sys.exit(main())
