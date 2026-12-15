"""Local desktop account controls; never accepts or returns OAuth tokens."""
from typing import Literal
from fastapi import APIRouter, HTTPException, Depends, Header
from pydantic import BaseModel, ConfigDict, Field, ValidationError

from core import mcp_tools
from core.codex_bridge import bridge, CodexError
from core.claude_bridge import bridge as claude_bridge, ClaudeError
from core.kimi_bridge import bridge as kimi_bridge, KimiError
from core.muse_bridge import bridge as muse_bridge, MuseError
from core.preferences import load_preferences, save_preferences


async def desktop_client(x_asrar_client: str | None = Header(default=None)):
    # A custom header forces browser preflight; foreign origins cannot submit
    # account/approval mutations using cross-site forms or simple requests.
    if x_asrar_client != "desktop-v1":
        raise HTTPException(403, "Use the Asrār desktop client")


router = APIRouter(dependencies=[Depends(desktop_client)])


class LoginRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    method: Literal["browser", "device"] = "browser"


class DecisionRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    conversation_id: str
    action_id: str
    approved: bool


class StopRequest(BaseModel):
    conversation_id: str


class AnswerRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    conversation_id: str
    action_id: str
    answers: dict[str, str]


class ClaudeLoginCode(BaseModel):
    model_config = ConfigDict(extra="forbid")
    code: str


class MCPServerCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: str = Field(pattern=r"^[A-Za-z0-9][A-Za-z0-9_-]{0,40}$")
    transport: Literal["stdio", "streamable_http", "sse"] = "stdio"
    url: str | None = Field(default=None, max_length=2048)
    auth: Literal["none", "oauth", "bearer_env"] = "none"
    token_env: str | None = Field(default=None, max_length=128)
    command: str | None = Field(default=None, max_length=512)
    args: list[str] = Field(default_factory=list, max_length=64)
    environment_keys: list[str] = Field(default_factory=list, max_length=32)
    cwd: str | None = Field(default=None, max_length=1024)


async def call(operation):
    try:
        return await operation
    except (CodexError, ClaudeError, KimiError, MuseError, OSError, TimeoutError) as exc:
        raise HTTPException(409, str(exc) or "The runtime did not respond. Reconnect and try again.") from exc


@router.get("/claude")
async def claude_status():
    return await claude_bridge.status()


@router.post("/claude/login")
async def claude_login():
    return await call(claude_bridge.begin_login())


@router.post("/claude/login/code")
async def claude_login_code(req: ClaudeLoginCode):
    await call(claude_bridge.submit_code(req.code))
    return {"success": True}


@router.post("/claude/login/cancel")
async def claude_cancel_login():
    await call(claude_bridge.cancel_login())
    return {"success": True}


@router.post("/claude/logout")
async def claude_logout():
    await call(claude_bridge.logout())
    return {"success": True}


@router.post("/claude/reconnect")
async def claude_reconnect():
    if claude_bridge.active:
        raise HTTPException(409, "Stop running Claude tasks before reconnecting")
    claude_bridge._catalog = None
    return await claude_bridge.status()


@router.get("/claude/models")
async def claude_models():
    return {"models": await call(claude_bridge.models())}


@router.post("/claude/approve")
async def claude_approve(req: DecisionRequest):
    await call(claude_bridge.decide(req.conversation_id, req.action_id, req.approved))
    return {"success": True}


@router.post("/claude/answer")
async def claude_answer(req: AnswerRequest):
    await call(claude_bridge.answer(req.conversation_id, req.action_id, req.answers))
    return {"success": True}


@router.post("/claude/stop")
async def claude_stop(req: StopRequest):
    await call(claude_bridge.interrupt(req.conversation_id))
    return {"success": True}


@router.get("/codex")
async def status():
    return await bridge.status()


@router.post("/codex/login")
async def login(req: LoginRequest):
    return await call(bridge.begin_login(req.method == "device"))


@router.post("/codex/login/cancel")
async def cancel():
    await call(bridge.cancel_login())
    return {"success": True}


@router.post("/codex/logout")
async def logout():
    await call(bridge.logout())
    return {"success": True}


@router.post("/codex/reconnect")
async def reconnect():
    if bridge.active:
        raise HTTPException(409, "Stop running tasks before reconnecting")
    await bridge.close()
    return await bridge.status()


@router.get("/codex/models")
async def models():
    if not await call(bridge.account()):
        return {"models": []}
    return {"models": await call(bridge.models())}


@router.get("/codex/usage")
async def usage():
    if not await call(bridge.account()):
        raise HTTPException(409, "Sign in with ChatGPT to view subscription usage")
    return await call(bridge.request("account/rateLimits/read"))


@router.post("/codex/approve")
async def approve(req: DecisionRequest):
    await call(bridge.decide(req.conversation_id, req.action_id, req.approved))
    return {"success": True}


@router.post("/codex/stop")
async def stop(req: StopRequest):
    await call(bridge.interrupt(req.conversation_id))
    return {"success": True}


@router.post("/codex/answer")
async def answer(req: AnswerRequest):
    await call(bridge.answer(req.conversation_id, req.action_id, req.answers))
    return {"success": True}


@router.post("/api/answer")
async def api_answer(req: AnswerRequest):
    """Answer an approval request from Asrār's own engine (API models)."""
    from core import approvals

    if not approvals.answer(req.conversation_id, req.action_id, req.answers):
        raise HTTPException(409, "This approval is no longer pending")
    return {"success": True}


@router.get("/api/pending")
async def api_pending(conversation_id: str):
    """Approval requests still waiting for an answer (after a page reload)."""
    from core import approvals

    return {"pending": approvals.pending_events(conversation_id)}


_FOLDER_PICKERS = (
    # (program, arguments before the starting folder is appended)
    ("zenity", ["--file-selection", "--directory", "--title=Choose an Asrār workspace"]),
    ("kdialog", ["--title", "Choose an Asrār workspace", "--getexistingdirectory"]),
    ("yad", ["--file", "--directory", "--title=Choose an Asrār workspace"]),
)


@router.post("/choose-folder")
async def choose_folder():
    """Open the system's folder picker on this computer (for the web UI, which
    cannot open one itself). Returns {"path": null} when the user cancels."""
    import asyncio
    import os
    import shutil
    from pathlib import Path as _Path

    try:
        start = str(_Path(load_preferences().workspace).expanduser())
    except Exception:
        start = str(_Path.home())
    for program, args in _FOLDER_PICKERS:
        exe = shutil.which(program)
        if not exe:
            continue
        if program == "zenity":
            args = [*args, f"--filename={start.rstrip('/')}/"]
        elif program == "kdialog":
            args = [*args, start]
        proc = await asyncio.create_subprocess_exec(exe, *args, stdout=asyncio.subprocess.PIPE,
                                                    stderr=asyncio.subprocess.DEVNULL, env=os.environ.copy())
        try:
            out, _ = await asyncio.wait_for(proc.communicate(), timeout=600)
        except asyncio.TimeoutError:
            proc.kill()
            return {"path": None}
        path = out.decode(errors="replace").strip()
        if proc.returncode != 0 or not path:
            return {"path": None}  # cancelled
        if not _Path(path).is_dir():
            raise HTTPException(400, "That is not a folder")
        return {"path": path}
    raise HTTPException(501, "No folder picker is installed. Install zenity (sudo apt install zenity) or type the path.")


@router.get("/preferences")
async def preferences():
    try:
        return load_preferences().model_dump()
    except (ValidationError, ValueError):
        raise HTTPException(409, "Saved preferences are invalid. Check data/preferences.json")


@router.patch("/preferences")
async def update_preferences(changes: dict):
    try:
        return save_preferences(changes).model_dump()
    except (ValidationError, ValueError) as exc:
        raise HTTPException(422, str(exc)) from exc


@router.get("/mcp")
async def mcp_servers():
    try:
        return {"servers": mcp_tools.list_server_configs(include_plugins=True)}
    except mcp_tools.MCPConfigurationError as exc:
        raise HTTPException(409, str(exc)) from exc


@router.post("/mcp")
async def add_mcp_server(req: MCPServerCreate):
    try:
        mcp_tools.add_server(
            req.name, req.command, req.args, req.environment_keys, req.cwd,
            transport=req.transport, url=req.url, auth=req.auth, token_env=req.token_env,
        )
        return {"servers": mcp_tools.list_server_configs(include_plugins=True)}
    except FileExistsError as exc:
        raise HTTPException(409, str(exc)) from exc
    except mcp_tools.MCPConfigurationError as exc:
        raise HTTPException(422, str(exc)) from exc


@router.delete("/mcp/{name}")
async def remove_mcp_server(name: str):
    try:
        mcp_tools.remove_server(name)
        return {"servers": mcp_tools.list_server_configs(include_plugins=True)}
    except FileNotFoundError as exc:
        raise HTTPException(404, str(exc)) from exc
    except mcp_tools.MCPConfigurationError as exc:
        raise HTTPException(409, str(exc)) from exc


@router.post("/mcp/{name}/test")
async def test_mcp_server(name: str):
    try:
        return await mcp_tools.test_server(name)
    except FileNotFoundError as exc:
        raise HTTPException(404, str(exc)) from exc
    except mcp_tools.MCPConfigurationError as exc:
        raise HTTPException(422, str(exc)) from exc


@router.post("/mcp/{name}/authorize")
async def authorize_mcp_server(name: str):
    try:
        return await mcp_tools.authorize_server(name)
    except FileNotFoundError as exc:
        raise HTTPException(404, str(exc)) from exc
    except mcp_tools.MCPConfigurationError as exc:
        raise HTTPException(422, str(exc)) from exc


@router.get("/mcp/{name}/authorization")
async def mcp_authorization_status(name: str):
    try:
        return await mcp_tools.authorization_status(name)
    except FileNotFoundError as exc:
        raise HTTPException(404, str(exc)) from exc
    except mcp_tools.MCPConfigurationError as exc:
        raise HTTPException(409, str(exc)) from exc


@router.post("/mcp/{name}/authorization/cancel")
async def cancel_mcp_authorization(name: str):
    try:
        if name not in {item["name"] for item in mcp_tools.list_server_configs(include_plugins=True)}:
            raise FileNotFoundError(f"MCP server {name!r} was not found.")
        mcp_tools.cancel_authorization(name)
        return {"status": "cancelled"}
    except FileNotFoundError as exc:
        raise HTTPException(404, str(exc)) from exc
    except mcp_tools.MCPConfigurationError as exc:
        raise HTTPException(409, str(exc)) from exc


@router.delete("/mcp/{name}/authorization")
async def revoke_mcp_authorization(name: str):
    try:
        if name not in {item["name"] for item in mcp_tools.list_server_configs(include_plugins=True)}:
            raise FileNotFoundError(f"MCP server {name!r} was not found.")
        mcp_tools.revoke_authorization(name)
        return {"status": "not_authorized"}
    except FileNotFoundError as exc:
        raise HTTPException(404, str(exc)) from exc
    except mcp_tools.MCPConfigurationError as exc:
        raise HTTPException(409, str(exc)) from exc


@router.get("/kimi")
async def kimi_status():
    return await kimi_bridge.status()


@router.post("/kimi/login")
async def kimi_login():
    return await call(kimi_bridge.begin_login())


@router.post("/kimi/login/cancel")
async def kimi_cancel():
    await call(kimi_bridge.cancel_login())
    return {"success": True}


@router.post("/kimi/logout")
async def kimi_logout():
    await call(kimi_bridge.logout())
    return {"success": True}


@router.post("/kimi/reconnect")
async def kimi_reconnect():
    if kimi_bridge.active:
        raise HTTPException(409, "Stop running Kimi tasks before reconnecting")
    return await kimi_bridge.status()


@router.get("/kimi/models")
async def kimi_models():
    return {"models": kimi_bridge._catalog if kimi_bridge.account() else []}


@router.post("/kimi/approve")
async def kimi_approve(req: DecisionRequest):
    await call(kimi_bridge.decide(req.conversation_id, req.action_id, req.approved))
    return {"success": True}


@router.post("/kimi/stop")
async def kimi_stop(req: StopRequest):
    await call(kimi_bridge.interrupt(req.conversation_id))
    return {"success": True}


@router.get("/muse")
async def muse_status():
    return await muse_bridge.status()


@router.post("/muse/login")
async def muse_login():
    return await call(muse_bridge.begin_login())


@router.post("/muse/login/cancel")
async def muse_cancel_login():
    await call(muse_bridge.cancel_login())
    return {"success": True}


@router.post("/muse/logout")
async def muse_logout():
    await call(muse_bridge.logout())
    return {"success": True}


@router.post("/muse/reconnect")
async def muse_reconnect():
    if muse_bridge.active:
        raise HTTPException(409, "Stop running Muse tasks before reconnecting")
    await muse_bridge.close()
    return await muse_bridge.status()


@router.get("/muse/models")
async def muse_models():
    return {"models": await call(muse_bridge.models())}


@router.post("/muse/approve")
async def muse_approve(req: DecisionRequest):
    await call(muse_bridge.decide(req.conversation_id, req.action_id, req.approved))
    return {"success": True}


@router.post("/muse/answer")
async def muse_answer(req: AnswerRequest):
    await call(muse_bridge.answer(req.conversation_id, req.action_id, req.answers))
    return {"success": True}


@router.post("/muse/stop")
async def muse_stop(req: StopRequest):
    await call(muse_bridge.interrupt(req.conversation_id))
    return {"success": True}


class MCPCredentials(BaseModel):
    url: str | None = Field(None, max_length=2000)
    token: str | None = Field(None, max_length=8000)
    header: str = Field("Authorization", max_length=100)
    scheme: str = Field("Bearer", max_length=40)
    client_id: str | None = Field(None, max_length=500)
    client_secret: str | None = Field(None, max_length=2000)
    port: int | None = None


@router.get("/mcp/{name}/credentials")
async def mcp_credentials(name: str):
    try:
        return mcp_tools.server_credentials(name)
    except FileNotFoundError as exc:
        raise HTTPException(404, str(exc)) from exc


@router.put("/mcp/{name}/credentials")
async def set_mcp_credentials(name: str, req: MCPCredentials):
    try:
        return await mcp_tools.set_server_credentials(
            name, url=req.url, token=req.token, header=req.header or "Authorization", scheme=req.scheme,
            client_id=req.client_id, client_secret=req.client_secret, port=req.port,
        )
    except FileNotFoundError as exc:
        raise HTTPException(404, str(exc)) from exc
    except mcp_tools.MCPConfigurationError as exc:
        raise HTTPException(422, str(exc)) from exc
