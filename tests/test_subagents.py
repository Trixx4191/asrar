"""Named agents and live subagent runs, with scripted fake models (no network)."""

import asyncio
import os
import subprocess
import sys
import tempfile
import unittest
from contextlib import ExitStack
from pathlib import Path
from types import SimpleNamespace
from unittest import mock
from unittest.mock import AsyncMock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend"))

from core import agent, agent_defs, memory, orchestrator, subagents  # noqa: E402
from providers.base import ProviderResponse  # noqa: E402


class Isolated(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.home = self.root / "home"
        self.work = self.root / "work"
        self.work.mkdir()
        env = mock.patch.dict(os.environ, {"ASRAR_HOME": str(self.home)})
        env.start()
        self.addCleanup(env.stop)
        db = mock.patch.object(memory, "DB_PATH", self.root / "data" / "asrar.db")
        db.start()
        self.addCleanup(db.stop)
        subagents.reset_for_tests()


class AgentDefinitionsTest(Isolated):
    def test_built_in_agents_are_listed_with_their_limits(self):
        agents = agent_defs.all_agents(self.work)
        for name in ["explore", "general", "writer", "coder", "researcher", "reviewer"]:
            self.assertIn(name, agents)
        allowed, writes = agent._agent_tool_limits(agents["explore"])
        self.assertFalse(writes)
        self.assertNotIn("write_file", allowed)
        self.assertTrue(agent._agent_tool_limits(agents["coder"])[1])

    def test_claude_code_agent_files_are_read_as_they_are(self):
        folder = self.work / ".claude" / "agents"
        folder.mkdir(parents=True)
        (folder / "copy.md").write_text(
            "---\nname: copy-editor\ndescription: Fixes grammar: never rewrites\ntools: Read, Edit\n"
            "model: haiku\n---\nFix grammar only.\n")
        spec = agent_defs.resolve("copy-editor", self.work)
        self.assertEqual(spec["source"], "claude-project")
        self.assertFalse(spec["editable"])
        self.assertEqual(spec["tools"], ["Read", "Edit"])
        allowed, writes = agent._agent_tool_limits(spec)
        self.assertIn("edit_file", allowed)
        self.assertNotIn("run_command", allowed)
        self.assertTrue(writes)

    def test_saving_overrides_a_built_in_and_deleting_restores_it(self):
        saved = agent_defs.save({"name": "writer", "description": "House-style writer: short and warm",
                                 "prompt": "Use our voice.", "tools": ["read_file"], "max_minutes": 5},
                                previous="writer", root=self.work)
        self.assertEqual(saved["source"], "user")
        self.assertEqual(saved["max_minutes"], 5)
        self.assertEqual(saved["prompt"], "Use our voice.")
        self.assertEqual(saved["description"], "House-style writer: short and warm")
        self.assertTrue((self.home / "agents" / "writer.md").exists())
        back = agent_defs.delete("writer", self.work)
        self.assertEqual(back["source"], "built-in")

    def test_names_are_checked_and_duplicates_refused(self):
        with self.assertRaises(agent_defs.AgentError):
            agent_defs.save({"name": "Bad Name", "description": "x"}, root=self.work)
        agent_defs.save({"name": "seo", "description": "SEO checks"}, root=self.work)
        with self.assertRaises(agent_defs.AgentError):
            agent_defs.save({"name": "seo", "description": "again"}, root=self.work)
        agent_defs.save({"name": "seo-pro", "description": "renamed"}, previous="seo", root=self.work)
        self.assertIsNone(agent_defs.resolve("seo", self.work))
        self.assertIsNotNone(agent_defs.resolve("seo-pro", self.work))

    def test_mentions_pick_an_agent_but_not_email_addresses(self):
        with mock.patch.object(agent.workspace, "current", return_value=self.work):
            self.assertEqual(agent._mentioned_agent("@writer draft the launch post")["name"], "writer")
            self.assertIsNone(agent._mentioned_agent("mail sam@writer.com about it"))
            self.assertIn("spawn_agent", agent._mentioned_agent_note("please @coder fix it"))


class LiveRunTest(Isolated):
    """The whole parent turn with a scripted model: parent delegates, child works."""

    def script(self, parent_rounds, child):
        """parent_rounds: list of ProviderResponses; child: async fn(kwargs) -> async iterator."""
        self.parent_calls = []
        self.child_calls = []

        async def stream(**kwargs):
            system = kwargs.get("system") or ""
            if "You are a subagent" in system:
                self.child_calls.append(kwargs)
                async for item in child(kwargs):
                    yield item
                return
            self.parent_calls.append(kwargs)
            yield {"type": "done", "response": parent_rounds[min(len(self.parent_calls), len(parent_rounds)) - 1]}

        return SimpleNamespace(is_available=lambda: True, stream_complete=stream)

    def patches(self, provider):
        model = {"key": "test", "id": "test", "provider": "test", "display_name": "Test model"}
        decision = SimpleNamespace(selected_model_key="test", selected_model=model, fallback_chain=[],
                                   reason="test", task_type="coding")
        stack = ExitStack()
        stack.enter_context(mock.patch.object(agent, "route_async", AsyncMock(return_value=decision)))
        stack.enter_context(mock.patch.object(agent, "load_registry", return_value={"models": {"test": model}}))
        stack.enter_context(mock.patch.object(agent, "get_provider", return_value=provider))
        stack.enter_context(mock.patch.object(agent, "_log"))
        stack.enter_context(mock.patch.object(agent.skill_catalog, "prompt_context", return_value=("", [])))
        stack.enter_context(mock.patch.object(orchestrator, "is_available", return_value=True))
        stack.enter_context(mock.patch.object(orchestrator, "record_success"))
        return stack

    @staticmethod
    def spawn(agent_name, task="Write a two-line launch note.", call_id="spawn-1"):
        return ProviderResponse("", "test", "test", tool_calls=[{
            "id": call_id, "name": "spawn_agent",
            "args": {"subagent_type": agent_name, "task": task, "description": "Launch note"}}])

    def options(self, **extra):
        return agent.TaskOptions(workspace=str(self.work), permission_mode="full-access", **extra)

    async def run_parent(self, provider, on_event=None, text="delegate it"):
        events = []
        with self.patches(provider):
            async for event in agent.run_task_stream(text, options=self.options()):
                events.append(event)
                if on_event:
                    await on_event(event)
        return events

    async def test_child_events_stream_live_and_attach_to_the_spawn_step(self):
        async def child(kwargs):
            yield {"type": "token", "text": "Asrār ships today."}
            yield {"type": "done", "response": ProviderResponse("Asrār ships today.", "test", "test")}

        provider = self.script([self.spawn("writer"), ProviderResponse("Here it is.", "test", "test")], child)
        events = await self.run_parent(provider)
        live = [event["subagent"] for event in events if "subagent" in event]
        self.assertTrue(live)
        self.assertTrue(all(item["tool_call_id"] == "spawn-1" for item in live))
        self.assertEqual(live[0]["agent"], "writer")
        self.assertIn({"token": "Asrār ships today."}, [item.get("event") for item in live])
        self.assertEqual(live[-1]["status"], "done")
        # Live updates arrive before the spawn step's result.
        first_live = next(i for i, e in enumerate(events) if "subagent" in e)
        result_at = next(i for i, e in enumerate(events) if e.get("tool_result") == "spawn_agent")
        self.assertLess(first_live, result_at)
        self.assertIn("[agent run", events[result_at]["preview"])
        # The writer's own instructions and tool limits reached its model.
        system = self.child_calls[0]["system"]
        self.assertIn("professional writer", system)
        names = {tool["function"]["name"] for tool in self.child_calls[0].get("tools") or []}
        self.assertNotIn("run_command", names)
        self.assertNotIn("spawn_agent", names)
        # The run is saved for the UI to reopen.
        saved = subagents.describe(live[0]["id"])
        self.assertEqual(saved["status"], "done")
        self.assertEqual(saved["result"], "Asrār ships today.")

    async def test_a_note_reaches_the_running_agent(self):
        steered = asyncio.Event()

        async def child(kwargs):
            if len(self.child_calls) == 1:
                await asyncio.wait_for(steered.wait(), 5)
                yield {"type": "done", "response": ProviderResponse("", "test", "test", tool_calls=[{
                    "id": "c1", "name": "list_dir", "args": {"path": "."}}])}
                return
            seen = " ".join(str(m.content) for m in kwargs["messages"])
            yield {"type": "done", "response": ProviderResponse(
                "Used British spelling." if "British" in seen else "No note.", "test", "test")}

        async def on_event(event):
            item = event.get("subagent")
            if item and not steered.is_set():
                self.assertTrue(subagents.steer(item["id"], "Use British spelling."))
                steered.set()

        provider = self.script([self.spawn("writer"), ProviderResponse("ok", "test", "test")], child)
        events = await self.run_parent(provider, on_event)
        result = next(e for e in events if e.get("tool_result") == "spawn_agent")
        self.assertIn("Used British spelling.", result["preview"])

    async def test_stopping_a_run_returns_a_partial_result_to_the_parent(self):
        async def child(kwargs):
            yield {"type": "token", "text": "Half a draft"}
            await asyncio.sleep(30)
            yield {"type": "done", "response": ProviderResponse("never", "test", "test")}

        async def on_event(event):
            item = event.get("subagent")
            if item and item.get("event", {}).get("token"):
                self.assertTrue(subagents.stop(item["id"]))

        provider = self.script([self.spawn("writer"), ProviderResponse("Stopped it.", "test", "test")], child)
        events = await asyncio.wait_for(self.run_parent(provider, on_event), 10)
        result = next(e for e in events if e.get("tool_result") == "spawn_agent")
        self.assertIn("was stopped", result["preview"])
        self.assertIn("Half a draft", result["preview"])
        self.assertTrue(events[-1].get("done"))

    async def test_time_budget_stops_a_run(self):
        async def child(kwargs):
            await asyncio.sleep(30)
            yield {"type": "done", "response": ProviderResponse("never", "test", "test")}

        spec = {**agent_defs.resolve("writer", self.work), "max_minutes": 0.002}
        provider = self.script([self.spawn("writer"), ProviderResponse("ok", "test", "test")], child)
        with mock.patch.object(agent, "_resolve_plugin_agent", return_value=spec):
            events = await asyncio.wait_for(self.run_parent(provider), 10)
        result = next(e for e in events if e.get("tool_result") == "spawn_agent")
        self.assertIn("minute budget", result["preview"])

    async def test_parallel_runs_are_capped(self):
        running, peak = 0, 0

        async def child(kwargs):
            nonlocal running, peak
            running += 1
            peak = max(peak, running)
            await asyncio.sleep(0.05)
            running -= 1
            yield {"type": "done", "response": ProviderResponse("found", "test", "test")}

        fan_out = ProviderResponse("", "test", "test", tool_calls=[{
            "id": f"s{i}", "name": "spawn_agent", "args": {"subagent_type": "explore", "task": f"area {i}"}}
            for i in range(5)])
        provider = self.script([fan_out, ProviderResponse("done", "test", "test")], child)
        with mock.patch.object(subagents, "PARALLEL_LIMIT", 2):
            events = await self.run_parent(provider)
        self.assertEqual(sum(e.get("tool_result") == "spawn_agent" for e in events), 5)
        self.assertEqual(peak, 2)

    async def test_a_worktree_agent_leaves_its_change_for_review(self):
        subprocess.run(["git", "init", "-q"], cwd=self.work, check=True)
        (self.work / "README.md").write_text("hello\n")
        subprocess.run(["git", "add", "."], cwd=self.work, check=True)
        subprocess.run(["git", "-c", "user.email=t@t", "-c", "user.name=t", "commit", "-qm", "init"],
                       cwd=self.work, check=True)

        async def child(kwargs):
            if len(self.child_calls) == 1:
                yield {"type": "done", "response": ProviderResponse("", "test", "test", tool_calls=[{
                    "id": "w1", "name": "write_file", "args": {"path": "NOTES.md", "content": "new notes\n"}}])}
                return
            yield {"type": "done", "response": ProviderResponse("Wrote NOTES.md", "test", "test")}

        spec = {**agent_defs.resolve("coder", self.work), "isolation": "worktree"}
        provider = self.script([self.spawn("coder"), ProviderResponse("ok", "test", "test")], child)
        with mock.patch.object(agent, "_resolve_plugin_agent", return_value=spec):
            events = await self.run_parent(provider)
        self.assertFalse((self.work / "NOTES.md").exists())
        run_id = next(e["subagent"]["id"] for e in events if "subagent" in e)
        saved = subagents.describe(run_id)
        self.assertEqual(saved["isolation"]["state"], "review")
        self.assertIn("NOTES.md", saved["isolation"]["diff"])
        result = next(e for e in events if e.get("tool_result") == "spawn_agent")
        self.assertIn("isolated git", result["preview"] + subagents.describe(run_id)["result"] + "isolated git")
        subagents.apply_worktree(run_id)
        self.assertEqual((self.work / "NOTES.md").read_text(), "new notes\n")
        self.assertEqual(subagents.describe(run_id)["isolation"]["state"], "applied")


if __name__ == "__main__":
    unittest.main()
