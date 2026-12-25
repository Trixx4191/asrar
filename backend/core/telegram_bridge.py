"""Talk to Asrār from Telegram.

You create a bot with @BotFather and give Asrār its token (Settings →
Telegram). Asrār then reads the bot's messages and answers them: every
message runs the same chat turn as the desktop window, and each Telegram chat
is one Asrār conversation that also shows in the sidebar.

Safety:

* Only Telegram accounts paired from this computer can use the bot. Settings
  → Telegram → "Pair a phone" makes a one-time code (10 minutes, 5 tries);
  sending it to the bot pairs that account. Everyone else is told the bot is
  private, and nothing they send reaches the agent.
* Private chats only: the bot leaves any group it is added to.
* Turns use the Telegram permission mode (workspace by default, not the
  desktop's own mode). A step that needs approval shows Allow / Deny buttons
  in the chat; forms that ask for passwords or other details are never
  answered over Telegram, they wait for you in the desktop app.
* The token and pairings live in Asrār's per-user data folder (owner-only
  file); the token is redacted from HTTP logs.

Messages travel through Telegram's servers (bot chats are not end-to-end
encrypted). Polling runs only in the real server process (``main.py``), never
in tests or the CLI, so two processes don't fight over the bot.
"""
from __future__ import annotations

import asyncio
import hmac
import json
import logging
import os
import re
import secrets
import tempfile
import time
import uuid
from contextlib import aclosing, suppress
from dataclasses import dataclass, field
from datetime import datetime
from html import escape
from pathlib import Path

import httpx

from core import approvals, memory, steering

logger = logging.getLogger("asrar.telegram")

API_BASE = "https://api.telegram.org"
POLL_SECONDS = 50
PAIR_MINUTES = 10
PAIR_ATTEMPTS = 5
CHUNK = 3500                       # Telegram allows 4096 characters per message
MAX_DOWNLOAD = 20 * 1024 * 1024    # the Bot API serves files up to 20 MB
MAX_UPLOAD = 50 * 1024 * 1024      # and accepts uploads up to 50 MB
PROGRESS_SECONDS = 3.0
PERMISSION_MODES = ("read-only", "ask", "workspace-write", "full-access")
DEFAULT_PERMISSION_MODE = "workspace-write"
TOKEN_PATTERN = re.compile(r"^\d{5,16}:[A-Za-z0-9_-]{30,64}$")
COMMANDS = (
    ("new", "Start a new conversation"),
    ("stop", "Stop the task Asrār is working on"),
    ("status", "What Asrār is doing"),
    ("help", "How to use this bot"),
)
HELP = (
    "Send me a message, a voice note, a photo or a file, and Asrār works on it on your computer. "
    "Each chat here is one Asrār conversation, also in the app's sidebar.\n\n"
    "/new — start a new conversation\n"
    "/stop — stop the running task\n"
    "/status — what Asrār is doing\n\n"
    "If a step needs your OK, I'll ask with buttons. Messages you send while Asrār works are added to the task."
)
PRIVATE_NOTE = (
    "This is a private Asrār bot. If it's yours, open Asrār → Settings → Telegram, "
    "choose “Pair a phone” and send the code here."
)


def _state_path() -> Path:
    from core.mcp_tools import AUTH_PATH
    return AUTH_PATH.parent / "telegram.json"


STATE_PATH = _state_path()


# ─────────────────────────────────────────────────────────────
# Keep the token out of logs
# ─────────────────────────────────────────────────────────────

_TOKEN_IN_URL = re.compile(r"/(file/)?bot\d+:[A-Za-z0-9_-]+")


def redact(text) -> str:
    return _TOKEN_IN_URL.sub(lambda m: f"/{m.group(1) or ''}bot<token>", str(text))


class _RedactFilter(logging.Filter):
    def filter(self, record: logging.LogRecord) -> bool:
        try:
            message = record.getMessage()
        except Exception:
            return True
        if "api.telegram.org" in message:
            record.msg, record.args = redact(message), None
        return True


for _name in ("httpx", "httpcore"):
    logging.getLogger(_name).addFilter(_RedactFilter())


# ─────────────────────────────────────────────────────────────
# Saved settings: token, paired accounts, chats, update offset
# ─────────────────────────────────────────────────────────────

def _now_iso() -> str:
    return datetime.now().replace(microsecond=0).isoformat()


def _load() -> dict:
    try:
        data = json.loads(STATE_PATH.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def _save(data: dict) -> None:
    STATE_PATH.parent.mkdir(parents=True, exist_ok=True)
    handle, temporary = tempfile.mkstemp(dir=STATE_PATH.parent, prefix=".telegram-", suffix=".json")
    try:
        with os.fdopen(handle, "w", encoding="utf-8") as stream:  # mkstemp files are owner-only
            json.dump(data, stream, indent=2)
        os.replace(temporary, STATE_PATH)
    except BaseException:
        with suppress(OSError):
            os.unlink(temporary)
        raise


def _update(**changes) -> dict:
    data = _load()
    for key, value in changes.items():
        if value is None:
            data.pop(key, None)
        else:
            data[key] = value
    _save(data)
    return data


def token() -> tuple[str | None, str | None]:
    """The bot token and where it came from: "saved" (Settings) or "env"."""
    saved = _load().get("token")
    if isinstance(saved, str) and saved:
        return saved, "saved"
    env = os.environ.get("TELEGRAM_BOT_TOKEN", "").strip()
    return (env, "env") if env else (None, None)


def _env_users() -> set[int]:
    users = set()
    for item in re.split(r"[,\s]+", os.environ.get("TELEGRAM_ALLOWED_USERS", "")):
        if item.strip().lstrip("-").isdigit():
            users.add(int(item))
    return users


def users() -> list[dict]:
    saved = _load().get("users") or {}
    out = [{"id": int(key), **value, "source": "paired"} for key, value in saved.items() if str(key).lstrip("-").isdigit()]
    known = {item["id"] for item in out}
    out += [{"id": user_id, "name": "", "username": "", "paired_at": None, "source": "env"}
            for user_id in sorted(_env_users() - known)]
    return out


def is_allowed(user_id) -> bool:
    if not isinstance(user_id, int):
        return False
    return str(user_id) in (_load().get("users") or {}) or user_id in _env_users()


def permission_mode() -> str:
    mode = _load().get("permission_mode") or os.environ.get("TELEGRAM_PERMISSION_MODE") or DEFAULT_PERMISSION_MODE
    return mode if mode in PERMISSION_MODES else DEFAULT_PERMISSION_MODE


def enabled() -> bool:
    return _load().get("enabled", True) is not False


def _active_pairing(data: dict | None = None) -> dict | None:
    pair = (data if data is not None else _load()).get("pair")
    if isinstance(pair, dict) and pair.get("code") and float(pair.get("expires", 0)) > time.time():
        return pair
    return None


def try_pair(sender: dict, code: str) -> bool:
    """Pair the sender's account if ``code`` is the current pairing code."""
    data = _load()
    pair = _active_pairing(data)
    user_id = sender.get("id")
    if not pair or not isinstance(user_id, int):
        return False
    if not hmac.compare_digest(str(pair["code"]), (code or "").strip()):
        pair["attempts"] = int(pair.get("attempts", 0)) + 1
        if pair["attempts"] >= PAIR_ATTEMPTS:
            data.pop("pair", None)
        _save(data)
        return False
    data.pop("pair", None)
    name = " ".join(filter(None, [sender.get("first_name"), sender.get("last_name")])).strip()
    data.setdefault("users", {})[str(user_id)] = {
        "name": name[:80], "username": str(sender.get("username") or "")[:64], "paired_at": _now_iso(),
    }
    _save(data)
    return True


# ─────────────────────────────────────────────────────────────
# Markdown → Telegram HTML
# ─────────────────────────────────────────────────────────────

_FENCE = re.compile(r"```[ \t]*([\w#+.-]*)[ \t]*\n?(.*?)```", re.S)


def _inline(text: str) -> str:
    codes: list[str] = []

    def keep(match):
        codes.append(f"<code>{escape(match.group(1), quote=False)}</code>")
        return f"\x00{len(codes) - 1}\x00"

    text = re.sub(r"`([^`\n]+)`", keep, text.replace("\x00", ""))
    text = escape(text, quote=False)
    text = re.sub(r"\[([^\]\n]+)\]\((https?://[^\s)\"<>]+)\)", r'<a href="\2">\1</a>', text)
    text = re.sub(r"(?m)^#{1,6}[ \t]+(.+?)[ \t]*#*$", r"<b>\1</b>", text)
    text = re.sub(r"\*\*(?=\S)(.+?)(?<=\S)\*\*", r"<b>\1</b>", text)
    text = re.sub(r"~~(?=\S)(.+?)(?<=\S)~~", r"<s>\1</s>", text)
    text = re.sub(r"(?<![*\w])\*(?=[^\s*])([^*\n]+?)(?<=[^\s*])\*(?![*\w])", r"<i>\1</i>", text)
    return re.sub(r"\x00(\d+)\x00", lambda match: codes[int(match.group(1))], text)


def to_html(markdown: str) -> str:
    """The subset of Markdown models write, as Telegram's HTML."""
    out, position = [], 0
    for match in _FENCE.finditer(markdown):
        out.append(_inline(markdown[position:match.start()]))
        language, code = match.group(1), escape(match.group(2).rstrip("\n"), quote=False)
        out.append(f'<pre><code class="language-{language}">{code}</code></pre>' if language else f"<pre>{code}</pre>")
        position = match.end()
    out.append(_inline(markdown[position:]))
    return "".join(out)


def split_markdown(text: str, limit: int = CHUNK) -> list[str]:
    """Message-sized pieces, cut at line breaks; a code block cut in two is
    closed and reopened so each piece renders on its own."""
    text = (text or "").strip()
    if not text:
        return []
    if len(text) <= limit:
        return [text]
    lines: list[str] = []
    for line in text.split("\n"):
        while len(line) > limit - 16:
            lines.append(line[:limit - 16])
            line = line[limit - 16:]
        lines.append(line)
    chunks, current, length, opener = [], [], 0, None
    for line in lines:
        if current and length + len(line) + 1 > limit - 4:
            body = "\n".join(current)
            chunks.append(body + "\n```" if opener else body)
            current, length = ([opener], len(opener) + 1) if opener else ([], 0)
        current.append(line)
        length += len(line) + 1
        if line.lstrip().startswith("```"):
            opener = None if opener else line.strip()
    if current:
        chunks.append("\n".join(current))
    return [chunk for chunk in chunks if chunk.strip()]


def describe_step(tool: str, args: dict) -> str:
    for key in ("command", "path", "file_path", "url", "query", "pattern", "action"):
        value = args.get(key) if isinstance(args, dict) else None
        if value:
            value = " ".join(str(value).split())
            return f"{tool}: {value[:120]}{'…' if len(value) > 120 else ''}"
    return tool


def _command(text: str, bot_username: str | None) -> tuple[str | None, str]:
    match = re.fullmatch(r"/([A-Za-z0-9_]{1,32})(?:@([A-Za-z0-9_]{3,64}))?(?:\s+(.*))?", text.strip(), re.S)
    if not match:
        return None, ""
    if match.group(2) and bot_username and match.group(2).lower() != bot_username.lower():
        return None, ""
    return match.group(1).lower(), (match.group(3) or "").strip()


# ─────────────────────────────────────────────────────────────
# Bot API
# ─────────────────────────────────────────────────────────────

class TelegramError(Exception):
    def __init__(self, code: int, description: str, retry_after: int | None = None):
        super().__init__(f"{code}: {description}")
        self.code, self.description, self.retry_after = code, description, retry_after


class Bot:
    def __init__(self, bot_token: str, client: httpx.AsyncClient):
        self.token, self.client = bot_token, client

    def _url(self, method: str) -> str:
        return f"{API_BASE}/bot{self.token}/{method}"

    @staticmethod
    def _result(response: httpx.Response):
        try:
            data = response.json()
        except ValueError:
            raise TelegramError(response.status_code, f"HTTP {response.status_code}") from None
        if not data.get("ok"):
            raise TelegramError(int(data.get("error_code") or response.status_code), str(data.get("description") or ""),
                                (data.get("parameters") or {}).get("retry_after"))
        return data.get("result")

    async def call(self, method: str, http_timeout: float = 30, **params):
        try:
            response = await self.client.post(self._url(method), timeout=http_timeout,
                                              json={key: value for key, value in params.items() if value is not None})
        except httpx.HTTPError as exc:
            raise ConnectionError(redact(f"{type(exc).__name__}: {exc}")) from None
        return self._result(response)

    async def upload(self, method: str, chat_id: int, field_name: str, path: Path, caption: str | None = None):
        data = {"chat_id": str(chat_id)}
        if caption:
            data["caption"] = caption[:1000]
        try:
            with path.open("rb") as stream:
                response = await self.client.post(self._url(method), data=data, timeout=300,
                                                  files={field_name: (path.name, stream)})
        except httpx.HTTPError as exc:
            raise ConnectionError(redact(f"{type(exc).__name__}: {exc}")) from None
        return self._result(response)

    async def download(self, file_id: str, destination: Path) -> Path:
        info = await self.call("getFile", file_id=file_id)
        if int(info.get("file_size") or 0) > MAX_DOWNLOAD or not info.get("file_path"):
            raise ValueError("Telegram only lets bots download files up to 20 MB.")
        size = 0
        try:
            async with self.client.stream("GET", f"{API_BASE}/file/bot{self.token}/{info['file_path']}", timeout=120) as response:
                if response.status_code != 200:
                    raise ValueError(f"Telegram didn't send the file (HTTP {response.status_code}).")
                with destination.open("wb") as stream:
                    async for chunk in response.aiter_bytes():
                        size += len(chunk)
                        if size > MAX_DOWNLOAD:
                            raise ValueError("Telegram only lets bots download files up to 20 MB.")
                        stream.write(chunk)
        except httpx.HTTPError as exc:
            destination.unlink(missing_ok=True)
            raise ConnectionError(redact(f"{type(exc).__name__}: {exc}")) from None
        except BaseException:
            destination.unlink(missing_ok=True)
            raise
        return destination


# ─────────────────────────────────────────────────────────────
# The bridge
# ─────────────────────────────────────────────────────────────

@dataclass
class ChatRun:
    chat_id: int
    conversation_id: str | None = None
    task: asyncio.Task | None = None
    started: float = field(default_factory=time.monotonic)
    step: str = "Thinking"
    status_message: int | None = None
    last_progress: float = 0.0
    questions: dict[str, int] = field(default_factory=dict)  # action_id → message id


ATTACHMENT_KINDS = {
    "document": "file", "audio": "audio.mp3", "video": "video.mp4", "animation": "animation.mp4",
    "video_note": "video-note.mp4",
}


class TelegramBridge:
    def __init__(self):
        self.state, self.detail = "off", ""
        self.bot_info: dict | None = None
        self._bot_token: str | None = None
        self._started = False
        self._task: asyncio.Task | None = None
        self._client: httpx.AsyncClient | None = None
        self._runs: dict[int, ChatRun] = {}
        self._warned: dict[int, float] = {}

    # ── lifecycle ───────────────────────────────────────────

    def _http(self) -> httpx.AsyncClient:
        if self._client is None or self._client.is_closed:
            proxy = os.environ.get("TELEGRAM_PROXY", "").strip() or None
            self._client = httpx.AsyncClient(proxy=proxy, timeout=30)
        return self._client

    def start(self) -> None:
        self._started = True
        if self._task is None or self._task.done():
            self._task = asyncio.create_task(self._loop(), name="telegram-bridge")

    async def _cancel_loop(self) -> None:
        task, self._task = self._task, None
        if task is not None and not task.done():
            task.cancel()
            with suppress(asyncio.CancelledError, Exception):
                await task

    async def restart(self) -> None:
        """Pick up changed settings. Conversations in progress keep going."""
        await self._cancel_loop()
        self.bot_info, self._bot_token = None, None
        if self._started:
            self.start()
        else:
            self._set(*self._idle_state())

    async def stop(self) -> None:
        self._started = False
        await self._cancel_loop()
        runs = [run.task for run in self._runs.values() if run.task and not run.task.done()]
        for task in runs:
            task.cancel()
        if runs:
            await asyncio.wait(runs, timeout=5)
        if self._client is not None:
            await self._client.aclose()
            self._client = None
        self.state, self.detail = "off", ""

    def _set(self, state: str, detail: str = "") -> None:
        if (state, detail) != (self.state, self.detail):
            logger.info("telegram bridge: %s %s", state, detail)
        self.state, self.detail = state, detail

    def _idle_state(self) -> tuple[str, str]:
        if not enabled():
            return "off", "Turned off."
        if not token()[0]:
            return "not_configured", "Add your bot's token to start."
        return "stopped", "Starts with the Asrār app."

    # ── polling ─────────────────────────────────────────────

    async def _loop(self) -> None:
        backoff = 2
        while True:
            bot_token, _ = token()
            if not enabled() or not bot_token:
                self._set(*self._idle_state())
                return
            bot = Bot(bot_token, self._http())
            try:
                if self.bot_info is None or self._bot_token != bot_token:
                    self._set("connecting")
                    self.bot_info = await bot.call("getMe")
                    self._bot_token = bot_token
                    with suppress(Exception):
                        await bot.call("setMyCommands", commands=[{"command": c, "description": d} for c, d in COMMANDS])
                updates = await bot.call("getUpdates", http_timeout=POLL_SECONDS + 15, timeout=POLL_SECONDS,
                                         offset=_load().get("offset"), allowed_updates=["message", "callback_query"])
                self._set("running")
                backoff = 2
                for update in updates or []:
                    _update(offset=int(update["update_id"]) + 1)
                    try:
                        await self._handle(bot, update)
                    except Exception:
                        logger.exception("telegram update failed")
                # Telegram holds getUpdates open, but a reply that comes back at
                # once (a proxy, an outage page) must not starve running chats.
                await asyncio.sleep(0 if updates else 0.5)
            except asyncio.CancelledError:
                raise
            except TelegramError as exc:
                if exc.code in (401, 404):
                    self.bot_info = None
                    self._set("bad_token", "Telegram rejected the bot token. Copy it again from @BotFather.")
                    return
                if exc.code == 409:
                    self._set("conflict", "Another program is reading this bot's messages (a second copy of Asrār, "
                                          "or a webhook). Retrying every 30 seconds.")
                    await asyncio.sleep(30)
                elif exc.code == 429:
                    await asyncio.sleep(min(int(exc.retry_after or 5), 300))
                else:
                    self._set("error", exc.description[:200])
                    await asyncio.sleep(backoff)
                    backoff = min(backoff * 2, 60)
            except ConnectionError:
                self._set("offline", "Can't reach Telegram; retrying. If Telegram is blocked here, set TELEGRAM_PROXY.")
                await asyncio.sleep(backoff)
                backoff = min(backoff * 2, 60)
            except Exception as exc:  # never let one bad reply stop the bridge
                logger.exception("telegram poll failed")
                self._set("error", redact(f"{type(exc).__name__}: {exc}")[:200])
                await asyncio.sleep(backoff)
                backoff = min(backoff * 2, 60)

    # ── incoming ────────────────────────────────────────────

    async def _handle(self, bot: Bot, update: dict) -> None:
        if update.get("callback_query"):
            await self._on_button(bot, update["callback_query"])
            return
        message = update.get("message")
        if not isinstance(message, dict):
            return
        chat, sender = message.get("chat") or {}, message.get("from") or {}
        chat_id, user_id = chat.get("id"), sender.get("id")
        if chat.get("type") != "private":
            with suppress(Exception):
                await bot.call("leaveChat", chat_id=chat_id)
            return
        text = (message.get("text") or message.get("caption") or "").strip()
        command, argument = _command(text, (self.bot_info or {}).get("username"))

        if not is_allowed(user_id):
            if command in ("pair", "start") and argument:
                if try_pair(sender, argument):
                    first = sender.get("first_name") or "there"
                    await self._send(bot, chat_id, f"Paired. Hi {first}!\n\n{HELP}")
                else:
                    await self._send(bot, chat_id, "That code didn't work. Make a new one in Asrār → Settings → Telegram.")
                return
            if time.time() - self._warned.get(user_id, 0) > 3600:
                self._warned[user_id] = time.time()
                await self._send(bot, chat_id, PRIVATE_NOTE)
            logger.info("telegram: ignored a message from an unpaired account")
            return

        run = self._runs.get(chat_id)
        if command in ("start", "help"):
            await self._send(bot, chat_id, HELP)
            return
        if command == "pair":
            await self._send(bot, chat_id, "This account is already paired.")
            return
        if command == "new":
            if run:
                await self._send(bot, chat_id, "Asrār is still working. Send /stop first, then /new.")
                return
            data = _load()
            (data.get("chats") or {}).pop(str(chat_id), None)
            _save(data)
            await self._send(bot, chat_id, "New conversation. What should Asrār do?")
            return
        if command == "stop":
            if run and run.task and not run.task.done():
                run.task.cancel()
                await self._send(bot, chat_id, "Stopping…", silent=True)
            else:
                await self._send(bot, chat_id, "Nothing is running.")
            return
        if command == "status":
            if run:
                minutes, seconds = divmod(int(time.monotonic() - run.started), 60)
                await self._send(bot, chat_id, f"Working for {minutes}m {seconds:02d}s.\nNow: {run.step}")
            else:
                conversation = memory.get_conversation((_load().get("chats") or {}).get(str(chat_id)) or "")
                where = f"Conversation: {conversation['title']}" if conversation else "No conversation yet."
                await self._send(bot, chat_id, f"Idle. {where}\nPermission mode: {permission_mode()}")
            return

        try:
            body = await self._message_text(bot, message, text)
        except (ValueError, ConnectionError, TelegramError) as exc:
            await self._send(bot, chat_id, f"⚠️ {redact(exc)}"[:1000])
            return
        if not body:
            await self._send(bot, chat_id, "I can read text, voice notes, photos and files.")
            return

        if run:
            if run.conversation_id and steering.push(run.conversation_id, body):
                memory.add_message(run.conversation_id, "user", body, task_type=memory.STEER_TASK_TYPE)
                await self._send(bot, chat_id, "Added to the task Asrār is working on.", silent=True)
            else:
                await self._send(bot, chat_id, "Asrār is still working on your last message. Wait for it, or send /stop.")
            return
        run = ChatRun(chat_id)
        self._runs[chat_id] = run
        run.task = asyncio.create_task(self._turn(bot, run, body), name=f"telegram-{chat_id}")

    async def _message_text(self, bot: Bot, message: dict, text: str) -> str:
        """The message as Asrār sees it: text, a voice note's transcript, and
        downloaded photos and files listed the way the desktop lists uploads."""
        from api.routes.uploads import UPLOADS_DIR, safe_name

        voice = message.get("voice")
        if voice:
            transcript = await self._transcribe(bot, voice)
            text = f"{text}\n\n{transcript}".strip() if text else transcript
        wanted: list[tuple[str, str, int]] = []
        if message.get("photo"):
            best = message["photo"][-1]
            wanted.append((best["file_id"], f"photo-{message.get('message_id', 0)}.jpg", int(best.get("file_size") or 0)))
        for key, default in ATTACHMENT_KINDS.items():
            item = message.get(key)
            if isinstance(item, dict) and item.get("file_id"):
                wanted.append((item["file_id"], item.get("file_name") or default, int(item.get("file_size") or 0)))
        paths = []
        for file_id, name, size in wanted:
            if size > MAX_DOWNLOAD:
                raise ValueError(f"{name} is over 20 MB, the most Telegram lets bots download. "
                                 "Put it in the workspace on your computer instead.")
            folder = UPLOADS_DIR / uuid.uuid4().hex[:12]
            folder.mkdir(parents=True, exist_ok=True)
            paths.append(str(await bot.download(file_id, folder / safe_name(name))))
        if paths:
            text = f"{text or 'Please look at the attached files.'}\n\nAttached files:\n" + "\n".join(f"- {p}" for p in paths)
        return text.strip()

    async def _transcribe(self, bot: Bot, voice: dict) -> str:
        from voice import stt
        if not stt.available()[0]:
            raise ValueError("Voice notes need speech recognition: add a Groq API key in Asrār → Settings → Models.")
        if int(voice.get("file_size") or 0) > MAX_DOWNLOAD:
            raise ValueError("That voice note is too long.")
        with tempfile.TemporaryDirectory(prefix="asrar-voice-") as folder:
            path = await bot.download(voice["file_id"], Path(folder) / "voice.ogg")
            content = path.read_bytes()
        try:
            transcript, _ = await stt.transcribe_file("voice.ogg", content, voice.get("mime_type") or "audio/ogg")
        except stt.SttError as exc:
            raise ValueError(str(exc)) from None
        if not transcript:
            raise ValueError("I couldn't make out any words in that voice note.")
        return transcript

    async def _on_button(self, bot: Bot, query: dict) -> None:
        user_id = (query.get("from") or {}).get("id")
        message = query.get("message") or {}
        chat_id = (message.get("chat") or {}).get("id")
        if not is_allowed(user_id):
            with suppress(Exception):
                await bot.call("answerCallbackQuery", callback_query_id=query.get("id"), text="Not allowed.")
            return
        match = re.fullmatch(r"([ah]):([0-9a-f]{16}):([ocd])", str(query.get("data") or ""))
        run = self._runs.get(chat_id)
        answered = False
        if match and run and run.conversation_id:
            kind, action_id, choice = match.groups()
            if kind == "a":
                answers = {"decision": {"o": approvals.ALLOW_ONCE, "c": approvals.ALLOW_CHAT, "d": approvals.DENY}[choice]}
            else:
                answers = {"handoff": approvals.HANDOFF_DONE if choice == "d" else approvals.HANDOFF_CANCEL}
            answered = approvals.answer(run.conversation_id, action_id, answers)
        with suppress(Exception):
            await bot.call("answerCallbackQuery", callback_query_id=query.get("id"),
                           text="Got it." if answered else "This question was already answered or has expired.")
        if not answered and message.get("message_id"):
            with suppress(Exception):
                await bot.call("editMessageReplyMarkup", chat_id=chat_id, message_id=message["message_id"],
                               reply_markup={"inline_keyboard": []})

    # ── one turn ────────────────────────────────────────────

    def _conversation(self, chat_id: int, text: str) -> str:
        conversation_id = (_load().get("chats") or {}).get(str(chat_id))
        if conversation_id and memory.get_conversation(conversation_id):
            return conversation_id
        first_line = text.split("\n\nAttached files:")[0]
        conversation_id = memory.create_conversation(title="Telegram · " + memory.auto_title(first_line, 40))
        data = _load()
        data.setdefault("chats", {})[str(chat_id)] = conversation_id
        _save(data)
        return conversation_id

    async def _turn(self, bot: Bot, run: ChatRun, text: str) -> None:
        from api.routes.chat import ChatRequest, turn_events
        from core import delivery

        chat_id = run.chat_id
        final, error, offered = "", None, []
        typing = asyncio.create_task(self._typing(bot, chat_id))
        try:
            run.conversation_id = self._conversation(chat_id, text)
            run.status_message = await self._send(bot, chat_id, "⏳ Working on it…", silent=True)
            request = ChatRequest(message=text, runtime="api", permission_mode=permission_mode())
            async with aclosing(turn_events(request, run.conversation_id)) as events:
                async for event in events:
                    if event.get("tool_start"):
                        run.step = describe_step(event["tool_start"], event.get("args") or {})
                        await self._progress(bot, run)
                    elif event.get("question_required"):
                        await self._ask(bot, run, event)
                    elif event.get("approval_resolved"):
                        await self._resolved(bot, run, event)
                    elif event.get("attachment"):
                        offered.append(event["attachment"])
                    elif event.get("token"):
                        final += event["token"]
                    if event.get("error"):
                        error = str(event["error"])
                    if event.get("done"):
                        final = event.get("response") or final
        except asyncio.CancelledError:
            error = "Stopped."
            raise
        except Exception as exc:
            logger.exception("telegram turn failed")
            error = f"{type(exc).__name__}: {exc}"
        finally:
            typing.cancel()
            if self._runs.get(chat_id) is run:
                self._runs.pop(chat_id, None)
            with suppress(Exception):
                await self._finish(bot, run, final, error, offered, delivery)

    async def _finish(self, bot: Bot, run: ChatRun, final: str, error: str | None, offered: list, delivery) -> None:
        chat_id = run.chat_id
        if run.status_message:
            with suppress(Exception):
                await bot.call("deleteMessage", chat_id=chat_id, message_id=run.status_message)
        for message_id in run.questions.values():
            with suppress(Exception):
                await bot.call("editMessageReplyMarkup", chat_id=chat_id, message_id=message_id,
                               reply_markup={"inline_keyboard": []})
        if final.strip():
            await self._reply(bot, chat_id, final)
        if error:
            await self._send(bot, chat_id, ("⏹ " if error == "Stopped." else "⚠️ ") + redact(error)[:1500])
        elif not final.strip():
            await self._send(bot, chat_id, "Done.")
        for item in offered:
            entry = delivery.resolve(str(item.get("id") or ""))
            if not entry:
                continue
            path = Path(entry["path"])
            if path.stat().st_size > MAX_UPLOAD:
                await self._send(bot, chat_id, f"{entry['name']} is over 50 MB; open it in the Asrār app.")
                continue
            try:
                await bot.upload("sendDocument", chat_id, "document", path)
            except (TelegramError, ConnectionError) as exc:
                await self._send(bot, chat_id, f"Couldn't send {entry['name']}: {redact(exc)}"[:500])

    async def _typing(self, bot: Bot, chat_id: int) -> None:
        with suppress(asyncio.CancelledError, Exception):
            while True:
                with suppress(TelegramError, ConnectionError):
                    await bot.call("sendChatAction", chat_id=chat_id, action="typing")
                await asyncio.sleep(4.5)

    async def _progress(self, bot: Bot, run: ChatRun) -> None:
        now = time.monotonic()
        if not run.status_message or now - run.last_progress < PROGRESS_SECONDS:
            return
        run.last_progress = now
        minutes, seconds = divmod(int(now - run.started), 60)
        with suppress(TelegramError, ConnectionError):
            await bot.call("editMessageText", chat_id=run.chat_id, message_id=run.status_message,
                           text=f"⏳ Working… {minutes}:{seconds:02d}\n{run.step}")

    async def _ask(self, bot: Bot, run: ChatRun, event: dict) -> None:
        action_id, kind = str(event.get("action_id") or ""), event.get("kind")
        summary = escape(str(event.get("summary") or ""), quote=False)
        if kind == "approval" and re.fullmatch(r"[0-9a-f]{16}", action_id):
            detail = str(event.get("detail") or "")
            text = f"🔐 <b>Asrār wants to use {escape(str(event.get('tool') or 'a tool'), quote=False)}</b>\n{summary}"
            if detail:
                text += f"\n<pre>{escape(detail[:1500], quote=False)}</pre>"
            labels = {option.get("label") for question in event.get("questions") or []
                      for option in question.get("options") or []}
            buttons = [[{"text": "Allow once", "callback_data": f"a:{action_id}:o"}],
                       [{"text": "Deny", "callback_data": f"a:{action_id}:d"}]]
            if approvals.ALLOW_CHAT in labels or not labels:  # left out for actions on Asrār itself
                buttons[0].append({"text": "Allow for this chat", "callback_data": f"a:{action_id}:c"})
        elif kind == "handoff" and re.fullmatch(r"[0-9a-f]{16}", action_id):
            text = f"🖐 <b>Asrār needs you to do a step in the browser window on your computer.</b>\n{summary}"
            buttons = [[{"text": "Done, continue", "callback_data": f"h:{action_id}:d"},
                        {"text": "Cancel", "callback_data": f"h:{action_id}:c"}]]
        else:
            fields = ", ".join(str(item.get("question") or "") for item in event.get("questions") or [])[:300]
            text = (f"📝 <b>Asrār needs some details to continue</b>{': ' + escape(fields, quote=False) if fields else ''}.\n"
                    f"{summary}\nFor your safety, answer this in the Asrār app on your computer. "
                    "The task waits until you do, or send /stop.")
            buttons = None
        message_id = await self._send(bot, run.chat_id, text, html=True, buttons=buttons)
        if message_id and buttons:
            run.questions[action_id] = message_id

    async def _resolved(self, bot: Bot, run: ChatRun, event: dict) -> None:
        message_id = run.questions.pop(str(event.get("action_id") or ""), None)
        if not message_id:
            return
        label = {"allow": "✅ Allowed once", "allow_chat": "✅ Allowed for this chat", "deny": "🚫 Denied",
                 "answered": "✅ Answered"}.get(str(event.get("decision")), "Answered")
        with suppress(TelegramError, ConnectionError):
            await bot.call("editMessageReplyMarkup", chat_id=run.chat_id, message_id=message_id,
                           reply_markup={"inline_keyboard": [[{"text": label, "callback_data": "x"}]]})

    # ── outgoing ────────────────────────────────────────────

    async def _send(self, bot: Bot, chat_id: int, text: str, *, html: bool = False, buttons=None,
                    silent: bool = False) -> int | None:
        params = {"chat_id": chat_id, "text": text[:4096], "disable_notification": silent or None,
                  "link_preview_options": {"is_disabled": True}}
        if html:
            params["parse_mode"] = "HTML"
        if buttons:
            params["reply_markup"] = {"inline_keyboard": buttons}
        try:
            sent = await bot.call("sendMessage", **params)
        except TelegramError as exc:
            if not html or exc.code != 400:
                raise
            params.pop("parse_mode")
            params["text"] = re.sub(r"<[^>]+>", "", text).replace("&lt;", "<").replace("&gt;", ">").replace("&amp;", "&")[:4096]
            sent = await bot.call("sendMessage", **params)
        return (sent or {}).get("message_id")

    async def _reply(self, bot: Bot, chat_id: int, markdown: str) -> None:
        for chunk in split_markdown(markdown):
            try:
                await bot.call("sendMessage", chat_id=chat_id, text=to_html(chunk), parse_mode="HTML",
                               link_preview_options={"is_disabled": True})
            except TelegramError as exc:
                if exc.code != 400:
                    raise
                await bot.call("sendMessage", chat_id=chat_id, text=chunk[:4096],
                               link_preview_options={"is_disabled": True})

    # ── settings (used by the API) ──────────────────────────

    def status(self) -> dict:
        bot_token, source = token()
        data = _load()
        pair = _active_pairing(data)
        username = (self.bot_info or {}).get("username")
        if not self._started:
            self.state, self.detail = self._idle_state()
        return {
            "enabled": enabled(),
            "state": self.state,
            "detail": self.detail,
            "token_source": source,
            "bot": {"username": username, "name": (self.bot_info or {}).get("first_name"),
                    "link": f"https://t.me/{username}" if username else None} if self.bot_info else None,
            "users": users(),
            "permission_mode": permission_mode(),
            "pairing": {
                "code": pair["code"],
                "expires_at": datetime.fromtimestamp(float(pair["expires"])).replace(microsecond=0).isoformat(),
                "link": f"https://t.me/{username}?start={pair['code']}" if username else None,
            } if pair else None,
            "running": [{"chat_id": run.chat_id, "conversation_id": run.conversation_id, "step": run.step,
                         "seconds": int(time.monotonic() - run.started)} for run in self._runs.values()],
            "proxy": bool(os.environ.get("TELEGRAM_PROXY", "").strip()),
            "configured": bool(bot_token),
        }

    async def set_token(self, value: str | None) -> dict:
        value = (value or "").strip()
        if value and not TOKEN_PATTERN.fullmatch(value):
            raise ValueError("That doesn't look like a bot token (it looks like 123456789:AA…). Copy it from @BotFather.")
        if value:
            try:
                await Bot(value, self._http()).call("getMe")
            except TelegramError as exc:
                if exc.code in (401, 404):
                    raise ValueError("Telegram doesn't recognise that token. Copy it again from @BotFather.") from None
            except ConnectionError:
                pass  # saved anyway; the status shows Telegram can't be reached
        previous = _load().get("token")
        if value != previous:
            _update(token=value or None, offset=None)
        await self.restart()
        return self.status()

    async def set_options(self, *, enabled_value: bool | None = None, mode: str | None = None) -> dict:
        if mode is not None and mode not in PERMISSION_MODES:
            raise ValueError(f"Unknown permission mode {mode!r}.")
        changes = {}
        if mode is not None:
            changes["permission_mode"] = mode
        if enabled_value is not None:
            changes["enabled"] = bool(enabled_value)
        if changes:
            _update(**changes)
        if enabled_value is not None:
            await self.restart()
        return self.status()

    def new_pairing(self) -> dict:
        code = f"{secrets.randbelow(10 ** 8):08d}"
        _update(pair={"code": code, "expires": time.time() + PAIR_MINUTES * 60, "attempts": 0})
        return self.status()

    def cancel_pairing(self) -> dict:
        _update(pair=None)
        return self.status()

    def remove_user(self, user_id: int) -> dict:
        data = _load()
        if str(user_id) not in (data.get("users") or {}):
            if user_id in _env_users():
                raise ValueError("This account is allowed by TELEGRAM_ALLOWED_USERS in .env; remove it there.")
            raise KeyError(user_id)
        data["users"].pop(str(user_id))
        (data.get("chats") or {}).pop(str(user_id), None)
        _save(data)
        return self.status()


bridge = TelegramBridge()
