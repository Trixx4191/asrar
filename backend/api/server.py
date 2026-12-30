"""
Asrār — FastAPI Server
Bridges the frontend (Electron) to the agent backend.
"""

import sys
from pathlib import Path

ROOT = Path(__file__).parent.parent.parent
sys.path.insert(0, str(ROOT / "backend"))
sys.path.insert(0, str(ROOT / "backend" / "core"))

from contextlib import asynccontextmanager
from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse
import os
from fastapi.staticfiles import StaticFiles
from fastapi.middleware.cors import CORSMiddleware
from dotenv import load_dotenv

load_dotenv(ROOT / ".env")

from api.routes import chat, models, tasks, debug, conversations, skills, connections, plugins, open_models, browser, downloads, uploads, voice, telegram as telegram_routes, routines as routine_routes, agents as agent_routes
from core import memory
from providers.transport import provider_client_pool
from core.muse_bridge import bridge as muse_bridge
from core.kimi_bridge import bridge as kimi_bridge
from core.codex_bridge import bridge
from core.claude_bridge import bridge as claude_bridge

memory.init_db()

@asynccontextmanager
async def lifespan(app):
    from core import account_home
    for name in account_home.ACCOUNTS:
        try:
            account_home.prepare(account_home.default_home(name), name)
        except OSError:
            pass  # each bridge retries when it starts
    async with provider_client_pool():
        from core import routines
        routines.init_tables()
        if os.environ.get("ASRAR_ROUTINES", "1") != "0":
            routines.start_scheduler()
        from core.telegram_bridge import bridge as telegram_bridge
        # Only the real server polls the bot (main.py sets ASRAR_MAIN), so tests
        # never take its messages. Popped so commands the agent runs (say, this
        # project's own tests) don't inherit it.
        is_main = os.environ.pop("ASRAR_MAIN", None) == "1"
        if is_main and os.environ.get("ASRAR_TELEGRAM", "1") != "0":
            telegram_bridge.start()
        try:
            yield
        finally:
            await telegram_bridge.stop()
            await routines.stop_scheduler()
            from tools import bash_session
            await bash_session.close_sessions()  # chat terminals must not outlive the server
            from tools import browser as browser_tool, dev_server
            await dev_server.stop_all()
            await browser_tool.manager.close()
            await bridge.close()
            await claude_bridge.close()
            await kimi_bridge.close()
            await muse_bridge.close()
            from core import open_accounts
            await open_accounts.openrouter.cancel_login()


app = FastAPI(title="Asrār Agent API", version="0.14.0", lifespan=lifespan)

TRUSTED_ORIGINS = {"http://localhost:5173", "http://127.0.0.1:5173", "http://localhost:8000", "http://127.0.0.1:8000"}


@app.middleware("http")
async def local_client_only(request: Request, call_next):
    host = request.url.hostname
    if host not in {"localhost", "127.0.0.1", "::1", "testserver"}:
        return JSONResponse({"detail": "Asrār accepts local hostnames only"}, status_code=403)
    origin = request.headers.get("origin")
    if origin and origin not in TRUSTED_ORIGINS and origin != str(request.base_url).rstrip("/"):
        return JSONResponse({"detail": "Untrusted desktop origin"}, status_code=403)
    return await call_next(request)

app.add_middleware(
    CORSMiddleware,
    allow_origins=list(TRUSTED_ORIGINS),
    allow_methods=["*"],
    allow_headers=["*"],
)

app.include_router(chat.router,          prefix="/chat",          tags=["chat"])
app.include_router(models.router,        prefix="/models",        tags=["models"])
app.include_router(tasks.router,         prefix="/tasks",         tags=["tasks"])
app.include_router(debug.router,         prefix="/debug",         tags=["debug"])
app.include_router(conversations.router, prefix="/conversations", tags=["conversations"])
app.include_router(skills.router, prefix="/skills", tags=["skills"])
app.include_router(connections.router, prefix="/connections", tags=["connections"])
app.include_router(plugins.router, prefix="/plugins", tags=["plugins"])
app.include_router(open_models.router, prefix="/open-models", tags=["open-models"])
app.include_router(downloads.router, prefix="/files", tags=["files"])
app.include_router(uploads.router, prefix="/uploads", tags=["uploads"])
app.include_router(browser.router, prefix="/browser", tags=["browser"])
app.include_router(routine_routes.router, prefix="/routines", tags=["routines"])
app.include_router(voice.router, prefix="/voice", tags=["voice"])
app.include_router(telegram_routes.router, prefix="/telegram", tags=["telegram"])
app.include_router(agent_routes.router, prefix="/agents", tags=["agents"])


@app.get("/")
async def root():
    return {"status": "ok", "agent": "Asrār", "version": "0.14.0"}


@app.get("/health")
async def health():
    return {"status": "alive"}


if (ROOT / "frontend" / "dist").is_dir():
    app.mount("/desktop", StaticFiles(directory=ROOT / "frontend" / "dist", html=True), name="desktop")
