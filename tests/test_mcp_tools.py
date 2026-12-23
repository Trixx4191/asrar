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


def setUpModule():
    # Keep the user's installed plugins (~/.asrar) out of these tests.
    global _home, _home_env
    _home = tempfile.TemporaryDirectory()
    _home_env = patch.dict("os.environ", {"ASRAR_HOME": _home.name, "ASRAR_PLUGIN_DIRS": ""})
    _home_env.start()
    from core import plugins
    plugins.reload()


def tearDownModule():
    _home_env.stop()
    _home.cleanup()
    from core import plugins
    plugins.reload()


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

        self.assertEqual(summary, [{
            "name": "private", "transport": "stdio", "url": None, "auth": "none",
            "environment_keys": ["TOKEN"],
        }])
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
        self.assertEqual(summary, [{
            "name": "demo", "transport": "stdio", "url": None, "auth": "none",
            "environment_keys": ["SERVICE_TOKEN"],
        }])
        self.assertEqual(remaining, [])

    def test_remote_bearer_server_uses_environment_reference_and_https(self):
        with tempfile.TemporaryDirectory() as directory:
            config = Path(directory) / "mcp.json"
            with patch.object(mcp_tools, "CONFIG_PATH", config), patch.dict(
                "os.environ", {"ASRAR_MCP_TOKEN": "do-not-return-this"},
            ):
                mcp_tools.add_server(
                    "remote", transport="streamable_http",
                    url="https://mcp.example/mcp?token=do-not-return-this",
                    auth="bearer_env", token_env="ASRAR_MCP_TOKEN",
                )
                server = mcp_tools._read_servers()["remote"]
                summary = mcp_tools.list_server_configs()
                with self.assertRaisesRegex(mcp_tools.MCPConfigurationError, "HTTPS"):
                    mcp_tools.add_server("unsafe", transport="streamable_http", url="http://example.test/mcp")

        self.assertEqual(server["headers"], {"Authorization": "Bearer do-not-return-this"})
        self.assertEqual(summary[0]["url"], "https://mcp.example/mcp")
        self.assertEqual(summary[0]["environment_keys"], ["ASRAR_MCP_TOKEN"])
        self.assertNotIn("do-not-return-this", json.dumps(summary))

    def test_unset_environment_reference_is_reported(self):
        with tempfile.TemporaryDirectory() as directory:
            config = Path(directory) / "mcp.json"
            config.write_text(json.dumps({"mcpServers": {
                "demo": {"command": "node", "env": {"TOKEN": "${ASRAR_MCP_MISSING_TOKEN}"}},
            }}))
            with patch.dict("os.environ", {}, clear=True):
                with self.assertRaisesRegex(mcp_tools.MCPConfigurationError, "ASRAR_MCP_MISSING_TOKEN"):
                    mcp_tools._read_servers(config)

    def test_server_without_credentials_is_skipped_not_fatal(self):
        with tempfile.TemporaryDirectory() as directory:
            config = Path(directory) / "mcp.json"
            config.write_text(json.dumps({"mcpServers": {
                "ready": {"command": "node", "env": {"MODE": "local"}},
                "discord": {"command": "java", "env": {"DISCORD_TOKEN": "${ASRAR_MCP_MISSING_TOKEN}"}},
                "slack": {"transport": "sse", "url": "https://mcp.example/sse", "auth": "bearer_env",
                          "token_env": "ASRAR_MCP_MISSING_TOKEN"},
            }}))
            with patch.dict("os.environ", {}, clear=True):
                skipped = []
                servers = mcp_tools._read_servers(config, skipped=skipped)
                with self.assertRaises(mcp_tools.MCPMissingCredential):
                    mcp_tools._read_servers(config)  # strict callers still see the problem
        self.assertEqual(list(servers), ["ready"])
        self.assertEqual([name for name, _ in skipped], ["discord", "slack"])
        self.assertIn("ASRAR_MCP_MISSING_TOKEN", skipped[0][1])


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
                        {
                            "name": "private", "transport": "stdio", "url": None,
                            "auth": "none", "environment_keys": ["SERVICE_TOKEN"],
                        },
                    ])
                    self.assertNotIn("do-not-return-this", listed.text)

                    removed = await client.delete("/connections/mcp/private", headers=headers)
                    self.assertEqual(removed.status_code, 200, removed.text)

    async def test_remote_server_api_redacts_credentials_from_endpoint_summary(self):
        app = FastAPI()
        app.include_router(connections.router, prefix="/connections")
        with tempfile.TemporaryDirectory() as directory:
            config = Path(directory) / "mcp.json"
            with patch.object(mcp_tools, "CONFIG_PATH", config):
                async with AsyncClient(
                    transport=ASGITransport(app=app), base_url="http://testserver",
                ) as client:
                    headers = {"X-Asrar-Client": "desktop-v1"}
                    created = await client.post("/connections/mcp", headers=headers, json={
                        "name": "remote",
                        "transport": "streamable_http",
                        "url": "https://mcp.example/mcp?token=never-return-this",
                        "auth": "bearer_env",
                        "token_env": "MCP_ACCESS_TOKEN",
                    })
                    self.assertEqual(created.status_code, 200, created.text)
                    self.assertIn("MCP_ACCESS_TOKEN", created.text)
                    self.assertNotIn("never-return-this", created.text)
                    self.assertIn("https://mcp.example/mcp", created.text)

    async def test_oauth_storage_round_trips_without_exposing_tokens(self):
        from mcp.shared.auth import OAuthClientInformationFull, OAuthToken
        with tempfile.TemporaryDirectory() as directory:
            storage = mcp_tools.MCPTokenStorage(Path(directory) / "credentials.json")
            token = OAuthToken(access_token="secret-access-token", refresh_token="secret-refresh-token")
            client = OAuthClientInformationFull(
                client_id="local-client",
                redirect_uris=["http://127.0.0.1:4321/oauth/callback"],
            )
            await storage.set_tokens(token)
            await storage.set_client_info(client)

            self.assertEqual(await storage.get_tokens(), token)
            self.assertEqual(await storage.get_client_info(), client)
            saved = storage.path.read_text()
            self.assertIn("secret-access-token", saved)
            if sys.platform != "win32":
                self.assertEqual(storage.path.stat().st_mode & 0o777, 0o600)

    async def test_oauth_provider_uses_loopback_callback_and_api_hides_tokens(self):
        from mcp.shared.auth import OAuthToken
        with tempfile.TemporaryDirectory() as directory:
            config = Path(directory) / "mcp.json"
            config.write_text(json.dumps({"mcpServers": {
                "remote": {
                    "transport": "streamable_http",
                    "url": "https://mcp.example/mcp",
                    "auth": "oauth",
                },
            }}))
            auth_path = Path(directory) / "auth"
            with patch.object(mcp_tools, "CONFIG_PATH", config), patch.object(mcp_tools, "AUTH_PATH", auth_path):
                provider, callback_server = await mcp_tools._oauth_provider(
                    "remote",
                    {"url": "https://mcp.example/mcp"},
                    interactive=True,
                )
                redirect_uri = str(provider.context.client_metadata.redirect_uris[0])
                self.assertTrue(redirect_uri.startswith("http://127.0.0.1:"))
                self.assertTrue(redirect_uri.endswith("/oauth/callback"))
                callback_server.close()
                await callback_server.wait_closed()

                await mcp_tools._token_storage("remote").set_tokens(
                    OAuthToken(access_token="never-return-this")
                )
                app = FastAPI()
                app.include_router(connections.router, prefix="/connections")
                async with AsyncClient(
                    transport=ASGITransport(app=app), base_url="http://testserver",
                ) as client:
                    response = await client.get(
                        "/connections/mcp/remote/authorization",
                        headers={"X-Asrar-Client": "desktop-v1"},
                    )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["status"], "authorized")
        self.assertNotIn("never-return-this", response.text)

    async def test_remote_streamable_server_registers_tools_resources_and_prompts(self):
        from contextlib import asynccontextmanager
        from types import SimpleNamespace

        class FakeSession:
            def __init__(self, *_):
                pass

            async def __aenter__(self):
                return self

            async def __aexit__(self, *_):
                return None

            async def initialize(self):
                return None

            def get_server_capabilities(self):
                return SimpleNamespace(tools=True, resources=True, prompts=True)

            async def list_tools(self):
                return SimpleNamespace(tools=[SimpleNamespace(
                    name="remote_echo", description="Echo input",
                    inputSchema={"type": "object", "properties": {"value": {"type": "string"}}},
                )])

        @asynccontextmanager
        async def fake_transport(url, headers=None, auth=None):
            self.assertEqual(url, "https://mcp.example/mcp")
            yield object(), object(), lambda: "session-id"

        with tempfile.TemporaryDirectory() as directory:
            config = Path(directory) / "mcp.json"
            config.write_text(json.dumps({"mcpServers": {
                "remote": {
                    "transport": "streamable_http",
                    "url": "https://mcp.example/mcp",
                    "auth": "none",
                },
            }}))
            with patch.object(mcp_tools, "CONFIG_PATH", config), \
                 patch("mcp.ClientSession", FakeSession), \
                 patch("mcp.client.streamable_http.streamablehttp_client", fake_transport):
                state = type("State", (), {
                    "catalog": mcp_tools.ToolCatalog([]),
                    "external_tools": {},
                    "mcp_status": [],
                })()
                from contextlib import AsyncExitStack
                async with AsyncExitStack() as stack:
                    await mcp_tools.connect_tools(state, stack)

        names = {item["function"]["name"] for item in state.catalog._dynamic_schemas}
        self.assertEqual(state.mcp_status[0]["status"], "connected")
        self.assertTrue(state.mcp_status[0]["resources_available"])
        self.assertTrue(state.mcp_status[0]["prompts_available"])
        self.assertTrue({
            "mcp_remote_remote_echo",
            "mcp_remote_list_resources",
            "mcp_remote_read_resource",
            "mcp_remote_list_resource_templates",
            "mcp_remote_list_prompts",
            "mcp_remote_get_prompt",
        }.issubset(names))

    async def test_mcp_discovery_reports_when_oauth_authorization_is_required(self):
        with tempfile.TemporaryDirectory() as directory:
            config = Path(directory) / "mcp.json"
            config.write_text(json.dumps({"mcpServers": {
                "remote": {
                    "transport": "streamable_http",
                    "url": "https://mcp.example/mcp",
                    "auth": "oauth",
                },
            }}))
            with patch.object(mcp_tools, "CONFIG_PATH", config), \
                 patch.object(mcp_tools, "AUTH_PATH", Path(directory) / "auth"):
                with runtime.task_scope(agent.TOOL_SCHEMAS) as state:
                    result = await agent._dispatch_tool("discover_tools", {"category": "mcp"})
                    self.assertIn("Authorization required on the MCP servers page", result)
                    self.assertEqual(state.mcp_status[0]["status"], "authorization_required")
                    await state.close()

    async def test_resource_and_prompt_operations_dispatch(self):
        from types import SimpleNamespace

        class FakeSession:
            async def list_resources(self, cursor=None):
                return SimpleNamespace(resources=[SimpleNamespace(
                    name="notes", uri="file:///notes", description="Notes", mimeType="text/plain",
                )], nextCursor=None)

            async def list_resource_templates(self, cursor=None):
                return SimpleNamespace(resourceTemplates=[SimpleNamespace(
                    name="note", uriTemplate="file:///notes/{id}", description="Note", mimeType="text/plain",
                )], nextCursor=None)

            async def read_resource(self, uri):
                return SimpleNamespace(contents=[SimpleNamespace(text="resource body")])

            async def list_prompts(self, cursor=None):
                return SimpleNamespace(prompts=[SimpleNamespace(
                    name="brief", description="Brief", arguments=[],
                )], nextCursor=None)

            async def get_prompt(self, name, arguments=None):
                message = SimpleNamespace(content=[SimpleNamespace(type="text", text="prompt body")])
                return SimpleNamespace(messages=[message])

        session = FakeSession()
        self.assertIn(
            '"uri": "file:///notes"',
            await mcp_tools.call_tool(mcp_tools.ActiveTool(session, "remote", "list_resources", "list_resources"), {}),
        )
        self.assertEqual(
            await mcp_tools.call_tool(mcp_tools.ActiveTool(session, "remote", "read_resource", "read_resource"),
                                      {"uri": "file:///notes"}),
            "resource body",
        )
        self.assertIn(
            '"name": "brief"',
            await mcp_tools.call_tool(mcp_tools.ActiveTool(session, "remote", "list_prompts", "list_prompts"), {}),
        )
        self.assertIn(
            '"uriTemplate": "file:///notes/{id}"',
            await mcp_tools.call_tool(
                mcp_tools.ActiveTool(session, "remote", "list_resource_templates", "list_resource_templates"), {},
            ),
        )
        self.assertEqual(
            await mcp_tools.call_tool(mcp_tools.ActiveTool(session, "remote", "get_prompt", "get_prompt"),
                                      {"name": "brief"}),
            "prompt body",
        )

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
