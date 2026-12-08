"""The eval runner scores real tool effects in a throwaway workspace (scripted model, no network)."""

import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

os.environ.setdefault("ASRAR_CHECKPOINTS", "0")  # tests must never snapshot a real workspace
ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend"))
sys.path.insert(0, str(ROOT))

from core import agent, memory, orchestrator  # noqa: E402
from evals import runner  # noqa: E402
from providers.base import ProviderCapabilities, ProviderResponse  # noqa: E402
from tools import bash_session  # noqa: E402

TASK = {
    "name": "fix-add",
    "prompt": "Fix the bug in calc.py so add() returns the sum.",
    "files": {
        "calc.py": "def add(a, b):\n    return a - b\n",
        "test_calc.py": "import calc\nassert calc.add(2, 3) == 5\n",
    },
    "checks": [
        {"type": "command", "run": "python3 test_calc.py", "expect_exit": 0},
        {"type": "unchanged", "path": "test_calc.py"},
        {"type": "response_contains", "text": "fixed"},
    ],
}


class ScriptedProvider:
    """First call writes the fix (or not); every later call gives a final answer."""

    capabilities = ProviderCapabilities()

    def __init__(self, fix: bool):
        self.fix = fix
        self.calls = 0

    def is_available(self):
        return True

    async def stream_complete(self, **kwargs):
        self.calls += 1
        response = ProviderResponse(content="", model_id="scripted", provider="anthropic")
        if self.calls == 1 and self.fix:
            response.tool_calls = [{"id": "w1", "name": "write_file", "args": {
                "path": "calc.py", "content": "def add(a, b):\n    return a + b\n", "overwrite": True}}]
        elif self.calls == 2 and self.fix:  # verify through the terminal, as a real model would
            response.tool_calls = [{"id": "r1", "name": "run_command", "args": {"command": "python3 test_calc.py"}}]
        else:
            response.content = "Fixed calc.py." if self.fix else "I looked at it."
            yield {"type": "token", "text": response.content}
        yield {"type": "done", "response": response}


class SuiteCase(unittest.IsolatedAsyncioTestCase):
    async def run_suite(self, provider):
        orchestrator.reset_circuit("anthropic")
        db_before = memory.DB_PATH
        with patch.dict(os.environ, {"ANTHROPIC_API_KEY": "test"}), \
             patch.object(agent, "get_provider", return_value=provider):
            report = await runner.run_suite([TASK], "claude-haiku")
        self.assertEqual(memory.DB_PATH, db_before)  # the isolated database is restored
        self.assertFalse(bash_session._sessions, "an eval case left a shell running")
        return report


class EvalRunnerTest(SuiteCase):
    async def test_passing_run_is_scored_from_the_workspace(self):
        report = await self.run_suite(ScriptedProvider(fix=True))
        result = report["results"][0]
        self.assertTrue(result["passed"], result)
        self.assertEqual(result["tools"], ["write_file", "run_command"])
        self.assertNotIn("not verified", result["response"])
        self.assertEqual((report["runs"], report["passed"], report["pass_rate"]), (1, 1, 1.0))

    async def test_failing_checks_are_reported(self):
        report = await self.run_suite(ScriptedProvider(fix=False))
        result = report["results"][0]
        self.assertFalse(result["passed"])
        failed = {check["type"] for check in result["checks"] if not check["passed"]}
        self.assertEqual(failed, {"command", "response_contains"})
        with tempfile.TemporaryDirectory() as directory:
            json_path, md_path = runner.write_report(report, Path(directory))
            self.assertEqual(json.loads(json_path.read_text())["passed"], 0)
            self.assertIn("| fix-add | 1 | FAIL |", md_path.read_text())


class UnverifiedEditTest(SuiteCase):
    async def test_an_unverified_edit_is_reported_incomplete(self):
        provider = ScriptedProvider(fix=True)
        provider.stream_complete = self.edit_then_stop(provider)
        report = await self.run_suite(provider)
        result = report["results"][0]
        self.assertTrue(result["incomplete"])
        self.assertFalse(result["passed"])
        self.assertTrue(all(check["passed"] for check in result["checks"]))  # the code is right, but unchecked
        self.assertIn("not verified", result["response"])

    @staticmethod
    def edit_then_stop(provider):
        original = provider.stream_complete

        async def stream(**kwargs):
            if provider.calls == 1:  # skip the verification step: answer straight after the nudge
                provider.calls += 1
            async for event in original(**kwargs):
                yield event
        return stream


class EvalTaskFilesTest(unittest.TestCase):
    def test_shipped_tasks_load(self):
        tasks = runner.load_tasks()
        self.assertGreaterEqual(len(tasks), 2)
        self.assertTrue(all(task["checks"] for task in tasks))

    def test_unknown_task_name_is_an_error(self):
        with self.assertRaises(ValueError):
            runner.load_tasks(only=["no-such-task"])

    def test_checks_without_the_engine(self):
        with tempfile.TemporaryDirectory() as directory:
            workspace = Path(directory)
            (workspace / "notes.txt").write_text("hello world\n")
            before = runner._snapshot(workspace)
            outcome = {"response": "The answer is verify_credentials.", "tool_calls": 3}
            run = lambda check: runner.run_check(check, workspace, outcome, before)["passed"]  # noqa: E731
            self.assertTrue(run({"type": "file_contains", "path": "notes.txt", "text": "world"}))
            self.assertTrue(run({"type": "file_lacks", "path": "notes.txt", "text": "bye"}))
            self.assertTrue(run({"type": "no_changes"}))
            self.assertTrue(run({"type": "response_contains", "any_of": ["nope", "VERIFY_CREDENTIALS"]}))
            self.assertFalse(run({"type": "max_tool_calls", "limit": 2}))
            self.assertTrue(run({"type": "command", "run": "echo hi", "stdout_equals": "hi"}))
            (workspace / "notes.txt").write_text("changed\n")
            self.assertFalse(run({"type": "unchanged", "path": "notes.txt"}))
            self.assertFalse(run({"type": "no_changes"}))
            self.assertFalse(run({"type": "bogus"}))


if __name__ == "__main__":
    unittest.main()
