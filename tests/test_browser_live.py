"""The browser works pages like a person (after OpenAI's Skydive): the pointer
travels to what it clicks, keys are pressed, links are followed by clicking,
the page is watched until it settles, the model gets a look at the page after
each step, and a user using the visible window comes first."""
import asyncio
import base64
import os
import random
import sys
import tempfile
import threading
import time
import unittest
from functools import partial
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend"))
os.environ.setdefault("ASRAR_CHECKPOINTS", "0")

from core import agent
from providers import anthropic, openai_compat
from tools import browser, pointer

PAGE = """<!doctype html><html><head><title>Live</title></head><body>
<h1>Live test</h1>
<p id="plain">Just text</p>
<button id="go" onclick="document.getElementById('out').textContent = 'clicked'">Go</button>
<p id="out"></p>
<label>Name <input id="name" value="old"></label>
<button id="load" onclick="fetch('/slow').then(r => r.json()).then(d => {
  const li = document.createElement('li'); li.textContent = 'loaded ' + d.ok; document.body.appendChild(li); })">Load</button>
<a href="/b.html">Second page</a>
<div style="height: 2400px"></div>
<button id="far" onclick="document.getElementById('out').textContent = 'far clicked'">Far away</button>
<script>
  window.moves = 0; window.keys = 0;
  addEventListener('mousemove', e => { if (e.isTrusted) window.moves++; });
  addEventListener('keydown', e => { if (e.isTrusted) window.keys++; });
  document.getElementById('go').addEventListener('click', e => { window.clickAt = [e.clientX, e.clientY]; });
</script>
</body></html>"""

SECOND = """<!doctype html><title>Second</title><h1>Second</h1><p id="ref"></p>
<script>document.getElementById('ref').textContent = 'from:' + document.referrer;</script>"""


def ref_for(snapshot: str, needle: str) -> str:
    for line in snapshot.splitlines():
        if needle in line and "[ref=" in line:
            return line.split("[ref=")[1].split("]")[0]
    raise AssertionError(f"{needle!r} not in snapshot:\n{snapshot}")


class PointerPathTest(unittest.TestCase):
    def test_path_bows_gently_and_ends_exactly_on_target(self):
        rng = random.Random(7)
        points = pointer.path((10, 10), (610, 410), rng)
        self.assertGreaterEqual(len(points), 6)
        self.assertEqual(points[-1], (610.0, 410.0))
        # Never wanders far off the straight line between the two points.
        for x, y in points:
            distance = abs(400 * x - 600 * y + 600 * 10 - 400 * 10) / (400 ** 2 + 600 ** 2) ** 0.5
            self.assertLess(distance, 95)
        self.assertEqual(pointer.path((5, 5), (6, 6)), [(6.0, 6.0)])

    def test_point_lands_inside_the_box_not_on_its_edge(self):
        rng = random.Random(3)
        box = {"x": 100, "y": 50, "width": 80, "height": 30}
        for _ in range(200):
            x, y = pointer.point_in(box, rng)
            self.assertTrue(100 + 80 * 0.2 <= x <= 180 - 80 * 0.2)
            self.assertTrue(50 + 30 * 0.25 <= y <= 80 - 30 * 0.25)

    def test_speed_setting(self):
        for value, expected in [("slow", 0.55), ("fast", 1.8), ("instant", 0.0), ("2", 2.0), ("nonsense", 1.0)]:
            with mock.patch.dict(os.environ, {"ASRAR_BROWSER_MOUSE_SPEED": value}):
                self.assertEqual(pointer.speed(), expected)
        self.assertEqual(pointer.travel_seconds(500, 0), 0.0)
        self.assertGreater(pointer.travel_seconds(800, 1), pointer.travel_seconds(50, 1))


if __name__ == "__main__":
    unittest.main()
