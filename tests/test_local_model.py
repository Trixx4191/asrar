"""Local model registrations must launch their matching GGUF and API alias."""

import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import AsyncMock, patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend"))

from core import local_model


class LocalModelWiringTest(unittest.IsolatedAsyncioTestCase):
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
