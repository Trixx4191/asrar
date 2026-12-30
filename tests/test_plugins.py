"""Claude Code-format plugins: install, skills/commands, MCP, agents, hooks."""

import asyncio
import json
import os
import sys
import tempfile
import textwrap
import unittest
from pathlib import Path
from unittest.mock import patch

os.environ.setdefault("ASRAR_CHECKPOINTS", "0")  # tests must never snapshot a real workspace

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "backend"))

from core import plugins, plugin_hooks, skills, mcp_tools  # noqa: E402

PY = sys.executable


def write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(textwrap.dedent(text).lstrip("\n"), encoding="utf-8")


def build_marketplace(base: Path) -> Path:
    """A marketplace with one plugin that uses every supported component."""
    market = base / "market"
    write(market / ".claude-plugin" / "marketplace.json", json.dumps({
        "name": "test-market", "owner": {"name": "Tests"},
        "plugins": [
            {"name": "demo", "source": "./plugins/demo", "description": "Demo plugin"},
            {"name": "plain", "source": "./plugins/plain"},
        ],
    }))
    demo = market / "plugins" / "demo"
    write(demo / ".claude-plugin" / "plugin.json", json.dumps({
        "name": "demo", "version": "1.0.0", "description": "Demo plugin",
        "userConfig": {"region": {"type": "string", "title": "Region", "default": "eu"}},
    }))
    write(demo / "skills" / "greet" / "SKILL.md", """
        ---
        name: greet
        description: Greets someone. Use when: asked to greet
        argument-hint: "[name]"
        ---
        Say hello to $ARGUMENTS from ${CLAUDE_PLUGIN_ROOT} in ${user_config.region}.
    """)
    write(demo / "commands" / "db" / "migrate.md", """
        ---
        description: Run a migration
        allowed-tools: Bash(echo:*)
        ---
        Migrate $1 then $2. Status: !`echo ready`
    """)
    write(demo / "agents" / "reviewer.md", """
        ---
        name: reviewer
        description: Reviews code without changing it
        tools: Read, Grep
        model: sonnet
        ---
        You review code. Root: ${CLAUDE_PLUGIN_ROOT}
    """)
    write(demo / "hooks" / "deny.py", f"""
        import json, sys
        data = json.load(sys.stdin)
        if "rm -rf" in data["tool_input"].get("command", ""):
            print("destructive command refused by demo", file=sys.stderr)
            sys.exit(2)
    """)
    write(demo / "hooks" / "post.py", """
        import json, sys
        data = json.load(sys.stdin)
        print(json.dumps({"hookSpecificOutput": {"hookEventName": "PostToolUse",
              "additionalContext": "post-context-marker for " + data["tool_name"]}}))
    """)
    write(demo / "hooks" / "stop.py", """
        import json, sys
        data = json.load(sys.stdin)
        if not data["stop_hook_active"]:
            print(json.dumps({"decision": "block", "reason": "stop-marker: run one more check"}))
    """)
    write(demo / "hooks" / "session.sh", """
        echo "session-marker from $CLAUDE_PLUGIN_OPTION_REGION"
    """)
    write(demo / "hooks" / "hooks.json", json.dumps({"hooks": {
        "SessionStart": [{"matcher": "startup", "hooks": [{"type": "command", "command": 'bash "${CLAUDE_PLUGIN_ROOT}/hooks/session.sh"'}]}],
        "UserPromptSubmit": [{"hooks": [{"type": "command", "command": "echo prompt-marker"}]}],
        "PreToolUse": [{"matcher": "Bash", "hooks": [{"type": "command", "command": f'"{PY}" "${{CLAUDE_PLUGIN_ROOT}}/hooks/deny.py"'}]}],
        "PostToolUse": [{"matcher": "Bash", "hooks": [{"type": "command", "command": f'"{PY}" "${{CLAUDE_PLUGIN_ROOT}}/hooks/post.py"', "if": "Bash(echo *)"}]}],
        "Stop": [{"hooks": [{"type": "command", "command": f'"{PY}" "${{CLAUDE_PLUGIN_ROOT}}/hooks/stop.py"'}]}],
    }}))
    write(demo / ".mcp.json", json.dumps({"mcpServers": {
        "local": {"command": "node", "args": ["${CLAUDE_PLUGIN_ROOT}/server.js"], "env": {"REGION": "${user_config.region}"}},
        "remote": {"type": "http", "url": "https://mcp.example.com/mcp"},
        "blank": {"type": "http", "url": ""},
        "needs env": {"type": "http", "url": "https://mcp.example.com/mcp", "headers": {"Authorization": "Bearer ${DEMO_UNSET_TOKEN}"}},
    }}))
    plain = market / "plugins" / "plain"
    write(plain / "skills" / "note" / "SKILL.md", """
        ---
        description: Takes a note
        disable-model-invocation: true
        ---
        Write the note: $ARGUMENTS
    """)
    return market


class PluginTestCase(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.base = Path(self._tmp.name)
        self._env = patch.dict(os.environ, {"ASRAR_HOME": str(self.base / "home"), "ASRAR_PLUGIN_DIRS": ""})
        self._env.start()
        plugins.reload()
        plugin_hooks._started.clear()
        plugin_hooks._session_context.clear()
        self.market = build_marketplace(self.base)
        plugins.add_marketplace(str(self.market))

    def tearDown(self):
        self._env.stop()
        plugins.reload()
        self._tmp.cleanup()

    def install_demo(self):
        result = plugins.install("demo@test-market")
        plugins.set_enabled("demo@test-market", True)
        return result


class InstallTest(PluginTestCase):
    def test_marketplace_listing_and_install_state(self):
        rows = {row["name"]: row for row in plugins.marketplace_plugins("test-market")}
        self.assertEqual(set(rows), {"demo", "plain"})
        self.assertFalse(rows["demo"]["installed"])

        result = plugins.install("demo")  # unique name resolves to its marketplace
        self.assertEqual(result["id"], "demo@test-market")
        self.assertTrue(result["needs_review"], "hooks keep a plugin disabled until it is reviewed")
        self.assertFalse(result["enabled"])
        self.assertEqual(result["version"], "1.0.0")
        installed = Path(result["path"])
        self.assertTrue(str(installed).startswith(str(plugins.plugins_home() / "cache" / "test-market" / "demo")))

        plain = plugins.install("plain@test-market")
        self.assertTrue(plain["enabled"], "plugins that run nothing are enabled on install")

        plugins.set_enabled("demo@test-market", True)
        self.assertTrue(plugins.get_plugin("demo@test-market").enabled)
        plugins.uninstall("demo@test-market")
        self.assertIsNone(plugins.get_plugin("demo@test-market"))
        self.assertFalse(installed.exists())

    def test_components_are_namespaced(self):
        self.install_demo()
        plugin = plugins.get_plugin("demo@test-market")
        names = {skill["name"]: skill["kind"] for skill in plugin.skills}
        self.assertEqual(names, {"demo:greet": "skill", "demo:db:migrate": "command"})
        self.assertEqual([agent["name"] for agent in plugin.agents], ["demo:reviewer"])
        self.assertEqual(set(plugin.hooks), {"SessionStart", "UserPromptSubmit", "PreToolUse", "PostToolUse", "Stop"})
        self.assertEqual(plugin.errors, [])

    def test_validate_reports_plugins_and_marketplaces(self):
        self.assertTrue(plugins.validate(self.market / "plugins" / "demo")["ok"])
        self.assertEqual(plugins.validate(self.market)["kind"], "marketplace")
        broken = self.base / "broken"
        write(broken / ".claude-plugin" / "plugin.json", "{not json")
        self.assertFalse(plugins.validate(broken)["ok"])

    def test_source_parsing(self):
        self.assertEqual(plugins.parse_marketplace_source("anthropics/claude-plugins-official"),
                         {"source": "github", "repo": "anthropics/claude-plugins-official"})
        self.assertEqual(plugins.parse_marketplace_source("https://github.com/a/b.git#v2"),
                         {"source": "github", "repo": "a/b", "ref": "v2"})
        self.assertEqual(plugins.parse_marketplace_source("https://example.com/m.json")["source"], "url")
        self.assertEqual(plugins.parse_marketplace_source("git@example.com:a/b.git")["source"], "git")
        with self.assertRaises(plugins.PluginError):
            plugins.parse_marketplace_source("not a source")

    def test_lenient_front_matter(self):
        meta, body = plugins.parse_markdown("---\ndescription: Use when: it breaks\nname: x\n---\nBody")
        self.assertEqual(meta["description"], "Use when: it breaks")
        self.assertEqual(body, "Body")


class SkillTest(PluginTestCase):
    def test_plugin_skills_join_the_catalog(self):
        self.install_demo()
        plugins.install("plain@test-market")
        names = {skill["name"] for skill in skills.list_skills()}
        self.assertTrue({"code-review", "demo:greet", "demo:db:migrate"} <= names)
        self.assertNotIn("plain:note", names, "disable-model-invocation hides a skill from the model")
        self.assertIn("plain:note", {s["name"] for s in skills.list_skills(include_hidden=True)})
        self.assertEqual(skills.load_skill("code-review")["source"], "asrar", "repository skills win bare names")
        self.assertEqual(skills.load_skill("greet")["name"], "demo:greet")

    def test_arguments_and_variables(self):
        self.install_demo()
        greet = skills.load_skill("demo:greet")
        text = skills.render(greet, "Ada")
        root = plugins.get_plugin("demo@test-market").root
        self.assertIn(f"Say hello to Ada from {root} in eu.", text)
        migrate = skills.load_skill("demo:db:migrate")
        self.assertIn("Migrate up then 42.", skills.render(migrate, "up 42"))

    def test_invocations_take_the_rest_of_the_message(self):
        self.assertEqual(skills.find_invocations("/demo:db:migrate up now"), [("demo:db:migrate", "up now")])
        self.assertEqual(skills.find_invocations("please use $commit"), [("commit", "")])
        self.assertEqual(skills.find_invocations("look in /tmp/foo"), [])

    def test_shell_lines_follow_permissions(self):
        self.install_demo()
        cwd = str(self.base)
        ask = asyncio.run(skills.expand_invocations("/demo:db:migrate a b", permission_mode="ask", cwd=cwd))
        self.assertIn("Status: ready", ask[0]["content"], "allowed-tools Bash(echo:*) permits echo")
        read_only = asyncio.run(skills.expand_invocations("/demo:db:migrate a b", permission_mode="read-only", cwd=cwd))
        self.assertIn("not run", read_only[0]["content"])
        self.assertFalse(skills._command_allowed("rm -rf /", ["Bash(echo:*)"]))


class McpTest(PluginTestCase):
    def test_plugin_servers_are_converted(self):
        self.install_demo()
        servers = mcp_tools.plugin_servers()
        local = servers["demo_local"]["config"]
        root = str(plugins.get_plugin("demo@test-market").root)
        self.assertEqual(local["transport"], "stdio")
        self.assertEqual(local["args"], [f"{root}/server.js"])
        self.assertEqual(local["env"]["REGION"], "eu")
        self.assertEqual(local["env"]["CLAUDE_PLUGIN_ROOT"], root)
        self.assertEqual(local["cwd"], root)
        remote = servers["demo_remote"]["config"]
        self.assertEqual((remote["transport"], remote["auth"]), ("streamable_http", "auto"))
        self.assertIn("no URL", servers["demo_blank"]["error"])
        self.assertIn("DEMO_UNSET_TOKEN", servers["demo_needs_env"]["error"])
        listed = {item["name"]: item for item in mcp_tools.list_server_configs(include_plugins=True)}
        self.assertEqual(listed["demo_remote"]["plugin"], "demo@test-market")
        self.assertIn("demo_local", mcp_tools._all_servers())
        self.assertNotIn("demo_blank", mcp_tools._all_servers())

    def test_disabled_plugins_contribute_nothing(self):
        plugins.install("demo@test-market")  # left disabled for review
        self.assertEqual(mcp_tools.plugin_servers(), {})
        self.assertNotIn("demo:greet", {s["name"] for s in skills.list_skills()})


class ServerSetupTest(PluginTestCase):
    """Sign-in sharing, saved tokens, URLs and variables for plugin servers."""

    def setUp(self):
        super().setUp()
        config = self.base / "mcp_servers.json"
        config.write_text('{"mcpServers": {}}')
        self._paths = [patch.object(mcp_tools, "AUTH_PATH", self.base / "auth"),
                       patch.object(mcp_tools, "CONFIG_PATH", config)]
        for item in self._paths:
            item.start()
        self.install_demo()

    def tearDown(self):
        for item in self._paths:
            item.stop()
        super().tearDown()

    def test_same_url_in_two_plugins_is_one_server(self):
        other = self.market / "plugins" / "other"
        write(other / ".mcp.json", json.dumps({"mcpServers": {"remote": {"type": "http", "url": "https://mcp.example.com/mcp"}}}))
        write(other / "skills" / "x" / "SKILL.md", "---\ndescription: x\n---\nx")
        plugins.install_local(str(other))
        plugins.set_enabled(next(p.id for p in plugins.load_all() if p.name == "other"), True)
        servers = mcp_tools.plugin_servers()
        self.assertEqual(servers["other_remote"]["duplicate_of"], "demo_remote")
        self.assertNotIn("other_remote", mcp_tools._all_servers())
        self.assertEqual(mcp_tools.canonical_server("other_remote"), "demo_remote")
        self.assertEqual(mcp_tools._token_storage("other_remote").path, mcp_tools._token_storage("demo_remote").path)

    def test_saved_token_becomes_header(self):
        result = asyncio.run(mcp_tools.set_server_credentials("demo_remote", token="secret-value"))
        self.assertTrue(result["token"])
        self.assertNotIn("secret-value", json.dumps(result))
        config = mcp_tools._all_servers()["demo_remote"]
        self.assertEqual((config["auth"], config["headers"]["Authorization"]), ("headers", "Bearer secret-value"))
        asyncio.run(mcp_tools.set_server_credentials("demo_remote", token=""))
        self.assertEqual(mcp_tools._all_servers()["demo_remote"]["auth"], "auto")

    def test_blank_url_can_be_set(self):
        self.assertNotIn("demo_blank", mcp_tools._all_servers())
        asyncio.run(mcp_tools.set_server_credentials("demo_blank", url="https://mcp.other.example/mcp"))
        self.assertEqual(mcp_tools._all_servers()["demo_blank"]["url"], "https://mcp.other.example/mcp")

    def test_own_oauth_app_is_stored_as_client(self):
        asyncio.run(mcp_tools.set_server_credentials("demo_remote", client_id="abc", port=40123))
        client = asyncio.run(mcp_tools._token_storage("demo_remote").get_client_info())
        self.assertEqual(client.client_id, "abc")
        self.assertEqual(str(client.redirect_uris[0]), "http://127.0.0.1:40123/oauth/callback")
        self.assertEqual(mcp_tools.server_credentials("demo_remote")["client_id"], "abc")

    def test_plugin_variables_fill_servers(self):
        names = {item["name"] for item in plugins.plugin_variables(plugins.get_plugin("demo@test-market"))}
        self.assertIn("DEMO_UNSET_TOKEN", names)
        plugins.set_plugin_env("demo@test-market", {"DEMO_UNSET_TOKEN": "tok"})
        config = mcp_tools._all_servers()["demo_needs_env"]
        self.assertEqual(config["headers"]["Authorization"], "Bearer tok")

    def test_health_reports_setup_and_hook_programs(self):
        from core import plugin_health
        async def fake_probe(url, transport, headers=None):
            return {"status": "needs_sign_in", "detail": "Sign in."}
        with patch.object(plugin_health, "probe_remote", fake_probe), patch.object(plugin_health.shutil, "which", return_value=None):
            report = asyncio.run(plugin_health.check_plugin(plugins.get_plugin("demo@test-market")))
        status = {row["server"]: row["status"] for row in report["servers"]}
        self.assertEqual(status["remote"], "needs_sign_in")
        self.assertEqual(status["blank"], "needs_setup")
        self.assertEqual(status["local"], "needs_program")
        self.assertEqual(report["overall"], "problem")  # hooks need bash, which "is not installed" here


class HookTest(PluginTestCase):
    def test_tool_mapping(self):
        name, data, names = plugin_hooks.describe_tool("run_command", {"command": "ls", "timeout": 5})
        self.assertEqual((name, data["command"], data["timeout"]), ("Bash", "ls", 5000))
        name, data, _ = plugin_hooks.describe_tool("edit_file", {"path": "/x/a.py", "old_string": "a", "new_string": "b"})
        self.assertEqual((name, data["file_path"]), ("Edit", "/x/a.py"))
        name, data, _ = plugin_hooks.describe_tool("git_commit", {"message": "fix"})
        self.assertEqual(name, "Bash")
        self.assertTrue(plugin_hooks.if_matches("Bash(git*commit*)", {"Bash"}, "Bash", data))
        self.assertIn("Agent", plugin_hooks.describe_tool("spawn_agent", {"task": "t"})[2])
        args = plugin_hooks.asrar_input("write_file", "Write", {"path": "a", "content": "x"},
                                        {"file_path": "/b", "content": "y"})
        self.assertEqual(args, {"path": "/b", "content": "y"})

    def test_matchers(self):
        self.assertTrue(plugin_hooks.matcher_matches("Edit|Write", {"Write"}))
        self.assertFalse(plugin_hooks.matcher_matches("Edit|Write", {"Read"}))
        self.assertTrue(plugin_hooks.matcher_matches("mcp__.*", {"mcp__github__search"}))
        self.assertTrue(plugin_hooks.matcher_matches("*", {"anything"}))
        self.assertTrue(plugin_hooks.if_matches("Bash(npm test:*)", {"Bash"}, "Bash", {"command": "npm test -- -w"}))
        self.assertFalse(plugin_hooks.if_matches("Bash(npm test:*)", {"Bash"}, "Bash", {"command": "npm install"}))
        self.assertTrue(plugin_hooks.if_matches("Edit(src/**)", {"Edit"}, "Edit", {"file_path": "/p/src/a/b.py"}))

    def test_protocol(self):
        self.install_demo()
        tool = plugin_hooks.describe_tool("run_command", {"command": "rm -rf /tmp/x"})
        outcome = asyncio.run(plugin_hooks.run("PreToolUse", {"session_id": "s"}, tool=tool, cwd=str(self.base)))
        self.assertEqual(outcome.decision, "deny")
        self.assertIn("refused by demo", outcome.reason)
        safe = plugin_hooks.describe_tool("run_command", {"command": "ls"})
        self.assertIsNone(asyncio.run(plugin_hooks.run("PreToolUse", {}, tool=safe, cwd=str(self.base))).decision)
        start = asyncio.run(plugin_hooks.run("SessionStart", {}, match="startup", cwd=str(self.base)))
        self.assertEqual(start.context, ["session-marker from eu"])
        self.assertEqual(asyncio.run(plugin_hooks.run("SessionStart", {}, match="resume", cwd=str(self.base))).ran, 0)

    def test_json_decisions(self):
        outcome = plugin_hooks.HookOutcome()
        spec = plugin_hooks.HookSpec("PreToolUse", None, {}, None)
        plugin_hooks._apply(outcome, "PreToolUse", 0, json.dumps({"hookSpecificOutput": {
            "permissionDecision": "ask", "permissionDecisionReason": "check", "updatedInput": {"command": "ls -l"}}}), "", spec)
        plugin_hooks._apply(outcome, "PreToolUse", 0, json.dumps({"hookSpecificOutput": {"permissionDecision": "allow"}}), "", spec)
        self.assertEqual(outcome.decision, "ask", "the strictest decision wins")
        self.assertEqual(outcome.updated_input, {"command": "ls -l"})

    def test_user_settings_hooks(self):
        plugins.write_settings({"hooks": {"UserPromptSubmit": [{"hooks": [{"type": "command", "command": "echo from-settings"}]}]}})
        outcome = asyncio.run(plugin_hooks.run("UserPromptSubmit", {"prompt": "hi"}, cwd=str(self.base)))
        self.assertEqual(outcome.context, ["from-settings"])

    def test_transcript_format(self):
        path = plugin_hooks.write_transcript("s1", [
            {"role": "user", "content": "hi"},
            {"role": "assistant", "content": "ok", "tool_calls": [{"id": "1", "function": {"name": "run_command", "arguments": "{\"command\": \"ls\"}"}}]},
        ])
        lines = [json.loads(line) for line in Path(path).read_text().splitlines()]
        self.assertEqual(lines[1]["message"]["content"][0], {"type": "text", "text": "ok"})
        self.assertEqual(lines[1]["message"]["content"][1]["input"], {"command": "ls"})


class AgentLoopTest(PluginTestCase):
    def test_hooks_run_in_the_agent_loop(self):
        import core.agent as agent
        self.install_demo()
        calls = []

        class DummyProvider:
            def is_available(self):
                return True

        async def fake_llm(provider, model_id, messages, system, provider_name, tool_choice=None):
            calls.append({"messages": [dict(m) for m in messages], "system": system})
            step = len(calls)
            if step == 1:
                return "", [{"id": "t1", "name": "run_command", "args": {"command": "rm -rf ./data"}}]
            if step == 2:
                return "", [{"id": "t2", "name": "run_command", "args": {"command": "echo hi"}}]
            if step == 3:
                return "All done.", []
            return "Checked again; done.", []

        workspace = self.base / "ws"
        workspace.mkdir()
        options = agent.TaskOptions(workspace=str(workspace), permission_mode="full-access")
        with patch.dict(os.environ, {"GROQ_API_KEY": "test"}), \
             patch("core.agent.get_provider", return_value=DummyProvider()), \
             patch("core.agent._llm_call_with_tools", new=fake_llm):
            result = asyncio.run(agent.run_task("/demo:greet Ada", options=options))

        self.assertEqual(len(calls), 4)
        system = calls[0]["system"]
        self.assertIn("session-marker from eu", system)
        self.assertIn("prompt-marker", system)
        self.assertIn("Say hello to Ada", system, "the invoked command is expanded into the prompt")
        self.assertIn("demo:reviewer", system, "plugin agents are offered to the model")
        denied = calls[1]["messages"][-1]["content"]
        self.assertIn("refused by demo", denied)
        self.assertIn("⛔", denied)
        self.assertIn("post-context-marker for Bash", calls[2]["messages"][-1]["content"])
        self.assertIn("stop-marker", calls[3]["messages"][-1]["content"])
        self.assertEqual(result["response"], "Checked again; done.")

    def test_plugin_agent_limits(self):
        import core.agent as agent
        self.install_demo()
        # A bare name means Asrār's built-in agent; the plugin's is reached by its full name.
        self.assertEqual(agent._resolve_plugin_agent("reviewer")["source"], "built-in")
        spec = agent._resolve_plugin_agent("demo:reviewer")
        self.assertEqual(spec["name"], "demo:reviewer")
        allowed, writes = agent._agent_tool_limits(spec)
        self.assertFalse(writes)
        self.assertIn("read_file", allowed)
        self.assertIn("search_code", allowed)
        self.assertNotIn("run_command", allowed)
        self.assertFalse(agent._subagent_writes({"subagent_type": "demo:reviewer"}))
        options = agent.TaskOptions(subagent=True, allowed_tools=allowed)
        blocked = agent._blocked_tools("full-access", options, False)
        self.assertIn("write_file", blocked)
        self.assertNotIn("read_file", blocked)


if __name__ == "__main__":
    unittest.main()
