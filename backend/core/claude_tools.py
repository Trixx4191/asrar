"""Asrār's own browser, offered to the Claude Code runtime as MCP tools.

Without these, Claude Code drives websites by launching Chromium itself and
writing throwaway Playwright scripts. Through them it gets the same browser
the API engine uses: form reading and filling with read-back, cookie-banner
handling, save tracking, the encrypted vault, remembered sign-ins, downloads
sent to the user, and a window the user can take over.
"""

from __future__ import annotations

import copy

from core import delivery

SERVER = "asrar"
TOOL_NAMES = ("browser", "browser_action")

PROMPT = (
    "\nFor anything on a website (portals, applications, sign-ups, forms, downloads) use the "
    f"mcp__{SERVER}__browser and mcp__{SERVER}__browser_action tools. Do not launch browsers or write "
    "Playwright/CDP scripts yourself. Use them like a person: open a site with navigate, then click its links "
    "and buttons to move around instead of typing addresses or reloading; a screenshot of the page comes with "
    "each step, so click by x/y anything the snapshot doesn't name. For repetitive work (adding many items, "
    "searching then clicking a result) send one browser_action steps call with real clicks and typing, and "
    "use browser find to locate elements on long pages; never click, navigate, fetch or wait from evaluate "
    "scripts on websites (they are refused: the user watches every step happen for real). To fill a form: browser form, one browser_action fill_form with every "
    "answer, check each ✓/✗ line, press the page's Continue/Save, then form again to confirm. When the user "
    "must sign in, enter a code or solve a CAPTCHA, call browser show_window, ask them to do it in that window, "
    "and continue after they reply. Leave certifications, signatures and final Submit to the user.\n"
)


def _schemas() -> dict[str, dict]:
    from core.agent import TOOL_SCHEMAS
    found = {}
    for schema in TOOL_SCHEMAS:
        function = schema.get("function", {})
        if function.get("name") in TOOL_NAMES:
            found[function["name"]] = copy.deepcopy(function)
    browser = found.get("browser")
    if browser:  # hand_off pauses Asrār's own engine; Claude Code uses show_window instead
        enum = browser["parameters"]["properties"]["action"]["enum"]
        browser["parameters"]["properties"]["action"]["enum"] = [a for a in enum if a != "hand_off"]
    return found


def server(sdk, conversation_id: str | None, emit):
    """An in-process MCP server exposing the browser tools for one chat."""
    from core import agent

    tools = []
    for name, function in _schemas().items():
        def make(tool_name):
            async def handler(args):
                from tools import browser as browser_tool
                token = browser_tool.VISION.set(True)  # Claude sees images: show it the page after each step
                try:
                    text = await agent._dispatch_tool(tool_name, dict(args or {}), conversation_id=conversation_id)
                finally:
                    browser_tool.VISION.reset(token)
                for item in delivery.take_offered():  # files the page downloaded
                    await emit({"attachment": item})
                content = [{"type": "text", "text": text}]
                view = browser_tool.take_view(conversation_id or "default")
                if view:
                    content.append({"type": "image", "data": view["data"], "mimeType": view["media_type"]})
                return {"content": content, "is_error": text.startswith("Error:")}
            return handler
        tools.append(sdk.tool(name, function["description"], function["parameters"])(make(name)))
    return sdk.create_sdk_mcp_server(name=SERVER, version="1.0.0", tools=tools)


def supported(sdk) -> bool:
    """In-process MCP servers need a recent Claude Agent SDK."""
    return callable(getattr(sdk, "tool", None)) and callable(getattr(sdk, "create_sdk_mcp_server", None))


def servers(sdk, conversation_id: str | None, emit) -> dict:
    """mcp_servers for a Claude Code turn: Asrār's browser when the SDK can host it."""
    if not supported(sdk):
        return {}
    try:
        return {SERVER: server(sdk, conversation_id, emit)}
    except Exception:
        return {}  # never let the browser tools stop a turn from starting


def prompt(sdk) -> str:
    return PROMPT if supported(sdk) else ""
