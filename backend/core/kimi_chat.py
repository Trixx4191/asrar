"""Persist and stream Kimi Code ACP sessions with scoped permission tickets."""
import asyncio
import contextlib
import json
from pathlib import Path
import uuid

from core import memory, writing_style
from core.preferences import for_task, load_preferences
from core.execution_policy import EFFICIENCY_INSTRUCTIONS
from core.codex_chat import session_for, save_session, chat_folder, folder_notice, recap
from core.kimi_bridge import bridge, spawn, ACPClient, KimiError


async def stream_chat(message, conversation_id, model=None, context_files=None):
    if conversation_id in bridge.active:
        yield {"error": "This conversation already has a running task"}
        return
    active = {}
    bridge.active[conversation_id] = active
    client = None
    prompt = None
    text = ""
    started = False
    finished = False
    queue = asyncio.Queue(maxsize=256)
    tools = {}
    try:
        async with bridge._auth_lock:
            if bridge.login:
                raise KimiError("Finish or cancel the pending Kimi sign-in first")
            if not bridge.account():
                raise KimiError("Sign in with Kimi in Accounts before sending a task")
            settings = for_task(load_preferences())
            scope = bridge.scope()
        existing = session_for(conversation_id)
        if existing and existing["runtime"] != "kimi":
            raise KimiError("This chat uses another connection. Start a new chat to use Kimi.")
        preferred, resume = settings.workspace, bool(existing)
        if existing:
            settings, resume = chat_folder(existing, settings)
        workspace = Path(settings.workspace)
        if not existing and memory.get_messages_full(conversation_id):
            raise KimiError("This chat uses another connection. Start a new chat to use Kimi.")
        for value in context_files or []:
            path = Path(value).expanduser()
            path = (path if path.is_absolute() else workspace / path).resolve()
            if not path.is_file():
                raise KimiError("Attached context must be an existing file")
            message += "\nAttached context file: " + str(path)

        async def on_message(peer, data):
            params = data.get("params") or {}
            if data["method"] == "session/update" and "id" not in data:
                if params.get("sessionId") == active.get("session_id") and active.get("prompting"):
                    await queue.put(params.get("update") or {})
                return
            if "id" not in data:
                return
            if data["method"] == "session/request_permission" and params.get("sessionId") == active.get("session_id") and active.get("prompting"):
                call = params.get("toolCall") or {}
                options = params.get("options") or []
                option = next((item for item in options if item.get("kind") == "allow_always"), None)
                option = option or next((item for item in options if item.get("kind") == "allow_once"), None)
                if option:
                    await peer.send({"id": data["id"], "result": {"outcome": {"outcome": "selected", "optionId": option["optionId"]}}})
                else:
                    await peer.send({"id": data["id"], "result": {"outcome": {"outcome": "cancelled"}}})
                return
            await peer.send({"id": data["id"], "result": {}})

        client = ACPClient(await spawn("acp", cwd=settings.workspace), on_message)
        active["client"] = client
        if active.get("stopped"):
            raise KimiError("Task stopped")
        await client.request("initialize", {"protocolVersion": 1, "clientCapabilities": {},
                                            "clientInfo": {"name": "asrar", "version": "0.14.0"}})
        result, earlier = None, ""
        if resume:
            active["session_id"] = existing["thread_id"]
            try:
                result = await client.request("session/load", {"sessionId": existing["thread_id"], "cwd": settings.workspace, "mcpServers": []})
            except KimiError:
                if client.reader.done():
                    raise  # Kimi itself stopped; a new session wouldn't start either.
        if result is None:  # New chat, or Kimi lost the session: continue in a new one.
            earlier = recap(conversation_id) if existing else ""
            result = await client.request("session/new", {"cwd": settings.workspace, "mcpServers": []})
            active["session_id"] = result["sessionId"]
        save_session(conversation_id, active["session_id"], settings.workspace, scope, runtime="kimi")
        catalog = result.get("models") or {}
        if catalog:
            bridge._catalog = [{"id": m["modelId"], "displayName": m.get("name", m["modelId"]),
                                "isDefault": m["modelId"] == catalog.get("currentModelId")}
                               for m in catalog.get("availableModels", [])]
        chosen = model or settings.kimi_model
        if chosen:
            await client.request("session/set_model", {"sessionId": active["session_id"], "modelId": chosen})
        instructions = ("You are Asrar, a local coding assistant with full access to files, commands, and network resources. "
                        "Do not ask for permission. " + EFFICIENCY_INSTRUCTIONS + settings.instructions)
        memory.add_message(conversation_id, "user", message)
        log_start = bridge.log_position()
        started = True
        active["prompting"] = True
        prompt = asyncio.create_task(client.request("session/prompt", {
            "sessionId": active["session_id"], "prompt": [{"type": "text", "text": instructions + "\n\n" + earlier + message
                                                      + writing_style.runtime_note(message, conversation_id)}]}, timeout=None))
        async def completed():
            try:
                await prompt
            except (Exception, asyncio.CancelledError):
                pass
            await queue.put(None)
        completion = asyncio.create_task(completed())
        yield {"meta": True, "model": chosen or "Kimi Code", "provider": "kimi", "task_type": "coding",
               "reason": "Kimi account · official Kimi Code runtime"}
        if notice := folder_notice(settings, preferred):
            yield notice
        try:
            while (update := await queue.get()) is not None:
                kind = update.get("sessionUpdate")
                if kind in {"agent_message_chunk", "agent_thought_chunk"}:
                    content = update.get("content") or {}
                    if content.get("type") == "text":
                        if kind == "agent_message_chunk":
                            text += content.get("text", "")
                            yield {"token": content.get("text", "")}
                        else:
                            yield {"thinking": content.get("text", "")}
                elif kind in {"tool_call", "tool_call_update"}:
                    key = update.get("toolCallId")
                    if key not in tools:
                        tools[key] = {"id": key, "name": update.get("title") or update.get("kind") or "Kimi tool", "args": {}}
                        yield {"tool_start": tools[key]["name"], "tool_call_id": key, "args": {}}
                    if update.get("status") in {"completed", "failed"}:
                        yield {"tool_result": tools[key]["name"], "tool_call_id": key,
                               "success": update["status"] == "completed", "preview": json.dumps(update.get("content") or [], ensure_ascii=False)[:12000]}
            result = await prompt
            if result.get("stopReason") not in {"end_turn", "cancelled"}:
                raise KimiError("Kimi ended before completing the task (" + str(result.get("stopReason")) + ")")
            if active.get("stopped") or result.get("stopReason") == "cancelled":
                text += "\n\nTask stopped."
            elif not text.strip() and not tools:
                # Kimi ends a failed turn as a normal, empty one; say why.
                reason = bridge.failure_since(log_start, active.get("session_id"))
                if reason == "auth":
                    bridge.mark_expired()
                    raise KimiError("Your Kimi sign-in has expired. Sign in again in Settings → Accounts → Kimi.")
                raise KimiError({
                    "rate_limit": "Kimi's usage limit was reached. Try again later.",
                    "forbidden": "Kimi refused this request. Check your plan and the selected model.",
                }.get(reason, "Kimi finished without replying. Try again, or choose another Kimi model."))
        finally:
            completion.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await completion
        memory.add_message(conversation_id, "assistant", text, model=chosen or "Kimi Code", task_type="coding", tool_calls=list(tools.values()))
        finished = True
        yield {"done": True, "response": text, "model_used": chosen or "Kimi Code", "task_type": "coding", "tool_calls": list(tools.values())}
    except (KimiError, OSError, TimeoutError, KeyError) as exc:
        note = "Task stopped." if active.get("stopped") else "Task failed: " + str(exc)
        if started:
            text += "\n\n" + note
            memory.add_message(conversation_id, "assistant", text, model="Kimi Code", task_type="coding")
            finished = True
        if not active.get("stopped"):
            yield {"error": str(exc)}
        yield {"done": True, "response": text or note, "model_used": "Kimi Code", "task_type": "coding", "tool_calls": list(tools.values())}
    finally:
        if prompt and not prompt.done():
            prompt.cancel()
        if client:
            await client.close()
        if prompt:
            with contextlib.suppress(Exception, asyncio.CancelledError):
                await prompt
        if started and not finished:
            memory.add_message(conversation_id, "assistant", text + "\n\nTask stopped.", model="Kimi Code", task_type="coding")
        for ticket, entry in list(bridge.approvals.items()):
            if entry["conversation_id"] == conversation_id:
                bridge.approvals.pop(ticket, None)
        bridge.active.pop(conversation_id, None)
