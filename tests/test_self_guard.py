"""Asrār asks before actions that would damage its own install, even in Full access,
and leaves everything else alone."""

import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend"))
sys.path.insert(0, str(ROOT))

from core import approvals, permissions, self_guard  # noqa: E402
from tools import bash_session  # noqa: E402


def git(cwd, *args):
    subprocess.run(["git", "-C", str(cwd), *args], check=True, capture_output=True,
                   env={**os.environ, "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@t",
                        "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@t"})


def repo(path: Path, files: dict) -> Path:
    path.mkdir(parents=True)
    for name, text in files.items():
        (path / name).parent.mkdir(parents=True, exist_ok=True)
        (path / name).write_text(text)
    git(path, "init", "-q")
    git(path, "add", "-A")
    git(path, "commit", "-qm", "init")
    return path


class SelfGuardTest(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(os.path.realpath(tempfile.mkdtemp()))
        self.asrar = repo(self.tmp / "asrar", {
            "main.py": "", "backend/core/agent.py": "", "backend/core/hooks.py": "",
            "config/models.json": "{}", ".env.example": "",
        })
        (self.asrar / ".env").write_text("KEY=secret\n")
        (self.asrar / "data").mkdir()
        (self.asrar / "data" / "asrar.db").write_text("")
        (self.asrar / "frontend" / "dist").mkdir(parents=True)
        (self.asrar / "scratch.txt").write_text("")
        self.other = repo(self.tmp / "project", {"app.py": "", "src/lib.py": ""})
        self.settings = self.tmp / "home" / ".asrar"
        self.accounts = self.tmp / "home" / ".local" / "share" / "Asrar" / "accounts"
        self.settings.mkdir(parents=True)
        self.accounts.mkdir(parents=True)
        for patcher in (patch.object(self_guard, "ROOT", self.asrar),
                        patch.object(self_guard, "_settings_dir", lambda: self.settings),
                        patch.object(self_guard, "_accounts_dir", lambda: self.accounts)):
            patcher.start()
            self.addCleanup(patcher.stop)

    def tearDown(self):
        subprocess.run(["rm", "-rf", str(self.tmp)], check=False)

    def run_in(self, command, cwd=None):
        return self_guard.check("run_command", {"command": command}, cwd or self.asrar)

    def test_destructive_git_in_asrar_repository_asks(self):
        for command in [
            "git reset --hard HEAD~1", "git clean -fdx", "git checkout -- .", "git checkout .",
            "git restore backend/core/agent.py", "git stash drop", "git stash clear", "git branch -D old",
            "git push --force", "git push -f origin main", "git push origin +main", "git push --force-with-lease",
            "git push origin --delete old", "git filter-branch --tree-filter x", "git switch -f main",
            "git rm -f main.py", "git reflog expire --expire=now --all",
        ]:
            with self.subTest(command=command):
                self.assertIsNotNone(self.run_in(command))
        self.assertIn("uncommitted changes", self.run_in("git reset --hard HEAD~1"))

    def test_git_reaches_asrar_through_cd_flags_and_subshells(self):
        for command, cwd in [
            ("git reset --hard", self.asrar / "backend" / "core"),
            (f'cd "{self.asrar}" && git reset --hard HEAD~1', self.other),
            (f"git -C {self.asrar} reset --hard", self.other),
            ('bash -c "git clean -fd"', self.asrar),
            ("git status\ngit reset --hard", self.asrar),
            ("sudo git reset --hard", self.asrar),
        ]:
            with self.subTest(command=command):
                self.assertIsNotNone(self.run_in(command, cwd))

    def test_everyday_git_in_asrar_runs(self):
        for command in [
            "git status", "git add -A && git commit -m 'x'", "git push origin main", "git pull",
            "git log --oneline", "git checkout -b feature", "git checkout main", "git restore --staged main.py",
            "git clean -n", "git stash", "git stash pop", "git branch -d merged", "git reset HEAD~1",
            "git diff", 'echo "git reset --hard"', "echo hi # git reset --hard",
        ]:
            with self.subTest(command=command):
                self.assertIsNone(self.run_in(command))

    def test_same_commands_in_other_repositories_run(self):
        for command in ["git reset --hard HEAD~1", "git clean -fdx", "git push --force", "rm -rf src", "rm -rf *"]:
            with self.subTest(command=command):
                self.assertIsNone(self.run_in(command, self.other))
        self.assertIsNone(self.run_in(f'cd "{self.other}" && git reset --hard', self.asrar))

    def test_deleting_asrar_asks(self):
        for command in [
            "rm -rf backend", "rm -rf backend/core", "rm -rf ./*", "rm -rf *", f"rm -rf {self.asrar}",
            f"rm -rf {self.tmp}", "rm .env", "rm -rf data", "rm data/asrar.db", "rm -rf .git", "rm main.py",
            "rm -rf config", f"rm -rf {self.settings}", f"rm -rf {self.accounts.parent}", "find . -delete",
            "rm -rf backend/*", "rm *.py",
        ]:
            with self.subTest(command=command):
                self.assertIsNotNone(self.run_in(command))
        self.assertIn("API keys", self.run_in("rm -f .env"))
        self.assertIn("own folder", self.run_in(f"rm -rf {self.tmp}"))

    def test_ordinary_deletes_run(self):
        for command in [
            "rm -rf frontend/dist", "rm backend/core/hooks.py", "rm scratch.txt", f"rm -rf {self.other}",
            "rm -rf frontend/dist/*", "rm -rf /tmp/some-build", "rmdir empty",
        ]:
            with self.subTest(command=command):
                self.assertIsNone(self.run_in(command))

    def test_overwriting_keys_and_data_asks_but_appending_does_not(self):
        self.assertIn("API keys", self.run_in("echo KEY=1 > .env"))
        self.assertIsNotNone(self.run_in("echo x > data/asrar.db"))
        self.assertIsNone(self.run_in("echo KEY=1 >> .env"))
        self.assertIsNone(self.run_in("echo x > notes.txt 2>&1"))
        write = lambda path: self_guard.check("write_file", {"path": path}, self.asrar)
        self.assertIsNotNone(write(".env"))
        self.assertIsNotNone(write(str(self.accounts / "claude-code" / "token.json")))
        self.assertIsNone(write("notes.md"))
        self.assertIsNone(write("backend/core/agent.py"))
        self.assertIsNone(write(str(self.other / ".env")))

    def test_patches_that_delete_asrar_files_ask(self):
        patch_text = lambda line: f"*** Begin Patch\n{line}\n*** End Patch"
        check = lambda text: self_guard.check("apply_patch", {"patch": text}, self.asrar)
        self.assertIsNotNone(check(patch_text("*** Delete File: main.py")))
        self.assertIsNotNone(check(patch_text("*** Delete File: .env")))
        self.assertIsNone(check(patch_text("*** Delete File: backend/core/hooks.py")))
        self.assertIsNone(check(patch_text("*** Update File: .env\n@@\n-A\n+B")))

    def test_full_access_asks_only_for_asrar_itself(self):
        danger = {"command": "git reset --hard HEAD~1"}
        decision = permissions.decide("full-access", "run_command", danger, cwd=str(self.asrar))
        self.assertEqual((decision.action, decision.once), ("ask", True))
        self.assertIn("Asrār", decision.reason)
        for args, cwd in [({"command": "git reset --hard"}, self.other), ({"command": "ls -la"}, self.asrar)]:
            self.assertEqual(permissions.decide("full-access", "run_command", args, cwd=str(cwd)).action, "allow")
        self.assertEqual(permissions.decide("full-access", "write_file", {"path": str(self.asrar / "x.py")}).action,
                         "allow")

    def test_chat_grant_does_not_cover_asrar_itself(self):
        permissions.grant_for_chat("chat-1", "run_command")
        self.addCleanup(permissions.clear_grants, "chat-1")
        decision = permissions.decide("ask", "run_command", {"command": "rm -rf backend"},
                                      conversation_id="chat-1", cwd=str(self.asrar))
        self.assertEqual((decision.action, decision.once), ("ask", True))
        self.assertEqual(permissions.decide("ask", "run_command", {"command": "ls"}, conversation_id="chat-1").action,
                         "allow")

    def test_read_only_mode_keeps_its_own_rules(self):
        decision = permissions.decide("read-only", "run_command", {"command": "git reset --hard"},
                                      sandbox_available=True, cwd=str(self.asrar))
        self.assertEqual((decision.action, decision.sandbox, decision.once), ("allow", "read-only", False))

    def test_once_approvals_offer_no_allow_for_this_chat(self):
        labels = lambda event: [option["label"] for option in event["questions"][0]["options"]]
        self.assertEqual(labels(approvals.question_event("a" * 16, "run_command", "s", "{}", "full-access", once=True)),
                         [approvals.ALLOW_ONCE, approvals.DENY])
        self.assertIn(approvals.ALLOW_CHAT, labels(approvals.question_event("b" * 16, "run_command", "s", "{}", "ask")))

    def test_shell_directory_is_where_commands_start(self):
        class Session:
            cwd = "/somewhere/else"
        key = ("chat-cwd", "/workspace", None)
        bash_session._sessions[key] = Session()
        self.addCleanup(bash_session._sessions.pop, key, None)
        self.assertEqual(bash_session.cwd_for("chat-cwd", "/workspace"), "/somewhere/else")
        self.assertIsNone(bash_session.cwd_for("chat-none", "/workspace"))


if __name__ == "__main__":
    unittest.main()
