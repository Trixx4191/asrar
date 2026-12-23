"""Files the user drops, pastes or picks into the message box.

Each upload is saved under ``data/uploads/<id>/<name>`` and its absolute path
goes back to the client, which lists it in the message so any runtime (Asrār's
own tools or a coding agent) can read it by path. Only images from this folder
are served back, as thumbnails for the sent message.
"""
import re
import uuid
from pathlib import Path

from fastapi import APIRouter, HTTPException, UploadFile
from fastapi.responses import FileResponse

router = APIRouter()

ROOT = Path(__file__).resolve().parents[3]
UPLOADS_DIR = ROOT / "data" / "uploads"
MAX_BYTES = 50 * 1024 * 1024
CHUNK = 1024 * 1024


def safe_name(name: str | None) -> str:
    base = Path(name or "").name.strip().replace("\x00", "")
    base = re.sub(r"[\\/:*?\"<>|\r\n\t]+", "_", base).lstrip(".")
    return base[:150] or "file"


@router.post("")
async def upload(file: UploadFile):
    name = safe_name(file.filename)
    folder = UPLOADS_DIR / uuid.uuid4().hex[:12]
    folder.mkdir(parents=True, exist_ok=True)
    destination = folder / name
    size = 0
    try:
        with destination.open("wb") as handle:
            while chunk := await file.read(CHUNK):
                size += len(chunk)
                if size > MAX_BYTES:
                    raise HTTPException(413, f"{name} is larger than {MAX_BYTES // (1024 * 1024)} MB.")
                handle.write(chunk)
    except BaseException:
        destination.unlink(missing_ok=True)
        folder.rmdir()
        raise
    finally:
        await file.close()
    return {"path": str(destination), "name": name, "size": size, "type": file.content_type or ""}


PREVIEW_TYPES = {".png": "image/png", ".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".gif": "image/gif", ".webp": "image/webp"}


@router.get("/preview")
async def preview(path: str):
    try:
        target = Path(path).resolve(strict=True)
    except (OSError, RuntimeError):
        raise HTTPException(404, "That file is no longer available.")
    if Path(UPLOADS_DIR).resolve() not in target.parents or target.suffix.lower() not in PREVIEW_TYPES or not target.is_file():
        raise HTTPException(404, "That file is no longer available.")
    return FileResponse(target, media_type=PREVIEW_TYPES[target.suffix.lower()])
