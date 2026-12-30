"""Named agents (definitions) and their live runs.

GET    /agents                       every agent, with where it is defined
GET    /agents/tools                 the tool groups the editor offers
PUT    /agents/{name}                create or update one of your agents
DELETE /agents/{name}                delete it (a built-in it overrode comes back)
GET    /agents/runs?conversation_id= runs in a chat
GET    /agents/runs/{id}             one run with its full transcript
POST   /agents/runs/{id}/steer       a note for the agent's next step
POST   /agents/runs/{id}/stop        stop it; the main agent gets the partial result
POST   /agents/runs/{id}/apply       bring an isolated run's change into the workspace
POST   /agents/runs/{id}/discard     throw an isolated run's change away
"""

import asyncio
from pathlib import Path

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field

from core import agent_defs, memory, subagents
from core import workspace as workspace_ctx
from core.preferences import load_preferences

router = APIRouter()


class AgentBody(BaseModel):
    name: str = Field(..., min_length=1, max_length=48)
    description: str = Field("", max_length=1000)
    prompt: str = Field("", max_length=agent_defs.MAX_PROMPT)
    tools: list[str] = Field(default_factory=list)
    disallowed_tools: list[str] = Field(default_factory=list)
    model: str = Field("inherit", max_length=200)
    max_turns: int | None = Field(None, ge=1, le=200)
    max_minutes: int | None = Field(None, ge=1, le=120)
    isolation: str = "none"
    color: str = "gray"
    scope: str = Field("user", pattern="^(user|project)$")


class SteerBody(BaseModel):
    message: str = Field(..., min_length=1, max_length=8000)


def _root(conversation_id: str | None = None) -> Path:
    folder = memory.get_chat_folder(conversation_id) if conversation_id else None
    return Path(folder or load_preferences().workspace).expanduser()


def _public(spec: dict) -> dict:
    keys = ("name", "source", "editable", "description", "tools", "disallowed_tools", "model", "max_turns",
            "max_minutes", "isolation", "color", "prompt", "path", "overrides", "plugin")
    return {key: spec.get(key) for key in keys}


@router.get("")
async def list_agents(conversation_id: str | None = None):
    root = _root(conversation_id)
    with workspace_ctx.scope(str(root)):
        agents = [_public(spec) for spec in agent_defs.all_agents(root).values()]
    return {"agents": agents, "workspace": str(root)}


@router.get("/tools")
async def tool_groups():
    return {"groups": [{"id": key, **value} for key, value in agent_defs.TOOL_GROUPS.items()],
            "colors": list(agent_defs.COLORS)}


@router.put("/{name}")
async def save_agent(name: str, body: AgentBody, conversation_id: str | None = None):
    root = _root(conversation_id)
    previous = name if name != "_new" else None
    try:
        spec = agent_defs.save(body.model_dump(), scope=body.scope, previous=previous, root=root)
    except agent_defs.AgentError as error:
        raise HTTPException(422, str(error))
    return {"agent": _public(spec)}


@router.delete("/{name}")
async def delete_agent(name: str, conversation_id: str | None = None):
    root = _root(conversation_id)
    try:
        remaining = agent_defs.delete(name, root)
    except agent_defs.AgentError as error:
        raise HTTPException(422, str(error))
    return {"deleted": name, "now": _public(remaining) if remaining else None}


@router.get("/runs")
async def list_runs(conversation_id: str):
    return {"runs": subagents.list_for(conversation_id)}


@router.get("/runs/{run_id}")
async def get_run(run_id: str):
    run = subagents.describe(run_id)
    if run is None:
        raise HTTPException(404, "No such agent run.")
    return {"run": run}


@router.post("/runs/{run_id}/steer")
async def steer_run(run_id: str, body: SteerBody):
    if not subagents.steer(run_id, body.message):
        raise HTTPException(409, "That agent is no longer running.")
    return {"status": "queued"}


@router.post("/runs/{run_id}/stop")
async def stop_run(run_id: str):
    if not subagents.stop(run_id):
        raise HTTPException(409, "That agent is no longer running.")
    return {"status": "stopping"}


@router.post("/runs/{run_id}/apply")
async def apply_run(run_id: str):
    try:
        return await asyncio.to_thread(subagents.apply_worktree, run_id)
    except ValueError as error:
        raise HTTPException(409, str(error))


@router.post("/runs/{run_id}/discard")
async def discard_run(run_id: str):
    try:
        return await asyncio.to_thread(subagents.discard_worktree, run_id)
    except ValueError as error:
        raise HTTPException(409, str(error))
