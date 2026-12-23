"""scripts/connect-messaging: .env editing, server registration and argument handling (no network)."""
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend"))

import messaging_setup as setup
from core import mcp_tools


class EnvFileTest(unittest.TestCase):
    def test_edit_env_keeps_other_lines(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / ".env"
            path.write_text("# keys\nANTHROPIC_API_KEY=abc\nDISCORD_TOKEN=old\n\nOTHER=1\n")
            with patch.dict(os.environ, {}, clear=False):
                setup.edit_env(path, {"DISCORD_TOKEN": "new", "DISCORD_GUILD_ID": "123", "OTHER": None})
                self.assertEqual(os.environ["DISCORD_TOKEN"], "new")
                self.assertNotIn("OTHER", os.environ)
            text = path.read_text()
            self.assertEqual(text, "# keys\nANTHROPIC_API_KEY=abc\nDISCORD_TOKEN=new\n\nDISCORD_GUILD_ID=123\n")
            self.assertEqual(setup.read_env(path), {"ANTHROPIC_API_KEY": "abc", "DISCORD_TOKEN": "new", "DISCORD_GUILD_ID": "123"})
            if os.name == "posix":
                self.assertEqual(path.stat().st_mode & 0o777, 0o600)

    def test_read_env_handles_quotes_and_export(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / ".env"
            path.write_text('export TELEGRAM_API_ID="123"\nTELEGRAM_API_HASH=\'abc\'\n# TELEGRAM_SESSION_STRING=x\n')
            self.assertEqual(setup.read_env(path), {"TELEGRAM_API_ID": "123", "TELEGRAM_API_HASH": "abc"})


class RegisterTest(unittest.TestCase):
    def test_register_writes_a_valid_entry_with_env_references(self):
        with tempfile.TemporaryDirectory() as folder:
            config = Path(folder) / "mcp.json"
            config.write_text(json.dumps({"mcpServers": {"existing": {"command": "node"}}}))

            async def fake_test(name):
                return {"status": "connected", "tools": ["send_message", "list_channels"]}
            with patch.object(mcp_tools, "CONFIG_PATH", config), patch.object(mcp_tools, "test_server", fake_test), \
                 patch.dict(os.environ, {"DISCORD_TOKEN": "t"}):
                setup.register("discord", "/usr/bin/java", ["-jar", Path("/x/server.jar")], env_refs=("DISCORD_TOKEN",),
                               env={"MODE": "stdio"}, cwd=Path(folder))
                setup.register("discord", "/usr/bin/java", ["-jar", "/y.jar"], env_refs=("DISCORD_TOKEN",))  # replaces
            saved = json.loads(config.read_text())["mcpServers"]
        self.assertEqual(set(saved), {"existing", "discord"})
        self.assertEqual(saved["discord"], {"transport": "stdio", "auth": "none", "command": "/usr/bin/java",
                                            "args": ["-jar", "/y.jar"], "env": {"DISCORD_TOKEN": "${DISCORD_TOKEN}"}})

    def test_register_refuses_invalid_names(self):
        with self.assertRaises(mcp_tools.MCPConfigurationError):
            setup.register("bad name!", "node", [])


class CommandTest(unittest.TestCase):
    def test_unknown_prepare_target_and_status(self):
        with tempfile.TemporaryDirectory() as folder, \
             patch.object(mcp_tools, "CONFIG_PATH", Path(folder) / "mcp.json"), \
             patch("builtins.print") as printed:
            self.assertEqual(setup.main(["prepare", "myspace"]), 1)
            self.assertEqual(setup.main(["status"]), 0)
        output = "\n".join(str(call.args[0]) for call in printed.call_args_list if call.args)
        self.assertIn("Unknown: myspace", output)
        self.assertIn("telegram  not set up", output)

    def test_whatsapp_requires_explicit_consent(self):
        with patch("builtins.input", return_value=""), patch("builtins.print"):
            self.assertEqual(setup.main(["whatsapp"]), 1)  # default answer is no


if __name__ == "__main__":
    unittest.main()
