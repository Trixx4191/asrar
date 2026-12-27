"""The low-memory note: free memory and the apps using the most, from a fake /proc."""
import os
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend"))
from core import low_memory

MB = 1024  # /proc reports kB


class LowMemoryNoteTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.proc = Path(self.temp.name)
        (self.proc / "self").mkdir()  # not a process folder: skipped

    def tearDown(self):
        self.temp.cleanup()

    def meminfo(self, available_mb, swap_total_mb=4096, swap_free_mb=1):
        (self.proc / "meminfo").write_text(
            f"MemTotal:       {10240 * MB} kB\nMemAvailable:   {available_mb * MB} kB\n"
            f"SwapTotal:      {swap_total_mb * MB} kB\nSwapFree:       {swap_free_mb * MB} kB\n")

    def process(self, pid, exe, pss_mb=None, rss_mb=None):
        folder = self.proc / str(pid)
        folder.mkdir()
        if exe:
            os.symlink(exe, folder / "exe")
        if pss_mb is not None:
            (folder / "smaps_rollup").write_text(f"Rss:  {pss_mb * 2 * MB} kB\nPss:  {pss_mb * MB} kB\n")
        if rss_mb is not None:
            (folder / "status").write_text(f"Name:\tx\nVmRSS:\t{rss_mb * MB} kB\n")

    def test_no_note_while_memory_is_fine(self):
        self.meminfo(available_mb=4000)
        self.process(1, "/usr/lib/firefox-esr/firefox-esr", pss_mb=5000)
        self.assertEqual(low_memory.note(self.proc), "")

    def test_low_memory_names_the_biggest_apps(self):
        self.meminfo(available_mb=900)
        self.process(101, "/usr/lib/firefox-esr/firefox-esr", pss_mb=3000)
        self.process(102, "/home/user/Downloads/firefox/firefox-bin", rss_mb=1000)  # no smaps_rollup: uses VmRSS
        self.process(103, "/usr/lib/claude-desktop/claude-desktop", pss_mb=800)
        self.process(104, None, pss_mb=9000)  # another user's process: its executable can't be read
        self.process(105, "/usr/bin/tiny", pss_mb=50)
        note = low_memory.note(self.proc)
        self.assertIn("only 900 MB of memory free and its swap is full", note)
        self.assertIn("the apps using the most are Firefox (3.9 GB) and Claude (800 MB)", note)
        self.assertNotIn("tiny", note)
        self.assertTrue(note.startswith(" ") and note.endswith("closing the browser."))

    def test_swap_with_room_is_not_called_full(self):
        self.meminfo(available_mb=1200, swap_free_mb=2000)
        self.assertNotIn("swap", low_memory.note(self.proc))

    def test_unreadable_proc_gives_no_note(self):
        self.assertEqual(low_memory.note(self.proc), "")
        self.assertEqual(low_memory.note(self.proc / "missing"), "")


if __name__ == "__main__":
    unittest.main()
