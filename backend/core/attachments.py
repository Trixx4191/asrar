"""Images the user attached to a message, sent to the model as real image input.

The desktop app uploads dropped, pasted or picked files (api/routes/uploads.py)
and lists their paths at the end of the message under "Attached files:". For
the turn they arrive in, image files from that upload folder go to the model
as image blocks when the model can see images; the saved history keeps only
the text, so old images are not re-sent on every later turn.

Image blocks are provider-neutral here:
    {"type": "image", "media_type": "image/png", "data": "<base64>"}
Each provider maps them to its own format (see image_part_* below).
"""
from __future__ import annotations

import base64
import re
from pathlib import Path

HEADING = "\n\nAttached files:\n"
IMAGE_TYPES = {".png": "image/png", ".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".gif": "image/gif", ".webp": "image/webp"}
MAX_IMAGE_BYTES = 5 * 1024 * 1024  # the strictest common provider limit (Anthropic)
MAX_IMAGES = 8

# Model ids that take image input, for providers that don't declare it.
VISION_ID = re.compile(
    r"claude|gemini|gemma-3|gpt-4o|gpt-4\.1|gpt-4-turbo|gpt-5|o3|o4|chatgpt-4o|grok-(?:2-vision|4)|pixtral|"
    r"llama-4|llama-3\.2-(?:11|90)b-vision|qwen.*-vl|qwen-vl|qwen3\.\d|qvq|kimi-k2\.\d|kimi-vl|glm-4\.\dv|"
    r"vision|-vl\b|multimodal|mistral-(?:medium|small)-(?:latest|2[5-9])",
    re.IGNORECASE,
)


def uploads_dir() -> Path:
    from api.routes import uploads  # the folder the upload route writes to
    return Path(uploads.UPLOADS_DIR).resolve()


def attached_paths(text: str) -> list[str]:
    at = (text or "").rfind(HEADING)
    if at < 0:
        return []
    lines = text[at + len(HEADING):].splitlines()
    return [line[2:].strip() for line in lines if line.startswith("- ") and line[2:].strip()]


def image_paths(text: str) -> list[str]:
    """Attached images that are safe to read: files Asrār's own upload route
    saved, with an image suffix, under the size limit."""
    try:
        root = uploads_dir()
    except Exception:
        return []
    found = []
    for value in attached_paths(text):
        path = Path(value).expanduser()
        try:
            path = path.resolve(strict=True)
        except (OSError, RuntimeError):
            continue
        if root not in path.parents or not path.is_file():
            continue
        if path.suffix.lower() not in IMAGE_TYPES or path.stat().st_size > MAX_IMAGE_BYTES:
            continue
        found.append(str(path))
        if len(found) >= MAX_IMAGES:
            break
    return found


def sees_images(model: dict | None) -> bool:
    # A provider's own vision flag is not used: aggregators such as OpenRouter
    # set it for every model, including text-only ones that reject images.
    model = model or {}
    if model.get("vision") is not None:
        return bool(model["vision"])
    if "multimodal" in (model.get("strengths") or []):
        return True
    return bool(VISION_ID.search(str(model.get("id", ""))))


def image_block(path: str) -> dict:
    p = Path(path)
    return {"type": "image", "media_type": IMAGE_TYPES[p.suffix.lower()],
            "data": base64.b64encode(p.read_bytes()).decode("ascii")}


def user_content(text: str, paths: list[str]) -> str | list[dict]:
    """Text plus image blocks; plain text when no image could be read."""
    blocks = []
    for path in paths:
        try:
            blocks.append(image_block(path))
        except OSError:
            continue
    if not blocks:
        return text
    return [*blocks, {"type": "text", "text": text}]


def note_unseen(text: str, model_name: str) -> str:
    return text + (f"\n\n[The attached image(s) were not shown to you: {model_name} does not take image input. "
                   "Say so plainly if the user asks about them, and suggest choosing a model that can see images.]")


# ── provider formats ──────────────────────────────────────────

def is_image(block) -> bool:
    return isinstance(block, dict) and block.get("type") == "image" and "data" in block and "media_type" in block


def to_anthropic(block: dict) -> dict:
    if not is_image(block):
        return block
    return {"type": "image", "source": {"type": "base64", "media_type": block["media_type"], "data": block["data"]}}


def to_openai(content):
    """OpenAI-style content parts: text and image_url data URLs."""
    if not isinstance(content, list):
        return content
    parts = []
    for block in content:
        if is_image(block):
            parts.append({"type": "image_url", "image_url": {"url": f"data:{block['media_type']};base64,{block['data']}"}})
        elif isinstance(block, dict) and block.get("type") == "text":
            parts.append({"type": "text", "text": block.get("text", "")})
    return parts


def to_google_parts(content) -> list[dict]:
    if not isinstance(content, list):
        return [{"text": content or ""}]
    parts = []
    for block in content:
        if is_image(block):
            parts.append({"inline_data": {"mime_type": block["media_type"], "data": block["data"]}})
        elif isinstance(block, dict) and block.get("type") == "text":
            parts.append({"text": block.get("text", "")})
    return parts or [{"text": ""}]


def text_only(content) -> str:
    """For anything that can't take images: the text of the blocks."""
    if isinstance(content, list):
        return "\n".join(block.get("text", "") for block in content if isinstance(block, dict) and block.get("type") == "text")
    return content
