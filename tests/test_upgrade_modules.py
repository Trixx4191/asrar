"""The Claude Code/Codex-style building blocks: patching, permission modes, the
bubblewrap sandbox, checkpoints, the persistent shell, Claude requests and
streams, approvals, steering, project instructions, read_file paging and
shell-command verification."""

import asyncio
import json
import os
import sys
import tempfile
import unittest
from contextlib import asynccontextmanager
from pathlib import Path
from unittest.mock import patch

os.environ.setdefault("ASRAR_CHECKPOINTS", "0")  # tests must never snapshot a real workspace
ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend"))

import httpx  # noqa: E402

from core import approvals, checkpoints, instructions, memory, permissions, sandbox, steering, workspace  # noqa: E402
from providers import anthropic  # noqa: E402
from providers.base import Message  # noqa: E402
from tools import bash_session, files, patching, testing  # noqa: E402


class TempDirTest(unittest.TestCase):
    def setUp(self):
        self._temp = tempfile.TemporaryDirectory(prefix="asrar-test-")
        self.root = Path(self._temp.name).resolve()

    def tearDown(self):
        self._temp.cleanup()


# ─────────────────────────────────────────────────────────────
# Edits and patches
# ─────────────────────────────────────────────────────────────

class PatchingTest(TempDirTest):
    def test_replace_text_needs_a_unique_match_unless_replace_all(self):
        with self.assertRaisesRegex(patching.PatchError, "matches 2 places"):
            patching.replace_text("a = 1\na = 1\n", "a = 1", "a = 2")
        self.assertEqual(patching.replace_text("a = 1\na = 1\n", "a = 1", "a = 2", replace_all=True),
                         ("a = 2\na = 2\n", 2))

    def test_a_miss_explains_the_near_match(self):
        with self.assertRaises(patching.PatchError) as caught:
            patching.replace_text("def f():\n        return 1\n", "def f():\n    return 1", "x")
        self.assertIn("different whitespace", str(caught.exception))

    def test_multi_edit_is_all_or_nothing(self):
        content = "alpha\nbeta\n"
        self.assertEqual(patching.multi_edit_text(content, [
            {"old_string": "alpha", "new_string": "ALPHA"}, {"old_string": "beta", "new_string": "BETA"},
        ]), ("ALPHA\nBETA\n", 2))
        with self.assertRaisesRegex(patching.PatchError, "edit 2 of 2 failed, so no edits were applied"):
            patching.multi_edit_text(content, [
                {"old_string": "alpha", "new_string": "ALPHA"}, {"old_string": "gamma", "new_string": "G"},
            ])

    def test_apply_patch_adds_updates_moves_and_deletes(self):
        (self.root / "app.py").write_text("def greet():\n    return 'hi'\n\nprint(greet())\n")
        (self.root / "old.txt").write_text("bye\n")
        (self.root / "notes.md").write_text("draft\n")
        result = patching.apply_patch(
            "*** Begin Patch\n"
            "*** Add File: pkg/new.py\n+VALUE = 1\n"
            "*** Update File: app.py\n@@ def greet():\n-    return 'hi'\n+    return 'hello'\n"
            "*** Update File: notes.md\n*** Move to: docs/notes.md\n"
            "*** Delete File: old.txt\n"
            "*** End Patch\n",
            lambda path: self.root / path,
        )
        self.assertEqual((self.root / "pkg/new.py").read_text(), "VALUE = 1\n")
        self.assertIn("return 'hello'", (self.root / "app.py").read_text())
        self.assertFalse((self.root / "old.txt").exists())
        self.assertFalse((self.root / "notes.md").exists())
        self.assertEqual((self.root / "docs/notes.md").read_text(), "draft\n")
        self.assertTrue(any(path == "app.py" and "+    return 'hello'" in diff for path, diff in result.diffs))

    def test_a_failing_hunk_changes_nothing(self):
        (self.root / "a.py").write_text("x = 1\n")
        with self.assertRaises(patching.PatchError):
            patching.apply_patch(
                "*** Begin Patch\n*** Add File: b.py\n+y = 2\n"
                "*** Update File: a.py\n@@\n-x = 999\n+x = 2\n*** End Patch\n",
                lambda path: self.root / path,
            )
        self.assertFalse((self.root / "b.py").exists())
        self.assertEqual((self.root / "a.py").read_text(), "x = 1\n")


# ─────────────────────────────────────────────────────────────
# Permission modes
# ─────────────────────────────────────────────────────────────

class PermissionsTest(TempDirTest):
    def decide(self, mode, name, args, **kwargs):
        with workspace.scope(self.root):
            return permissions.decide(mode, name, args, **kwargs)

    def test_reads_are_always_allowed_and_full_access_allows_everything(self):
        for mode in ("read-only", "ask", "workspace-write"):
            self.assertEqual(self.decide(mode, "read_file", {"path": "/etc/hosts"}).action, "allow")
        self.assertEqual(self.decide("full-access", "run_command", {"command": "rm -rf build"}).action, "allow")

    def test_read_only_refuses_writes_and_sandboxes_commands(self):
        self.assertEqual(self.decide("read-only", "write_file", {"path": "a.py"}).action, "deny")
        sandboxed = self.decide("read-only", "run_command", {"command": "ls"}, sandbox_available=True)
        self.assertEqual((sandboxed.action, sandboxed.sandbox), ("allow", "read-only"))
        self.assertEqual(self.decide("read-only", "run_command", {"command": "ls"}).action, "deny")

    def test_ask_mode_asks_for_changes_and_commands(self):
        decision = self.decide("ask", "run_command", {"command": "npm test"})
        self.assertEqual(decision.action, "ask")
        self.assertIn("npm test", decision.reason)
        self.assertEqual(self.decide("ask", "edit_file", {"path": "a.py"}).action, "ask")

    def test_workspace_write_allows_edits_inside_and_asks_outside(self):
        self.assertEqual(self.decide("workspace-write", "write_file", {"path": "src/a.py"}).action, "allow")
        outside = self.decide("workspace-write", "write_file", {"path": str(Path.home() / ".bashrc")})
        self.assertEqual(outside.action, "ask")
        self.assertIn("outside the workspace", outside.reason)
        escape = Path.home() / "asrar-escape.py"  # only decided, never written
        patch_out = self.decide("workspace-write", "apply_patch", {"patch": f"*** Begin Patch\n*** Add File: {escape}\n+x\n*** End Patch"})
        self.assertEqual(patch_out.action, "ask")
        temp_write = self.decide("workspace-write", "write_file", {"path": "../scratch.txt"})  # /tmp is writable
        self.assertEqual(temp_write.action, "allow")
        command = self.decide("workspace-write", "run_command", {"command": "make"}, sandbox_available=True)
        self.assertEqual((command.action, command.sandbox), ("allow", "workspace-write"))
        self.assertEqual(self.decide("workspace-write", "pip_install", {"package": "requests"}).action, "ask")

    def test_allow_for_this_chat_is_scoped_to_the_tool_and_chat(self):
        try:
            permissions.grant_for_chat("chat-1", "run_command")
            self.assertEqual(self.decide("ask", "run_command", {"command": "ls"}, conversation_id="chat-1").action, "allow")
            self.assertEqual(self.decide("ask", "run_command", {"command": "ls"}, conversation_id="chat-2").action, "ask")
            self.assertEqual(self.decide("ask", "write_file", {"path": "a"}, conversation_id="chat-1").action, "ask")
        finally:
            permissions.clear_grants("chat-1")
        self.assertEqual(permissions.chat_grants("chat-1"), set())


# ─────────────────────────────────────────────────────────────
# bubblewrap sandbox
# ─────────────────────────────────────────────────────────────

class SandboxTest(TempDirTest):
    def test_workspace_write_binds_the_workspace_writable(self):
        argv = sandbox.wrap(["bash", "-c", "make"], sandbox.SandboxSpec("workspace-write", str(self.root)), str(self.root))
        joined = " ".join(argv)
        self.assertIn(f"--bind {self.root} {self.root}", joined)
        self.assertIn("--ro-bind / /", joined)
        self.assertNotIn("--unshare-net", argv)
        self.assertEqual(argv[-4:], ["--", "bash", "-c", "make"])

    def test_read_only_mode_and_network_off(self):
        argv = sandbox.wrap(["ls"], sandbox.SandboxSpec("read-only", str(self.root), network=False))
        joined = " ".join(argv)
        self.assertIn(f"--ro-bind {self.root} {self.root}", joined)
        self.assertNotIn(f"--bind {self.root}", joined.replace("--ro-bind", ""))
        self.assertIn("--unshare-net", argv)

    def test_failure_hint_mentions_escalation(self):
        hint = sandbox.explain_failure("touch: cannot touch '/etc/x': Read-only file system",
                                       sandbox.SandboxSpec("workspace-write", str(self.root)))
        self.assertIn("escalate=true", hint)
        self.assertEqual(sandbox.explain_failure("ok", None), "")

    @unittest.skipUnless(sandbox.available(), "bubblewrap is not usable here")
    def test_the_sandbox_really_blocks_writes(self):
        import subprocess
        target = self.root / "made.txt"
        read_only = sandbox.wrap(["touch", str(target)], sandbox.SandboxSpec("read-only", str(self.root)))
        proc = subprocess.run(read_only, capture_output=True, text=True, timeout=30)
        self.assertNotEqual(proc.returncode, 0)
        self.assertFalse(target.exists())
        writable = sandbox.wrap(["touch", str(target)], sandbox.SandboxSpec("workspace-write", str(self.root)))
        self.assertEqual(subprocess.run(writable, capture_output=True, timeout=30).returncode, 0)
        self.assertTrue(target.exists())


# ─────────────────────────────────────────────────────────────
# Checkpoints (shadow git)
# ─────────────────────────────────────────────────────────────

class CheckpointTest(TempDirTest):
    def setUp(self):
        super().setUp()
        self.workspace = self.root / "project"
        self.workspace.mkdir()
        patches = [
            patch.object(memory, "DB_PATH", self.root / "test.db"),
            patch.object(checkpoints, "STORE_DIR", self.root / "store"),
            patch.dict(os.environ, {"ASRAR_CHECKPOINTS": "1"}),
        ]
        for item in patches:
            item.start()
            self.addCleanup(item.stop)
        memory.init_db()
        self.conversation = memory.create_conversation("checkpoint test")

    def test_restore_puts_files_back_and_can_be_undone(self):
        (self.workspace / "calc.py").write_text("v1\n")
        (self.workspace / "keep.txt").write_text("same\n")
        first = checkpoints.snapshot(self.conversation, str(self.workspace), "Before: edit", user_message_id=1)
        self.assertIsNotNone(first)
        (self.workspace / "calc.py").write_text("v2\n")
        (self.workspace / "keep.txt").unlink()
        (self.workspace / "new").mkdir()
        (self.workspace / "new" / "extra.py").write_text("added\n")
        changed = checkpoints.changed_files(memory.get_checkpoint(first.id))
        self.assertEqual(sorted(line.split()[-1] for line in changed), ["calc.py", "keep.txt", "new/extra.py"])

        result = checkpoints.restore(memory.get_checkpoint(first.id))
        self.assertEqual((self.workspace / "calc.py").read_text(), "v1\n")
        self.assertEqual((self.workspace / "keep.txt").read_text(), "same\n")
        self.assertFalse((self.workspace / "new").exists())  # emptied folders go too
        self.assertEqual(result["removed"], ["new/extra.py"])
        self.assertEqual(sorted(result["reverted"]), ["calc.py", "keep.txt"])
        self.assertIsNotNone(memory.get_checkpoint(first.id)["restored_at"])

        # The pre-restore snapshot brings the newer files back and re-arms the checkpoint.
        undo = checkpoints.restore(memory.get_checkpoint(result["undo_checkpoint"]))
        self.assertEqual(undo["undid_restore_of"], first.id)
        self.assertEqual((self.workspace / "calc.py").read_text(), "v2\n")
        self.assertEqual((self.workspace / "new" / "extra.py").read_text(), "added\n")
        self.assertFalse((self.workspace / "keep.txt").exists())
        self.assertIsNone(memory.get_checkpoint(first.id)["restored_at"])

    def test_unchanged_workspace_reuses_the_snapshot_commit(self):
        (self.workspace / "a.txt").write_text("x\n")
        one = checkpoints.snapshot(self.conversation, str(self.workspace), "one", 1)
        two = checkpoints.snapshot(self.conversation, str(self.workspace), "two", 2)
        self.assertEqual(one.commit, two.commit)

    def test_disabled_or_unsuitable_workspaces_are_skipped(self):
        with patch.dict(os.environ, {"ASRAR_CHECKPOINTS": "0"}):
            self.assertIsNone(checkpoints.snapshot(self.conversation, str(self.workspace), "off", 1))
        self.assertFalse(checkpoints.suitable(str(Path.home())))
        self.assertFalse(checkpoints.suitable("/"))


# ─────────────────────────────────────────────────────────────
# Persistent shell
# ─────────────────────────────────────────────────────────────

class BashSessionTest(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self._temp = tempfile.TemporaryDirectory(prefix="asrar-shell-")
        self.root = Path(self._temp.name).resolve()
        (self.root / "sub").mkdir()
        self.session = bash_session.BashSession(str(self.root))

    async def asyncTearDown(self):
        await self.session.close()
        self._temp.cleanup()

    async def test_directory_and_variables_persist_between_commands(self):
        first = await self.session.run("cd sub && export GREETING=salaam", 20)
        self.assertEqual(first.exit_code, 0)
        second = await self.session.run('pwd; echo "$GREETING"', 20)
        self.assertEqual(second.output.split(), [str(self.root / "sub"), "salaam"])
        self.assertEqual(second.cwd, str(self.root / "sub"))

    async def test_exit_codes_and_stdin_closed(self):
        self.assertEqual((await self.session.run("exit_code_test() { return 3; }; exit_code_test", 20)).exit_code, 3)
        reading = await self.session.run("read -r line; echo \"got:$line\"", 20)
        self.assertIn("got:", reading.output)  # read hits EOF instead of hanging

    async def test_a_timeout_kills_the_command_and_the_next_one_runs(self):
        slow = await self.session.run("sleep 30", 1)
        self.assertTrue(slow.timed_out)
        after = await self.session.run("echo alive", 20)
        self.assertEqual(after.output.strip(), "alive")
        self.assertEqual(after.exit_code, 0)

    async def test_sessions_are_closed_per_conversation(self):
        key = ("chat-shell-test", str(self.root), None)
        session = await bash_session.get_session(key, str(self.root))
        self.assertIs(await bash_session.get_session(key, str(self.root)), session)
        await bash_session.close_sessions("chat-shell-test")
        self.assertNotIn(key, bash_session._sessions)


# ─────────────────────────────────────────────────────────────
# Claude requests and streams
# ─────────────────────────────────────────────────────────────

def _call(call_id, name, args):
    return {"id": call_id, "type": "function", "function": {"name": name, "arguments": json.dumps(args)}}


TOOLS = [{"type": "function", "function": {"name": "read_file", "description": "Read",
                                           "parameters": {"type": "object", "properties": {"path": {"type": "string"}}}}}]


class AnthropicRequestTest(unittest.TestCase):
    def setUp(self):
        self.provider = anthropic.AnthropicProvider()
        self.messages = [Message("user", "Fix the bug")]

    def test_claude_5_uses_adaptive_thinking_without_forced_tools_or_sampling(self):
        body, headers = self.provider.build_request(self.messages, "claude-opus-5-5", system="sys", max_tokens=500_000,
                                                    tools=TOOLS, temperature=0.2, tool_choice="required")
        self.assertEqual(body["thinking"]["type"], "adaptive")
        self.assertEqual(body["thinking"]["display"], "summarized")
        self.assertEqual(body["thinking"]["block_binding"], {"prefix_mismatch_behavior": "drop_block"})
        self.assertEqual(headers["anthropic-beta"], anthropic.THINKING_BINDING_BETA)
        self.assertNotIn("tool_choice", body)
        self.assertNotIn("temperature", body)
        self.assertEqual(body["max_tokens"], 128_000)
        # Cache breakpoints: system, last tool, newest message.
        self.assertEqual(body["system"][0]["cache_control"], {"type": "ephemeral"})
        self.assertEqual(body["tools"][-1]["cache_control"], {"type": "ephemeral"})
        self.assertEqual(body["messages"][-1]["content"][-1]["cache_control"], {"type": "ephemeral"})

    def test_haiku_4_5_keeps_forced_tools_and_temperature_unless_thinking(self):
        body, headers = self.provider.build_request(self.messages, "claude-haiku-4-5", tools=TOOLS,
                                                    temperature=0.2, tool_choice="required")
        self.assertNotIn("thinking", body)
        self.assertEqual(body["tool_choice"], {"type": "any"})
        self.assertEqual(body["temperature"], 0.2)
        self.assertNotIn("anthropic-beta", headers)
        thinking, _ = self.provider.build_request(self.messages, "claude-haiku-4-5", tools=TOOLS, temperature=0.2,
                                                  tool_choice="required", reasoning_effort="high")
        self.assertEqual(thinking["thinking"], {"type": "enabled", "budget_tokens": 12_000})
        self.assertGreater(thinking["max_tokens"], 12_000)
        self.assertNotIn("tool_choice", thinking)
        self.assertNotIn("temperature", thinking)

    def test_effort_maps_to_a_level_the_model_accepts(self):
        body, _ = self.provider.build_request(self.messages, "claude-sonnet-4-6", reasoning_effort="xhigh")
        self.assertEqual(body["thinking"], {"type": "adaptive"})  # no summarized display before 4.7
        self.assertIn(body["output_config"]["effort"], anthropic.model_traits("claude-sonnet-4-6").effort_levels)
        off, _ = self.provider.build_request(self.messages, "claude-sonnet-4-6", reasoning_effort="off")
        self.assertNotIn("thinking", off)

    def test_parallel_tool_results_share_one_user_turn(self):
        history = [
            Message("user", "Read both"),
            Message("assistant", "", tool_calls=[_call("t1", "read_file", {"path": "a"}), _call("t2", "read_file", {"path": "b"})]),
            Message("tool", "A", tool_call_id="t1"),
            Message("tool", "⛔ Not run: denied", tool_call_id="t2"),
        ]
        out = anthropic.to_messages(history)
        self.assertEqual([turn["role"] for turn in out], ["user", "assistant", "user"])
        self.assertEqual([block["tool_use_id"] for block in out[2]["content"]], ["t1", "t2"])
        self.assertTrue(out[2]["content"][1]["is_error"])
        self.assertEqual(out[1]["content"][0]["input"], {"path": "a"})

    def test_thinking_blocks_return_in_place_and_can_be_dropped(self):
        reasoning = [{"type": "thinking", "thinking": "plan", "signature": "sig"}, {"type": "text", "chars": 4},
                     {"type": "tool_use", "id": "t1"}]
        turn = Message("assistant", "Done", tool_calls=[_call("t1", "read_file", {"path": "a"})], reasoning=reasoning)
        kept = anthropic.to_messages([Message("user", "go"), turn])[1]["content"]
        self.assertEqual([block["type"] for block in kept], ["thinking", "text", "tool_use"])
        dropped = anthropic.to_messages([Message("user", "go"), turn], keep_thinking=False)[1]["content"]
        self.assertEqual([block["type"] for block in dropped], ["text", "tool_use"])


def _sse(*events) -> str:
    return "".join(f"event: {event['type']}\ndata: {json.dumps(event)}\n\n" for event in events)


def _start(index, block):
    return {"type": "content_block_start", "index": index, "content_block": block}


def _delta(index, delta):
    return {"type": "content_block_delta", "index": index, "delta": delta}


MESSAGE_START = {"type": "message_start", "message": {"id": "m1", "model": "claude-opus-5-5", "usage": {
    "input_tokens": 10, "cache_read_input_tokens": 900, "cache_creation_input_tokens": 90, "output_tokens": 1}}}


class AnthropicStreamTest(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.requests: list[dict] = []
        self.responses: list[httpx.Response] = []
        self.provider = anthropic.AnthropicProvider()
        self.provider.api_key = "test-key"

    def respond(self, sse_text=None, status=200, payload=None):
        if payload is not None:
            self.responses.append(httpx.Response(status, json=payload))
        else:
            self.responses.append(httpx.Response(status, text=sse_text, headers={"content-type": "text/event-stream"}))

    async def run_stream(self, messages=None, model="claude-opus-5-5"):
        def handler(request):
            self.requests.append(json.loads(request.content))
            return self.responses.pop(0)

        @asynccontextmanager
        async def client(*_args, **_kwargs):
            async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as mock:
                yield mock

        events = []
        with patch.object(anthropic, "provider_client", client):
            async for event in self.provider.stream_complete(messages or [Message("user", "hi")], model, tools=TOOLS):
                events.append(event)
        return events, events[-1]["response"]

    async def test_thinking_text_and_tool_use_are_parsed(self):
        self.respond(_sse(
            MESSAGE_START,
            _start(0, {"type": "thinking", "thinking": ""}),
            _delta(0, {"type": "thinking_delta", "thinking": "Read a.py first."}),
            _delta(0, {"type": "signature_delta", "signature": "sig-1"}),
            {"type": "content_block_stop", "index": 0},
            _start(1, {"type": "text", "text": ""}),
            _delta(1, {"type": "text_delta", "text": "Reading."}),
            {"type": "content_block_stop", "index": 1},
            _start(2, {"type": "tool_use", "id": "toolu_1", "name": "read_file", "input": {}}),
            _delta(2, {"type": "input_json_delta", "partial_json": '{"path": '}),
            _delta(2, {"type": "input_json_delta", "partial_json": '"a.py"}'}),
            {"type": "content_block_stop", "index": 2},
            {"type": "message_delta", "delta": {"stop_reason": "tool_use"}, "usage": {"output_tokens": 42}},
            {"type": "message_stop"},
        ))
        events, response = await self.run_stream()
        self.assertTrue(response.success)
        self.assertIn({"type": "reasoning", "text": "Read a.py first."}, events)
        self.assertEqual(response.content, "Reading.")
        self.assertEqual(response.tool_calls, [{"id": "toolu_1", "name": "read_file", "args": {"path": "a.py"}}])
        self.assertEqual(response.reasoning, [
            {"type": "thinking", "thinking": "Read a.py first.", "signature": "sig-1"},
            {"type": "text", "chars": 8}, {"type": "tool_use", "id": "toolu_1"},
        ])
        self.assertEqual((response.input_tokens, response.cache_read_tokens, response.cache_write_tokens,
                          response.output_tokens), (1000, 900, 90, 42))

    async def test_refusal_is_an_explicit_failure(self):
        self.respond(_sse(MESSAGE_START,
                          {"type": "message_delta", "delta": {"stop_reason": "refusal"}, "usage": {"output_tokens": 0}}))
        _, response = await self.run_stream()
        self.assertFalse(response.success)
        self.assertTrue(response.error.startswith("Provider refusal: claude-opus-5-5 declined"))

    async def test_cut_off_tool_arguments_are_never_run(self):
        self.respond(_sse(
            MESSAGE_START,
            _start(0, {"type": "tool_use", "id": "toolu_1", "name": "write_file", "input": {}}),
            _delta(0, {"type": "input_json_delta", "partial_json": '{"path": "a.py", "content": "def'}),
            {"type": "content_block_stop", "index": 0},
            {"type": "message_delta", "delta": {"stop_reason": "max_tokens"}, "usage": {"output_tokens": 9}},
        ))
        _, response = await self.run_stream()
        self.assertFalse(response.success)
        self.assertEqual(response.error, "Provider error: completion stopped with length")
        self.assertEqual(response.tool_calls, [])

    async def test_stream_error_events_keep_their_status(self):
        self.respond(_sse(MESSAGE_START, {"type": "error", "error": {"type": "overloaded_error", "message": "Overloaded"}}))
        _, response = await self.run_stream()
        self.assertEqual(response.error, "Provider HTTP 529: Overloaded")

    async def test_a_rejected_thinking_signature_is_retried_without_thinking(self):
        self.respond(status=400, payload={"type": "error", "error": {
            "type": "invalid_request_error", "message": "messages.1.content.0: Invalid `signature` in `thinking` block"}})
        self.respond(_sse(MESSAGE_START, _start(0, {"type": "text", "text": ""}),
                          _delta(0, {"type": "text_delta", "text": "ok"}), {"type": "content_block_stop", "index": 0},
                          {"type": "message_delta", "delta": {"stop_reason": "end_turn"}, "usage": {"output_tokens": 1}}))
        history = [
            Message("user", "go"),
            Message("assistant", "x", reasoning=[{"type": "thinking", "thinking": "t", "signature": "old"},
                                                 {"type": "text", "chars": 1}]),
            Message("user", "again"),
        ]
        _, response = await self.run_stream(history)
        self.assertTrue(response.success)
        self.assertEqual(response.content, "ok")
        self.assertEqual(len(self.requests), 2)
        kinds = lambda body: [block["type"] for turn in body["messages"] for block in turn["content"]]  # noqa: E731
        self.assertIn("thinking", kinds(self.requests[0]))
        self.assertNotIn("thinking", kinds(self.requests[1]))


# ─────────────────────────────────────────────────────────────
# Approvals and steering
# ─────────────────────────────────────────────────────────────

class ApprovalTest(unittest.IsolatedAsyncioTestCase):
    async def test_an_approval_round_trip(self):
        action_id, future = approvals.request("chat-a", "run_command")
        event = approvals.question_event(action_id, "run_command", "Run command: make", '{"command": "make"}', "ask")
        self.assertEqual(event["kind"], "approval")
        self.assertEqual([option["label"] for option in event["questions"][0]["options"]],
                         [approvals.ALLOW_ONCE, approvals.ALLOW_CHAT, approvals.DENY])
        self.assertEqual([item["action_id"] for item in approvals.pending_events("chat-a")], [action_id])
        self.assertFalse(approvals.answer("chat-b", action_id, {"decision": approvals.ALLOW_ONCE}))  # wrong chat
        self.assertTrue(approvals.answer("chat-a", action_id, {"decision": approvals.ALLOW_CHAT}))
        self.assertEqual(await future, "allow_chat")
        self.assertFalse(approvals.answer("chat-a", action_id, {"decision": approvals.DENY}))  # already answered
        self.assertEqual(approvals.pending_events("chat-a"), [])
        approvals.discard(action_id)

    async def test_unknown_answers_deny_and_discard_cancels(self):
        action_id, future = approvals.request("chat-c", "write_file")
        self.assertTrue(approvals.answer("chat-c", action_id, {"decision": "maybe?"}))
        self.assertEqual(await future, "deny")
        approvals.discard(action_id)
        second, pending = approvals.request("chat-c", "write_file")
        approvals.discard(second)
        self.assertTrue(pending.cancelled())
        self.assertEqual(approvals.pending_for("chat-c"), [])


class SteeringTest(unittest.TestCase):
    def test_notes_are_queued_only_while_a_task_runs(self):
        self.assertFalse(steering.push("chat-s", "too early"))
        steering.begin("chat-s")
        self.assertTrue(steering.push("chat-s", "use pathlib"))
        self.assertEqual(steering.take("chat-s"), ["use pathlib"])
        self.assertTrue(steering.push("chat-s", "late note"))
        self.assertEqual(steering.end("chat-s"), ["late note"])  # handed back, never lost
        self.assertFalse(steering.running("chat-s"))
        self.assertIn("use pathlib", steering.as_user_message(["use pathlib"])["content"])

    def test_undelivered_notes_are_removed_from_the_chat(self):
        with tempfile.TemporaryDirectory() as directory, patch.object(memory, "DB_PATH", Path(directory) / "t.db"):
            memory.init_db()
            chat = memory.create_conversation("steer")
            memory.add_message(chat, "user", "do it")
            memory.add_message(chat, "user", "late note", task_type=memory.STEER_TASK_TYPE)
            memory.add_message(chat, "user", "late note")  # an ordinary message with the same text stays
            self.assertEqual(memory.remove_steer_messages(chat, ["late note", "never stored"]), 1)
            rows = [(row["content"], row["task_type"]) for row in memory.get_messages_full(chat)]
            self.assertEqual(rows, [("do it", None), ("late note", None)])


# ─────────────────────────────────────────────────────────────
# Project instructions, read_file paging, shell verification
# ─────────────────────────────────────────────────────────────

class InstructionsTest(TempDirTest):
    def test_nearest_files_refine_outer_ones_and_agents_md_wins(self):
        nested = self.root / "repo" / "service"
        nested.mkdir(parents=True)
        (self.root / "repo" / "AGENTS.md").write_text("Use tabs.")
        (self.root / "repo" / "CLAUDE.md").write_text("ignored: AGENTS.md wins in the same folder")
        (nested / "CLAUDE.md").write_text("Run make test.")
        with patch.object(Path, "home", return_value=self.root / "home"):
            text = instructions.load(nested)
        self.assertLess(text.index("Use tabs."), text.index("Run make test."))
        self.assertNotIn("ignored", text)
        with patch.object(Path, "home", return_value=self.root / "home"):
            self.assertEqual(instructions.load(self.root / "home"), "")


class ReadFileTest(TempDirTest):
    def test_paging_names_the_next_offset(self):
        path = self.root / "long.py"
        path.write_text("".join(f"line {number}\n" for number in range(1, 101)))
        first = files.read_file(str(path), limit=10)
        self.assertTrue(first.success)
        self.assertIn("     1\tline 1", first.content)
        self.assertIn("[Showing lines 1-10 of 100. Call read_file with offset=11 to continue.]", first.content)
        last = files.read_file(str(path), offset=95)
        self.assertIn("   100\tline 100", last.content)
        self.assertIn("[Showing lines 95-100 of 100.]", last.content)
        self.assertIn("past the end", files.read_file(str(path), offset=500).content)

    def test_binary_files_are_reported_not_decoded(self):
        path = self.root / "blob.dat"
        path.write_bytes(b"\x00\x01\x02" * 100)
        result = files.read_file(str(path))
        self.assertFalse(result.success)
        self.assertIn("binary", result.error)


class ModelTuningTest(TempDirTest):
    def test_effort_changes_keep_the_last_connection_test(self):
        import shutil
        from core import registry
        from providers import configuration
        config = self.root / "models.json"
        shutil.copy(registry.CONFIG_PATH, config)
        env = self.root / ".env"
        env.write_text("")
        with patch.object(registry, "CONFIG_PATH", config), patch.object(configuration, "ENV_PATH", env):
            data = registry.load_registry()
            key = next(iter(data["models"]))
            data["models"][key]["validation"] = {"status": "ready", "message": "ok"}
            registry.save_registry(data)
            tuned = registry.configure_model(key, reasoning_effort="high", max_output_tokens=8000)
            self.assertEqual((tuned["reasoning_effort"], tuned["max_output_tokens"]), ("high", 8000))
            self.assertEqual(tuned["validation"]["status"], "ready")
            cleared = registry.configure_model(key, reasoning_effort="", max_output_tokens=0)
            self.assertNotIn("reasoning_effort", cleared)
            self.assertNotIn("max_output_tokens", cleared)
            with self.assertRaises(ValueError):
                registry.configure_model(key, reasoning_effort="extreme")
            moved = registry.configure_model(key, priority=3)  # anything else asks for a new test
            self.assertEqual(moved["validation"]["status"], "untested")


class VerificationCommandTest(unittest.TestCase):
    def test_tests_builds_and_scripts_count_but_reading_does_not(self):
        for command in ("pytest -q", "cd app && npm test", "python3 test_calc.py", "go test ./...",
                        "timeout 60 cargo check", "uv run pytest", "bash -c 'make test'", "./run_tests.sh"):
            self.assertTrue(testing.is_verification_command(command), command)
        for command in ("ls -la", "cat calc.py", "grep -rn pytest .", "npm ci", "pip install -e .", "git diff",
                        "cat ./notes.txt", "make clean"):
            self.assertFalse(testing.is_verification_command(command), command)


if __name__ == "__main__":
    unittest.main()
