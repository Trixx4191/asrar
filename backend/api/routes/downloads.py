"""Serve files Asrār has offered to the user as downloads.

Only files registered through core.delivery (by a tool that explicitly offered
them) are served, and only by their opaque id — never by arbitrary path. Plain
link navigation can't send the desktop-client header, so this route is reachable
without it, but the local-only middleware still restricts it to localhost.
"""
from fastapi import APIRouter, HTTPException
from fastapi.responses import FileResponse

from core import delivery

router = APIRouter()


@router.get("/{file_id}")
async def download(file_id: str):
    entry = delivery.resolve(file_id)
    if not entry:
        raise HTTPException(404, "That file is no longer available.")
    return FileResponse(entry["path"], filename=entry["name"],
                        media_type="application/octet-stream")
