"""Regression coverage for repeated work and real read-only concurrency."""

import asyncio
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack
from pathlib import Path
import sys
import threading
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, patch
import os
os.environ.setdefault("ASRAR_CHECKPOINTS", "0")  # tests must never snapshot a real workspace

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend"))

from core import agent, orchestrator
from core.progress import ToolProgressGuard
from core.tool_catalog import ToolCatalog
from providers.base import ProviderResponse


class ProgressGuardTest(unittest.TestCase):
    def test_new_ids_and_argument_order_do_not_hide_repeated_work(self):
        guard = ToolProgressGuard()
        for index in range(3):
            args = {"path": ".", "pattern": "name"} if index % 2 else {"pattern": "name", "path": "."}
            self.assertEqual(guard.stalled([
                {"id": f"call-{index}", "name": "search_code", "args": args},
            ], ["No matches"]), index == 2)

    def test_changing_observations_and_intervening_edits_reset_the_count(self):
        guard = ToolProgressGuard()
        read = [{"name": "read_file", "args": {"path": "app.py"}}]
        self.assertFalse(guard.stalled(read, ["old contents"]))
        self.assertFalse(guard.stalled(read, ["old contents"]))
        self.assertFalse(guard.stalled(read, ["new contents"]))
        self.assertFalse(guard.stalled(read, ["new contents"]))
        self.assertFalse(guard.observe("edit_file", {"path": "app.py"}, "edited"))
        self.assertFalse(guard.stalled(read, ["new contents"]))
        self.assertFalse(guard.stalled(read, ["new contents"]))
        guard.reset()
        self.assertFalse(guard.stalled(read, ["new contents"]))

    def test_alternating_and_three_round_cycles_are_detected(self):
        a = [{"name": "read_file", "args": {"path": "a.py"}}]
        b = [{"name": "list_dir", "args": {"path": "."}}]
        c = [{"name": "search_code", "args": {"pattern": "x"}}]
        guard = ToolProgressGuard()
        sequence = [a, b] * 3
        outcomes = [guard.stalled(calls, ["same"]) for calls in sequence]
        self.assertEqual(outcomes, [False] * 5 + [True])

        guard = ToolProgressGuard()
        sequence = [a, b, c] * 3
        outcomes = [guard.stalled(calls, ["same"]) for calls in sequence]
        self.assertEqual(outcomes, [False] * 8 + [True])

    def test_revisiting_a_file_between_new_reads_is_not_a_loop(self):
        guard = ToolProgressGuard()
        a = [{"name": "read_file", "args": {"path": "a.py"}}]
        for index in range(10):
            self.assertFalse(guard.stalled(a, ["same"]) if index % 2 == 0 else guard.stalled(
                [{"name": "read_file", "args": {"path": f"other{index}.py"}}], ["text"]))

    def test_results_beyond_ui_preview_are_compared(self):
        guard = ToolProgressGuard()
        calls = [{"name": "read_file", "args": {"path": "app.py"}}]
        for suffix in ["a", "a", "b", "b", "c"]:
            self.assertFalse(guard.stalled(calls, ["prefix" * 1000 + suffix]))

    def test_successful_commands_and_live_process_polls_are_exempt(self):
        for name in ["run_command", "inspect_process", "list_processes", "fetch_page", "run_tests"]:
            with self.subTest(tool=name):
                guard = ToolProgressGuard()
                for _ in range(5):
                    self.assertFalse(agent._stalled_tool_round(guard, [
                        {"name": name, "args": {}},
                    ], ["still running"]))

    def test_repeated_failures_of_mutating_tools_are_bounded(self):
        guard = ToolProgressGuard()
        for index in range(3):
            self.assertEqual(agent._stalled_tool_round(guard, [
                {"name": "edit_file", "args": {"path": "missing.py"}},
            ], ["Error: file not found"]), index == 2)


# A provider flagged small_model in the registry; the compact-profile tests use it.
SMALL_PROVIDER = "small-test"


class AgentEfficiencyTest(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        compact = patch.object(
            agent.model_registry, "compact_provider", side_effect=lambda name: name == SMALL_PROVIDER,
        )
        compact.start()
        self.addCleanup(compact.stop)

    def _patch_agent(self, provider):
        model = {"id": "test", "provider": "test", "display_name": "Test model"}
        decision = SimpleNamespace(
            selected_model_key="test", selected_model=model, fallback_chain=[],
            reason="test", task_type="coding",
        )
        stack = ExitStack()
        stack.enter_context(patch.object(agent, "route_async", AsyncMock(return_value=decision)))
        stack.enter_context(patch.object(agent, "load_registry", return_value={"models": {"test": model}}))
        stack.enter_context(patch.object(agent, "get_provider", return_value=provider))
        stack.enter_context(patch.object(agent, "_log"))
        stack.enter_context(patch.object(orchestrator, "is_available", return_value=True))
        stack.enter_context(patch.object(orchestrator, "record_success"))
        return stack

    def test_actionable_intents_require_tools_across_models_but_not_for_chat(self):
        for task_type in ["coding", "document_work", "pc_diagnosis", "shell_automation", "web_research", "analysis"]:
            with self.subTest(task_type=task_type):
                self.assertEqual(agent._tool_choice_for_iteration(task_type, 0), "required")
        self.assertEqual(
            agent._tool_choice_for_iteration("general", 0, explicit_intent=True),
            "required",
        )
        self.assertIsNone(agent._tool_choice_for_iteration("fast_chat", 0))
        self.assertIsNone(agent._tool_choice_for_iteration("coding", 1))
        self.assertIsNone(agent._tool_choice_for_iteration("coding", 0, sticky=True))

    async def test_selected_model_system_prompt_is_built_once_on_both_paths(self):
        model = {"id": "test", "provider": "test", "display_name": "Test model"}
        for streamed in (False, True):
            with self.subTest(streamed=streamed):
                provider = SimpleNamespace(is_available=lambda: True)
                response = ProviderResponse("Done.", model["id"], "test")

                async def complete(**_kwargs):
                    return response

                async def stream_complete(**_kwargs):
                    yield {"type": "token", "text": "Done."}
                    yield {"type": "done", "response": response}

                provider.complete = complete
                if streamed:
                    provider.stream_complete = stream_complete
                patches = self._patch_agent(provider)
                with patches, \
                        patch.object(agent.skill_catalog, "prompt_context", return_value=("", [])), \
                        patch.object(agent, "_candidate_system_prompt", wraps=agent._candidate_system_prompt) as build_prompt:
                    if streamed:
                        events = [event async for event in agent.run_task_stream("do the task")]
                        self.assertEqual(events[-1]["response"], "Done.")
                    else:
                        result = await agent.run_task("do the task")
                        self.assertEqual(result["response"], "Done.")

                self.assertEqual(build_prompt.call_count, 1)

    async def test_local_shell_automation_requires_tool_then_allows_a_final_answer(self):
        model = {"id": "local-test", "provider": SMALL_PROVIDER, "display_name": "Local test"}
        decision = SimpleNamespace(
            selected_model_key="local-test", selected_model=model, fallback_chain=[],
            reason="local test", task_type="shell_automation",
        )
        from providers.compatible import CompatibleProvider

        provider = CompatibleProvider()
        provider.name = SMALL_PROVIDER
        provider.is_available = lambda: True
        tool_choices = []

        async def stream_complete(**kwargs):
            tool_choices.append(kwargs.get("tool_choice"))
            if len(tool_choices) == 1:
                text = (
                    '{{"name": "run_command", "arguments": {"command": "df -h"}}} '
                    "This displays the disk space usage."
                )
                yield {"type": "token", "text": text}
                response = ProviderResponse(
                    text, model["id"], SMALL_PROVIDER, success=False,
                    error="Provider error: completion stopped with length",
                    finish_reason="length",
                )
            else:
                response = ProviderResponse("Command completed.", model["id"], SMALL_PROVIDER)
            yield {"type": "done", "response": response}

        provider.stream_complete = stream_complete
        patches = ExitStack()
        patches.enter_context(patch.object(agent, "route_async", AsyncMock(return_value=decision)))
        patches.enter_context(patch.object(agent, "load_registry", return_value={"models": {"local-test": model}}))
        patches.enter_context(patch.object(agent, "get_provider", return_value=provider))
        patches.enter_context(patch.object(agent.skill_catalog, "prompt_context", return_value=("", [])))
        patches.enter_context(patch.object(agent, "_log"))
        patches.enter_context(patch.object(orchestrator, "is_available", return_value=True))
        patches.enter_context(patch.object(orchestrator, "record_success"))
        execute = AsyncMock(return_value="Filesystem report")
        patches.enter_context(patch.object(agent, "_call_tool", execute))

        with patches:
            events = [event async for event in agent.run_task_stream("run that")]

        self.assertEqual(tool_choices, ["required", None])
        execute.assert_awaited_once_with("run_command", {"command": "df -h"}, conversation_id=None)
        self.assertEqual(events[-1]["response"], "Command completed.")

    def test_embedded_local_tool_json_is_only_recovered_when_required(self):
        response = (
            '{{"name": "run_command", "arguments": {"command": "df -h"}}} '
            "This displays the disk space usage."
        )
        tools = {"run_command"}
        self.assertIsNone(agent._parse_local_text_tool_call(response, tools))
        recovered = agent._parse_local_text_tool_call(response, tools, allow_embedded=True)
        self.assertEqual(recovered["name"], "run_command")
        self.assertEqual(recovered["args"], {"command": "df -h"})

    def test_local_prompt_and_general_tasks_use_coding_agent_role(self):
        with patch.object(agent.skill_catalog, "prompt_context", return_value=("", [])):
            prompt, _ = agent._candidate_system_prompt(SMALL_PROVIDER, "inspect this repository", "")

        normalized_prompt = " ".join(prompt.split())
        self.assertIn("coding agent", prompt)
        self.assertIn('Treat task labels such as "general" as routing metadata', normalized_prompt)
        self.assertIn("Never print JSON, XML, or fenced text that imitates a tool call", prompt)
        self.assertIn("Use diagnose_system only when asked about the computer", prompt)

        state = SimpleNamespace(catalog=ToolCatalog(agent.TOOL_SCHEMAS))
        agent._configure_task_tools(state, "general", SMALL_PROVIDER, reset=True)
        enabled = {schema["function"]["name"] for schema in state.catalog.schemas}
        self.assertTrue({
            "read_file", "list_dir", "edit_file", "write_file",
            "search_code", "find_files", "run_tests", "run_command",
        } <= enabled)
        self.assertLessEqual(len(enabled), 10)
        self.assertNotIn("diagnose_system", enabled)
        self.assertNotIn("pip_install", enabled)

        shell_state = SimpleNamespace(catalog=ToolCatalog(agent.TOOL_SCHEMAS))
        agent._configure_task_tools(shell_state, "shell_automation", SMALL_PROVIDER, reset=True)
        shell_enabled = {schema["function"]["name"] for schema in shell_state.catalog.schemas}
        self.assertEqual(shell_enabled, {
            "run_command", "pip_install", "npm_install", "discover_tools", "use_skill",
        })

    async def test_local_fenced_tool_json_is_adapted_to_a_native_call(self):
        tool_text = '```json\n{"name":"read_file","arguments":{"path":"/mnt/sda5/Agent\\\\ 01/asrar/README.md"}}\n```'

        async def stream(**kwargs):
            for part in ["```", "json\n", '{"name":"read_file","arguments":', '{"path":"README.md"}}\n```']:
                yield {"type": "token", "text": part}
            yield {
                "type": "done",
                "response": ProviderResponse(tool_text, "local", SMALL_PROVIDER),
            }

        provider = SimpleNamespace(name=SMALL_PROVIDER, stream_complete=stream)
        with agent.runtime_mgr.task_scope(agent.TOOL_SCHEMAS) as state:
            agent._configure_task_tools(state, "general", SMALL_PROVIDER, reset=True)
            events = [event async for event in agent._stream_provider(
                provider, messages=[], system="", model_id="local", max_tokens=128,
            )]

        self.assertEqual([event["type"] for event in events], ["done"])
        response = events[0]["response"]
        self.assertEqual(response.content, "")
        self.assertEqual(response.tool_calls[0]["name"], "read_file")
        self.assertEqual(
            response.tool_calls[0]["args"],
            {"path": "/mnt/sda5/Agent 01/asrar/README.md"},
        )

    async def test_local_embedded_read_tool_runs_and_returns_its_result(self):
        model = {"id": "local-test", "provider": SMALL_PROVIDER, "display_name": "Local test"}
        decision = SimpleNamespace(
            selected_model_key="local-test", selected_model=model, fallback_chain=[],
            reason="local test", task_type="general",
        )
        from providers.compatible import CompatibleProvider

        provider = CompatibleProvider()
        provider.name = SMALL_PROVIDER
        provider.is_available = lambda: True
        requests = []
        tool_text = (
            "I'll inspect that folder now.\n"
            '```json\n{"name":"list_dir","arguments":{"path":"/mnt/sda5/dig/tara"}}\n```'
        )

        async def stream_complete(**kwargs):
            requests.append(kwargs)
            if len(requests) == 1:
                text = tool_text
                response = ProviderResponse(text, model["id"], SMALL_PROVIDER)
            else:
                text = "The folder contains main.py."
                response = ProviderResponse(text, model["id"], SMALL_PROVIDER)
            yield {"type": "token", "text": text}
            yield {"type": "done", "response": response}

        provider.stream_complete = stream_complete
        patches = ExitStack()
        patches.enter_context(patch.object(agent, "route_async", AsyncMock(return_value=decision)))
        patches.enter_context(patch.object(agent, "load_registry", return_value={"models": {"local-test": model}}))
        patches.enter_context(patch.object(agent, "get_provider", return_value=provider))
        patches.enter_context(patch.object(agent.skill_catalog, "prompt_context", return_value=("", [])))
        patches.enter_context(patch.object(agent, "_log"))
        patches.enter_context(patch.object(orchestrator, "is_available", return_value=True))
        patches.enter_context(patch.object(orchestrator, "record_success"))
        execute = AsyncMock(return_value="main.py\n")
        patches.enter_context(patch.object(agent, "_call_tool", execute))

        with patches:
            events = [event async for event in agent.run_task_stream("/mnt/sda5/dig/tara")]

        execute.assert_awaited_once_with(
            "list_dir", {"path": "/mnt/sda5/dig/tara"}, conversation_id=None,
        )
        self.assertIsNone(requests[0].get("tool_choice"))
        self.assertTrue(any(event.get("tool_result") == "list_dir" for event in events))
        self.assertEqual(events[-1]["response"], "The folder contains main.py.")

    def test_unforced_local_embedded_calls_cannot_run_mutating_tools(self):
        tool_schemas = agent.TOOL_SCHEMAS
        command = 'I could install this: {"name":"pip_install","arguments":{"package":"demo"}}'

        self.assertIsNone(agent._recover_local_text_tool_call(
            command, tool_schemas, force_tool_call=False,
        ))
        self.assertEqual(
            agent._recover_local_text_tool_call(command, tool_schemas, force_tool_call=True)["name"],
            "pip_install",
        )

    async def test_local_text_responses_keep_streaming_and_unknown_tool_json_stays_text(self):
        async def stream(**kwargs):
            yield {"type": "token", "text": "Hello."}
            yield {
                "type": "done",
                "response": ProviderResponse("Hello.", "local", SMALL_PROVIDER),
            }

        provider = SimpleNamespace(name=SMALL_PROVIDER, stream_complete=stream)
        with agent.runtime_mgr.task_scope(agent.TOOL_SCHEMAS):
            events = [event async for event in agent._stream_provider(
                provider, messages=[], system="", model_id="local", max_tokens=128,
            )]
        self.assertEqual([event.get("text") for event in events if event["type"] == "token"], ["Hello."])

        self.assertIsNone(agent._parse_local_text_tool_call(
            '```json\n{"name":"unknown_tool","arguments":{}}\n```',
            {"read_file"},
        ))

    async def test_buffered_task_stops_repeated_rounds_before_ten_model_calls(self):
        count = 0

        async def repeat(**kwargs):
            nonlocal count
            count += 1
            return "Looking again", [{"id": f"call-{count}", "name": "read_file", "args": {"path": "app.py"}}]

        with self._patch_agent(SimpleNamespace(is_available=lambda: True)), \
             patch.object(agent, "_llm_call_with_tools", new=repeat), \
             patch.object(agent, "_call_tool", AsyncMock(return_value="same contents")) as execute:
            result = await agent.run_task("read the file")
        self.assertEqual(count, 3)
        self.assertEqual(execute.await_count, 3)
        self.assertTrue(result["incomplete"])
        self.assertIn("identical results", result["response"])

    async def test_streamed_task_stops_repeated_rounds_and_surfaces_incomplete(self):
        calls = []

        async def stream(**kwargs):
            calls.append(kwargs)
            response = ProviderResponse("", "test", "test", tool_calls=[{
                "id": f"call-{len(calls)}", "name": "search_code", "args": {"pattern": "missing"},
            }])
            yield {"type": "done", "response": response}

        provider = SimpleNamespace(is_available=lambda: True, stream_complete=stream)
        with self._patch_agent(provider), \
             patch.object(agent, "_call_tool", AsyncMock(return_value="No matches")):
            events = [event async for event in agent.run_task_stream("find the function")]
        self.assertEqual(len(calls), 3)
        self.assertEqual(sum("tool_result" in event for event in events), 3)
        self.assertTrue(events[-1]["done"])
        self.assertTrue(events[-1]["incomplete"])

    async def test_identical_queries_with_changing_results_can_finish_normally(self):
        repeated = ("", [{"id": "call", "name": "read_file", "args": {"path": "app.py"}}])
        completion = AsyncMock(side_effect=[repeated, repeated, repeated, ("Completed", [])])
        with self._patch_agent(SimpleNamespace(is_available=lambda: True)), \
             patch.object(agent, "_llm_call_with_tools", new=completion), \
             patch.object(agent, "_call_tool", AsyncMock(side_effect=["one", "two", "three"])):
            result = await agent.run_task("inspect the results")
        self.assertEqual(completion.await_count, 4)
        self.assertEqual(result["response"], "Completed")
        self.assertFalse(result["incomplete"])

    async def test_round_limit_marks_both_paths_incomplete_despite_intermediate_narration(self):
        call = {"id": "call", "name": "run_command", "args": {"command": "echo running"}}
        completion = AsyncMock(return_value=("Finishing up", [call]))

        async def stream(**kwargs):
            yield {"type": "token", "text": "Finishing up"}
            yield {"type": "done", "response": ProviderResponse("Finishing up", "test", "test", tool_calls=[call])}

        provider = SimpleNamespace(is_available=lambda: True, stream_complete=stream)
        for streamed in [False, True]:
            with self.subTest(streamed=streamed), self._patch_agent(provider), \
                 patch.object(agent, "_max_tool_rounds", return_value=10), \
                 patch.object(agent, "_llm_call_with_tools", new=completion), \
                 patch.object(agent, "_call_tool", AsyncMock(return_value="running")) as execute:
                if streamed:
                    result = [event async for event in agent.run_task_stream("check jobs")][-1]
                else:
                    result = await agent.run_task("check jobs")
            self.assertEqual(execute.await_count, 10)
            self.assertTrue(result["incomplete"])
            self.assertIn("Stopped after 10 tool rounds", result["response"])
            self.assertIn("ASRAR_MAX_TOOL_ROUNDS", result["response"])

    async def _run_rounds(self, rounds: int, *, streamed: bool, max_rounds: int | None = None):
        """Drive a task that needs `rounds` distinct tool rounds before answering."""
        state = {"n": 0}

        def step():
            state["n"] += 1
            if state["n"] <= rounds:
                call = {"id": f"call-{state['n']}", "name": "run_command",
                        "args": {"command": f"step {state['n']}"}}
                return "Working", [call]
            return "All done.", []

        async def completion(**kwargs):
            return step()

        async def stream(**kwargs):
            text, calls = step()
            yield {"type": "done", "response": ProviderResponse(text, "test", "test", tool_calls=calls)}

        provider = SimpleNamespace(is_available=lambda: True, stream_complete=stream)
        patches = ExitStack()
        patches.enter_context(self._patch_agent(provider))
        patches.enter_context(patch.object(agent, "_llm_call_with_tools", new=completion))
        execute = patches.enter_context(patch.object(
            agent, "_call_tool", AsyncMock(side_effect=lambda name, args, **kw: f"ran {args['command']}"),
        ))
        if max_rounds is not None:
            patches.enter_context(patch.object(agent, "_max_tool_rounds", return_value=max_rounds))
        with patches:
            if streamed:
                result = [event async for event in agent.run_task_stream("long task")][-1]
            else:
                result = await agent.run_task("long task")
        return result, execute.await_count

    async def test_long_tasks_are_not_cut_off_at_ten_rounds(self):
        for streamed in [False, True]:
            with self.subTest(streamed=streamed):
                result, executed = await self._run_rounds(25, streamed=streamed)
                self.assertEqual(executed, 25)
                self.assertFalse(result.get("incomplete"))
                self.assertEqual(result["response"], "All done.")

    async def test_zero_round_limit_removes_the_cap(self):
        for streamed in [False, True]:
            with self.subTest(streamed=streamed):
                result, executed = await self._run_rounds(120, streamed=streamed, max_rounds=0)
                self.assertEqual(executed, 120)
                self.assertFalse(result.get("incomplete"))
                self.assertEqual(result["response"], "All done.")

    def test_round_limit_setting_parsing(self):
        cases = {"": agent.DEFAULT_MAX_TOOL_ROUNDS, "250": 250, "0": 0, "-5": 0,
                 "lots": agent.DEFAULT_MAX_TOOL_ROUNDS}
        for raw, expected in cases.items():
            with self.subTest(raw=raw), patch.object(agent, "setting", return_value=raw):
                self.assertEqual(agent._max_tool_rounds(), expected)
        self.assertEqual(agent.DEFAULT_MAX_TOOL_ROUNDS, 100)

    async def test_synchronous_file_reads_really_overlap_and_release_the_event_loop(self):
        barrier = threading.Barrier(2)
        worker_ids = []
        loop_thread = threading.get_ident()

        def read(path, max_chars=None, **kwargs):
            # The dispatcher resolves paths against the task workspace and
            # passes offset/limit, so compare by file name.
            worker_ids.append(threading.get_ident())
            barrier.wait(timeout=2)
            return SimpleNamespace(success=True, content=Path(path).name)

        calls = [{"name": "read_file", "args": {"path": path}} for path in ["first", "second"]]
        # Own the test's workers explicitly, so runner teardown does not need
        # to create another executor-shutdown thread in restricted sandboxes.
        with ThreadPoolExecutor(max_workers=2) as executor, \
             patch.object(asyncio.get_running_loop(), "_default_executor", executor), \
             patch.object(agent.files, "read_file", side_effect=read):
            results = await asyncio.wait_for(orchestrator.run_tool_calls(
                calls, lambda name, args, index: agent._call_tool(name, args),
            ), timeout=3)
        self.assertEqual(results, ["first", "second"])
        self.assertTrue(all(worker != loop_thread for worker in worker_ids))


if __name__ == "__main__":
    unittest.main()
