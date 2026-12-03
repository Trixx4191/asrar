"""Local model registrations must launch their matching GGUF and API alias."""

import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import AsyncMock, patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend"))

from core import local_model
from core import router
from core.classifier import ClassifiedTask, TASK_TYPES


class LocalModelWiringTest(unittest.IsolatedAsyncioTestCase):
    async def test_stop_local_model_is_idempotent_when_no_managed_model_runs(self):
        with (
            patch.object(local_model, "_managed_server_key", return_value=None),
            patch.object(local_model, "_stop_managed_server", new=AsyncMock()) as stop,
        ):
            result = await local_model.stop_local_model()

        self.assertEqual(result, {"status": "stopped", "already_stopped": True})
        stop.assert_not_awaited()

    async def test_stop_local_model_stops_the_managed_server_and_reports_model(self):
        key = "local-qwen25-coder-7b-abliterated"
        with (
            patch.object(local_model, "_managed_server_key", return_value=key),
            patch.object(local_model, "_stop_managed_server", new=AsyncMock()) as stop,
        ):
            result = await local_model.stop_local_model()

        self.assertEqual(result, {"status": "stopped", "model_key": key})
        stop.assert_awaited_once()

    def test_managed_server_status_ignores_unrelated_processes(self):
        key = "local-qwen25-coder-7b-abliterated"
        with tempfile.TemporaryDirectory() as temporary:
            pid_file = Path(temporary) / "server.pid"
            pid_file.write_text("43210")
            with (
                patch.object(local_model, "PID_FILE", pid_file),
                patch.object(local_model, "_SERVER_PROCESS", None),
                patch.object(
                    Path,
                    "read_bytes",
                    return_value=b"/usr/bin/python\0unrelated\0",
                ),
            ):
                self.assertIsNone(local_model._managed_server_key())

            argv = [
                str(local_model.CPU_RUNTIME_DIR / "llama-server"),
                "--model",
                str(local_model.LOCAL_MODELS[key]),
            ]
            cmdline = b"\0".join(os.fsencode(arg) for arg in argv) + b"\0"
            with (
                patch.object(local_model, "PID_FILE", pid_file),
                patch.object(local_model, "_SERVER_PROCESS", None),
                patch.object(Path, "read_bytes", return_value=cmdline),
            ):
                self.assertEqual(local_model._managed_server_key(), key)

    def test_default_context_size_adapts_to_memory_and_model_limit(self):
        gib = 1024**3
        model = {"context_window": 32768}

        self.assertEqual(local_model._default_context_size(model, total_memory_bytes=8 * gib), 4096)
        self.assertEqual(local_model._default_context_size(model, total_memory_bytes=10 * gib), 8192)
        self.assertEqual(local_model._default_context_size(model, total_memory_bytes=24 * gib), 16384)
        self.assertEqual(local_model._default_context_size(model, total_memory_bytes=48 * gib), 32768)
        self.assertEqual(
            local_model._default_context_size({"context_window": 4096}, total_memory_bytes=48 * gib),
            4096,
        )

    def test_default_context_size_uses_conservative_limit_when_memory_is_unavailable(self):
        self.assertEqual(
            local_model._default_context_size({"context_window": 32768}, total_memory_bytes=0),
            4096,
        )

    def test_qwen_registration_matches_installed_model_file(self):
        key = "local-qwen25-coder-7b-abliterated"
        registry = json.loads((ROOT / "config" / "models.json").read_text(encoding="utf-8"))
        model = registry["models"][key]

        self.assertEqual(model["provider"], "local-llama")
        self.assertEqual(model["api_base"], "http://127.0.0.1:9931/v1")
        self.assertEqual(
            local_model.LOCAL_MODELS[key],
            ROOT / "models" / "models" / "Qwen2.5-Coder-7B-Instruct-abliterated-Q4_K_M.gguf",
        )
        self.assertTrue(local_model.LOCAL_MODELS[key].is_file())

    def test_installed_qwen_is_available_for_local_coding_routes(self):
        registry = json.loads((ROOT / "config" / "models.json").read_text(encoding="utf-8"))
        self.assertIn(
            "local-qwen25-coder-7b-abliterated",
            registry["task_model_map"]["coding"],
        )

    def test_installed_local_model_is_routable_without_credentials_for_every_task(self):
        key = "local-qwen25-coder-7b-abliterated"
        model = {
            "id": "Qwen2.5-Coder-7B",
            "display_name": "Local Qwen",
            "provider": "local-llama",
            "api_base": "http://127.0.0.1:9931/v1",
            "api_key_env": "LOCAL_LLAMA_API_KEY",
            "protocol": "openai_compatible",
            "enabled": True,
            "priority": 2,
            "validation": {"status": "untested"},
        }
        registry_data = {"models": {key: model}, "task_model_map": {}}
        with patch.dict(os.environ, {}, clear=True):
            available = router.get_available_models(registry_data)
        self.assertEqual(available, {key})

        for task_type in TASK_TYPES:
            with self.subTest(task_type=task_type):
                task = ClassifiedTask(raw_input="task", task_type=task_type, confidence=1.0)
                decision = router._build_decision(task, registry_data, available)
                self.assertEqual(decision.selected_model_key, key)

    def test_vulkan_defaults_are_adaptive_and_avoid_flash_attention(self):
        with tempfile.TemporaryDirectory() as temporary:
            runtime = Path(temporary)
            (runtime / "llama-server").touch()
            probe = type(
                "Probe", (), {"returncode": 0, "stdout": "Vulkan0: AMD Radeon Vega 8 Graphics (RADV RAVEN)"}
            )()
            with (
                patch.object(local_model, "VULKAN_RUNTIME_DIR", runtime),
                patch.object(local_model, "CPU_RUNTIME_DIR", runtime / "cpu"),
                patch.object(local_model.subprocess, "run", return_value=probe),
                patch.dict(os.environ, {}, clear=True),
            ):
                options = local_model._runtime_options()

            self.assertEqual(options[0][1], [
                "--n-gpu-layers", "8",
                "--fit", "off",
                "--batch-size", "512",
                "--ubatch-size", "128",
                "--device", "Vulkan0",
                "--flash-attn", "off",
            ])

            with (
                patch.object(local_model, "VULKAN_RUNTIME_DIR", runtime),
                patch.object(local_model, "CPU_RUNTIME_DIR", runtime / "cpu"),
                patch.object(local_model.subprocess, "run", return_value=probe),
                patch.dict(os.environ, {
                    "LLAMA_BATCH_SIZE": "256",
                    "LLAMA_UBATCH_SIZE": "64",
                }, clear=True),
            ):
                options = local_model._runtime_options()
            self.assertEqual(options[0][1][4:8], [
                "--batch-size", "256", "--ubatch-size", "64",
            ])

    def test_other_vulkan_gpus_use_runtime_defaults_unless_overridden(self):
        with tempfile.TemporaryDirectory() as temporary:
            runtime = Path(temporary)
            (runtime / "llama-server").touch()
            probe = type("Probe", (), {"returncode": 0, "stdout": "Vulkan0: other GPU"})()
            with (
                patch.object(local_model, "VULKAN_RUNTIME_DIR", runtime),
                patch.object(local_model, "CPU_RUNTIME_DIR", runtime / "cpu"),
                patch.object(local_model.subprocess, "run", return_value=probe),
                patch.dict(os.environ, {}, clear=True),
            ):
                options = local_model._runtime_options()
            self.assertEqual(options[0][1], [
                "--device", "Vulkan0",
                "--flash-attn", "off",
            ])

            with (
                patch.object(local_model, "VULKAN_RUNTIME_DIR", runtime),
                patch.object(local_model, "CPU_RUNTIME_DIR", runtime / "cpu"),
                patch.object(local_model.subprocess, "run", return_value=probe),
                patch.dict(os.environ, {"LLAMA_GPU_LAYERS": "4"}, clear=True),
            ):
                options = local_model._runtime_options()
        self.assertEqual(options[0][1][:4], ["--n-gpu-layers", "4", "--fit", "off"])

    async def test_vulkan_startup_crash_falls_back_to_cpu_runtime(self):
        key = "local-qwen25-coder-7b-abliterated"
        registry = json.loads((ROOT / "config" / "models.json").read_text(encoding="utf-8"))
        model = registry["models"][key]
        previous_process = local_model._SERVER_PROCESS

        class FakeProcess:
            def __init__(self, pid, polls):
                self.pid = pid
                self.polls = iter(polls)

            def poll(self):
                return next(self.polls)

        try:
            with tempfile.TemporaryDirectory() as temporary:
                temp = Path(temporary)
                vulkan = temp / "vulkan"
                cpu = temp / "cpu"
                vulkan.mkdir()
                cpu.mkdir()
                (vulkan / "llama-server").touch()
                (cpu / "llama-server").touch()
                with (
                    patch.object(local_model, "LOG_FILE", temp / "server.log"),
                    patch.object(local_model, "PID_FILE", temp / "server.pid"),
                    patch.object(local_model, "_runtime_options", return_value=[
                        (vulkan, ["--n-gpu-layers", "auto", "--flash-attn", "off"]),
                        (cpu, []),
                    ]),
                    patch.object(local_model, "_healthy", new=AsyncMock(side_effect=[False, False, True])),
                    patch.object(local_model.asyncio, "sleep", new=AsyncMock()),
                    patch.object(local_model.subprocess, "Popen", side_effect=[
                        FakeProcess(43210, [1]),
                        FakeProcess(43211, [None]),
                    ]) as popen,
                ):
                    result = await local_model.start_local_model(key, model)

            self.assertEqual(result["status"], "ready")
            self.assertEqual(len(popen.call_args_list), 2)
            self.assertEqual(popen.call_args_list[1].args[0][0], str(cpu / "llama-server"))
        finally:
            local_model._SERVER_PROCESS = previous_process

    async def test_missing_model_does_not_stop_another_running_local_model(self):
        registry = json.loads((ROOT / "config" / "models.json").read_text(encoding="utf-8"))
        with tempfile.TemporaryDirectory() as temporary:
            missing = Path(temporary) / "missing.gguf"
            with (
                patch.dict(local_model.LOCAL_MODELS, {"local-lfm3-1.7b": missing}),
                patch.object(local_model, "_healthy", new=AsyncMock(return_value=True)) as healthy,
                patch.object(local_model, "_stop_managed_server", new=AsyncMock()) as stop,
            ):
                with self.assertRaisesRegex(RuntimeError, "Local model file is missing"):
                    await local_model.start_local_model(
                        "local-lfm3-1.7b",
                        registry["models"]["local-lfm3-1.7b"],
                    )

        healthy.assert_not_awaited()
        stop.assert_not_awaited()

    async def test_start_uses_qwen_gguf_and_registry_alias(self):
        key = "local-qwen25-coder-7b-abliterated"
        registry = json.loads((ROOT / "config" / "models.json").read_text(encoding="utf-8"))
        model = registry["models"][key]
        previous_process = local_model._SERVER_PROCESS

        class FakeProcess:
            pid = 43210

            @staticmethod
            def poll():
                return None

        try:
            with tempfile.TemporaryDirectory() as temporary:
                temp = Path(temporary)
                runtime = temp / "runtime"
                runtime.mkdir()
                (runtime / "llama-server").touch()
                with (
                    patch.object(local_model, "LOG_FILE", temp / "server.log"),
                    patch.object(local_model, "PID_FILE", temp / "server.pid"),
                    patch.object(local_model, "_runtime_options", return_value=[(runtime, [])]),
                    patch.object(local_model, "_healthy", new=AsyncMock(side_effect=[False, True])),
                    patch.object(local_model.subprocess, "Popen", return_value=FakeProcess()) as popen,
                ):
                    result = await local_model.start_local_model(key, model)

            command = popen.call_args.args[0]
            self.assertEqual(result["status"], "ready")
            self.assertEqual(command[command.index("--model") + 1], str(local_model.LOCAL_MODELS[key]))
            self.assertEqual(command[command.index("--alias") + 1], model["id"])
        finally:
            local_model._SERVER_PROCESS = previous_process


if __name__ == "__main__":
    unittest.main()
