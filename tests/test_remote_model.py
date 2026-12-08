"""Self-hosted small models (e.g. the Kaggle remote-qwen tunnel) get the compact agent profile."""

from contextlib import ExitStack
import importlib.util
import json
import os
from pathlib import Path
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend"))

from core import agent, registry, router
from core.tool_catalog import ToolCatalog
from providers import configuration, get_provider

_spec = importlib.util.spec_from_file_location("remote_model", ROOT / "scripts" / "remote_model.py")
remote_model = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(remote_model)


class RemoteModelTest(unittest.TestCase):
    def setUp(self):
        self.stack = ExitStack()
        tmp = Path(self.stack.enter_context(tempfile.TemporaryDirectory()))
        self.config_path = tmp / "models.json"
        self.env_path = tmp / ".env"
        self.config_path.write_text(json.dumps({"models": {}, "task_model_map": {}}))
        self.env_path.write_text("OTHER_API_KEY=keep-me\n")
        self.env_path.chmod(0o600)
        self.stack.enter_context(patch.object(registry, "CONFIG_PATH", self.config_path))
        self.stack.enter_context(patch.object(router, "CONFIG_PATH", self.config_path))
        self.stack.enter_context(patch.object(configuration, "ENV_PATH", self.env_path))
        self.stack.enter_context(patch.object(remote_model, "ENV_PATH", self.env_path))
        self.stack.enter_context(patch.dict(os.environ, {}, clear=True))

    def tearDown(self):
        self.stack.close()

    def add_remote(self, **overrides):
        args = dict(key="remote-qwen", model_id="remote-qwen", provider="remote-qwen",
                    display_name="Remote Qwen", strengths=["coding", "general"],
                    api_base="https://remote-qwen.invalid/v1", protocol="openai_compatible",
                    api_key_env="REMOTE_QWEN_API_KEY", small_model=True)
        args.update(overrides)
        return registry.add_model(**args)

    def test_small_model_flag_selects_compact_profile(self):
        self.assertFalse(registry.compact_provider("local-llama"))
        self.assertFalse(registry.compact_provider("remote-qwen"))
        entry = self.add_remote()
        self.assertIs(entry["small_model"], True)
        self.assertTrue(registry.compact_provider("remote-qwen"))
        self.assertFalse(registry.compact_provider("groq"))
        self.assertFalse(registry.compact_provider(""))

    def test_unflagged_models_keep_full_profile_and_flag_must_be_boolean(self):
        entry = self.add_remote(small_model=False)
        self.assertNotIn("small_model", entry)
        self.assertFalse(registry.compact_provider("remote-qwen"))
        with self.assertRaises(ValueError):
            registry.configure_model("remote-qwen", small_model="yes")
        registry.configure_model("remote-qwen", small_model=True)
        self.assertTrue(registry.compact_provider("remote-qwen"))

    def test_remote_small_model_gets_compact_prompt_and_tools(self):
        self.add_remote()
        with patch.object(agent.skill_catalog, "prompt_context", return_value=("", [])) as context:
            prompt, _ = agent._candidate_system_prompt("remote-qwen", "inspect this repository", "")
        self.assertTrue(prompt.startswith(agent.LOCAL_SYSTEM_PROMPT))
        self.assertEqual(context.call_args.kwargs["max_chars"], 160)

        remote = SimpleNamespace(catalog=ToolCatalog(agent.TOOL_SCHEMAS))
        compact = SimpleNamespace(catalog=ToolCatalog(agent.TOOL_SCHEMAS))
        full = SimpleNamespace(catalog=ToolCatalog(agent.TOOL_SCHEMAS))
        agent._configure_task_tools(remote, "general", "remote-qwen", reset=True)
        compact.catalog.configure_local_general(reset=True)
        agent._configure_task_tools(full, "general", "groq", reset=True)
        names = lambda state: {schema["function"]["name"] for schema in state.catalog.schemas}
        self.assertEqual(names(remote), names(compact))
        self.assertNotEqual(names(remote), names(full))

    def test_env_base_overrides_placeholder_without_editing_registry(self):
        self.add_remote()
        model = registry.load_registry()["models"]["remote-qwen"]
        remote_model.write_env("REMOTE_QWEN_API_BASE", remote_model.normalize_url("https://abc-def.trycloudflare.com/"))
        provider = get_provider("remote-qwen", model=model)
        self.assertEqual(provider.base_url, "https://abc-def.trycloudflare.com/v1")
        self.assertEqual(registry.load_registry()["models"]["remote-qwen"]["api_base"], "https://remote-qwen.invalid/v1")

    def test_write_env_replaces_in_place_and_keeps_permissions(self):
        remote_model.write_env("REMOTE_QWEN_API_BASE", "https://one.trycloudflare.com/v1")
        remote_model.write_env("REMOTE_QWEN_API_BASE", "https://two.trycloudflare.com/v1")
        text = self.env_path.read_text()
        self.assertIn("OTHER_API_KEY=keep-me", text)
        self.assertEqual(text.count("REMOTE_QWEN_API_BASE="), 1)
        self.assertIn("https://two.trycloudflare.com/v1", text)
        self.assertEqual(self.env_path.stat().st_mode & 0o777, 0o600)

    def test_url_normalization(self):
        self.assertEqual(remote_model.normalize_url("https://x.trycloudflare.com"), "https://x.trycloudflare.com/v1")
        self.assertEqual(remote_model.normalize_url("https://x.trycloudflare.com/v1/"), "https://x.trycloudflare.com/v1")
        for bad in ("http://x.trycloudflare.com", "https://user:pw@x.example", "https://x.example/v1?k=1"):
            with self.assertRaises(SystemExit):
                remote_model.normalize_url(bad)


if __name__ == "__main__":
    unittest.main()
