"""
Route: /chat
POST /chat        — full response (uses agent loop, returns when done)
POST /chat/stream — SSE streaming via shared run_task_stream (no duplicated loop)
POST /chat/steer  — add a message to a running API-runtime task
POST /chat/approve — human-gated destructive command approval
"""

from fastapi import APIRouter, HTTPException, Header
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field
from typing import Literal
import json
from contextlib import aclosing
import traceback
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).parent.parent.parent))

from core.agent import run_task, run_task_stream, TaskOptions
from core import memory, steering
from tools import shell

router = APIRouter()


class ChatRequest(BaseModel):
    message: str = Field(min_length=1, max_length=100000)
    conversation_id: str | None = None
    history: list[dict] = []
    force_model: str | None = None
    runtime: Literal["api", "codex", "claude", "kimi", "muse"] = "api"
    codex_model: str | None = None
    reasoning_effort: str | None = None
    claude_model: str | None = None
    claude_effort: str | None = None
    kimi_model: str | None = None
    muse_model: str | None = None
    muse_effort: str | None = None
    context_files: list[str] = Field(default_factory=list, max_length=8)
    # API runtime only: plan without changing anything, or use a different
    # permission mode for this message than the saved preference.
    plan_mode: bool = False
    permission_mode: Literal["read-only", "ask", "workspace-write", "full-access"] | None = None
    # Continue an unfinished task: the user row is tagged so the UI shows a
    # divider instead of a typed message. Set by the /resume endpoint only.
    resume: bool = False
    # Spoken turn (voice mode): short, speakable replies. API runtime only.
    voice: bool = False


def check_conversation(conversation_id, runtime):
    from core.codex_chat import session_for
    if conversation_id and not memory.get_conversation(conversation_id):
        raise HTTPException(404, "Conversation not found")
    session = session_for(conversation_id) if conversation_id else None
    if session and session["runtime"] != runtime:
        raise HTTPException(409, "This chat uses another connection. Start a new chat to switch connections.")


class ChatResponse(BaseModel):
    response: str
    model_used: str | None
    task_type: str
    routing_reason: str
    tool_calls: list[dict]
    conversation_id: str
    incomplete: bool = False
    usage: dict | None = None


@router.post("", response_model=ChatResponse)
async def chat(req: ChatRequest):
    """Non-streaming chat — shared agent loop."""
    check_conversation(req.conversation_id, req.runtime)
    if req.runtime != "api":
        raise HTTPException(400, "Use /chat/stream for subscription tasks and interactive approvals")
    conversation_id = req.conversation_id or memory.create_conversation(
        title=memory.auto_title(req.message)
    )
    history = memory.get_history(conversation_id)
    user_message_id = memory.add_message(conversation_id, "user", req.message)

    result = await run_task(
        user_input=req.message,
        history=history,
        force_model=req.force_model,
        conversation_id=conversation_id,
        options=TaskOptions(user_message_id=user_message_id, plan_mode=req.plan_mode,
                            permission_mode=req.permission_mode),
    )

    memory.add_message(
        conversation_id,
        "assistant",
        result["response"],
        model=result["model_used"],
        task_type=result["task_type"],
        tool_calls=result["tool_calls"],
    )

    return ChatResponse(**result, conversation_id=conversation_id)


class ApprovalRequest(BaseModel):
    conversation_id: str
    action_id: str
    approved: bool


class ApprovalResponse(BaseModel):
    status: str
    output: str | None = None


@router.post("/approve", response_model=ApprovalResponse)
async def approve_action(req: ApprovalRequest):
    """Resolve a pending destructive-command approval."""
    pending = memory.get_pending_action(req.action_id)
    if not pending or pending["conversation_id"] != req.conversation_id:
        return ApprovalResponse(status="not_found")

    if pending["status"] != "pending":
        return ApprovalResponse(status="already_resolved")

    if not req.approved:
        memory.resolve_pending_action(req.action_id, "denied")
        command = pending["args"].get("command", "")
        note = f"❌ Command was not approved:\n```bash\n{command}\n```"
        memory.add_message(req.conversation_id, "assistant", note)
        return ApprovalResponse(status="denied", output=note)

    resolved = memory.resolve_pending_action(req.action_id, "approved")
    if not resolved:
        return ApprovalResponse(status="already_resolved")

    tool = pending.get("tool") or "run_command"
    args = dict(pending.get("args") or {})
    args["confirmed"] = True

    if tool == "run_command":
        command = args.get("command", "")
        timeout = args.get("timeout", 30)
        result = await shell.run(command, timeout=timeout, override=True)
        output = result.stdout or result.stderr or "(no output)"
        status_line = "✅" if result.success else f"❌ exit {result.returncode}"
        note = f"✅ Approved and ran:\n```bash\n{command}\n```\n{status_line}\n{output}"
    else:
        # Re-dispatch gated tools (pip_install, npm_install, git_commit, kill_process, …)
        from core.agent import _call_tool
        from core.hooks import approved_action
        with approved_action(tool, args):
            output = await _call_tool(tool, args, conversation_id=req.conversation_id)
        note = f"✅ Approved `{tool}`:\n{output}"

    memory.add_message(req.conversation_id, "assistant", note)
    return ApprovalResponse(status="approved", output=note)


def _log_failure(req, conversation_id: str, error: str, trace: str | None = None) -> None:
    """Failed turns go to the action log too, so they can be diagnosed later."""
    try:
        from core.agent import _log
        entry = {"turn_failed": True, "conversation_id": conversation_id, "model": req.force_model,
                 "task": req.message[:200], "error": error[:1000]}
        if trace:
            entry["trace"] = trace
        _log(entry)
    except Exception:
        pass


async def turn_events(req: ChatRequest, conversation_id: str, workspace_path: str | None = None):
    """One chat turn as events, for any runtime. Shared by the chat stream and
    by routines, which run the same turn with nobody watching."""
    from core import workspace as workspace_ctx
    from core.preferences import load_preferences
    # Each chat works in its own folder: the one set for it (or for the routine),
    # else the default workspace, which the chat then keeps.
    folder = str(Path(workspace_path or memory.get_chat_folder(conversation_id)
                      or load_preferences().workspace).expanduser().resolve())
    memory.set_chat_folder(conversation_id, folder)
    workspace_path = folder
    yield {"conversation_id": conversation_id, "workspace": folder}
    with workspace_ctx.scope(workspace_path):
        if req.runtime != "api":
            if req.runtime == "muse":
                from core.muse_chat import stream_chat as muse_stream
                runtime_stream = muse_stream(req.message, conversation_id, req.muse_model, req.muse_effort, req.context_files)
            elif req.runtime == "kimi":
                from core.kimi_chat import stream_chat as kimi_stream
                runtime_stream = kimi_stream(req.message, conversation_id, req.kimi_model, req.context_files)
            elif req.runtime == "claude":
                from core.claude_chat import stream_chat as claude_stream
                runtime_stream = claude_stream(req.message, conversation_id, req.claude_model, req.claude_effort, req.context_files)
            else:
                from core.codex_chat import stream_chat as codex_stream
                runtime_stream = codex_stream(req.message, conversation_id, req.codex_model, req.reasoning_effort, req.context_files)
            async with aclosing(runtime_stream) as runtime_events:
                async for event in runtime_events:
                    yield event
            return

        history = memory.get_history(conversation_id)
        user_message_id = (
            memory.add_message(conversation_id, "user", req.message, task_type=memory.RESUME_TASK_TYPE)
            if req.resume else memory.add_message(conversation_id, "user", req.message)
        )

        final_text = ""
        final_tool_calls: list = []
        model_used = None
        task_type = None

        try:
            async with aclosing(run_task_stream(
                user_input=req.message,
                history=history,
                force_model=req.force_model,
                conversation_id=conversation_id,
                options=TaskOptions(user_message_id=user_message_id if isinstance(user_message_id, int) else None,
                                    plan_mode=req.plan_mode, permission_mode=req.permission_mode,
                                    workspace=workspace_path, voice=req.voice),
            )) as task_events:
                async for event in task_events:
                    if event.get("unsent_steering"):
                        memory.remove_steer_messages(conversation_id, event["unsent_steering"])

                    if "error" in event:
                        _log_failure(req, conversation_id, str(event.get("error")))
                        yield event
                        return

                    if event.get("token"):
                        final_text += event["token"]

                    if event.get("done"):
                        final_tool_calls = event.get("tool_calls") or []
                        if event.get("response") is not None:
                            final_text = event["response"] or final_text
                        model_used = event.get("model_used") or model_used
                        task_type = event.get("task_type") or task_type
                        # Commit before announcing completion so the client can
                        # immediately refresh the conversation without a race.
                        memory.add_message(
                            conversation_id, "assistant", final_text,
                            model=model_used, task_type=task_type, tool_calls=final_tool_calls,
                        )

                    if event.get("meta"):
                        model_used = event.get("model") or model_used
                        task_type = event.get("task_type") or task_type

                    yield event

        except Exception as e:
            _log_failure(req, conversation_id, f"{type(e).__name__}: {e}", traceback.format_exc()[-1500:])
            yield {"error": str(e), "trace": traceback.format_exc()[:500]}
            return


@router.post("/stream")
async def chat_stream(req: ChatRequest, x_asrar_client: str | None = Header(default=None)):
    """SSE streaming — thin wrapper around shared run_task_stream."""
    check_conversation(req.conversation_id, req.runtime)
    if req.runtime != "api" and x_asrar_client != "desktop-v1":
        raise HTTPException(403, "Use the Asrār desktop client")

    async def generator():
        conversation_id = req.conversation_id or memory.create_conversation(
            title=memory.auto_title(req.message)
        )
        async with aclosing(turn_events(req, conversation_id)) as events:
            async for event in events:
                yield f"data: {json.dumps(event)}\n\n"

    return StreamingResponse(generator(), media_type="text/event-stream", headers={
        "Cache-Control": "no-cache", "X-Accel-Buffering": "no",
    })


RESUME_NUDGE = (
    "Continue the task from where you left off. Everything above — your earlier "
    "steps and their tool results — is already done, so do not repeat any of it; "
    "pick up from the last result and carry the task through to completion."
)


@router.post("/{conversation_id}/resume")
async def resume_chat(conversation_id: str, x_asrar_client: str | None = Header(default=None)):
    """Continue an unfinished task. The partial work was checkpointed as it ran,
    so this re-enters the agent with that history and a continue instruction —
    no tool is repeated. Only the API runtime tracks resumable turns."""
    if not memory.get_conversation(conversation_id):
        raise HTTPException(404, "Conversation not found")
    resumable = memory.get_resumable(conversation_id)
    if not resumable:
        raise HTTPException(409, "This task has nothing to resume.")

    # Continue on the model the interrupted turn was using, not whatever routing
    # would pick now. (None when every model failed up front — then routing picks.)
    req = ChatRequest(message=RESUME_NUDGE, conversation_id=conversation_id, runtime="api",
                      resume=True, force_model=resumable.get("model_key"))

    async def generator():
        async with aclosing(turn_events(req, conversation_id)) as events:
            async for event in events:
                yield f"data: {json.dumps(event)}\n\n"

    return StreamingResponse(generator(), media_type="text/event-stream", headers={
        "Cache-Control": "no-cache", "X-Accel-Buffering": "no",
    })


class SteerRequest(BaseModel):
    conversation_id: str
    message: str = Field(min_length=1, max_length=20000)


@router.post("/steer")
async def steer(req: SteerRequest):
    """Queue a message for a running API-runtime task (injected at the next step)."""
    if not memory.get_conversation(req.conversation_id):
        raise HTTPException(404, "Conversation not found")
    if not steering.push(req.conversation_id, req.message):
        raise HTTPException(409, "No task is running in this chat; send the message normally.")
    memory.add_message(req.conversation_id, "user", req.message, task_type=memory.STEER_TASK_TYPE)
    return {"queued": True}
