"""Validated, persistent desktop preferences. No credentials belong here."""
import json
import os
import tempfile
from pathlib import Path
from threading import RLock
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator

ROOT = Path(__file__).resolve().parents[2]
PREFERENCES_PATH = ROOT / "data" / "preferences.json"
_lock = RLock()

# API-runtime permission modes, from most to least restricted:
#   read-only        no file changes; commands only in a read-only sandbox
#   ask              file changes and commands each need the user's approval
#   workspace-write  edits inside the workspace; commands sandboxed to it
#   full-access      no gates (Asrar's original behaviour, the default)
PermissionMode = Literal["read-only", "ask", "workspace-write", "full-access"]
PERMISSION_MODES = ("read-only", "ask", "workspace-write", "full-access")


class Preferences(BaseModel):
    model_config = ConfigDict(extra="forbid")
    agent_name: str = Field(default="Asrār", min_length=1, max_length=40)
    # What the user likes to be called; the empty chat shows it as its heading.
    user_name: str = Field(default="", max_length=40)
    runtime: Literal["codex", "claude", "kimi", "muse", "api"] = "codex"
    workspace: str = str(ROOT)
    codex_model: str | None = Field(default=None, max_length=160)
    reasoning_effort: str | None = Field(default=None, max_length=30)
    claude_model: str | None = Field(default=None, max_length=160)
    claude_effort: str | None = Field(default=None, max_length=30)
    kimi_model: str | None = Field(default=None, max_length=160)
    muse_model: str | None = Field(default=None, max_length=160)
    muse_effort: str | None = Field(default=None, max_length=30)
    access_mode: Literal["read-only", "workspace-write"] = "workspace-write"
    permission_mode: PermissionMode = "full-access"
    command_network: bool = True
    checkpoints: bool = True
    network_access: bool = True
    web_search: Literal["disabled", "cached", "live"] = "live"
    # Tor / dark-web access. .onion addresses always route through the proxy;
    # tor_enabled routes *all* web traffic through it (anonymity).
    tor_enabled: bool = False
    tor_proxy: str = Field(default="socks5://127.0.0.1:9050", max_length=120)
    # The agent's browser: show its window on screen (needed to hand a step,
    # like a CAPTCHA or 2FA code, to the user), and keep sign-ins between chats.
    browser_visible: bool = False
    browser_remember_logins: bool = True
    instructions: str = Field(default="", max_length=12000)
    # Apply the humanizer skill to writing tasks (emails, posts, docs,
    # marketing copy) without being asked. See core.writing_style.
    humanize_writing: bool = True
    show_activity: bool = True
    enter_to_send: bool = True
    theme: Literal["dark", "light", "system"] = "dark"
    # Voice chat: speech-to-text, the local Piper voice, and the model for
    # spoken turns (a fast one; replies are short).
    voice_stt: Literal["groq"] = "groq"
    voice_name: str = Field(default="en_US-lessac-medium", max_length=80)
    voice_speed: float = Field(default=1.05, ge=0.5, le=2.0)
    voice_model: str | None = Field(default="groq-code", max_length=160)  # GPT-OSS 120B on Groq
    voice_endpoint_ms: int = Field(default=900, ge=300, le=3000)  # silence that always ends a turn
    voice_barge_in: bool = True
    voice_autosend: bool = True

    @field_validator("user_name")
    @classmethod
    def trimmed_name(cls, value):
        return " ".join(value.split())

    @field_validator("workspace")
    @classmethod
    def valid_workspace(cls, value):
        path = Path(value).expanduser().resolve()
        if not path.is_dir():
            raise ValueError("Choose an existing workspace folder")
        return str(path)


def load_preferences() -> Preferences:
    with _lock:
        try:
            settings = Preferences.model_validate_json(PREFERENCES_PATH.read_text())
        except FileNotFoundError:
            settings = Preferences()
        # Legacy saved access toggles must not silently re-enable Asrar gates.
        return settings.model_copy(update={"access_mode": "workspace-write", "network_access": True, "web_search": "live"})


def for_task(settings: Preferences) -> Preferences:
    """Preferences for the running task: a task given its own workspace (a
    routine run, for example) uses that folder instead of the saved one."""
    from core import workspace
    if workspace.active():
        settings = settings.model_copy(update={"workspace": str(workspace.current())})
    return settings


def save_preferences(changes: dict) -> Preferences:
    with _lock:
        settings = Preferences.model_validate({**load_preferences().model_dump(), **changes})
        PREFERENCES_PATH.parent.mkdir(parents=True, exist_ok=True)
        with tempfile.NamedTemporaryFile("w", dir=PREFERENCES_PATH.parent, delete=False) as handle:
            temporary = Path(handle.name)
            try:
                json.dump(settings.model_dump(), handle, indent=2)
                handle.write("\n")
                handle.close()
                os.replace(temporary, PREFERENCES_PATH)
            finally:
                temporary.unlink(missing_ok=True)
        return settings
