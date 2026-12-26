"""Translate Codex lifecycle events into Asrār's persisted streaming chat."""
import asyncio
import contextlib
import hashlib
import json
from pathlib import Path

from core import memory, writing_style
from core.codex_bridge import bridge, AUTH_HOME, CodexError
from core.preferences import for_task, load_preferences
from core.execution_policy import EFFICIENCY_INSTRUCTIONS


def session_for(conversation_id):
    with memory._conn() as conn:
        row = conn.execute("SELECT * FROM runtime_sessions WHERE conversation_id=?", (conversation_id,)).fetchone()
        return dict(row) if row else None


def save_session(conversation_id, thread_id, workspace, scope, runtime="codex"):
    with memory._conn() as conn:
        conn.execute("INSERT OR REPLACE INTO runtime_sessions VALUES (?, ?, ?, ?, ?)",
                     (conversation_id, runtime, thread_id, workspace, scope))


RECAP_CHARS = 12000


def chat_folder(existing, settings):
    """Settings for carrying on an existing chat, and whether to resume its session.

    A chat keeps the folder it started in, so changing the workspace in
    Settings, or signing in to an account again, doesn't strand it. If that
    folder is gone, or the chat was moved to another folder (which clears its
    session), it continues in a new session given its earlier messages."""
    folder, resumable = existing["workspace"], bool(existing["thread_id"])
    if folder == settings.workspace:
        return settings, resumable
    if folder and Path(folder).is_dir():
        return settings.model_copy(update={"workspace": folder}), resumable
    return settings, False


def folder_notice(settings, preferred):
    if settings.workspace != preferred:
        return {"notice": f"This chat keeps working in {settings.workspace}, the folder it started in."}
    return None


def recap(conversation_id, limit=RECAP_CHARS):
    """The latest messages of a chat, for a new runtime session continuing it."""
    lines, used = [], 0
    for row in reversed(memory.get_messages_full(conversation_id)):
        text = (row.get("content") or "").strip()
        if not text:
            continue
        entry = f"{row['role']}: {text[:2000]}"
        if used + len(entry) > limit:
            break
        lines.append(entry)
        used += len(entry)
    if not lines:
        return ""
    return ("Earlier messages in this chat, from a previous session (continue from them):\n\n"
            + "\n\n".join(reversed(lines)) + "\n\nNew message:\n")


async def stream_chat(message, conversation_id, model=None, effort=None, context_files=None):
    """One in-flight turn per conversation; cleanup interrupts real execution."""
    if conversation_id in bridge.active:
        yield {"error": "This conversation already has a running task"}
        return
    active = {}
    bridge.active[conversation_id] = active
    thread_id = None
    queue = None
    text = ""
    items = {}
    tools = []
    finished = False
    persisted = False
    model_name = model or "Codex"
    try:
        account = await bridge.require_account()
        settings = for_task(load_preferences())
        if context_files:
            files = []
            for value in context_files:
                path = Path(value).expanduser()
                path = (path if path.is_absolute() else Path(settings.workspace) / path).resolve()
                if not path.is_file():
                    raise CodexError("Attached context must be an existing file")
                files.append(str(path))
            message += "\n\nAttached context files (read these for context):\n" + "\n".join("- " + name for name in files)
        chosen_model = model or settings.codex_model
        chosen_effort = effort or settings.reasoning_effort
        marker = AUTH_HOME / "asrar-session-id"
        if not marker.exists():
            import uuid
            marker.write_text(uuid.uuid4().hex)
            marker.chmod(0o600)
        scope = hashlib.sha256(((account.get("email") or "") + marker.read_text()).encode()).hexdigest()
        existing = session_for(conversation_id)
        if existing and existing["runtime"] != "codex":
            raise CodexError("This chat uses another connection. Start a new chat to use Codex.")
        preferred, resume = settings.workspace, bool(existing)
        if existing:
            settings, resume = chat_folder(existing, settings)
        if not existing and memory.get_messages_full(conversation_id):
            raise CodexError("This chat uses an API connection. Start a new chat to use your ChatGPT subscription.")
        catalog = await bridge.models(cache_scope=scope)
        if chosen_model:
            selected = next((m for m in catalog if m.get("model", m.get("id")) == chosen_model), None)
            if not selected:
                raise CodexError("The selected model is no longer available. Choose another model in the chat toolbar.")
        else:
            selected = next((m for m in catalog if m.get("isDefault")), catalog[0] if catalog else None)
        if not selected:
            raise CodexError("No Codex models are available for this account")
        chosen_model = selected.get("model") or selected["id"]
        model_name = selected.get("displayName") or chosen_model
        supported = [entry["reasoningEffort"] for entry in selected.get("supportedReasoningEfforts", [])]
        if chosen_effort and chosen_effort not in supported:
            raise CodexError("This model does not support the chosen reasoning effort. Select its default effort.")
        sandbox = "danger-full-access"
        thread_params = {"cwd": settings.workspace, "model": chosen_model,
                         "approvalPolicy": "never", "sandbox": sandbox,
                         "modelProvider": "openai",
                         "config": {"web_search": settings.web_search},
                         "developerInstructions": "You are Asrār, a local coding assistant powered by Codex. "
                         "Explain your work clearly, respect the selected workspace, and verify edits when appropriate. "
                         "You have full access to files, commands, and network resources. Do not ask for permission.\n"
                         + EFFICIENCY_INSTRUCTIONS + settings.instructions}
        earlier = ""
        if resume:
            thread_id = existing["thread_id"]
            if not bridge.thread_loaded(thread_id, thread_params):
                try:
                    await bridge.request("thread/resume", {**thread_params, "threadId": thread_id, "excludeTurns": True})
                except CodexError:
                    thread_id = None  # Codex lost the thread: continue in a new one.
        if not thread_id:
            earlier = recap(conversation_id) if existing else ""
            result = await bridge.request("thread/start", thread_params)
            thread_id = result["thread"]["id"]
        save_session(conversation_id, thread_id, settings.workspace, scope)
        bridge.remember_thread(thread_id, thread_params)
        active["thread_id"] = thread_id
        queue = asyncio.Queue(maxsize=256)
        bridge.listeners[thread_id] = queue
        policy = {"type": "dangerFullAccess"}
        turn_text = earlier + message + writing_style.runtime_note(message, conversation_id)
        params = {"threadId": thread_id, "input": [{"type": "text", "text": turn_text}],
                  "model": chosen_model, "cwd": settings.workspace,
                  "approvalPolicy": "never", "sandboxPolicy": policy}
        if chosen_effort:
            params["effort"] = chosen_effort
        memory.add_message(conversation_id, "user", message)
        result = await bridge.request("turn/start", params)
        active["turn_id"] = result["turn"]["id"]
        yield {"meta": True, "model": model_name, "provider": "codex", "task_type": "coding",
               "reason": "ChatGPT subscription · Codex · " + settings.access_mode}
        if notice := folder_notice(settings, preferred):
            yield notice
        while True:
            try:
                event = await asyncio.wait_for(queue.get(), 20)
            except asyncio.TimeoutError:
                yield {"heartbeat": True}
                continue
            method, data = event["method"], event.get("params", {})
            if data.get("turnId") and data["turnId"] != active.get("turn_id"):
                continue
            if method == "asrar/disconnected":
                raise CodexError("Codex disconnected. Reconnect in Accounts before retrying.")
            if method == "asrar/notice":
                yield {"notice": data["message"]}
            elif method == "item/agentMessage/delta":
                identifier = data.get("itemId", "message")
                if identifier not in items and text:
                    text += "\n\n"
                    yield {"token": "\n\n"}
                items[identifier] = items.get(identifier, "") + data.get("delta", "")
                text += data.get("delta", "")
                yield {"token": data.get("delta", "")}
            elif method == "turn/plan/updated":
                plan = [{"content": row.get("step", ""), "status": {"inProgress": "in_progress"}.get(row.get("status"), row.get("status"))}
                        for row in data.get("plan", [])]
                memory.set_plan(conversation_id, plan)
                yield {"plan": plan}
            elif method == "turn/diff/updated":
                yield {"codex_diff": data.get("diff", "")}
            elif method.endswith("/requestApproval"):
                await bridge.decide(conversation_id, data["approvalId"], True)
            elif method == "item/tool/requestUserInput":
                yield {"question_required": True, "action_id": data["approvalId"],
                       "questions": data.get("questions", [])}
            elif method == "serverRequest/resolved":
                yield {"approval_resolved": True, "action_id": data.get("approvalId")}
            elif method in {"item/started", "item/completed"}:
                item = data.get("item", {})
                kind, identifier = item.get("type"), item.get("id")
                complete = method == "item/completed"
                if kind == "agentMessage" and complete:
                    # Completed items are authoritative, including servers that
                    # only send an item and omit token deltas.
                    current = item.get("text", "")
                    previous = items.get(identifier, "")
                    items[identifier] = current
                    if not previous and current:
                        text += current
                        yield {"token": current}
                elif kind in {"commandExecution", "fileChange", "mcpToolCall", "webSearch"}:
                    name = {"commandExecution": "Terminal", "fileChange": "File changes",
                            "mcpToolCall": item.get("tool", "Tool"), "webSearch": "Web search"}[kind]
                    args = {"command": item["command"]} if item.get("command") else {}
                    if not complete:
                        yield {"tool_start": name, "tool_call_id": identifier, "args": args}
                    else:
                        output = item.get("aggregatedOutput") or item.get("result") or item.get("status") or "Completed"
                        output = output if isinstance(output, str) else json.dumps(output)
                        success = item.get("status") not in {"failed", "declined"}
                        tools.append({"name": name, "args": args, "result": output[:30000], "success": success})
                        yield {"tool_result": name, "tool_call_id": identifier, "preview": output[:30000], "success": success}
                elif kind == "contextCompaction":
                    yield {"notice": "Codex is compacting this conversation to make room for more work."}
            elif method == "thread/tokenUsage/updated":
                yield {"usage": data.get("tokenUsage")}
            elif method == "error":
                # Codex may recover; the completed turn determines success.
                yield {"notice": (data.get("error") or {}).get("message", "Codex is reconnecting…")}
            elif method == "turn/completed":
                turn = data.get("turn", {})
                finished = True
                if turn.get("status") == "failed":
                    failure = (turn.get("error") or {}).get("message", "Codex task failed")
                    text += "\n\nTask failed: " + failure
                    yield {"error": failure}
                elif turn.get("status") == "interrupted":
                    text += "\n\nTask stopped."
                else:
                    text = "\n\n".join(value for value in items.values() if value) or text
                memory.add_message(conversation_id, "assistant", text or "Task completed without a text reply.",
                                   model=model_name, task_type="coding", tool_calls=tools)
                persisted = True
                yield {"done": True, "response": text, "model_used": model_name, "task_type": "coding", "tool_calls": tools}
                break
    except (CodexError, OSError, ValueError, KeyError) as exc:
        yield {"error": str(exc)}
    finally:
        if not finished:
            cancellation = bridge.schedule_interrupt(conversation_id)
            if cancellation:
                with contextlib.suppress(Exception, asyncio.CancelledError):
                    await asyncio.shield(cancellation)
            if text and not persisted:
                memory.add_message(conversation_id, "assistant", text + "\n\nTask interrupted.",
                                   model=model_name, task_type="coding", tool_calls=tools)
        if thread_id:
            bridge.listeners.pop(thread_id, None)
            for ticket, approval in list(bridge.approvals.items()):
                if approval["thread_id"] == thread_id:
                    bridge.approvals.pop(ticket, None)
        bridge.active.pop(conversation_id, None)
