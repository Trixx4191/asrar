"""The agent's browser and dev-server tools, against a real Chromium and server."""
import asyncio
import os
import shlex
import sys
import tempfile
import textwrap
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend"))
os.environ.setdefault("ASRAR_CHECKPOINTS", "0")

from core import agent, permissions, tool_catalog, workspace
from tools import browser, dev_server

APP = textwrap.dedent("""
    <!doctype html>
    <html><head><title>Todo test</title></head><body>
    <h1>Todos</h1>
    <label>New todo <input id="new"></label>
    <button id="add" onclick="add()">Add</button>
    <ul id="list"></ul>
    <p id="count">0 items</p>
    <button onclick="broken()">Break</button>
    <script>
      function add() {
        const value = document.getElementById('new').value.trim();
        if (!value) return;
        const li = document.createElement('li'); li.textContent = value;
        document.getElementById('list').appendChild(li);
        document.getElementById('count').textContent = document.querySelectorAll('li').length + ' items';
        document.getElementById('new').value = '';
      }
      document.getElementById('new').addEventListener('keydown', e => { if (e.key === 'Enter') add(); });
      function broken() { undefinedFunctionCall(); }
      fetch('/missing.json');
    </script>
    </body></html>
""")


def ref_for(snapshot: str, needle: str) -> str:
    for line in snapshot.splitlines():
        if needle in line and "[ref=" in line:
            return line.split("[ref=")[1].split("]")[0]
    raise AssertionError(f"{needle!r} not in snapshot:\n{snapshot}")


@unittest.skipUnless(browser.available()[0], "Playwright is not installed")
class BrowserToolTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        (self.root / "index.html").write_text(APP)
        self.key = f"test-{id(self)}"

    def tearDown(self):
        self.tmp.cleanup()

    async def call(self, tool, **args):
        with workspace.scope(self.root):
            return await agent._dispatch_tool(tool, args, self.key)

    def test_agent_starts_app_and_tests_it_like_a_user(self):
        async def run():
            try:
                started = await self.call("dev_server", action="start", command=f"{shlex.quote(sys.executable)} -m http.server 0 --bind 127.0.0.1", name="web")
                self.assertIn("ready at http://localhost:", started)
                url = started.split("ready at ")[1].split()[0]

                page = await self.call("browser", action="navigate", url=url)
                self.assertIn("HTTP 200", page)
                self.assertIn('heading "Todos"', page)
                field = ref_for(page, 'textbox "New todo"')

                typed = await self.call("browser_action", action="type", ref=field, text_value="Buy milk", submit=True)
                self.assertIn("Buy milk", typed)
                self.assertIn("1 items", typed)

                field = ref_for(typed, 'textbox "New todo"')
                await self.call("browser_action", action="type", ref=field, text_value="Walk dog")
                clicked = await self.call("browser_action", action="click", ref=ref_for(typed, 'button "Add"'))
                self.assertIn("2 items", clicked)

                await self.call("browser_action", action="click", text="Break")
                console = await self.call("browser", action="console")
                self.assertIn("undefinedFunctionCall", console)
                network = await self.call("browser", action="network")
                self.assertIn("404", network)
                self.assertIn("missing.json", network)

                shot = await self.call("browser", action="screenshot")
                self.assertTrue(shot.startswith("Screenshot saved to "))
                path = Path(shot.split("Screenshot saved to ")[1].split("\n")[0])
                self.assertTrue(path.is_file())
                self.assertTrue(path.is_relative_to(self.root / ".asrar" / "screenshots"))
                self.assertEqual(path.read_bytes()[:4], b"\x89PNG")

                resized = await self.call("browser_action", action="resize", preset="mobile")
                self.assertIn("390×844", resized)
                width = await self.call("browser_action", action="evaluate", script="() => window.innerWidth")
                self.assertEqual(width.strip(), "390")

                logs = await self.call("dev_server", action="logs", name="web")
                self.assertIn("GET /", logs)
            finally:
                await self.call("dev_server", action="stop")
                await browser.manager.close()
        asyncio.run(run())

    def test_stale_refs_and_bad_urls_give_useful_errors(self):
        async def run():
            try:
                bad = await self.call("browser", action="navigate", url="javascript:alert(1)")
                self.assertTrue(bad.startswith("Error:"))
                outside = await self.call("browser", action="navigate", url="/etc/passwd")
                self.assertIn("inside the workspace", outside)
                local = await self.call("browser", action="navigate", url=str(self.root / "index.html"))
                self.assertIn('heading "Todos"', local)
                stale = await self.call("browser_action", action="click", ref="e999")
                self.assertTrue(stale.startswith("Error:"))
            finally:
                await browser.manager.close()
        asyncio.run(run())

    def test_action_before_any_page_is_explained(self):
        async def run():
            result = await self.call("browser_action", action="click", ref="e1")
            self.assertIn("navigate", result)
        asyncio.run(run())


class ScreenshotRouteTest(unittest.TestCase):
    def test_only_browser_screenshots_are_served(self):
        from fastapi import FastAPI
        from fastapi.testclient import TestClient
        from api.routes import browser as browser_routes
        app = FastAPI()
        app.include_router(browser_routes.router, prefix="/browser")
        client = TestClient(app)
        headers = {"X-Asrar-Client": "desktop-v1"}
        with tempfile.TemporaryDirectory() as folder:
            shots = Path(folder) / ".asrar" / "screenshots"
            shots.mkdir(parents=True)
            shot = shots / "shot-1.png"
            shot.write_bytes(b"\x89PNG fake")
            other = Path(folder) / "secret.png"
            other.write_bytes(b"x")
            with workspace.scope(folder):
                ok = client.get("/browser/screenshot", params={"path": str(shot)}, headers=headers)
                self.assertEqual(ok.status_code, 200)
                self.assertTrue(ok.json()["data_url"].startswith("data:image/png;base64,"))
                self.assertEqual(client.get("/browser/screenshot", params={"path": str(other)}, headers=headers).status_code, 404)
                self.assertEqual(client.get("/browser/screenshot", params={"path": "/etc/passwd"}, headers=headers).status_code, 404)
                self.assertEqual(client.get("/browser/screenshot", params={"path": str(shot)}).status_code, 403)


class BrowserWiringTest(unittest.TestCase):
    def test_permissions_and_menus(self):
        self.assertEqual(permissions.tool_class("browser"), permissions.READ)
        self.assertEqual(permissions.tool_class("browser_action"), permissions.EXEC)
        self.assertEqual(permissions.tool_class("dev_server"), permissions.EXEC)
        # Browser tools are kept out of the default menu (they are heavy and rarely
        # the first reach) but stay one discover_tools("browser") call away.
        self.assertEqual(tool_catalog.GROUPS["browser"], {"browser", "browser_action", "dev_server", "request_details"})
        self.assertNotIn("browser", tool_catalog.PROFILES["coding"])
        cat = tool_catalog.ToolCatalog(agent.TOOL_SCHEMAS)
        cat.configure("coding", reset=True)
        cat.discover("browser")
        self.assertTrue({"browser", "browser_action", "dev_server"}
                        <= {s["function"]["name"] for s in cat.schemas})
        names = {schema["function"]["name"] for schema in agent.TOOL_SCHEMAS}
        self.assertTrue({"browser", "browser_action", "dev_server"} <= names)

    def test_failed_server_reports_its_output(self):
        async def run():
            with tempfile.TemporaryDirectory() as folder:
                with self.assertRaises(dev_server.DevServerError) as caught:
                    await dev_server.start("t", command="echo boom-output; exit 3", cwd=folder)
                self.assertIn("boom-output", str(caught.exception))
        asyncio.run(run())


if __name__ == "__main__":
    unittest.main()
