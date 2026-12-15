"""Screenshots the agent's browser took, for the chat to show."""

import base64
import tempfile
from pathlib import Path

from fastapi import APIRouter, Depends, HTTPException

from api.routes.connections import desktop_client
from core import workspace

router = APIRouter(dependencies=[Depends(desktop_client)])


def _allowed(path: Path) -> bool:
    roots = [Path(tempfile.gettempdir()) / "asrar-screenshots"]
    folders = [workspace.current()]
    try:
        from core.preferences import load_preferences
        folders.append(Path(load_preferences().workspace))  # the chats' workspace
    except Exception:
        pass
    roots += [Path(folder) / ".asrar" / "screenshots" for folder in folders]
    return (path.suffix == ".png" and path.name.startswith("shot-")
            and any(path.is_relative_to(root.resolve()) for root in roots if root.exists()))


@router.get("/screenshot")
async def screenshot(path: str):
    target = Path(path).resolve()
    if not _allowed(target) or not target.is_file():
        raise HTTPException(404, "Screenshot not found")
    return {"data_url": "data:image/png;base64," + base64.b64encode(target.read_bytes()).decode()}


@router.get("/accounts")
async def accounts():
    """Saved account details (labels and sites only, never values)."""
    from core import vault
    from tools import browser as browser_tool

    return {"entries": vault.list_entries(), "has_logins": browser_tool.PROFILE_PATH.exists()}


@router.delete("/accounts/{entry_id}")
async def delete_account_entry(entry_id: str):
    from core import vault

    if not vault.delete(entry_id):
        raise HTTPException(404, "Not found")
    return {"success": True}


@router.delete("/accounts")
async def delete_site(site: str):
    from core import vault

    return {"deleted": vault.delete_site(site)}


@router.delete("/logins")
async def forget_logins():
    """Sign the agent's browser out of every site (drops its saved cookies)."""
    from tools import browser as browser_tool

    await browser_tool.manager.forget_logins()
    return {"success": True}
