"""File delivery: registering a file, zipping several, resolving a download id,
and the download route serving only registered files."""
import asyncio
import os
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend"))

from core import delivery
from tools import files


class DeliveryTest(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        # Isolate the registry so tests never touch data/deliveries.json.
        delivery.REGISTRY_PATH = self.tmp / "deliveries.json"
        delivery._offered_var.set(None)
        (self.tmp / "a.txt").write_text("hello")
        (self.tmp / "b.txt").write_text("world")
        sub = self.tmp / "folder"; sub.mkdir()
        (sub / "c.txt").write_text("nested")

    def test_register_and_resolve_roundtrip(self):
        info = delivery.register(str(self.tmp / "a.txt"))
        self.assertEqual(info["name"], "a.txt")
        self.assertEqual(info["size"], 5)
        self.assertTrue(info["url"].startswith("/files/"))
        entry = delivery.resolve(info["id"])
        self.assertEqual(entry["path"], str((self.tmp / "a.txt").resolve()))

    def test_resolve_unknown_id_is_none(self):
        self.assertIsNone(delivery.resolve("nope"))

    def test_send_single_file_is_offered(self):
        r = files.send_file(path=str(self.tmp / "a.txt"))
        self.assertTrue(r.success)
        offered = delivery.take_offered()
        self.assertEqual(len(offered), 1)
        self.assertEqual(offered[0]["name"], "a.txt")
        self.assertEqual(delivery.take_offered(), [])  # one-shot

    def test_multiple_files_are_zipped(self):
        r = files.send_file(paths=[str(self.tmp / "a.txt"), str(self.tmp / "b.txt")], zip_name="bundle")
        self.assertTrue(r.success)
        offered = delivery.take_offered()
        self.assertEqual(offered[0]["name"], "bundle.zip")
        import zipfile
        with zipfile.ZipFile(delivery.resolve(offered[0]["id"])["path"]) as zf:
            self.assertEqual(sorted(zf.namelist()), ["a.txt", "b.txt"])

    def test_directory_is_zipped_with_structure(self):
        r = files.send_file(path=str(self.tmp / "folder"))
        self.assertTrue(r.success)
        offered = delivery.take_offered()
        self.assertTrue(offered[0]["name"].endswith(".zip"))
        import zipfile
        with zipfile.ZipFile(delivery.resolve(offered[0]["id"])["path"]) as zf:
            self.assertIn("folder/c.txt", zf.namelist())

    def test_workspace_relative_path(self):
        r = files.send_file(path="a.txt", workspace=str(self.tmp))
        self.assertTrue(r.success)
        self.assertEqual(delivery.take_offered()[0]["name"], "a.txt")

    def test_missing_file_errors(self):
        r = files.send_file(path=str(self.tmp / "ghost.txt"))
        self.assertFalse(r.success)
        self.assertIn("Not found", r.error)

    def test_download_route_serves_registered_only(self):
        from api.routes import downloads
        info = delivery.register(str(self.tmp / "a.txt"))
        resp = asyncio.run(downloads.download(info["id"]))
        self.assertEqual(Path(resp.path).read_text(), "hello")
        self.assertEqual(resp.filename, "a.txt")
        from fastapi import HTTPException
        with self.assertRaises(HTTPException):
            asyncio.run(downloads.download("bogus-id"))


if __name__ == "__main__":
    unittest.main()
