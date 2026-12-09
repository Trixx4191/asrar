"""Open-model accounts: OpenRouter sign-in and local Ollama models."""

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field

from api.routes.connections import desktop_client
from core import open_accounts, registry

# Sign-ins and downloads: desktop client only, like the other accounts.
router = APIRouter(dependencies=[Depends(desktop_client)])


class ModelChoice(BaseModel):
    model: str = Field(..., min_length=1, max_length=256)


async def _guard(awaitable):
    try:
        return await awaitable
    except open_accounts.OpenAccountError as exc:
        raise HTTPException(422, str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc


def _added(provider: str) -> set[str]:
    return {entry["id"] for entry in registry.list_models() if entry.get("provider") == provider}


@router.get("/openrouter")
async def openrouter_status():
    return await open_accounts.openrouter.status()


@router.post("/openrouter/login")
async def openrouter_login():
    return await _guard(open_accounts.openrouter.begin_login())


@router.post("/openrouter/login/cancel")
async def openrouter_cancel():
    await open_accounts.openrouter.cancel_login()
    return {"ok": True}


@router.post("/openrouter/logout")
async def openrouter_logout():
    await open_accounts.openrouter.logout()
    return await open_accounts.openrouter.status()


@router.get("/openrouter/models")
async def openrouter_models(free: bool = True):
    try:
        rows = await open_accounts.openrouter.models(free_only=free)
    except Exception as exc:  # network or catalog errors
        raise HTTPException(502, "Could not load OpenRouter's model list.") from exc
    added = _added("openrouter")
    return {"models": [{**row, "added": row["id"] in added} for row in rows]}


@router.post("/openrouter/models")
async def add_openrouter_model(req: ModelChoice):
    entry = await _guard(registry.lookup_and_register_model(req.model, provider="openrouter", validate=False))
    return {"model": entry}


@router.get("/ollama")
async def ollama_status():
    status = await open_accounts.ollama.status()
    added = _added("ollama")
    status["models"] = [{**row, "added": row["name"] in added} for row in status.get("models", [])]
    status["suggestions"] = open_accounts.OLLAMA_SUGGESTIONS
    return status


@router.post("/ollama/pull")
async def ollama_pull(req: ModelChoice):
    return await _guard(open_accounts.ollama.pull(req.model))


@router.post("/ollama/remove")
async def ollama_remove(req: ModelChoice):
    await _guard(open_accounts.ollama.remove(req.model))
    return {"ok": True}


@router.post("/ollama/models")
async def add_ollama_model(req: ModelChoice):
    entry = await _guard(registry.lookup_and_register_model(req.model, provider="ollama", validate=False))
    return {"model": entry}
