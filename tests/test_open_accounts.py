"""Private account folders, Kimi expiry detection, OpenRouter sign-in, Ollama."""
import asyncio
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend"))

import httpx

from core import account_home, kimi_bridge, open_accounts


class AccountHomeTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        base = Path(self.tmp.name)
        self.env = patch.dict(os.environ, {"ASRAR_ACCOUNTS_HOME": str(base / "private")})
        self.env.start()
        self.legacy = base / "legacy"
        self.root = patch.object(account_home, "legacy_home", lambda name: self.legacy / name)
        self.root.start()

    def tearDown(self):
        self.root.stop()
        self.env.stop()
        self.tmp.cleanup()

    def test_old_sign_in_is_copied_once_and_made_private(self):
        old = self.legacy / "kimi-code" / "credentials"
        old.mkdir(parents=True)
        (old / "kimi-code.json").write_text("{}")
        home = account_home.prepare(account_home.default_home("kimi-code"), "kimi-code")
        copied = home / "credentials" / "kimi-code.json"
        self.assertTrue(copied.exists())
        if os.name != "nt":
            self.assertEqual(home.stat().st_mode & 0o077, 0)
            self.assertEqual(copied.stat().st_mode & 0o077, 0)
        copied.write_text('{"new": 1}')
        account_home.prepare(home, "kimi-code")  # a second start does not copy again
        self.assertEqual(copied.read_text(), '{"new": 1}')

    def test_other_folders_are_never_migrated_into(self):
        (self.legacy / "codex").mkdir(parents=True)
        (self.legacy / "codex" / "auth.json").write_text("{}")
        elsewhere = Path(self.tmp.name) / "test-home"
        account_home.prepare(elsewhere, "codex")
        self.assertFalse((elsewhere / "auth.json").exists())


class KimiExpiryTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.home = Path(self.tmp.name)
        self.patch = patch.object(kimi_bridge, "AUTH_HOME", self.home)
        self.patch.start()
        (self.home / "credentials").mkdir()
        (self.home / "credentials/kimi-code.json").write_text(json.dumps(
            {"access_token": "a", "refresh_token": "r", "expires_at": 0}))
        (self.home / "logs").mkdir()
        self.bridge = kimi_bridge.KimiBridge()

    def tearDown(self):
        self.patch.stop()
        self.tmp.cleanup()

    def test_revoked_refresh_token_marks_sign_in_expired(self):
        self.assertIsNotNone(self.bridge.account())
        start = self.bridge.log_position()
        with open(self.home / "logs/kimi.log", "a") as log:
            log.write("sess-1 - Failed to refresh OAuth token: The provided authorization grant is invalid\n")
        self.assertEqual(self.bridge.failure_since(start, "sess-1"), "auth")
        self.assertIsNone(self.bridge.failure_since(start, "another-session"))
        self.bridge.mark_expired()
        self.assertIsNone(self.bridge.account())
        status = asyncio.run(self.bridge.status())
        self.assertFalse(status["connected"])
        self.assertIn("expired", status["message"])
        # New credentials (a fresh sign-in) clear the expiry.
        path = self.home / "credentials/kimi-code.json"
        os.utime(path, ns=(1, path.stat().st_mtime_ns + 10_000))
        self.assertIsNotNone(self.bridge.account())


class OpenRouterTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.env = patch.dict(os.environ, {"ASRAR_ACCOUNTS_HOME": self.tmp.name})
        self.env.start()

    def tearDown(self):
        self.env.stop()
        self.tmp.cleanup()

    def test_pkce_sign_in_saves_key_privately(self):
        exchanged = {}

        class FakeClient:
            def __init__(self, *a, **k):
                pass

            async def __aenter__(self):
                return self

            async def __aexit__(self, *a):
                return False

            async def post(self, url, json=None):
                exchanged.update(json)
                return httpx.Response(200, json={"key": "sk-or-test"}, request=httpx.Request("POST", url))

        async def flow():
            account = open_accounts.OpenRouterAccount()
            login = await account.begin_login()
            url = httpx.URL(login["authUrl"])
            self.assertEqual(url.params["code_challenge_method"], "S256")
            callback = httpx.URL(url.params["callback_url"])
            callback = str(callback).replace("localhost", "127.0.0.1")
            async with httpx.AsyncClient() as real:
                with patch.object(open_accounts, "httpx", type("H", (), {"AsyncClient": FakeClient, "HTTPError": httpx.HTTPError})):
                    bad = await real.get(callback.replace("/callback/", "/callback/wrong"), params={"code": "x"})
                    self.assertEqual(bad.status_code, 404)
                    ok = await real.get(callback, params={"code": "the-code"})
                    self.assertEqual(ok.status_code, 200)
                    await asyncio.wait_for(account._task, 5)
            return account

        account = asyncio.run(flow())
        self.assertEqual(exchanged["code"], "the-code")
        self.assertTrue(exchanged["code_verifier"])
        self.assertEqual(open_accounts.openrouter_key(), "sk-or-test")
        if os.name != "nt":
            self.assertEqual(open_accounts._key_path().stat().st_mode & 0o077, 0)
        self.assertIsNone(account.login)

    def test_provider_uses_signed_in_key(self):
        open_accounts._save_key("sk-or-saved")
        from providers import get_provider
        with patch("providers.configuration.setting", return_value=""):
            provider = get_provider("openrouter")
        self.assertEqual(provider.api_key, "sk-or-saved")

    def test_free_and_uncensored_models_are_marked(self):
        account = open_accounts.OpenRouterAccount()
        account._models = (10**12, [
            {"id": "a/free:free", "name": "A", "pricing": {"prompt": "0", "completion": "0"}, "supported_parameters": ["tools"]},
            {"id": "venice/uncensored", "name": "Venice Uncensored", "pricing": {"prompt": "0.1", "completion": "0.1"}},
        ])
        with patch.object(open_accounts.time, "monotonic", return_value=10**12):
            free = asyncio.run(account.models(free_only=True))
            every = asyncio.run(account.models(free_only=False))
        self.assertEqual([row["id"] for row in free], ["a/free:free"])
        self.assertTrue(next(row for row in every if row["id"] == "venice/uncensored")["uncensored"])


class OllamaTest(unittest.TestCase):
    def test_not_running_is_reported_plainly(self):
        with patch.object(open_accounts, "OLLAMA", "http://127.0.0.1:9"):
            status = asyncio.run(open_accounts.OllamaRuntime().status())
        self.assertFalse(status["running"])
        self.assertEqual(status["models"], [])

    def test_bad_model_names_are_refused(self):
        with self.assertRaises(open_accounts.OpenAccountError):
            asyncio.run(open_accounts.OllamaRuntime().pull("x; rm -rf /"))

    def test_ollama_models_register_as_local(self):
        from providers.configuration import connection_config
        config = connection_config("ollama")
        self.assertTrue(config["local"])
        self.assertEqual(config["api_base"], "http://127.0.0.1:11434/v1")


if __name__ == "__main__":
    unittest.main()
