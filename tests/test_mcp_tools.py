"""MCP configuration, discovery, dispatch, and failure isolation."""
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend"))
from api.routes import connections
from core import agent, mcp_tools, orchestrator, runtime


class MCPConfigurationTests(unittest.TestCase):
    def test_environment_references_are_resolved_without_changing_server_args(self):
        with tempfile.TemporaryDirectory() as directory:
            config = Path(directory) / "mcp.json"
            config.write_text(json.dumps({"mcpServers": {
                "demo": {
                    "command": "node",
                    "args": ["server.js"],
                    "env": {"TOKEN": "${ASRAR_MCP_TEST_TOKEN}"},
                },
            }}))
            with patch.dict("os.environ", {"ASRAR_MCP_TEST_TOKEN": "local-secret"}):
                servers = mcp_tools._read_servers(config)

        self.assertEqual(servers["demo"]["args"], ["server.js"])
        self.assertEqual(servers["demo"]["env"], {"TOKEN": "local-secret"})

    def test_ui_summaries_do_not_expose_command_arguments_or_environment_values(self):
        with tempfile.TemporaryDirectory() as directory:
            config = Path(directory) / "mcp.json"
            config.write_text(json.dumps({"mcpServers": {
                "private": {
                    "command": "node",
                    "args": ["server.js", "--token", "do-not-return-this"],
                    "env": {"TOKEN": "also-private"},
                },
            }}))
            with patch.object(mcp_tools, "CONFIG_PATH", config):
                summary = mcp_tools.list_server_configs()

        self.assertEqual(summary, [{"name": "private", "environment_keys": ["TOKEN"]}])
        self.assertNotIn("do-not-return-this", json.dumps(summary))
        self.assertNotIn("also-private", json.dumps(summary))

    def test_ui_add_and_remove_store_only_environment_references(self):
        with tempfile.TemporaryDirectory() as directory:
            config = Path(directory) / "mcp.json"
            with patch.object(mcp_tools, "CONFIG_PATH", config):
                mcp_tools.add_server(
                    "demo", "node", ["server.js"], ["SERVICE_TOKEN"], directory,
                )
                saved = json.loads(config.read_text())
                summary = mcp_tools.list_server_configs()
                mcp_tools.remove_server("demo")
                remaining = mcp_tools.list_server_configs()

        self.assertEqual(saved["mcpServers"]["demo"]["env"], {"SERVICE_TOKEN": "${SERVICE_TOKEN}"})
        self.assertEqual(summary, [{"name": "demo", "environment_keys": ["SERVICE_TOKEN"]}])
        self.assertEqual(remaining, [])

    def test_unset_environment_reference_is_reported(self):
        with tempfile.TemporaryDirectory() as directory:
            config = Path(directory) / "mcp.json"
            config.write_text(json.dumps({"mcpServers": {
                "demo": {"command": "node", "env": {"TOKEN": "${ASRAR_MCP_MISSING_TOKEN}"}},
            }}))
            with patch.dict("os.environ", {}, clear=True):
                with self.assertRaisesRegex(mcp_tools.MCPConfigurationError, "ASRAR_MCP_MISSING_TOKEN"):
                    mcp_tools._read_servers(config)


class MCPTaskTests(unittest.IsolatedAsyncioTestCase):
    async def test_ui_api_is_desktop_only_and_does_not_return_server_secrets(self):
        app = FastAPI()
        app.include_router(connections.router, prefix="/connections")
        with tempfile.TemporaryDirectory() as directory:
            config = Path(directory) / "mcp.json"
            with patch.object(mcp_tools, "CONFIG_PATH", config):
                async with AsyncClient(
                    transport=ASGITransport(app=app), base_url="http://testserver",
                ) as client:
                    denied = await client.get("/connections/mcp")
                    self.assertEqual(denied.status_code, 403)

                    headers = {"X-Asrar-Client": "desktop-v1"}
                    created = await client.post("/connections/mcp", headers=headers, json={
                        "name": "private",
                        "command": "node",
                        "args": ["server.js", "--token", "do-not-return-this"],
                        "environment_keys": ["SERVICE_TOKEN"],
                    })
                    self.assertEqual(created.status_code, 200, created.text)
                    listed = await client.get("/connections/mcp", headers=headers)
                    self.assertEqual(listed.json()["servers"], [
                        {"name": "private", "environment_keys": ["SERVICE_TOKEN"]},
                    ])
                    self.assertNotIn("do-not-return-this", listed.text)

                    removed = await client.delete("/connections/mcp/private", headers=headers)
                    self.assertEqual(removed.status_code, 200, removed.text)

    async def test_tools_are_loaded_on_demand_and_dispatched_via_native_loop(self):
        with tempfile.TemporaryDirectory() as directory:
            config = Path(directory) / "mcp.json"
            server = Path(__file__).parent / "fixtures" / "mcp_echo_server.py"
            config.write_text(json.dumps({"mcpServers": {
                "demo": {"command": sys.executable, "args": [str(server)]},
            }}))
            with patch.object(mcp_tools, "CONFIG_PATH", config):
                probe = await mcp_tools.test_server("demo")
                self.assertEqual(probe["status"], "connected")
                self.assertEqual(probe["tools"], ["echo"])
                with runtime.task_scope(agent.TOOL_SCHEMAS) as state:
                    try:
                        self.assertNotIn("mcp_demo_echo", {tool["function"]["name"] for tool in state.catalog.schemas})
                        calls = [
                            {"name": "discover_tools", "args": {"category": "mcp"}},
                            {"name": "mcp_demo_echo", "args": {"value": "hello"}},
                        ]
                        results = await orchestrator.run_tool_calls(
                            calls,
                            lambda name, args, _index: agent._dispatch_tool(name, args),
                        )
                        self.assertIn("mcp_demo_echo", results[0])
                        self.assertEqual(results[1], "echo: hello")
                        self.assertIn(
                            "mcp_demo_echo",
                            {tool["function"]["name"] for tool in state.catalog.schemas},
                        )
                        self.assertEqual(state.summary()["active_mcp_tools"], 1)
                    finally:
                        await state.close()

    async def test_unavailable_server_does_not_disable_native_tools(self):
        with tempfile.TemporaryDirectory() as directory:
            config = Path(directory) / "mcp.json"
            missing_command = Path(directory) / "missing-mcp-server"
            config.write_text(json.dumps({"mcpServers": {
                "offline": {"command": str(missing_command)},
            }}))
            with patch.object(mcp_tools, "CONFIG_PATH", config):
                with runtime.task_scope(agent.TOOL_SCHEMAS) as state:
                    result = await agent._dispatch_tool("discover_tools", {"category": "mcp"})
                    self.assertIn("offline", result)
                    self.assertIn("Unavailable:", result)
                    self.assertEqual(state.mcp_status[0]["status"], "unavailable")
                    self.assertIn("read_file", state.catalog.discover("files"))
                    await state.close()


if __name__ == "__main__":
    unittest.main()
