"""MCP configuration, discovery, dispatch, and failure isolation."""
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend"))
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
    async def test_tools_are_loaded_on_demand_and_dispatched_via_native_loop(self):
        with tempfile.TemporaryDirectory() as directory:
            config = Path(directory) / "mcp.json"
            server = Path(__file__).parent / "fixtures" / "mcp_echo_server.py"
            config.write_text(json.dumps({"mcpServers": {
                "demo": {"command": sys.executable, "args": [str(server)]},
            }}))
            with patch.object(mcp_tools, "CONFIG_PATH", config):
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
