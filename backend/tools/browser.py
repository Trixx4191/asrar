"""A real browser for the agent: open pages, read them, click, type, and test.

Uses Playwright with the system's Chromium (or Playwright's own, if installed).
Each chat gets its own browser profile, so cookies and sign-ins never leak
between chats or into the user's own browser. Pages are read as an
accessibility snapshot whose elements carry refs (e5, e12…); actions target
those refs, the same way Playwright's own agent tooling works.

Two tools use this module:
  browser          looks: navigate, snapshot, screenshot, console, network, tabs, wait
  browser_action   acts:  click, type, press, select, hover, drag, upload, evaluate, resize, dialog

It works the page like a person (see tools/pointer.py, after OpenAI's Skydive):
the pointer travels to what it clicks, keys are pressed one by one, the wheel
scrolls, links on the page are followed by clicking them, and after every step
the page is watched until it settles and the agent is told what changed. When
the model can see images it also gets a screenshot of the page after each step
(take_view), so it sees what a person would see, and can click by x/y.
"""
from __future__ import annotations

import asyncio
import base64
import contextvars
import difflib
import os
import re
import shutil
import tempfile
import time
from dataclasses import dataclass, field
from pathlib import Path
from urllib.parse import urlsplit

from core import low_memory, vault
from tools import forms, pointer

# Set by the agent loop when the model on duty can see images: the browser then
# keeps a screenshot of the page after each step for take_view().
VISION: contextvars.ContextVar[bool] = contextvars.ContextVar("browser_vision", default=False)
VIEW_QUALITY = 60

SNAPSHOT_LIMIT = 24_000
TEXT_LIMIT = 12_000
DOWNLOAD_DIR = Path(__file__).resolve().parents[1].parent / "data" / "tool-output" / "browser-downloads"
# Cookies and local storage shared by every chat when "remember sign-ins" is on,
# so an account created or signed into once stays signed in.
PROFILE_PATH = Path(os.environ.get("ASRAR_BROWSER_PROFILE")
                    or Path(__file__).resolve().parents[1].parent / "data" / "browser-profile.json")
ACTION_TIMEOUT_MS = 10_000
NAVIGATION_TIMEOUT_MS = 30_000
IDLE_CLOSE_SECONDS = 30 * 60
FETCH_PATIENCE = 2.5  # seconds a step waits for a fetch it started
PRESETS = {"mobile": (390, 844), "tablet": (820, 1180), "desktop": (1280, 800)}


class BrowserError(RuntimeError):
    pass


def chromium_path() -> str | None:
    configured = os.environ.get("ASRAR_BROWSER_PATH")
    if configured:
        return shutil.which(configured) or (configured if Path(configured).is_file() else None)
    for name in ("chromium", "chromium-browser", "google-chrome", "google-chrome-stable", "microsoft-edge", "brave-browser"):
        found = shutil.which(name)
        if found:
            return found
    for candidate in ("/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
                      r"C:\Program Files\Google\Chrome\Application\chrome.exe",
                      r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe"):
        if Path(candidate).is_file():
            return candidate
    return None  # Playwright's own download, if the user ran `playwright install chromium`


def available() -> tuple[bool, str]:
    try:
        import playwright  # noqa: F401
    except ImportError:
        return False, "The browser needs Playwright: run `venv/bin/pip install playwright` in the Asrār folder."
    return True, ""


def check_url(url: str, workspace: Path | None = None) -> str:
    url = (url or "").strip()
    if re.fullmatch(r"(localhost|127\.0\.0\.1|\[::1\]|0\.0\.0\.0)(:\d+)?(/.*)?", url):
        url = "http://" + url
    elif workspace and url and "://" not in url and not url.startswith("/") and (Path(workspace) / url).is_file():
        url = str((Path(workspace) / url).resolve())  # a workspace file like index.html, not a site
    elif re.fullmatch(r"(www\.)?[a-z0-9-]+(\.[a-z0-9-]+)*\.[a-z]{2,}(:\d+)?(/\S*)?", url, re.I):
        url = "https://" + url  # a bare address like medium.com
    parts = urlsplit(url)
    if parts.scheme in {"http", "https"} and parts.hostname:
        if parts.username or parts.password:
            raise BrowserError("Put sign-in details in the page, not in the URL.")
        return url
    if parts.scheme == "file" or (not parts.scheme and url.startswith("/")):
        path = Path(parts.path if parts.scheme else url).resolve()
        if workspace and not path.is_relative_to(Path(workspace).resolve()):
            raise BrowserError("Only files inside the workspace can be opened in the browser.")
        return path.as_uri()
    if parts.scheme == "about" and url == "about:blank":
        return url
    raise BrowserError("Open http, https, or a file in the workspace.")


@dataclass
class Session:
    context: object
    pages: list = field(default_factory=list)
    current: int = 0
    console: list = field(default_factory=list)
    network: list = field(default_factory=list)
    dialogs: list = field(default_factory=list)
    dialog_policy: str = "accept"
    last_used: float = field(default_factory=time.monotonic)
    profile: str = ""
    downloads: list = field(default_factory=list)      # {path, name} saved from the page
    downloads_reported: int = 0                         # how many have been handed back
    downloads_pending: int = 0                          # downloads still saving
    secrets: list = field(default_factory=list)         # vault values typed here; scrubbed from output
    writes: list = field(default_factory=list)          # POST/PUT/PATCH the page sent to its own site
    remember: bool = False                              # save sign-ins to the shared profile
    headed: bool = False                                # its window is on screen
    cursors: dict = field(default_factory=dict)         # id(page) -> where the pointer is
    watch: dict = field(default_factory=dict)           # id(page) -> (document id, input count) after our last step
    nav: dict = field(default_factory=dict)             # id(page) -> [started, finished] of a navigation in flight
    fetching: dict = field(default_factory=dict)        # id(page) -> {id(request): started} fetch/XHR in flight
    view: dict | None = None                            # the latest screenshot for the model (take_view)
    handed_over: bool = False                           # the user was asked to use the window
    save_task: object = None                            # a background save of sign-ins on its way
    restored: int = 0                                   # fields carried into a shown window
    crashed: set = field(default_factory=set)           # id(page) of tabs whose renderer died
    snaps: dict = field(default_factory=dict)           # id(page) -> (document id, snapshot) the model last saw
    notice: str = ""                                    # to tell the model with the next result
    refound: list = field(default_factory=list)         # refs the page redrew, found again by role and name

    @property
    def page(self):
        if not self.pages:
            raise BrowserError("No page is open. Use navigate first.")
        return self.pages[self.current]


class BrowserManager:
    def __init__(self):
        self._playwright = None
        self._browser = None
        self._lock = asyncio.Lock()
        self.sessions: dict[str, Session] = {}
        self.headed = os.environ.get("ASRAR_BROWSER_HEADED", "") == "1"
        self._launched_headed: bool | None = None
        self._visible_browser = None   # a window opened for one chat's hand-off while the main browser is hidden

    @staticmethod
    def _prefs():
        try:
            from core.preferences import load_preferences
            return load_preferences()
        except Exception:
            return None

    def wants_headed(self) -> bool:
        prefs = self._prefs()
        return self.headed or bool(getattr(prefs, "browser_visible", False))

    def remembers_logins(self) -> bool:
        prefs = self._prefs()
        return bool(getattr(prefs, "browser_remember_logins", True)) if prefs is not None else True

    async def _ensure_browser(self):
        if self._browser and self._browser.is_connected():
            # The "show the browser" setting changed: relaunch once no chat is using it.
            if self._launched_headed == self.wants_headed() or self.sessions:
                return self._browser
            try:
                await self._browser.close()
            except Exception:
                pass
            self._browser = None
        headed = self.wants_headed()
        self._browser = await self._launch(headed)
        self._launched_headed = headed
        return self._browser

    async def _launch(self, headed: bool):
        ok, message = available()
        if not ok:
            raise BrowserError(message)
        from playwright.async_api import async_playwright
        if self._playwright is None:
            self._playwright = await async_playwright().start()
        args = ["--no-first-run", "--no-default-browser-check", "--disable-dev-shm-usage"]
        launch_kwargs = {}
        # Route the whole browser through Tor when the user asked for it, so .onion
        # sites load and clearnet browsing is anonymised. (Chromium does remote DNS
        # over SOCKS5, so hidden services resolve.)
        try:
            from core import tor
            if tor.route_all():
                launch_kwargs["proxy"] = {"server": tor.proxy_url()}
        except Exception:
            pass
        try:
            return await self._playwright.chromium.launch(
                executable_path=chromium_path(), headless=not headed, args=args, **launch_kwargs)
        except Exception as exc:
            raise BrowserError(
                "Could not start a browser. Install Chromium or Chrome, or run "
                "`venv/bin/python -m playwright install chromium`. (" + str(exc).splitlines()[0][:200] + ")") from exc

    async def show(self, key: str) -> "Session":
        """Put this chat's browser on screen so the user can take over a step
        (a CAPTCHA, a verification code). A hidden browser is reopened in a
        window with the same cookies and tabs; other chats keep theirs."""
        async with self._lock:
            item = self.sessions.get(key)
            if item is None:
                raise BrowserError("No browser is open in this chat.")
            if item.headed:
                return item
            if self._launched_headed and self._browser and self._browser.is_connected():
                browser = self._browser
            else:
                if not (self._visible_browser and self._visible_browser.is_connected()):
                    self._visible_browser = await self._launch(True)
                browser = self._visible_browser
            state = await item.context.storage_state()
            urls = [page.url for page in item.pages]
            # What was typed into each page and where it was scrolled, so the
            # window opens where the agent left off instead of on blank forms.
            typed = []
            for page in item.pages:
                try:
                    typed.append(await page.evaluate(_CARRY_JS))
                except Exception:
                    typed.append(None)
            context = await browser.new_context(viewport={"width": 1280, "height": 800}, accept_downloads=True,
                                                ignore_https_errors=False, storage_state=state)
            context.set_default_timeout(ACTION_TIMEOUT_MS)
            context.set_default_navigation_timeout(NAVIGATION_TIMEOUT_MS)
            await self._watch(context, headed=True)
            shown = Session(context=context, dialog_policy=item.dialog_policy, profile=item.profile,
                            downloads=item.downloads, downloads_reported=item.downloads_reported,
                            secrets=item.secrets, remember=item.remember, headed=True)
            context.on("page", lambda page: self._attach(shown, page))
            for index, url in enumerate(urls or ["about:blank"]):
                page = await context.new_page()
                self._attach(shown, page)
                if url.startswith(("http://", "https://", "file://")):
                    try:
                        await page.goto(url, wait_until="domcontentloaded")
                        saved = typed[index] if index < len(typed) else None
                        if saved and page.url == url:
                            shown.restored += int(await page.evaluate(_RESTORE_JS, saved) or 0)
                    except Exception:
                        pass  # the user can still reload it themselves
            shown.current = min(item.current, len(shown.pages) - 1)
            self.sessions[key] = shown
        try:
            await item.context.close()
        except Exception:
            pass
        return shown

    @staticmethod
    def _alive(item: Session) -> bool:
        browser = getattr(item.context, "browser", None)
        try:
            return browser is None or browser.is_connected()
        except Exception:
            return False

    async def session(self, key: str) -> Session:
        lost: list[str] = []
        async with self._lock:
            existing = self.sessions.get(key)
            if existing and self._alive(existing):
                existing.last_used = time.monotonic()
                return existing
            if existing:  # its browser was killed (out of memory) or crashed: start again with the sign-ins
                self.sessions.pop(key, None)
                lost = [page.url for page in existing.pages if page.url.startswith(("http://", "https://", "file://"))]
            item = await self._new_session(key)
        for url in lost:
            page = await item.context.new_page()
            try:
                await page.goto(url, wait_until="domcontentloaded")
            except Exception:
                pass
        if lost:
            item.current = 0
            item.notice = ("The browser had closed unexpectedly (usually the computer running low on memory); it was "
                           f"reopened with your sign-ins at {lost[0]}. Anything typed and not saved is gone: check "
                           "the page before going on." + await asyncio.to_thread(low_memory.note))
        return item

    async def recover(self, item: Session) -> None:
        """A tab whose renderer died (Chrome's "Aw, Snap!" page): reload it in a
        fresh tab, the way a person presses Reload, so the work can go on."""
        old = item.page
        index, url = item.current, old.url
        item.crashed.discard(id(old))
        try:
            await old.close()
        except Exception:
            pass
        if old in item.pages:
            item.pages.remove(old)
        fresh = await item.context.new_page()
        await asyncio.sleep(0)
        self._attach(item, fresh)
        item.pages.remove(fresh)
        index = min(index, len(item.pages))
        item.pages.insert(index, fresh)
        item.current = index
        if url.startswith(("http://", "https://", "file://")):
            try:
                await fresh.goto(url, wait_until="domcontentloaded")
                await _settle(item, fresh, cap=6.0)
            except Exception:
                pass
        item.notice = (f"The tab had crashed (Chromium closes tabs when the computer runs low on memory) and was "
                       f"reloaded at {url}. Anything typed there and not saved is gone: check the page before going on."
                       + await asyncio.to_thread(low_memory.note))

    async def _new_session(self, key: str) -> Session:
        browser = await self._ensure_browser()
        remember = self.remembers_logins()
        context = await browser.new_context(viewport={"width": 1280, "height": 800}, accept_downloads=True,
                                             ignore_https_errors=False,
                                             storage_state=str(PROFILE_PATH) if remember and PROFILE_PATH.exists() else None)
        context.set_default_timeout(ACTION_TIMEOUT_MS)
        context.set_default_navigation_timeout(NAVIGATION_TIMEOUT_MS)
        await self._watch(context, headed=bool(self._launched_headed))
        item = Session(context=context)
        item.remember = remember
        item.headed = bool(self._launched_headed)
        context.on("page", lambda page: self._attach(item, page))
        self.sessions[key] = item
        return item

    @staticmethod
    async def _watch(context, *, headed: bool) -> None:
        """Every page watches itself for changes and real input; a window the
        user can see also shows the agent's pointer and clicks."""
        try:
            await context.add_init_script(pointer.WATCH_JS)
            if headed:
                await context.add_init_script(pointer.cursor_js())
        except Exception:
            pass  # the browser still works, it just can't tell what changed

    async def save_logins(self, item: Session) -> None:
        """Keep this chat's sign-ins for the next chat (owner-only file)."""
        if not getattr(item, "remember", False):
            return
        try:
            state = await item.context.storage_state()
            PROFILE_PATH.parent.mkdir(parents=True, exist_ok=True)
            tmp = PROFILE_PATH.with_suffix(".tmp")
            fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
            with os.fdopen(fd, "w") as handle:
                import json
                json.dump(state, handle)
            os.replace(tmp, PROFILE_PATH)
        except Exception:
            pass  # a closed context or full disk shouldn't fail the action

    def save_logins_soon(self, item: Session, delay: float = 1.5) -> None:
        """Save sign-ins in the background a moment after the latest step, so a
        click doesn't wait half a second on writing the profile. Closing the
        browser still saves at once."""
        if not getattr(item, "remember", False):
            return
        if item.save_task is not None and not item.save_task.done():
            return  # one is already on its way and will pick up this step's cookies

        async def later():
            await asyncio.sleep(delay)
            await self.save_logins(item)

        item.save_task = asyncio.create_task(later())

    async def forget_logins(self) -> None:
        for item in list(self.sessions.values()):
            item.remember = False
            try:
                await item.context.clear_cookies()
            except Exception:
                pass
        PROFILE_PATH.unlink(missing_ok=True)

    async def _save_download(self, item: Session, download) -> None:
        """Save a file the page downloaded, so the agent can hand it to the user."""
        try:
            DOWNLOAD_DIR.mkdir(parents=True, exist_ok=True)
            name = download.suggested_filename or "download"
            target = DOWNLOAD_DIR / name
            # Avoid clobbering a previous download of the same name.
            if target.exists():
                stem, suffix = target.stem, target.suffix
                target = DOWNLOAD_DIR / f"{stem}-{int(time.time())}{suffix}"
            await download.save_as(str(target))
            item.downloads.append({"path": str(target), "name": name})
        except Exception:
            pass  # a cancelled/failed download shouldn't break the action
        finally:
            item.downloads_pending = max(0, item.downloads_pending - 1)

    def _attach(self, item: Session, page) -> None:
        if page in item.pages:
            return
        item.pages.append(page)
        item.current = len(item.pages) - 1

        def on_download(download):
            item.downloads_pending += 1
            asyncio.create_task(self._save_download(item, download))

        page.on("download", on_download)

        def on_console(message):
            location = (message.location or {}).get("url", "")
            if _is_favicon(location):
                return  # a site without a favicon is not a page error
            item.console.append({"type": message.type, "text": message.text[:2000], "url": page.url,
                                 "location": location})
            del item.console[:-300]

        def on_error(error):
            item.console.append({"type": "pageerror", "text": str(error)[:2000], "url": page.url, "location": ""})

        def on_response(response):
            request = response.request
            if (request.method in {"POST", "PUT", "PATCH", "DELETE"} and request.resource_type in {"xhr", "fetch"}
                    and _same_site(response.url, page.url)):
                item.writes.append({"status": response.status, "method": request.method, "url": response.url[:300]})
                del item.writes[:-200]
            if response.status >= 400 and not _is_favicon(response.url):
                item.network.append({"status": response.status, "method": response.request.method,
                                     "url": response.url[:500], "type": response.request.resource_type})
                del item.network[:-300]

        # What's in flight, so settle() waits for a click's navigation or fetch.
        def is_navigation(request) -> bool:
            try:
                return request.is_navigation_request() and request.frame == page.main_frame
            except Exception:
                return False  # service-worker requests have no frame

        def on_request(request):
            key = id(page)
            if is_navigation(request):
                item.nav[key] = [time.monotonic(), None]
            elif request.resource_type in {"xhr", "fetch"}:
                item.fetching.setdefault(key, {})[id(request)] = time.monotonic()

        def on_request_done(request):
            key = id(page)
            if is_navigation(request):
                if key in item.nav:
                    item.nav[key][1] = time.monotonic()
            elif request.resource_type in {"xhr", "fetch"}:
                item.fetching.get(key, {}).pop(id(request), None)

        def on_document(_page):
            item.nav.pop(id(page), None)
            item.fetching[id(page)] = {}  # the old document's requests died with it

        def on_failed(request):
            on_request_done(request)
            item.network.append({"status": "failed", "method": request.method, "url": request.url[:500],
                                 "type": request.resource_type, "error": (request.failure or "")[:200]})

        async def on_dialog(dialog):
            item.dialogs.append({"type": dialog.type, "message": dialog.message[:500]})
            if item.dialog_policy == "dismiss":
                await dialog.dismiss()
            else:
                await dialog.accept()

        def on_close(_page):
            if page in item.pages:
                index = item.pages.index(page)
                item.pages.remove(page)
                if item.current >= index:
                    item.current = max(0, item.current - 1)

        page.on("console", on_console)
        page.on("pageerror", on_error)
        page.on("response", on_response)
        page.on("request", on_request)
        page.on("requestfinished", on_request_done)
        page.on("domcontentloaded", on_document)
        page.on("requestfailed", on_failed)
        page.on("dialog", on_dialog)
        page.on("close", on_close)
        page.on("crash", lambda _page: item.crashed.add(id(page)))

    async def page(self, key: str, *, create: bool = True):
        item = await self.session(key)
        if not item.pages and create:
            await item.context.new_page()  # attached by the "page" event
            await asyncio.sleep(0)
        if item.pages and id(item.page) in item.crashed:
            await self.recover(item)
        return item, item.page

    async def close(self, key: str | None = None) -> None:
        keys = [key] if key else list(self.sessions)
        for name in keys:
            item = self.sessions.pop(name, None)
            if item:
                if item.save_task is not None and not item.save_task.done():
                    item.save_task.cancel()  # saved right here instead
                await self.save_logins(item)
                try:
                    await item.context.close()
                except Exception:
                    pass
        visible = self._visible_browser
        if visible is not None and not any(getattr(s.context, "browser", None) is visible for s in self.sessions.values()):
            self._visible_browser = None
            try:
                await visible.close()
            except Exception:
                pass
        if not self.sessions and key is None:
            try:
                if self._browser:
                    await self._browser.close()
                if self._playwright:
                    await self._playwright.stop()
            except Exception:
                pass
            self._browser = self._playwright = None

    async def close_idle(self) -> None:
        now = time.monotonic()
        for name, item in list(self.sessions.items()):
            if now - item.last_used > IDLE_CLOSE_SECONDS:
                await self.close(name)


manager = BrowserManager()


# ----------------------------------------------------------------- helpers

def _locator(page, args: dict):
    ref = str(args.get("ref") or "").strip()
    if ref:
        if not re.fullmatch(r"[a-z]?\d+|f\d+e\d+", ref):
            raise BrowserError("Use a ref from the latest snapshot, such as e12.")
        return page.locator(f"aria-ref={ref}")
    if args.get("selector"):
        return page.locator(str(args["selector"])).first
    if args.get("role"):
        return _shown(page.get_by_role(str(args["role"]), name=args.get("name") or None))
    words = args.get("text") or args.get("name")
    if words:
        # What a person would go by: the words on it, its label, placeholder or tooltip.
        words = str(words)
        return _shown(page.get_by_text(words).or_(page.get_by_label(words)).or_(page.get_by_placeholder(words))
                      .or_(page.get_by_title(words)))
    raise BrowserError("Say which element: a ref from the snapshot (best), role and name, the words on it (text), "
                       "or a CSS selector.")


_SNAPSHOT_LINE = re.compile(r'^\s*- (?P<role>[\w-]+)(?: "(?P<name>(?:[^"\\]|\\.)*)")?')


async def _refind(page, item: Session | None, ref: str):
    """The element a redrawn ref stood for, found again the way a person would:
    by its role and name (or its words) in the snapshot the ref came from.
    Only when exactly one element on the page matches."""
    seen = item.snaps.get(id(page)) if item is not None else None
    line = next((row for row in (seen[1] if seen else "").splitlines() if f"[ref={ref}]" in row), None)
    match = _SNAPSHOT_LINE.match(line or "")
    if not match:
        return None
    candidates = []
    if match["name"]:
        candidates.append(page.get_by_role(match["role"], name=match["name"].replace('\\"', '"'), exact=True))
    words = re.search(r'\]: "?(.+?)"?$', line)
    if words and words.group(1).strip():
        candidates.append(page.get_by_text(words.group(1).strip(), exact=True))
    for candidate in candidates:
        try:
            candidate = candidate.filter(visible=True)
            if await candidate.count() == 1:
                return candidate.first
        except Exception:
            continue
    return None


async def _resolve(page, args: dict, item: Session | None = None):
    """The element to act on, for a step about to happen. A ref that's no longer
    on the page fails at once (refs come only from snapshots, so it won't come
    back), and words match what an element says before its label or tooltip,
    so "Book flights" means the todo, not the checkbox "Toggle Book flights"."""
    ref = str(args.get("ref") or "").strip()
    if ref:
        locator = _locator(page, args)
        if not await locator.count():
            again = await _refind(page, item, ref)
            if again is not None:  # the app redrew it (a rebuilt list): the same thing, by its name
                if item is not None:
                    item.refound.append(ref)
                return again
            raise BrowserError(f"{ref} is no longer on the page (it changed since that snapshot, e.g. the app redrew "
                               "it). Use a ref from the latest reply, or role and name, or the words on it.")
        return locator
    words = None if (args.get("selector") or args.get("role")) else (args.get("text") or args.get("name"))
    if words:
        words = str(words)
        for exact in (True, False):
            for kind in (page.get_by_text, page.get_by_label, page.get_by_placeholder, page.get_by_title):
                found = _shown(kind(words, exact=exact))
                if await found.count():
                    return found
    return _locator(page, args)  # not there yet: Playwright waits for it to appear


def _shown(locator):
    """The first match a person could see (a hidden copy of a menu or dialog doesn't count)."""
    try:
        return locator.filter(visible=True).first
    except TypeError:  # older Playwright
        return locator.first


def _local_page(url: str) -> bool:
    """A developer's own test site, where scripts may do anything."""
    parts = urlsplit(url or "")
    if parts.scheme in {"file", "about", "data", "blob"}:
        return True
    host = (parts.hostname or "").lower()
    return host in {"localhost", "127.0.0.1", "::1", "0.0.0.0"} or host.endswith((".localhost", ".test"))


# What a script must not do on a real website: there Asrār works the page like a
# person (real pointer and keys), never by script clicks, address jumps or sleeps.
_SCRIPT_ACTS = (
    (re.compile(r"\.click\s*\(|dispatchEvent\s*\(|new\s+(Mouse|Keyboard|Pointer|Input|Touch)Event\b"), "click or press things"),
    (re.compile(r"\.(submit|requestSubmit)\s*\("), "submit a form"),
    (re.compile(r"\blocation\s*(\.\s*href\s*)?=(?!=)|\blocation\s*\.\s*(assign|replace|reload)\s*\(|\bwindow\s*\.\s*open\s*\("
                r"|\bhistory\s*\.\s*(pushState|replaceState|back|forward|go)\s*\("), "change the address"),
    (re.compile(r"\bfetch\s*\(|XMLHttpRequest|sendBeacon\s*\(|\bimport\s*\("), "load pages behind the page's back"),
    (re.compile(r"\bset(Timeout|Interval)\s*\("), "sit and wait"),
    (re.compile(r"\.(value|checked|selected|selectedIndex|innerText|textContent|innerHTML|outerHTML)\s*=(?!=)"
                r"|execCommand\s*\(|\.(remove|append|prepend|replaceWith|insertAdjacentHTML)\s*\("), "change fields or the page directly"),
)


def _script_acts(script: str) -> str:
    return " and ".join(what for pattern, what in _SCRIPT_ACTS if pattern.search(script))


def _is_favicon(url: str) -> bool:
    return urlsplit(url or "").path.endswith("/favicon.ico")


def _site(url: str) -> str:
    host = (urlsplit(url).hostname or "").lower()
    parts = host.split(".")
    return ".".join(parts[-2:]) if len(parts) >= 2 and not re.fullmatch(r"[\d.]+", host) else host


def _same_site(url: str, page_url: str) -> bool:
    return bool(_site(url)) and _site(url) == _site(page_url)


def _writes_note(item: "Session", start: int) -> str:
    """What the page saved to its server since `start`, so the agent knows if
    answers really reached the site (many portals save only on Continue/Save)."""
    new = item.writes[start:]
    if not new:
        return ""
    ok = [w for w in new if isinstance(w["status"], int) and w["status"] < 400]
    bad = [w for w in new if w not in ok]
    note = f"The page sent {len(new)} save request(s) to its server"
    note += f": {len(ok)} succeeded" + (f", {len(bad)} failed (HTTP {', '.join(str(w['status']) for w in bad[:3])})" if bad else "")
    return note + "."


def _label(args: dict) -> str:
    named = args.get("element") or args.get("ref") or args.get("selector") or args.get("text") or args.get("name")
    if named:
        return str(named)
    if args.get("x") is not None and args.get("y") is not None:
        try:
            return f"at ({float(args['x']):.0f}, {float(args['y']):.0f})"
        except (TypeError, ValueError):
            pass
    if args.get("action") == "scroll":
        try:
            amount = float(args.get("amount") or 600)
        except (TypeError, ValueError):
            amount = 600
        return f"{abs(amount):.0f}px {'up' if amount < 0 else 'down'}"
    return "element"


async def _snapshot(page, limit: int = SNAPSHOT_LIMIT) -> str:
    try:
        text = await page.locator("body").aria_snapshot(mode="ai", timeout=ACTION_TIMEOUT_MS)
    except TypeError:  # older Playwright
        text = await page.locator("body").aria_snapshot()
    if len(text) > limit:
        text = text[:limit] + f"\n… snapshot cut at {limit} characters; use selector-scoped actions or evaluate for the rest."
    return text


FIND_LIMIT = 25


async def _find(page, words: str) -> str:
    """Elements whose role, name or text mention these words, anywhere on the
    page (off screen too), with refs to act on: a person's Ctrl+F, without
    reading the whole snapshot or running a script."""
    words = words.strip()
    if not words:
        raise BrowserError('Give the words to look for in text, such as "Add Pomona".')
    lines = (await _snapshot(page, limit=2_000_000)).splitlines()
    want = words.lower()
    found, seen = [], set()
    for index, line in enumerate(lines):
        if want not in line.lower():
            continue
        entry = line.strip()
        if "[ref=" not in line:  # plain text: name the element it's in
            for k in range(index - 1, -1, -1):
                if _indent(lines[k]) < _indent(line) and "[ref=" in lines[k]:
                    entry = f"{lines[k].strip()}  ⟶  {entry}"
                    break
        if entry not in seen:
            seen.add(entry)
            found.append(entry)
    if not found:
        return f"Nothing on {page.url} mentions {words!r} (the whole page was searched, including off screen)."
    more = (f"\n… and {len(found) - FIND_LIMIT} more: give more of the words to narrow it."
            if len(found) > FIND_LIMIT else "")
    return (f"Found {len(found)} on {page.url} (act on them by ref):\n" + "\n".join(found[:FIND_LIMIT]) + more)


async def _state(page, item: Session, *, snapshot: bool = True, changed_only: bool = False) -> str:
    title = ""
    try:
        title = await page.title()
    except Exception:
        pass
    lines = [f"Page: {page.url}", f"Title: {title}"]
    if len(item.pages) > 1:
        lines.append(f"Tabs: {len(item.pages)} (current {item.current + 1})")
    errors = [entry for entry in item.console if entry["type"] in {"error", "pageerror"}]
    if errors:
        lines.append(f"Console errors so far: {len(errors)} (use console to read them)")
    if item.dialogs:
        dialog = item.dialogs[-1]
        lines.append(f"Last dialog ({dialog['type']}): {dialog['message']}")
    if snapshot:
        full = await _snapshot(page)
        state = await pointer.page_state(page)
        doc = state["doc"] if state else ""
        seen = item.snaps.get(id(page))
        item.snaps[id(page)] = (doc, full)
        changes = _snapshot_changes(seen[1], full) if (changed_only and seen and doc and seen[0] == doc) else None
        lines.append(changes if changes is not None else "Snapshot:\n" + full)
    return "\n".join(lines)


_REF = re.compile(r"\[ref=([a-z]?\d+|f\d+e\d+)\]")


def _indent(line: str) -> int:
    return len(line) - len(line.lstrip(" "))


def _snapshot_changes(old: str, new: str) -> str | None:
    """The parts of the snapshot a step changed, each under the elements that
    hold it, so the model reads a few lines instead of the whole page again.
    None when so much changed that the whole snapshot is clearer."""
    if old == new:
        return "Snapshot: nothing in it changed since the last one (its refs still work)."
    before, after = old.splitlines(), new.splitlines()
    matcher = difflib.SequenceMatcher(None, before, after, autojunk=False)
    shown, printed, gone = [], set(), []
    refs_now = set(_REF.findall(new))
    lines_now = {line.strip() for line in after}
    for tag, i1, i2, j1, j2 in matcher.get_opcodes():
        if tag == "equal":
            continue
        for line in before[i1:i2]:
            ref = _REF.search(line)
            if (ref.group(1) not in refs_now) if ref else (line.strip() not in lines_now):
                gone.append(line.strip())
        if j2 <= j1:
            continue
        chain, level = [], _indent(after[j1])
        for k in range(j1 - 1, -1, -1):  # where it is: the elements around the change
            if _indent(after[k]) < level:
                chain.append(k)
                level = _indent(after[k])
                if level == 0:
                    break
        for k in [*reversed(chain), *range(j1, j2)]:
            if k not in printed:
                printed.add(k)
                shown.append(after[k])
    parts = shown or ["(nothing new appeared)"]
    if gone:
        parts.append("Gone from the page:")
        parts += [f"  {line}" for line in gone[:15]] + ([f"  … and {len(gone) - 15} more"] if len(gone) > 15 else [])
    body = "\n".join(parts)
    if len(body) > 0.6 * len(new):
        return None
    return ("Snapshot changes since the last step (refs shown here and in unchanged parts of earlier snapshots "
            "still work; `snapshot` shows the whole page):\n" + body)


def _screenshot_dir(workspace: Path | None) -> Path:
    base = Path(workspace) / ".asrar" / "screenshots" if workspace else Path(tempfile.gettempdir()) / "asrar-screenshots"
    base.mkdir(parents=True, exist_ok=True)
    return base


# ------------------------------------------------- working the page like a person

# Typed values and scroll position, carried into a window shown for a hand-off.
_CARRY_JS = r"""
() => ({
  scroll: [scrollX, scrollY],
  fields: [...document.querySelectorAll('input, textarea, select')].map(el => {
    const type = (el.type || '').toLowerCase();
    if (['file', 'submit', 'button', 'reset', 'image', 'hidden'].includes(type)) return null;
    return { tag: el.tagName, type, name: el.name || '', id: el.id || '', value: el.value, checked: !!el.checked };
  })
})
"""

_RESTORE_JS = r"""
(saved) => {
  const els = [...document.querySelectorAll('input, textarea, select')];
  let restored = 0;
  (saved.fields || []).forEach((f, i) => {
    const el = els[i];
    if (!f || !el || el.tagName !== f.tag || (el.name || '') !== f.name || (el.id || '') !== f.id) return;
    if (f.type === 'checkbox' || f.type === 'radio') {
      if (el.checked !== f.checked) { el.checked = f.checked; el.dispatchEvent(new Event('change', { bubbles: true })); restored++; }
      return;
    }
    if (el.value === f.value) return;
    const setter = Object.getOwnPropertyDescriptor(Object.getPrototypeOf(el), 'value')?.set;
    setter ? setter.call(el, f.value) : (el.value = f.value);
    el.dispatchEvent(new Event('input', { bubbles: true }));
    el.dispatchEvent(new Event('change', { bubbles: true }));
    restored++;
  });
  if (saved.scroll) scrollTo(saved.scroll[0], saved.scroll[1]);
  return restored;
}
"""

# The index (among a[href]) of a visible link on this page to `target`, or -1.
_FOLLOW_JS = r"""
(target) => {
  const keep = /#./.test(target);  // a single-page app's #route counts
  const norm = u => { try { const x = new URL(u, location.href); if (!keep) x.hash = ''; return x.href.replace(/\/$/, ''); } catch (e) { return ''; } };
  const want = norm(target);
  if (!want || norm(location.href) === want) return -1;
  const links = [...document.querySelectorAll('a[href]')];
  for (let i = 0; i < links.length; i++) {
    const a = links[i];
    if (norm(a.href) !== want || a.target === '_blank' || a.hasAttribute('download')) continue;
    const r = a.getBoundingClientRect(), s = getComputedStyle(a);
    if (r.width >= 2 && r.height >= 2 && s.visibility !== 'hidden' && s.display !== 'none') return i;
  }
  return -1;
}
"""


def _norm_url(url: str) -> str:
    return (url or "").split("#", 1)[0].rstrip("/")


def _busy(item: Session, page) -> bool:
    """A navigation or fetch the page started is still in flight."""
    now = time.monotonic()
    nav = item.nav.get(id(page))
    if nav:
        started, finished = nav
        if finished is None and now - started < NAVIGATION_TIMEOUT_MS / 1000:
            return True
        if finished is not None and now - finished < 1.5:  # response in, document not committed yet
            return True
    # A fetch the step started is waited for; one open longer than this is a
    # long poll or a stream, and is not.
    return any(now - started < FETCH_PATIENCE for started in item.fetching.get(id(page), {}).values())


async def _settle(item: Session, page, cap: float = 4.0) -> dict:
    return await pointer.settle(page, lambda: _busy(item, page), cap=cap)


def _xy(args: dict, prefix: str = "") -> tuple[float, float] | None:
    x, y = args.get(prefix + "x"), args.get(prefix + "y")
    if x is None and y is None:
        return None
    try:
        return float(x), float(y)
    except (TypeError, ValueError):
        raise BrowserError(f"Give both {prefix}x and {prefix}y: a point on the page's screenshot, in pixels.")


def _check_point(page, point: tuple[float, float]) -> tuple[float, float]:
    size = page.viewport_size or {"width": 1280, "height": 800}
    x, y = point
    if not (0 <= x <= size["width"] and 0 <= y <= size["height"]):
        raise BrowserError(f"({x:.0f}, {y:.0f}) is outside the visible page ({size['width']}×{size['height']}). "
                           "Scroll first, then use a point from the new screenshot.")
    return point


async def _stable_box(locator, tries: int = 5) -> dict | None:
    """The element's box once it has stopped moving (smooth scrolling, animations)."""
    box = await locator.bounding_box()
    for _ in range(tries):
        await asyncio.sleep(0.05)
        again = await locator.bounding_box()
        if box is None or again is None:
            return again
        if abs(again["x"] - box["x"]) < 1 and abs(again["y"] - box["y"]) < 1:
            return again
        box = again
    return box


async def _bring_into_view(page, item: Session, locator) -> dict | None:
    """Scroll an element into view the way a person does: the wheel, over the page."""
    size = page.viewport_size or {"width": 1280, "height": 800}
    box = await locator.bounding_box()
    for _ in range(4):
        if box is None:
            return None
        cx, cy = box["x"] + box["width"] / 2, box["y"] + box["height"] / 2
        if 4 <= cx <= size["width"] - 4 and 4 <= cy <= size["height"] - 4:
            return await _stable_box(locator)
        cursor = item.cursors.get(id(page))
        if cursor is None or not (0 <= cursor[0] <= size["width"] and 0 <= cursor[1] <= size["height"]):
            item.cursors[id(page)] = cursor = await pointer.move(page, cursor, size["width"] * 0.5, size["height"] * 0.5)
        dx = cx - size["width"] * 0.5 if not 4 <= cx <= size["width"] - 4 else 0.0
        await pointer.wheel(page, cy - size["height"] * 0.45, dx)
        await asyncio.sleep(0.12)
        moved = await locator.bounding_box()
        if moved and abs(moved["y"] - box["y"]) < 1 and abs(moved["x"] - box["x"]) < 1:
            break  # the wheel doesn't scroll it (an inner panel): fall back below
        box = moved
    await locator.scroll_into_view_if_needed(timeout=ACTION_TIMEOUT_MS)
    return await _stable_box(locator)


async def _aim(page, item: Session, locator) -> tuple[float, float] | None:
    """Where to put the pointer to click this element: a point inside it that a
    click would really reach. None means let Playwright do it (hidden, disabled,
    covered or moving elements), which waits and explains failures."""
    try:
        await locator.wait_for(state="visible", timeout=2500)
        if not await locator.is_enabled():
            return None
        box = await _bring_into_view(page, item, locator)
    except Exception:
        return None
    if not box or box["width"] < 1 or box["height"] < 1:
        return None
    for x, y in (pointer.point_in(box), (box["x"] + box["width"] / 2, box["y"] + box["height"] / 2)):
        try:
            if not await locator.evaluate(pointer.COVER_JS, [x, y]):
                return x, y
        except Exception:
            return x, y
    return None


async def _click_at(page, item: Session, x: float, y: float, **options) -> None:
    item.cursors[id(page)] = await pointer.click(page, item.cursors.get(id(page)), x, y, **options)


async def _follow_link(page, item: Session, url: str) -> bool:
    """Open `url` by clicking the page's own link to it, if there is one in
    view or nearby, instead of loading the address (a person clicks links)."""
    if not (page.url.startswith(("http://", "https://")) and url.startswith(("http://", "https://"))):
        return False
    try:
        index = await page.evaluate(_FOLLOW_JS, url)
        if index is None or index < 0:
            return False
        link = page.locator("a[href]").nth(int(index))
        if _norm_url(await link.evaluate("a => a.href")) != _norm_url(url):
            return False  # shadow DOM made the indexes differ: don't click the wrong link
        aim = await _aim(page, item, link)
        if aim is None:
            return False
        before = page.url
        await _click_at(page, item, *aim)
        await _settle(item, page, cap=8.0)
    except Exception:
        return False
    return _norm_url(page.url) != _norm_url(before)


async def _user_activity(item: Session, page) -> str:
    """In a window the user can see: did they click, type or scroll in it since
    the agent's last step? Then the agent should stop and ask (the user always
    comes first). Resets the baseline either way."""
    if not item.headed:
        return ""
    seen = item.watch.get(id(page))
    state = await pointer.page_state(page)
    if state is None:
        return ""
    item.watch[id(page)] = (state["doc"], state["input"])
    if item.handed_over:  # they were asked to use the window: that's expected
        item.handed_over = False
        return ""
    if seen is None:
        return ""
    doc, count = seen
    if (state["doc"] == doc and state["input"] > count) or (state["doc"] != doc and state["input"] > 0):
        verb = {"mousedown": "clicked", "keydown": "typed", "wheel": "scrolled",
                "touchstart": "touched the page"}.get(state.get("lastInput"), "used the page")
        return f"they {verb} in it"
    return ""


async def _after_step(item: Session) -> None:
    """After every step: remember the input baseline and, when the model can
    see, keep a screenshot of what the page looks like now."""
    if not item.pages:
        return
    page = item.page
    state = await pointer.page_state(page)
    cursor = item.cursors.get(id(page))
    if item.headed and cursor and state is not None and item.watch.get(id(page), ("",))[0] != state["doc"]:
        try:  # a new page doesn't know where the pointer is until it moves: show it where it is
            await page.mouse.move(*cursor)
        except Exception:
            pass
    if state is not None:
        item.watch[id(page)] = (state["doc"], state["input"])
    if not VISION.get():
        return
    try:
        data = await page.screenshot(type="jpeg", quality=VIEW_QUALITY, scale="css", timeout=5000)
    except Exception:
        item.view = None
        return
    size = page.viewport_size or {}
    item.view = {"media_type": "image/jpeg", "data": base64.b64encode(data).decode("ascii"),
                 "url": page.url, "width": size.get("width"), "height": size.get("height")}


def take_view(key: str) -> dict | None:
    """The screenshot from this chat's latest browser step, once: {media_type,
    data (base64), url, width, height}. None when there is none."""
    item = manager.sessions.get(key)
    if item is None:
        return None
    view, item.view = item.view, None
    return view


def _change_note(before_page, before_url: str, before: dict | None, item: Session, state: dict) -> str:
    """What the step changed, as a person watching the screen would notice."""
    page = item.page
    if page is not before_page:
        return f"A new tab opened: {page.url}."
    if page.url.rstrip("/") != (before_url or "").rstrip("/"):  # including #/routes of single-page apps
        return f"The page went to {page.url}."
    if before is None or not state.get("doc"):
        return ""
    if state["doc"] != before.get("doc"):
        return "The page reloaded."
    if state.get("mutations", 0) > before.get("mutations", 0) or state.get("fields") != before.get("fields"):
        return "The page changed." + ("" if state.get("settled", True) else " It is still changing.")
    if state.get("editing"):
        return "The cursor is in that field now."
    return "Nothing on the page changed: the step may have missed. Look again before repeating it."


SELECT_ALL = "ControlOrMeta+A"


_READ_FOCUSED_JS = r"""
() => {
  const a = document.activeElement;
  if (!a) return null;
  if ('value' in a && /^(INPUT|TEXTAREA|SELECT)$/.test(a.tagName)) return a.value;
  return a.isContentEditable ? a.innerText : null;
}
"""


async def _read_back(page, locator, secret: bool) -> str:
    """What the field holds now, as a person would see it after typing."""
    value = None
    try:
        value = await page.evaluate(_READ_FOCUSED_JS)
        if value is None and locator is not None:
            value = await locator.input_value(timeout=1000)
    except Exception:
        pass
    if value is None:
        return ""
    if secret:
        return "The field is filled in (the secret is hidden)."
    shown = value if len(value) <= 160 else value[:157] + "…"
    return f"The field now reads {shown!r}."


async def _type(page, item: Session, args: dict, action: str) -> str:
    """type: click into the field, select what's there, and press the keys, as a
    person does. fill: set the whole value at once (like pasting). Returns what
    the field reads afterwards."""
    point = _xy(args)
    raw = args.get("text_value")
    if raw is None:
        raw = args.get("value")
    located = any(args.get(name) for name in ("ref", "selector", "role", "name")) or point is not None
    if raw is None and args.get("text") is not None and located:
        raw = args["text"]  # models often put the words to type in `text`; the field is already named
        args = {**args, "text": None}
    if raw is None:
        raise BrowserError("Give the words to type in text_value (text_value=\"\" clears the field).")
    try:
        text, revealed = vault.substitute(str(raw))
    except KeyError:
        raise BrowserError("That secret reference is unknown or was deleted; ask the user again with request_details.")
    item.secrets.extend(value for value in revealed if value not in item.secrets)
    targeted = any(args.get(name) for name in ("ref", "selector", "text", "role", "name"))
    locator = await _resolve(page, args, item) if targeted else None
    if action == "fill":
        if locator is None:
            raise BrowserError("fill needs the field: a ref from the snapshot (or a selector).")
        await locator.fill(text)
    else:
        if point is not None:
            await _click_at(page, item, *_check_point(page, point))
        elif locator is not None:
            aim = await _aim(page, item, locator)
            if aim is not None:
                await _click_at(page, item, *aim)
            if aim is None or not await page.evaluate(pointer.EDITABLE_JS):
                try:
                    await locator.focus()
                except Exception:
                    pass
        if await page.evaluate(pointer.EDITABLE_JS):
            if not args.get("append"):
                await page.keyboard.press(SELECT_ALL)  # type over what's there
                if not text:
                    await page.keyboard.press("Backspace")
            if text:
                await pointer.type_text(page, text)
        elif locator is not None:
            await locator.fill(text)  # not an ordinary text field: set it directly
        else:
            raise BrowserError("There is nothing to type into there. Click a text field first, or give its ref.")
    reads = await _read_back(page, locator, bool(revealed))  # before Enter, which may clear or close the field
    if args.get("submit"):
        await page.keyboard.press("Enter")
        reads += " Then pressed Enter."
    return reads.strip()


async def _drag(page, item: Session, args: dict) -> None:
    targeted = any(args.get(name) for name in ("ref", "selector", "text", "role"))
    dropping = bool(args.get("target_ref") or args.get("target_selector"))
    source, target = _xy(args), _xy(args, "target_")
    if target is None and not dropping:
        raise BrowserError("Say where to drop it: target_ref, or target_x and target_y.")
    locator = await _resolve(page, args, item) if source is None else None
    target_locator = (_locator(page, {"ref": args.get("target_ref"), "selector": args.get("target_selector")})
                      if target is None else None)
    source = _check_point(page, source) if source is not None else await _aim(page, item, locator)
    target = _check_point(page, target) if target is not None else await _aim(page, item, target_locator)
    if locator is not None and source is not None and target_locator is not None:
        box = await locator.bounding_box()  # aiming at the target may have scrolled the source
        size = page.viewport_size or {"width": 1280, "height": 800}
        inside = box and 0 <= box["y"] + box["height"] / 2 <= size["height"]
        source = pointer.point_in(box) if inside else None
    if source is None or target is None:
        if locator is not None and target_locator is not None:
            await locator.drag_to(target_locator)  # Playwright can still do it, or say why not
            return
        raise BrowserError("Could not reach what to drag or where to drop it. Take a fresh snapshot.")
    item.cursors[id(page)] = await pointer.drag(page, item.cursors.get(id(page)), source, target)


async def _scroll(page, item: Session, args: dict) -> None:
    """Scroll with the wheel: to an element (ref), or by amount over a point."""
    if any(args.get(name) for name in ("ref", "selector", "text", "role")):
        if await _bring_into_view(page, item, await _resolve(page, args, item)) is None:
            raise BrowserError("That element isn't on the page. Take a fresh snapshot.")
        return
    size = page.viewport_size or {"width": 1280, "height": 800}
    point = _xy(args)
    if point is not None:
        point = _check_point(page, point)
    else:
        cursor = item.cursors.get(id(page))
        inside = cursor and 0 <= cursor[0] <= size["width"] and 0 <= cursor[1] <= size["height"]
        point = cursor if inside else (size["width"] * 0.5, size["height"] * 0.5)
    item.cursors[id(page)] = await pointer.move(page, item.cursors.get(id(page)), *point)
    await pointer.wheel(page, float(args.get("amount") or 600))


# ------------------------------------------------------------------ tools

VIEW_ACTIONS = ("navigate", "back", "forward", "reload", "snapshot", "screenshot", "text", "console", "network",
                "wait", "tabs", "new_tab", "select_tab", "close_tab", "close", "hand_off", "form", "field_options",
                "show_window", "find")
ACT_ACTIONS = ("click", "double_click", "type", "fill", "press", "select", "check", "uncheck", "hover", "drag",
               "upload", "evaluate", "resize", "dialog", "scroll", "fill_form", "steps")

# What one browser_action call can do in a row (steps): the page actions a person
# does with the pointer and keys, plus waiting for something to show up.
STEP_ACTIONS = ("click", "double_click", "hover", "type", "fill", "press", "select", "check", "uncheck", "scroll",
                "drag", "wait")
MAX_STEPS = 30


# Steps after which the model gets a fresh look at the page (take_view).
VIEW_AFTER = {"navigate", "back", "forward", "reload", "snapshot", "screenshot", "wait", "select_tab", "new_tab",
              "close_tab", "show_window"}


async def view(key: str, args: dict, workspace: Path | None = None) -> dict:
    """Read-only browser actions. Returns {"text": ..., "image": optional path}."""
    action = args.get("action") or "snapshot"
    note = ""
    item = manager.sessions.get(key)
    if (item is not None and item.pages and action not in {"close", "hand_off", "show_window"}
            and not args.get("after_handoff")):
        took = await _user_activity(item, item.page)
        if took:
            note = f"Note: the user is using the browser window ({took}). Check with them before acting on the page.\n"
    result = await _guarded(key, _view(key, args, workspace))
    item = manager.sessions.get(key)
    if item is not None and action in VIEW_AFTER:
        await _after_step(item)
    if note:
        result["text"] = note + result["text"]
    return _with_notice(key, result)


async def act(key: str, args: dict, workspace: Path | None = None) -> dict:
    """Browser actions that change the page: click, type, submit, run script."""
    action = args.get("action") or ""
    if action in VIEW_ACTIONS and action != "hand_off":
        # Models often send read actions (snapshot, navigate, text) here; they're
        # the browser tool's, and harmless, so just do them.
        return await view(key, args, workspace)
    args = _as_ref(args)
    item = manager.sessions.get(key)
    if item is not None and item.pages:
        took = await _user_activity(item, item.page)
        if took:
            raise BrowserError(f"Stopped: the user is using the browser window ({took}). The user comes first: "
                               "ask them whether to continue before acting on the page.")
    if action == "steps" or (not action and isinstance(args.get("steps"), list)):
        result = await _guarded(key, _steps(key, args, workspace))
    else:
        result = await _guarded(key, _act(key, args, workspace))
    item = manager.sessions.get(key)
    if item is not None and action != "dialog":
        await _after_step(item)
    return _with_notice(key, result)


async def _view(key: str, args: dict, workspace: Path | None = None) -> dict:
    action = args.get("action") or "snapshot"
    if action not in VIEW_ACTIONS:
        raise BrowserError(f"Unknown browser action {action!r}. Use one of: {', '.join(VIEW_ACTIONS)}.")
    if action == "close":
        await manager.close(key)
        return {"text": "Closed this chat's browser."}
    if action == "hand_off":
        raise BrowserError("Nobody can take over the browser in this run; describe the step to the user instead.")
    item, page = await manager.page(key)
    if action == "navigate":
        url = check_url(args.get("url", ""), workspace)
        item.dialogs.clear()
        if page.url not in ("", "about:blank") and url.rstrip("/") == page.url.rstrip("/"):
            # A person doesn't reload a page to look at it again.
            return {"text": "Already on that page, so it was not reloaded (use reload only if the page is broken).\n"
                            + await _state(page, item)}
        if await _follow_link(page, item, url):
            # Clicked the page's own link, the way a person gets around a site.
            status = "Followed the page's link (clicked it, as a person would, instead of loading the address).\n"
            page = item.page
            declined = await forms.decline_cookies(page)
            if declined:
                status += f"Cookie banner answered with {declined!r} (the most private choice).\n"
            manager.save_logins_soon(item)
            result = {"text": status + await _state(page, item)}
            new_downloads = await _drain_downloads(item)
            if new_downloads:
                result["downloads"] = new_downloads
                result["text"] = "Downloaded: " + ", ".join(d["name"] for d in new_downloads) + ".\n" + result["text"]
            return result
        try:
            response = await page.goto(url, wait_until="domcontentloaded")
            await _settle(item, page, cap=6.0)  # watch it finish drawing, not a fixed network-idle wait
        except Exception as exc:
            # Opening a file URL directly starts a download instead of a page;
            # Playwright reports that as an error, but it's what we wanted.
            if "download is starting" in str(exc).lower():
                await asyncio.sleep(0.2)  # let the download event register
                new_downloads = await _drain_downloads(item)
                if new_downloads:
                    names = ", ".join(d["name"] for d in new_downloads)
                    return {"text": f"Downloaded: {names}.", "downloads": new_downloads}
            raise BrowserError(f"Could not open {url}: {str(exc).splitlines()[0][:300]}") from exc
        status = f"HTTP {response.status}\n" if response is not None else ""
        declined = await forms.decline_cookies(page)
        if declined:
            status += f"Cookie banner answered with {declined!r} (the most private choice).\n"
            await asyncio.sleep(0.3)
        manager.save_logins_soon(item)
        result = {"text": status + await _state(page, item)}
        new_downloads = await _drain_downloads(item)
        if new_downloads:
            result["downloads"] = new_downloads
            result["text"] = "Downloaded: " + ", ".join(d["name"] for d in new_downloads) + ".\n" + result["text"]
        return result
    if action == "show_window":
        item = await manager.show(key)
        item.handed_over = True
        try:
            await item.page.bring_to_front()
        except Exception:
            pass
        carried = f"Carried over {item.restored} typed field(s). " if item.restored else ""
        return {"text": "The browser window is on the user's screen now (same tabs and sign-ins). " + carried
                        + "Ask them to do their step there (sign in, a code, a CAPTCHA) and wait for their reply.\n"
                        + await _state(item.page, item)}
    if action in {"back", "forward", "reload"}:
        await getattr(page, {"back": "go_back", "forward": "go_forward", "reload": "reload"}[action])()
        await _settle(item, page)
        return {"text": await _state(page, item)}
    if action == "form":
        declined = await forms.decline_cookies(page)
        fields = await forms.read_form(page)
        head = f"Page: {page.url}\n" + (f"Cookie banner answered with {declined!r}.\n" if declined else "")
        return {"text": head + forms.describe(fields)}
    if action == "field_options":
        try:
            choices = await forms.field_options(page, str(args.get("field") or ""))
        except ValueError as exc:
            raise BrowserError(str(exc)) from exc
        return {"text": ("Choices: " + " | ".join(choices)) if choices else "No choices appeared for that field."}
    if action == "snapshot":
        return {"text": await _state(page, item)}
    if action == "find":
        return {"text": await _find(page, str(args.get("text") or args.get("query") or args.get("name") or ""))}
    if action == "text":
        content = await page.locator("body").inner_text()
        return {"text": f"Page: {page.url}\n" + content[:TEXT_LIMIT]}
    if action == "screenshot":
        path = _screenshot_dir(workspace) / f"shot-{int(time.time() * 1000)}.png"
        target = _locator(page, args) if (args.get("ref") or args.get("selector")) else page
        options = {"path": str(path)}
        if target is page:
            options["full_page"] = bool(args.get("full_page"))
        await target.screenshot(**options)
        return {"text": f"Screenshot saved to {path}\nPage: {page.url}\nThe user sees this image in the chat. Use snapshot to read the page's text and refs.",
                "image": str(path)}
    if action == "console":
        entries = item.console
        if args.get("only_errors", True):
            entries = [entry for entry in entries if entry["type"] in {"error", "pageerror", "warning"}]
        if not entries:
            return {"text": "No console errors or warnings." if args.get("only_errors", True) else "The console is empty."}
        return {"text": "\n".join(f"[{entry['type']}] {entry['text']}" + (f"  ({entry['location']})" if entry["location"] else "")
                                  for entry in entries[-60:])}
    if action == "network":
        if not item.network:
            return {"text": "No failed requests (all responses were below HTTP 400)."}
        return {"text": "\n".join(f"{entry['status']} {entry['method']} {entry['url']}" + (f" ({entry['error']})" if entry.get("error") else "")
                                  for entry in item.network[-60:])}
    if action == "wait":
        waited = await _wait(item, page, args)
        result = {"text": waited + "\n" + await _state(page, item, changed_only=True)}
        new_downloads = await _drain_downloads(item)
        if new_downloads:
            result["downloads"] = new_downloads
            result["text"] = "Downloaded: " + ", ".join(d["name"] for d in new_downloads) + ".\n" + result["text"]
        return result
    if action == "tabs":
        rows = []
        for index, tab in enumerate(item.pages):
            rows.append(f"{index + 1}. {'(current) ' if index == item.current else ''}{tab.url}")
        return {"text": "\n".join(rows) or "No tabs."}
    if action == "new_tab":
        await item.context.new_page()
        await asyncio.sleep(0)
        if args.get("url"):
            return await view(key, {"action": "navigate", "url": args["url"]}, workspace)
        return {"text": f"Opened tab {len(item.pages)}."}
    if action in {"select_tab", "close_tab"}:
        index = int(args.get("index") or item.current + 1) - 1
        if not 0 <= index < len(item.pages):
            raise BrowserError("There is no tab with that number.")
        if action == "close_tab":
            await item.pages[index].close()
            return {"text": f"Closed tab {index + 1}." + (f" Current: {item.page.url}" if item.pages else "")}
        item.current = index
        await item.page.bring_to_front()
        return {"text": await _state(item.page, item)}
    raise BrowserError("Unhandled browser action.")


async def _act(key: str, args: dict, workspace: Path | None = None, *, report: bool = True) -> dict:
    action = args.get("action") or ""
    if action not in ACT_ACTIONS:
        raise BrowserError(f"Unknown browser action {action!r}. Use one of: {', '.join(ACT_ACTIONS)} "
                           f"(hand_off and page reading are actions of the browser tool).")
    item, page = await manager.page(key, create=False) if key in manager.sessions else (None, None)
    if page is None:
        raise BrowserError("Open a page with the browser tool (action navigate) first.")
    item.dialogs.clear()
    writes_start = len(item.writes)
    # Vault references ({{secret:id}}) are only ever typed, never handed to scripts or selectors.
    for name, value in args.items():
        if name not in {"text_value", "value"} and isinstance(value, str) and vault.REF_RE.search(value):
            raise BrowserError("Secret references can only be typed (type/fill text_value).")
    if action not in {"type", "fill"} and any(isinstance(args.get(k), str) and vault.REF_RE.search(args[k])
                                               for k in ("text_value", "value")):
        raise BrowserError("Secret references can only be typed (type/fill text_value).")
    if action == "resize":
        width, height = PRESETS.get(args.get("preset") or "", (args.get("width"), args.get("height")))
        if not (width and height):
            raise BrowserError("Give a preset (mobile, tablet, desktop) or width and height.")
        await page.set_viewport_size({"width": int(width), "height": int(height)})
        return {"text": f"Viewport is now {width}×{height}.\n" + await _state(page, item)}
    if action == "dialog":
        item.dialog_policy = "dismiss" if args.get("accept") is False else "accept"
        return {"text": f"Future dialogs will be {'dismissed' if item.dialog_policy == 'dismiss' else 'accepted'}."}
    if action == "evaluate":
        script = str(args.get("script") or "")
        if not script:
            raise BrowserError("Give the JavaScript to run in script.")
        acts = "" if _local_page(page.url) else _script_acts(script)
        if acts:
            raise BrowserError(
                f"Not run: on websites Asrār works the page the way a person does, so scripts there may only read "
                f"it, and this one would {acts}. Use browser_action instead: click, type or press (by ref, role and "
                f"name, or the words on it), several in one call with steps; browser find to locate something; "
                f"navigate or a click to open a page; a wait step (text) to wait for something. (Scripts may do "
                f"anything on local test sites such as localhost.)")
        target = _locator(page, args) if (args.get("ref") or args.get("selector")) else None
        result = await (target.evaluate(script) if target else page.evaluate(script))
        text = repr(result)
        return {"text": text[:TEXT_LIMIT]}
    if action == "fill_form":
        entries = args.get("fields")
        if not isinstance(entries, list) or not entries:
            raise BrowserError("Give fields: a list of {field, value} using ids from browser form.")
        start = len(item.writes)

        def reveal(value: str):
            try:
                real, revealed = vault.substitute(value)
            except KeyError:
                raise BrowserError("A secret reference is unknown or was deleted; ask the user again with request_details.")
            item.secrets.extend(v for v in revealed if v not in item.secrets)
            return real, ("••••••" if revealed else value)

        await forms.decline_cookies(page)
        report, _ = await forms.fill_form(page, entries, reveal=reveal)
        await asyncio.sleep(0.4)
        saved = _writes_note(item, start)
        await manager.save_logins(item)
        text = "Filled the form. Each field read back from the page:\n" + "\n".join(report)
        text += "\n" + (saved or "No save request reached the site yet: this page probably saves when you press "
                                  "its Continue/Save/Next button. Press it, then check the form again.")
        return {"text": text}
    before_page, before_url = page, page.url
    before = await pointer.page_state(page)
    point = _xy(args)
    typed = ""
    if action == "press":
        key_name = str(args.get("key") or "")
        if not key_name:
            raise BrowserError("Give the key to press, such as Enter or Control+A.")
        if any(args.get(name) for name in ("ref", "selector", "text", "role", "name")):
            await (await _resolve(page, args, item)).focus()  # the key goes to the element named, not wherever focus is
        await page.keyboard.press(key_name)
    elif action == "scroll":
        await _scroll(page, item, args)
    elif action in {"type", "fill"}:
        typed = await _type(page, item, args, action)
    elif action == "drag":
        await _drag(page, item, args)
    elif action in {"click", "double_click", "hover"} and point is not None:
        # A point on the screenshot, the way Skydive clicks what it sees.
        x, y = _check_point(page, point)
        if action == "hover":
            item.cursors[id(page)] = await pointer.move(page, item.cursors.get(id(page)), x, y)
        else:
            await _click_at(page, item, x, y, button=args.get("button") or "left",
                            count=2 if action == "double_click" else 1, modifiers=args.get("modifiers") or None)
    else:
        locator = await _resolve(page, args, item)
        if action in {"click", "double_click"}:
            aim = await _aim(page, item, locator)
            if aim is None:
                # Hidden, covered, disabled or still moving: Playwright waits for it and explains a failure.
                if action == "click":
                    await locator.click(button=args.get("button") or "left", modifiers=args.get("modifiers") or None)
                else:
                    await locator.dblclick()
            else:
                await _click_at(page, item, *aim, button=args.get("button") or "left",
                                count=2 if action == "double_click" else 1, modifiers=args.get("modifiers") or None)
        elif action == "hover":
            aim = await _aim(page, item, locator)
            if aim is None:
                await locator.hover()
            else:
                item.cursors[id(page)] = await pointer.move(page, item.cursors.get(id(page)), *aim)
        elif action == "select":
            aim = await _aim(page, item, locator) if await locator.is_visible() else None
            if aim is not None:  # a person goes to the dropdown first
                item.cursors[id(page)] = await pointer.move(page, item.cursors.get(id(page)), *aim)
            values = args.get("values") or args.get("value")
            await locator.select_option(values if isinstance(values, list) else [str(values)])
        elif action in {"check", "uncheck"}:
            want = action == "check"
            try:
                current = await locator.is_checked()
            except Exception:
                current = None  # not a checkbox: Playwright explains below
            if current is not None and current != want and await locator.is_visible():
                aim = await _aim(page, item, locator)  # hidden inputs (styled boxes) go to Playwright below
                if aim is not None:
                    await _click_at(page, item, *aim)
                    await asyncio.sleep(0.05)
                    if await locator.count():
                        current = await locator.is_checked(timeout=2000)
                    else:  # the app redrew its list after the click: the new box's state is in the snapshot
                        current = want
            if current != want:
                await (locator.check() if want else locator.uncheck())
        elif action == "upload":
            files = args.get("files") or []
            paths = []
            for value in files if isinstance(files, list) else [files]:
                path = Path(value) if Path(value).is_absolute() else Path(workspace or ".") / value
                path = path.resolve()
                if workspace and not path.is_relative_to(Path(workspace).resolve()):
                    raise BrowserError("Only workspace files can be uploaded.")
                paths.append(str(path))
            await locator.set_input_files(paths)
    # Watch the page until it settles instead of sleeping a fixed time.
    state = await _settle(item, before_page)
    if item.page is not before_page:  # a click opened a new tab
        state = await _settle(item, item.page)
    page = item.page
    new_downloads = await _drain_downloads(item)
    manager.save_logins_soon(item)
    note = f"Done: {action} {_label(args)}."
    if item.refound:
        note += (f" ({', '.join(item.refound)} had been redrawn by the page; acted on the same element, found "
                 "again by its name.)")
        item.refound.clear()
    if typed:
        note += " " + typed
    change = _change_note(before_page, before_url, before, item, state)
    if change and (action in {"click", "double_click", "drag"}
                   or (action == "press" and not change.startswith("Nothing"))):
        note += " " + change
    saved = _writes_note(item, writes_start)
    if saved:
        note += " " + saved
    if new_downloads:
        note += " Downloaded: " + ", ".join(d["name"] for d in new_downloads) + "."
    if not report:  # one step of several: the page is reported once, after the last
        return {"text": note, "downloads": new_downloads}
    result = {"text": note + "\n" + await _state(page, item, changed_only=True)}
    if new_downloads:
        result["downloads"] = new_downloads
    return result


async def _guarded(key: str, work):
    """Run a step; if the tab crashed under it, reload the tab and say so."""
    try:
        return await work
    except Exception as exc:
        item = manager.sessions.get(key)
        if item is None or "crash" not in str(exc).lower() or not item.pages:
            raise
        item.crashed.add(id(item.page))
        try:
            await manager.recover(item)
        except Exception:
            pass
        notice, item.notice = item.notice, ""
        raise BrowserError(notice + " The step may not have happened: look at the page before trying it again.") from exc


def _with_notice(key: str, result: dict) -> dict:
    item = manager.sessions.get(key)
    if item is not None and item.notice:
        result["text"] = item.notice + "\n" + result["text"]
        item.notice = ""
    return result


def _as_ref(args: dict) -> dict:
    """A ref under a mangled name (ref_at, ref_id, reference) is still the ref,
    rather than silently acting on whatever has focus."""
    if not args.get("ref"):
        for name, value in args.items():
            if name.startswith("ref") and isinstance(value, str) and re.fullmatch(r"[a-z]?\d+|f\d+e\d+", value.strip()):
                return {**args, "ref": value.strip()}
    return args


async def _mark(item: Session) -> None:
    """The agent's own input so far is not the user's (see _user_activity)."""
    state = await pointer.page_state(item.page) if item.pages else None
    if state is not None:
        item.watch[id(item.page)] = (state["doc"], state["input"])


async def _steps(key: str, args: dict, workspace: Path | None) -> dict:
    """Several page actions in one call, each done for real (pointer, keys),
    each watched until the page settles. Stops at the first that fails."""
    steps = args.get("steps")
    if not isinstance(steps, list) or not steps:
        raise BrowserError('Give steps: a list of actions, e.g. [{"action": "click", "ref": "e12"}, '
                           '{"action": "type", "ref": "e14", "text_value": "Oslo", "submit": true}].')
    if len(steps) > MAX_STEPS:
        raise BrowserError(f"At most {MAX_STEPS} steps at a time.")
    for number, step in enumerate(steps, 1):
        if not isinstance(step, dict) or step.get("action") not in STEP_ACTIONS:
            raise BrowserError(f"Step {number} is not one of: {', '.join(STEP_ACTIONS)}. Nothing was done.")
    item = manager.sessions.get(key)
    if item is None or not item.pages:
        raise BrowserError("Open a page with the browser tool (action navigate) first.")
    done, stopped, downloads = [], "", []
    for number, step in enumerate(steps, 1):
        step = _as_ref(step)
        if number > 1:
            took = await _user_activity(item, item.page)
            if took:
                stopped = (f"Stopped before step {number}: the user is using the browser window ({took}). "
                           "Ask them before going on.")
                break
        try:
            if step["action"] == "wait":
                waited = await _wait(item, item.page, step)
                done.append(f"{number}. {waited}")
            else:
                result = await _act(key, step, workspace, report=False)
                done.append(f"{number}. {result['text']}")
                downloads += result.get("downloads") or []
        except Exception as exc:
            reason = str(exc).splitlines()[0][:300] if str(exc) else type(exc).__name__
            if "crash" in reason.lower():
                raise
            left = len(steps) - number
            stopped = (f"Step {number} ({step['action']} {_label(step)}) failed: {reason}"
                       + ("" if not left else f" Step {number + 1} was not run." if left == 1
                          else f" Steps {number + 1}–{len(steps)} were not run."))
            break
        await _mark(item)
    text = "\n".join(done + ([stopped] if stopped else []))
    result = {"text": text + "\n" + await _state(item.page, item, changed_only=True)}
    if downloads:
        result["downloads"] = downloads
    return result


async def _wait(item: Session, page, args: dict) -> str:
    """Wait for something to appear or go away, or a few seconds."""
    seconds = min(float(args.get("seconds") or 10), 60)
    if args.get("text"):
        await page.get_by_text(str(args["text"])).first.wait_for(timeout=seconds * 1000)
        return f"Waited for {str(args['text'])!r}: it's on the page."
    if args.get("text_gone"):
        await page.get_by_text(str(args["text_gone"])).first.wait_for(state="hidden", timeout=seconds * 1000)
        return f"Waited for {str(args['text_gone'])!r} to go away: it's gone."
    # Seconds only: like a person, stop once the page has changed and settled
    # (the results came in), or after the time given.
    limit = min(float(args.get("seconds") or 1), 30)
    began = time.monotonic()
    before = await pointer.page_state(page)
    while time.monotonic() - began < limit:
        await asyncio.sleep(min(0.15, max(0.0, limit - (time.monotonic() - began))))
        now = await pointer.page_state(page)
        if (before and now and (now["doc"] != before["doc"] or now["mutations"] != before["mutations"])
                and now["quiet"] >= 500 and not _busy(item, page)):
            return f"Waited {time.monotonic() - began:.1f}s, until the page changed and settled."
    return f"Waited {limit:g}s."


def scrub(key: str, text: str) -> str:
    """Blank out any secret this chat's browser has typed from text for the model."""
    item = manager.sessions.get(key)
    return vault.scrub(text, item.secrets) if item is not None and item.secrets else text


async def _drain_downloads(item: Session, max_wait: float = 60.0) -> list:
    """Files the page downloaded since the last report. Waits only while a
    download is actually still saving, so ordinary clicks pay nothing."""
    waited = 0.0
    while item.downloads_pending > 0 and waited < max_wait:
        await asyncio.sleep(0.1)
        waited += 0.1
    new = item.downloads[item.downloads_reported:]
    item.downloads_reported = len(item.downloads)
    return list(new)


def image_data_url(path: str) -> str | None:
    try:
        return "data:image/png;base64," + base64.b64encode(Path(path).read_bytes()).decode()
    except OSError:
        return None
