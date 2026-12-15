"""The account-details vault and request_details: secrets are encrypted at rest,
the model only ever sees references, and the browser types the real value."""
import asyncio
import os
import stat
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend"))

from core import agent, approvals, vault
from tools import browser as bt


class VaultCase(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self._paths = (vault.KEY_PATH, vault.VAULT_PATH)
        vault.KEY_PATH, vault.VAULT_PATH = self.tmp / "vault.key", self.tmp / "vault.json"

    def tearDown(self):
        vault.KEY_PATH, vault.VAULT_PATH = self._paths


class VaultTest(VaultCase):
    def test_secret_is_encrypted_at_rest_and_key_is_private(self):
        entry_id = vault.store("hunter2-correct-horse", "Password", site="https://www.Example.com/signup", field="password")
        self.assertNotIn("hunter2", vault.VAULT_PATH.read_text())
        self.assertEqual(stat.S_IMODE(os.stat(vault.KEY_PATH).st_mode), 0o600)
        self.assertEqual(vault.reveal(entry_id), "hunter2-correct-horse")
        self.assertIn("password", vault.for_site("example.com"))

    def test_same_site_and_field_replaces_old_value(self):
        vault.store("old", "Password", site="example.com", field="password")
        new_id = vault.store("new", "Password", site="example.com", field="password")
        self.assertEqual(len(vault.list_entries()), 1)
        self.assertEqual(vault.for_site("example.com")["password"]["id"], new_id)

    def test_substitute_and_scrub(self):
        entry_id = vault.store("s3cr3t-value", "Password")
        text, revealed = vault.substitute(f"pw={vault.ref(entry_id)}")
        self.assertEqual(text, "pw=s3cr3t-value")
        self.assertEqual(vault.scrub("textbox: s3cr3t-value", revealed), "textbox: ••••••")
        with self.assertRaises(KeyError):
            vault.substitute("{{secret:deadbeef0000}}")

    def test_list_entries_never_contains_values(self):
        vault.store("s3cr3t-value", "Password", site="example.com", field="password")
        self.assertNotIn("s3cr3t", repr(vault.list_entries()))


class DetailsResultTest(VaultCase):
    def test_model_gets_plain_values_and_secret_references(self):
        fields = agent._details_fields({"fields": [
            {"id": "email", "label": "Email"}, {"id": "username", "label": "Username"},
            {"id": "password", "label": "Password"},  # secret inferred from the id
        ]})
        self.assertTrue(fields[2]["secret"])
        out = agent._details_result("example.com", fields,
                                    {"email": "me@example.com", "username": "me", "password": "Sup3r-secret!"}, {})
        self.assertIn("email: me@example.com", out)
        self.assertNotIn("Sup3r-secret!", out)
        self.assertRegex(out, r"password: \{\{secret:[0-9a-f]+\}\}")

    def test_saved_details_are_reused(self):
        vault.store("me@example.com", "Email", site="example.com", field="email", secret=False)
        vault.store("Sup3r-secret!", "Password", site="example.com", field="password")
        fields = agent._details_fields({"fields": [{"id": "email", "label": "Email"}, {"id": "password", "label": "Password"}]})
        out = agent._details_result("example.com", fields, {}, vault.for_site("example.com"))
        self.assertIn("email: me@example.com (saved)", out)
        self.assertNotIn("Sup3r-secret!", out)


class InputFormTest(unittest.TestCase):
    def test_form_answers_come_back_whole(self):
        async def run():
            action_id, future = approvals.request("c1", "request_details", raw=True)
            event = approvals.input_event(action_id, "request_details", "To sign up",
                                          [{"id": "password", "label": "Password", "secret": True}])
            self.assertEqual(event["kind"], "details")
            self.assertTrue(event["questions"][0]["isSecret"])
            self.assertTrue(approvals.answer("c1", action_id, {"password": "x"}))
            return await future

        self.assertEqual(asyncio.run(run()), {"password": "x"})


class BrowserSecretsTest(VaultCase):
    """The real browser types the secret, and nothing returned contains it."""

    def test_browser_types_secret_without_returning_it(self):
        page = self.tmp / "form.html"
        page.write_text('<html><body><label>Pass <input id="p" type="text"></label></body></html>')
        entry_id = vault.store("Typed-Secret-42", "Password")

        async def run():
            key = "vault-test"
            try:
                await bt.view(key, {"action": "navigate", "url": page.as_uri()}, self.tmp)
                result = await bt.act(key, {"action": "fill", "selector": "#p", "text_value": vault.ref(entry_id)}, self.tmp)
                typed = (await bt.act(key, {"action": "evaluate", "script": "() => document.querySelector('#p').value"}, self.tmp))["text"]
                with self.assertRaises(bt.BrowserError):
                    await bt.act(key, {"action": "evaluate", "script": f"() => '{vault.ref(entry_id)}'"}, self.tmp)
                return bt.scrub(key, result["text"]), bt.scrub(key, typed), typed
            finally:
                await bt.manager.close(key)

        try:
            shown, shown_eval, raw_eval = asyncio.run(run())
        except bt.BrowserError as exc:  # no Chromium on this machine
            self.skipTest(str(exc))
        self.assertIn("Typed-Secret-42", raw_eval)        # the page really got the value
        self.assertNotIn("Typed-Secret-42", shown)        # but the model never sees it
        self.assertNotIn("Typed-Secret-42", shown_eval)


if __name__ == "__main__":
    unittest.main()
