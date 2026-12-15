"""Browser downloads: files a page downloads are collected once, waited for only
while still saving, and handed to the user through the delivery registry."""
import asyncio
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend"))

from core import agent, delivery
from tools import browser as bt


class DrainDownloadsTest(unittest.TestCase):
    def test_reports_each_download_once(self):
        item = bt.Session(context=None)
        item.downloads.append({"path": "/x/a.zip", "name": "a.zip"})
        self.assertEqual([d["name"] for d in asyncio.run(bt._drain_downloads(item))], ["a.zip"])
        self.assertEqual(asyncio.run(bt._drain_downloads(item)), [])  # already reported
        item.downloads.append({"path": "/x/b.pdf", "name": "b.pdf"})
        self.assertEqual([d["name"] for d in asyncio.run(bt._drain_downloads(item))], ["b.pdf"])

    def test_waits_for_a_download_that_is_still_saving(self):
        item = bt.Session(context=None)
        item.downloads_pending = 1

        async def finish_later():
            await asyncio.sleep(0.3)
            item.downloads.append({"path": "/x/late.bin", "name": "late.bin"})
            item.downloads_pending = 0

        async def run():
            task = asyncio.create_task(finish_later())
            got = await bt._drain_downloads(item, max_wait=5)
            await task
            return got

        self.assertEqual([d["name"] for d in asyncio.run(run())], ["late.bin"])

    def test_no_pending_download_means_no_wait(self):
        item = bt.Session(context=None)
        import time
        start = time.monotonic()
        asyncio.run(bt._drain_downloads(item))
        self.assertLess(time.monotonic() - start, 0.05)


class BrowserDispatchOffersDownloadsTest(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        delivery.REGISTRY_PATH = self.tmp / "deliveries.json"
        delivery._offered_var.set(None)
        self.file = self.tmp / "report.pdf"
        self.file.write_bytes(b"%PDF-1.4 test")

    def test_page_downloads_become_download_cards(self):
        fake = AsyncMock(return_value={"text": "Done: click Get it. Downloaded: report.pdf.",
                                       "downloads": [{"path": str(self.file), "name": "report.pdf"}]})

        async def run():
            # Drain in the same task, as _run_one does (asyncio.run uses a copied context).
            with patch.object(bt, "act", fake):
                out = await agent._dispatch_tool("browser_action", {"action": "click", "text": "Get it"},
                                                 conversation_id="c1")
            return out, delivery.take_offered()

        out, offered = asyncio.run(run())
        self.assertIn("Sent to the user: report.pdf", out)
        self.assertEqual([o["name"] for o in offered], ["report.pdf"])
        self.assertEqual(delivery.resolve(offered[0]["id"])["path"], str(self.file.resolve()))


if __name__ == "__main__":
    unittest.main()
