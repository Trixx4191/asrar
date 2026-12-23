"""
Route: /telegram — talk to Asrār from Telegram (see core/telegram_bridge.py)
GET    /telegram                 status, bot, paired accounts, pairing code
PUT    /telegram/token           save (or clear) the bot token from @BotFather
PATCH  /telegram                 turn the bridge on/off, permission mode for its turns
POST   /telegram/pair            make a one-time pairing code (10 minutes)
DELETE /telegram/pair            cancel the pairing code
DELETE /telegram/users/{id}      unpair an account
"""
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field

from api.routes.connections import desktop_client
from core.telegram_bridge import bridge

# The token and pairing codes are for the desktop app only.
router = APIRouter(dependencies=[Depends(desktop_client)])


class TokenRequest(BaseModel):
    token: str = Field(default="", max_length=200)


class OptionsRequest(BaseModel):
    enabled: bool | None = None
    permission_mode: Literal["read-only", "ask", "workspace-write", "full-access"] | None = None


@router.get("")
async def telegram_status():
    return bridge.status()


@router.put("/token")
async def set_token(req: TokenRequest):
    try:
        return await bridge.set_token(req.token)
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc


@router.patch("")
async def set_options(req: OptionsRequest):
    try:
        return await bridge.set_options(enabled_value=req.enabled, mode=req.permission_mode)
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc


@router.post("/pair")
async def new_pairing():
    if not bridge.status()["configured"]:
        raise HTTPException(409, "Add your bot's token first.")
    return bridge.new_pairing()


@router.delete("/pair")
async def cancel_pairing():
    return bridge.cancel_pairing()


@router.delete("/users/{user_id}")
async def remove_user(user_id: int):
    try:
        return bridge.remove_user(user_id)
    except KeyError:
        raise HTTPException(404, "That account isn't paired.") from None
    except ValueError as exc:
        raise HTTPException(409, str(exc)) from exc
