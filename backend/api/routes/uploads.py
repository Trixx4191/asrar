"""Files the user drops, pastes or picks into the message box.

Each upload is saved under ``data/uploads/<id>/<name>`` and its absolute path
goes back to the client, which lists it in the message so any runtime (Asrār's
own tools or a coding agent) can read it by path. Nothing here is served back.
"""
import re
import uuid
from pathlib import Path

from fastapi import APIRouter, HTTPException, UploadFile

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
