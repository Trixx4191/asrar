"""
Route: /conversations
CRUD for persisted chat conversations (SQLite-backed, see core/memory.py).

GET    /conversations          — list all saved chats (id, title, timestamps, message_count)
POST   /conversations          — create a new empty conversation, optional {title}
GET    /conversations/folders  — recent chat folders and the default workspace
GET    /conversations/{id}     — full message history for one conversation
PUT    /conversations/{id}/workspace — move a chat to another folder, body {workspace}
PATCH  /conversations/{id}     — rename a conversation, body {title}
DELETE /conversations/{id}     — delete a conversation and its messages
GET    /conversations/{id}/checkpoints — workspace snapshots taken before agent edits
POST   /conversations/{id}/checkpoints/{checkpoint_id}/restore — put files back
POST   /conversations/{id}/undo — restore the latest checkpoint not yet restored
"""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent.parent.parent))

import asyncio

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel

from core import checkpoints, memory, permissions

router = APIRouter()


class CreateConversationRequest(BaseModel):
    title: str | None = None


class RenameConversationRequest(BaseModel):
    title: str


class FolderRequest(BaseModel):
    workspace: str


@router.get("")
async def list_conversations():
    return {"conversations": memory.list_conversations()}


@router.post("")
async def create_conversation(req: CreateConversationRequest):
    conv_id = memory.create_conversation(title=req.title)
    conv = memory.get_conversation(conv_id)
    return {"conversation": conv}


@router.get("/folders")
async def recent_folders():
    from core.preferences import load_preferences
    return {"default": load_preferences().workspace, "folders": memory.recent_folders()}


def _running(conversation_id: str) -> bool:
    """Whether a task is working in this chat, on any connection."""
    from core import steering
    from core.claude_bridge import bridge as claude
    from core.codex_bridge import bridge as codex
    from core.kimi_bridge import bridge as kimi
    from core.muse_bridge import bridge as muse
    return steering.running(conversation_id) or any(conversation_id in runtime.active for runtime in (claude, codex, kimi, muse))


@router.put("/{conversation_id}/workspace")
async def set_workspace(conversation_id: str, req: FolderRequest):
    """Move a chat to another folder. A Claude, Codex, Kimi or Muse chat starts
    a new session there on its next message, given the chat's earlier messages."""
    from core.codex_chat import session_for, save_session
    if not memory.get_conversation(conversation_id):
        raise HTTPException(status_code=404, detail="Conversation not found")
    folder = Path(req.workspace.strip()).expanduser()
    if not req.workspace.strip() or not folder.is_dir():
        raise HTTPException(status_code=400, detail="Choose an existing folder")
    folder = str(folder.resolve())
    if _running(conversation_id):
        raise HTTPException(status_code=409, detail="Wait for this chat's task to finish before changing its folder")
    memory.set_chat_folder(conversation_id, folder)
    session = session_for(conversation_id)
    if session and session["workspace"] != folder:
        save_session(conversation_id, None, folder, session["account_scope"], runtime=session["runtime"])
    return {"workspace": folder}


@router.get("/{conversation_id}")
async def get_conversation(conversation_id: str):
    conv = memory.get_conversation(conversation_id)
    if not conv:
        raise HTTPException(status_code=404, detail="Conversation not found")
    conv["messages"] = memory.get_messages_full(conversation_id)
    conv["plan"] = memory.get_plan(conversation_id)
    # Whether the last turn stopped unfinished, so the UI can auto-continue a soft
    # stop or offer a Continue button after a crash or failure.
    conv["resumable"] = memory.get_resumable(conversation_id)
    from core.codex_chat import session_for
    session = session_for(conversation_id)
    conv["runtime"] = session["runtime"] if session else "api"
    conv["workspace"] = memory.get_chat_folder(conversation_id)
    return {"conversation": conv}


@router.get("/{conversation_id}/plan")
async def get_plan(conversation_id: str):
    conv = memory.get_conversation(conversation_id)
    if not conv:
        raise HTTPException(status_code=404, detail="Conversation not found")
    return {"plan": memory.get_plan(conversation_id)}


@router.patch("/{conversation_id}")
async def rename_conversation(conversation_id: str, req: RenameConversationRequest):
    ok = memory.rename_conversation(conversation_id, req.title)
    if not ok:
        raise HTTPException(status_code=404, detail="Conversation not found")
    return {"success": True}


@router.get("/{conversation_id}/log")
async def get_execution_log(conversation_id: str):
    conv = memory.get_conversation(conversation_id)
    if not conv:
        raise HTTPException(status_code=404, detail="Conversation not found")
    return {"log": memory.get_log(conversation_id)}


@router.delete("/{conversation_id}")
async def delete_conversation(conversation_id: str):
    ok = memory.delete_conversation(conversation_id)
    if not ok:
        raise HTTPException(status_code=404, detail="Conversation not found")
    permissions.clear_grants(conversation_id)
    try:
        from tools import bash_session
        await bash_session.close_sessions(conversation_id)
        from tools import browser as browser_tool, dev_server
        await dev_server.stop_all(conversation_id)
        await browser_tool.manager.close(conversation_id)
    except Exception:
        pass
    return {"success": True}


def _require_conversation(conversation_id: str) -> None:
    if memory.get_conversation(conversation_id) is None:
        raise HTTPException(status_code=404, detail="Conversation not found")


@router.get("/{conversation_id}/checkpoints")
async def list_checkpoints(conversation_id: str):
    _require_conversation(conversation_id)
    return {"checkpoints": list(reversed(memory.list_checkpoints(conversation_id)))}


@router.get("/{conversation_id}/checkpoints/{checkpoint_id}")
async def checkpoint_changes(conversation_id: str, checkpoint_id: int):
    checkpoint = memory.get_checkpoint(checkpoint_id)
    if checkpoint is None or checkpoint["conversation_id"] != conversation_id:
        raise HTTPException(status_code=404, detail="Checkpoint not found")
    try:
        changed = await asyncio.to_thread(checkpoints.changed_files, checkpoint)
    except Exception as exc:
        raise HTTPException(status_code=409, detail=f"Could not compare the checkpoint: {exc}") from exc
    return {"checkpoint": checkpoint, "changed": changed}


async def _restore(checkpoint: dict) -> dict:
    from core import steering  # a running task must not race the restore

    if steering.running(checkpoint["conversation_id"]):
        raise HTTPException(status_code=409, detail="Stop the running task before restoring files")
    try:
        result = await asyncio.to_thread(checkpoints.restore, checkpoint)
    except checkpoints.CheckpointError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    memory.log_event(checkpoint["conversation_id"], "checkpoint_restored", {
        "checkpoint": checkpoint["id"], "removed": len(result["removed"]), "reverted": len(result["reverted"]),
    })
    return {"success": True, **result}


@router.post("/{conversation_id}/checkpoints/{checkpoint_id}/restore")
async def restore_checkpoint(conversation_id: str, checkpoint_id: int):
    checkpoint = memory.get_checkpoint(checkpoint_id)
    if checkpoint is None or checkpoint["conversation_id"] != conversation_id:
        raise HTTPException(status_code=404, detail="Checkpoint not found")
    return await _restore(checkpoint)


@router.post("/{conversation_id}/undo")
async def undo_last_turn(conversation_id: str):
    """Restore the newest checkpoint the agent took (not a pre-restore snapshot)."""
    _require_conversation(conversation_id)
    candidates = [item for item in memory.list_checkpoints(conversation_id)
                  if not item.get("restored_at") and item.get("user_message_id") is not None]
    if not candidates:
        raise HTTPException(status_code=404, detail="There is nothing to undo in this chat")
    return await _restore(candidates[-1])
