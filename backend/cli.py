"""Asrār on the command line: run a task headlessly, list models, run evals.

    scripts/asrar exec "fix the failing test" --workspace ~/project
    scripts/asrar exec --json --permission-mode workspace-write "add a README"
    echo "explain main.py" | scripts/asrar exec --permission-mode read-only -
    scripts/asrar models
    scripts/asrar eval --model claude-sonnet

``exec`` streams the answer to stdout and tool activity to stderr, or every
engine event as one JSON object per line with ``--json``. Exit status: 0 when
the task finished, 2 when the engine reported it incomplete, 1 on an error.

Approvals (in the "ask" and "workspace-write" modes): ``--yes`` allows every
action the mode would ask about; otherwise you are asked on the terminal, and
actions are denied when no terminal is attached.

Nothing is saved unless ``--conversation ID`` continues a saved chat (that also
enables workspace checkpoints for the run).
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend"))

from dotenv import load_dotenv  # noqa: E402

load_dotenv(ROOT / ".env")

from core import agent, memory, permissions  # noqa: E402
from providers import transport  # noqa: E402

EXIT_OK, EXIT_ERROR, EXIT_INCOMPLETE = 0, 1, 2


def _stderr(text: str) -> None:
    print(text, file=sys.stderr, flush=True)


def _short(value, limit: int = 120) -> str:
    text = value if isinstance(value, str) else json.dumps(value, ensure_ascii=False, default=str)
    text = " ".join(text.split())
    return text if len(text) <= limit else text[:limit - 1] + "…"


def make_approver(allow_all: bool, interactive: bool):
    """Approver for actions the permission mode asks about."""
    always: set[str] = set()

    async def approve(tool: str, args: dict, summary: str) -> str:
        if allow_all or tool in always:
            return "allow"
        if not interactive:
            return "deny"
        question = (f"\n[asrar] Approval needed: {summary}\n"
                    f"        {tool} {_short(args, 300)}\n"
                    "        Allow? [y]es / [a]lways for this run / [N]o: ")
        try:
            reply = (await asyncio.to_thread(input, question)).strip().lower()
        except EOFError:
            return "deny"
        if reply in {"a", "always"}:
            always.add(tool)
            return "allow"
        return "allow" if reply in {"y", "yes"} else "deny"

    return approve


class HumanRenderer:
    """Answer text on stdout; what the agent does on stderr."""

    def __init__(self, verbose: bool = False):
        self.verbose = verbose
        self.round_text = ""
        self.printed_any = False

    def __call__(self, event: dict) -> None:
        if event.get("meta"):
            _stderr(f"[asrar] {event.get('model')} ({event.get('provider')}) · {event.get('task_type')} · "
                    f"mode {event.get('permission_mode')} · {event.get('workspace')}")
        elif "token" in event:
            sys.stdout.write(event["token"])
            sys.stdout.flush()
            self.round_text += event["token"]
            self.printed_any = True
        elif "reasoning" in event and self.verbose:
            sys.stderr.write(event["reasoning"])
            sys.stderr.flush()
        elif "tool_start" in event:
            if self.round_text and not self.round_text.endswith("\n"):
                sys.stdout.write("\n")
            self.round_text = ""
            _stderr(f"→ {event['tool_start']} {_short(event.get('args'), 140)}")
        elif "tool_result" in event:
            mark = "✓" if event.get("success", True) else "✗"
            first = (event.get("preview") or "").strip().splitlines()
            _stderr(f"  {mark} {event['tool_result']}" + (f": {_short(first[0], 140)}" if first else ""))
        elif isinstance(event.get("checkpoint"), dict):
            _stderr(f"[asrar] checkpoint {event['checkpoint'].get('id')} saved before changes "
                    "(undo with the chat's Undo button)")
        elif event.get("notice"):
            _stderr(f"[asrar] {event['notice']}")
        elif event.get("steer"):
            _stderr("[asrar] steering message delivered")
        elif event.get("done"):
            response = event.get("response") or ""
            if not self.round_text.strip():
                sys.stdout.write(response)
            elif response.startswith(self.round_text):
                sys.stdout.write(response[len(self.round_text):])
            elif response.strip() != self.round_text.strip():
                sys.stdout.write("\n\n" + response)
            sys.stdout.write("\n")
            sys.stdout.flush()
            usage = event.get("usage") or {}
            parts = [f"{usage.get('input_tokens', 0)} in / {usage.get('output_tokens', 0)} out tokens"]
            if usage.get("cache_read_tokens"):
                parts.append(f"{usage['cache_read_tokens']} cached")
            timings = event.get("timings") or {}
            if timings.get("total_ms") is not None:
                parts.append(f"{timings['total_ms'] / 1000:.1f}s")
            _stderr(f"[asrar] done with {event.get('model_used')} · " + " · ".join(parts)
                    + (" · INCOMPLETE" if event.get("incomplete") else ""))
        elif event.get("error"):
            _stderr(f"[asrar] error: {event['error']}")


def json_renderer(event: dict) -> None:
    sys.stdout.write(json.dumps(event, ensure_ascii=False, default=str) + "\n")
    sys.stdout.flush()


async def run_exec(args) -> int:
    prompt = args.prompt
    prompt_from_stdin = prompt in (None, "-")
    if prompt_from_stdin:
        prompt = sys.stdin.read()
    prompt = (prompt or "").strip()
    if not prompt:
        _stderr("[asrar] nothing to do: give a prompt (or '-' to read it from stdin)")
        return EXIT_ERROR

    workspace = None
    if args.workspace:
        path = Path(args.workspace).expanduser().resolve()
        if not path.is_dir():
            _stderr(f"[asrar] workspace does not exist: {path}")
            return EXIT_ERROR
        workspace = str(path)

    interactive = not args.yes and not prompt_from_stdin and sys.stdin.isatty()
    options = agent.TaskOptions(
        workspace=workspace, permission_mode=args.permission_mode, plan_mode=args.plan,
        approver=make_approver(args.yes, interactive),
    )

    conversation_id = history = None
    if args.conversation:
        memory.init_db()
        if memory.get_conversation(args.conversation) is None:
            _stderr(f"[asrar] unknown conversation: {args.conversation}")
            return EXIT_ERROR
        conversation_id = args.conversation
        history = memory.get_history(conversation_id)
        options.user_message_id = memory.add_message(conversation_id, "user", prompt)

    render = json_renderer if args.json else HumanRenderer(verbose=args.verbose)
    status = EXIT_ERROR
    async with transport.provider_client_pool():
        stream = agent.run_task_stream(prompt, history, force_model=args.model,
                                       conversation_id=conversation_id, options=options)
        try:
            async for event in stream:
                render(event)
                if event.get("done"):
                    status = EXIT_INCOMPLETE if event.get("incomplete") else EXIT_OK
                    if conversation_id:
                        memory.add_message(conversation_id, "assistant", event.get("response") or "",
                                           model=event.get("model_used"), task_type=event.get("task_type"),
                                           tool_calls=event.get("tool_calls") or [])
                elif event.get("error"):
                    status = EXIT_ERROR
        finally:
            from tools import bash_session
            await stream.aclose()
            await bash_session.close_sessions()  # one-shot process: no terminal outlives it
    return status


def run_models(args) -> int:
    from core.registry import load_registry
    from providers import get_provider

    models = load_registry().get("models", {})
    rows = []
    for key, model in sorted(models.items()):
        try:
            ready = get_provider(model.get("provider", ""), model=model).is_available()
        except Exception:
            ready = False
        rows.append({
            "key": key, "provider": model.get("provider"), "id": model.get("id"),
            "enabled": model.get("enabled", True), "credentials": ready,
            "reasoning_effort": model.get("reasoning_effort"),
        })
    if args.json:
        print(json.dumps(rows, indent=2))
        return EXIT_OK
    width = max([len(row["key"]) for row in rows] + [3])
    for row in rows:
        flags = ("" if row["enabled"] else " (disabled)") + ("" if row["credentials"] else " (no credentials)")
        effort = f" effort={row['reasoning_effort']}" if row["reasoning_effort"] else ""
        print(f"{row['key']:<{width}}  {row['provider']:<12} {row['id']}{effort}{flags}")
    return EXIT_OK


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="asrar", description="Run Asrār without the desktop app.")
    commands = parser.add_subparsers(dest="command", required=True)

    run = commands.add_parser("exec", help="run one task and print the result")
    run.add_argument("prompt", nargs="?", help="the task; '-' or nothing reads it from stdin")
    run.add_argument("-m", "--model", help="registered model key (default: Asrār's router decides)")
    run.add_argument("-w", "--workspace", help="project folder (default: the workspace in Settings)")
    run.add_argument("-p", "--permission-mode", choices=sorted(permissions.MODE_LABELS),
                     help="override the saved permission mode for this run")
    run.add_argument("--plan", action="store_true", help="plan mode: investigate and propose, change nothing")
    run.add_argument("-y", "--yes", action="store_true", help="allow every action the mode would ask about")
    run.add_argument("--json", action="store_true", help="print every engine event as a JSON line")
    run.add_argument("-v", "--verbose", action="store_true", help="also show the model's thinking summaries")
    run.add_argument("-c", "--conversation", help="continue (and save to) an existing chat by its id")

    listing = commands.add_parser("models", help="list registered models and whether credentials are set")
    listing.add_argument("--json", action="store_true")

    evaluate = commands.add_parser("eval", help="run the evaluation tasks (see evals/README.md)", add_help=False)
    evaluate.add_argument("rest", nargs=argparse.REMAINDER)
    return parser


def main(argv: list[str] | None = None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    if argv and argv[0] == "eval":
        sys.path.insert(0, str(ROOT))
        from evals import runner
        return runner.main(argv[1:])
    args = build_parser().parse_args(argv)
    if args.command == "exec":
        try:
            return asyncio.run(run_exec(args))
        except KeyboardInterrupt:
            _stderr("\n[asrar] stopped")
            return 130
    if args.command == "models":
        return run_models(args)
    return EXIT_ERROR


if __name__ == "__main__":
    os.environ.setdefault("PYTHONUNBUFFERED", "1")
    sys.exit(main())
