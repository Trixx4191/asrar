"""Tor / deep & dark web routing: .onion detection, proxy selection, the
clear error when Tor is not running, and the Ahmia result parser."""
import asyncio
import os
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend"))

from core import tor
from tools import web

ONION = "http://juhanurmihxlp77nkq76byazcldy2hlmovfu2epvl5ankdibsot4csyd.onion/wiki"


class TorRoutingTest(unittest.TestCase):
    def setUp(self):
        for k in ("ASRAR_TOR_ALL", "ASRAR_TOR_PROXY"):
            os.environ.pop(k, None)

    def tearDown(self):
        for k in ("ASRAR_TOR_ALL", "ASRAR_TOR_PROXY"):
            os.environ.pop(k, None)

    def test_onion_is_detected(self):
        self.assertTrue(tor.is_onion(ONION))
        self.assertTrue(tor.is_onion("abcdef0123456789.onion"))  # v2, no scheme
        self.assertFalse(tor.is_onion("https://example.com/onion-news"))

    def test_onion_always_routes_clearnet_stays_direct(self):
        self.assertEqual(tor.proxy_for(ONION), tor.DEFAULT_PROXY)
        self.assertIsNone(tor.proxy_for("https://example.com"))

    def test_route_all_sends_clearnet_through_tor(self):
        os.environ["ASRAR_TOR_ALL"] = "1"
        self.assertEqual(tor.proxy_for("https://example.com"), tor.DEFAULT_PROXY)

    def test_proxy_override_from_env(self):
        os.environ["ASRAR_TOR_PROXY"] = "socks5://127.0.0.1:9150"
        self.assertEqual(tor.proxy_url(), "socks5://127.0.0.1:9150")

    def test_fetch_onion_without_tor_gives_a_clear_error(self):
        # Point at a port nothing listens on, so Tor is definitively unreachable.
        os.environ["ASRAR_TOR_PROXY"] = "socks5://127.0.0.1:9"
        r = asyncio.run(web.fetch_page(ONION))
        self.assertFalse(r.success)
        self.assertIn("Tor", r.error)
        self.assertIn("127.0.0.1:9", r.error)  # names the proxy it tried

    def test_dark_web_search_without_tor_gives_a_clear_error(self):
        os.environ["ASRAR_TOR_PROXY"] = "socks5://127.0.0.1:9"
        out = asyncio.run(web.search_dark_web("privacy forum"))
        self.assertIn("failed", out.lower())
        self.assertIn("Tor", out)


class AhmiaParseTest(unittest.TestCase):
    def test_parses_titles_urls_snippets(self):
        html = """
        <ol>
          <li class="result">
            <h4><a href="http://aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa.onion/">Privacy Forum</a></h4>
            <cite>aaaa….onion</cite>
            <p>A community about anonymity and privacy.</p>
          </li>
          <li class="result">
            <h4><a href="http://bbbbbbbbbbbbbbbb.onion/board">Tech Board</a></h4>
            <p>Discussion of security tools.</p>
          </li>
        </ol>
        """
        results = web._extract_onions(html)
        self.assertEqual(len(results), 2)
        self.assertEqual(results[0].title, "Privacy Forum")
        self.assertTrue(results[0].url.endswith(".onion/"))
        self.assertIn("anonymity", results[0].snippet)
        self.assertEqual(results[1].title, "Tech Board")

    def test_fallback_grabs_bare_onion_links(self):
        html = 'no result blocks, just <a href="http://cccccccccccccccc.onion/x">here</a>'
        results = web._extract_onions(html)
        self.assertEqual(len(results), 1)
        self.assertTrue(results[0].url.endswith(".onion/x"))

    def test_excludes_the_search_engine_itself(self):
        html = f'<a href="http://{tor.AHMIA_ONION}/search">ahmia</a>'
        results = web._extract_onions(html, exclude={tor.AHMIA_ONION.split(".")[0]})
        self.assertEqual(results, [])


if __name__ == "__main__":
    unittest.main()
