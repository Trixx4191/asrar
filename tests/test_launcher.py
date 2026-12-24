"""scripts/open-asrar and scripts/install-launcher: opening Asrār without a terminal (Linux)."""
import os
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def write(path, text, mode=None):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)
    if mode:
        path.chmod(mode)


@unittest.skipUnless(sys.platform.startswith("linux") and shutil.which("bash") and shutil.which("flock"), "Linux launcher")
class OpenAsrarTest(unittest.TestCase):
    """A copy of the launcher in a fake checkout, with stand-ins for Electron, Vite and notify-send."""

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.root = self.tmp / "asrar"
        write(self.root / "scripts" / "open-asrar", (ROOT / "scripts" / "open-asrar").read_text(), 0o755)
        front = self.root / "frontend"
        self.calls = self.tmp / "calls"
        write(front / "src" / "main.jsx", "app")
        write(front / "index.html", "<html>")
        write(front / "node_modules" / "electron" / "dist" / "electron",
              f'#!/bin/sh\necho "electron $*" >> "{self.calls}"\n', 0o755)
        self.vite = front / "node_modules" / ".bin" / "vite"
        self.vite_works()
        write(self.tmp / "bin" / "notify-send", f'#!/bin/sh\necho "notify $*" >> "{self.calls}"\n', 0o755)
        self.env = {**os.environ, "HOME": str(self.tmp), "XDG_STATE_HOME": str(self.tmp / "state"),
                    "PATH": f"{self.tmp / 'bin'}:{os.environ['PATH']}"}

    def vite_works(self, ok=True):
        body = 'mkdir -p dist && echo built > dist/index.html && echo vite >> "{calls}"' if ok else 'echo "vite failed" >> "{calls}"; exit 1'
        write(self.vite, "#!/bin/sh\n" + body.format(calls=self.calls) + "\n", 0o755)

    def run_launcher(self, *args):
        if self.calls.exists():
            self.calls.unlink()
        result = subprocess.run([str(self.root / "scripts" / "open-asrar"), *args], env=self.env, timeout=30)
        calls = self.calls.read_text().splitlines() if self.calls.exists() else []
        return result.returncode, calls

    def age(self, path, seconds):
        stamp = time.time() - seconds
        os.utime(path, (stamp, stamp))

    def test_builds_when_missing_then_opens_the_app_with_its_arguments(self):
        code, calls = self.run_launcher("--hidden")
        self.assertEqual(code, 0)
        self.assertIn("vite", calls)
        self.assertEqual(calls[-1], f"electron {self.root / 'frontend'} --hidden")
        self.assertTrue(any(line.startswith("notify") and "Updating Asrār" in line for line in calls))
        log = (self.tmp / "state" / "asrar" / "launcher.log").read_text()
        self.assertIn("Rebuilt the interface", log)

    def test_skips_the_build_when_nothing_changed_and_rebuilds_after_an_edit(self):
        self.run_launcher()
        for source in (self.root / "frontend" / "src" / "main.jsx", self.root / "frontend" / "index.html"):
            self.age(source, 60)
        code, calls = self.run_launcher()
        self.assertEqual((code, calls), (0, [f"electron {self.root / 'frontend'}"]))
        (self.root / "frontend" / "src" / "main.jsx").write_text("edited")
        code, calls = self.run_launcher()
        self.assertIn("vite", calls)

    def test_failed_build_opens_the_last_version_or_stops_with_a_message(self):
        self.vite_works(False)
        code, calls = self.run_launcher()
        self.assertEqual(code, 1)
        self.assertFalse(any(line.startswith("electron") for line in calls))
        self.assertTrue(any("Asrār can't start" in line for line in calls))
        write(self.root / "frontend" / "dist" / "index.html", "old build")
        self.age(self.root / "frontend" / "dist" / "index.html", 60)
        code, calls = self.run_launcher()
        self.assertEqual(code, 0)
        self.assertTrue(any("couldn't update" in line for line in calls))
        self.assertEqual(calls[-1], f"electron {self.root / 'frontend'}")

    def test_missing_electron_says_how_to_install(self):
        (self.root / "frontend" / "node_modules" / "electron" / "dist" / "electron").unlink()
        code, calls = self.run_launcher()
        self.assertEqual(code, 1)
        self.assertTrue(any("npm install" in line for line in calls))


@unittest.skipUnless(sys.platform.startswith("linux") and shutil.which("bash"), "Linux launcher")
class InstallLauncherTest(unittest.TestCase):
    def setUp(self):
        self.home = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.home, True)
        (self.home / "Desktop").mkdir()
        self.env = {**os.environ, "HOME": str(self.home), "XDG_DATA_HOME": str(self.home / "share"),
                    "XDG_CONFIG_HOME": str(self.home / "config"), "ASRAR_SKIP_MENU_REFRESH": "1"}
        if not (ROOT / "frontend" / "node_modules" / "electron" / "dist" / "electron").exists():
            self.skipTest("Electron isn't installed in this checkout")

    def install(self, *args):
        return subprocess.run([str(ROOT / "scripts" / "install-launcher"), *args], env=self.env,
                              capture_output=True, text=True, timeout=30)

    def test_menu_entry_desktop_icon_and_autostart(self):
        autostart = self.home / "config" / "autostart" / "asrar.desktop"
        write(autostart, '[Desktop Entry]\nExec="/old/electron" "/old/frontend" "--hidden"\n')
        result = self.install()
        self.assertEqual(result.returncode, 0, result.stderr)
        menu = (self.home / "share" / "applications" / "asrar.desktop").read_text()
        launcher = str(ROOT / "scripts" / "open-asrar").replace("\\", "\\\\").replace('"', '\\"')
        self.assertIn(f'Exec="{launcher}"\n', menu)
        self.assertIn("StartupWMClass=asrar\n", menu)  # the window groups with the menu entry
        self.assertIn("Icon=asrar\n", menu)
        self.assertTrue((self.home / "share" / "icons" / "hicolor" / "512x512" / "apps" / "asrar.png").is_file())
        desktop = self.home / "Desktop" / "asrar.desktop"
        self.assertEqual(desktop.read_text(), menu)
        self.assertTrue(os.access(desktop, os.X_OK))
        self.assertIn(f'Exec="{launcher}" --hidden\n', autostart.read_text())
        if shutil.which("desktop-file-validate"):
            check = subprocess.run(["desktop-file-validate", str(self.home / "share" / "applications" / "asrar.desktop")],
                                   capture_output=True, text=True)
            self.assertEqual(check.returncode, 0, check.stdout + check.stderr)

        result = self.install("--remove")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertFalse((self.home / "share" / "applications" / "asrar.desktop").exists())
        self.assertFalse(desktop.exists())
        self.assertTrue(autostart.exists())  # start at login stays the app's setting

    def test_no_desktop_and_bad_options(self):
        self.assertEqual(self.install("--no-desktop").returncode, 0)
        self.assertFalse((self.home / "Desktop" / "asrar.desktop").exists())
        self.assertFalse((self.home / "config" / "autostart" / "asrar.desktop").exists())  # not turned on by us
        self.assertEqual(self.install("--bogus").returncode, 2)


if __name__ == "__main__":
    unittest.main()
