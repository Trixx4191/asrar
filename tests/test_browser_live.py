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


def xcursor(sizes: dict[int, tuple[int, int, int, int, tuple[int, int, int, int]]]) -> bytes:
    """A minimal Xcursor file: {nominal size: (w, h, hot_x, hot_y, premultiplied ARGB pixel)}."""
    import struct
    header = struct.pack("<4sIII", b"Xcur", 16, 0x10000, len(sizes))
    toc, chunks, offset = b"", b"", 16 + 12 * len(sizes)
    for nominal, (w, h, hx, hy, (a, r, g, b)) in sizes.items():
        toc += struct.pack("<III", 0xFFFD0002, nominal, offset + len(chunks))
        chunks += struct.pack("<IIIIIIIII", 36, 0xFFFD0002, nominal, 1, w, h, hx, hy, 0) + bytes((b, g, r, a)) * (w * h)
    return header + toc + chunks


class CursorThemeTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.home = Path(self.tmp.name)
        cursors = self.home / ".icons" / "MyTheme" / "cursors"
        cursors.mkdir(parents=True)
        (cursors / "left_ptr").write_bytes(xcursor({24: (3, 2, 1, 0, (128, 64, 0, 128)), 48: (6, 4, 2, 1, (255, 0, 0, 0))}))
        parent = self.home / ".icons" / "Base" / "cursors"
        parent.mkdir(parents=True)
        (parent / "hand2").write_bytes(xcursor({24: (2, 2, 1, 0, (255, 255, 255, 255))}))
        (self.home / ".icons" / "MyTheme" / "index.theme").write_text("[Icon Theme]\nInherits=Base\n")
        (self.home / ".config").mkdir()
        (self.home / ".config" / "kcminputrc").write_text("[Mouse]\ncursorTheme=MyTheme\ncursorSize=24\n")
        self.env = mock.patch.dict(os.environ, {"HOME": str(self.home), "XDG_CONFIG_HOME": str(self.home / ".config"),
                                                "XDG_DATA_HOME": str(self.home / "none"), "XDG_DATA_DIRS": str(self.home / "none")})
        self.env.start()
        self.addCleanup(self.env.stop)
        pointer._cursor_js_cache.clear()

    def test_reads_the_kde_theme_and_its_inherited_cursors(self):
        self.assertEqual(pointer.cursor_theme(), ("MyTheme", 24))
        arrow = pointer.read_xcursor(pointer.find_cursor("MyTheme", pointer.CURSOR_NAMES["arrow"]), 24)
        self.assertEqual((arrow["w"], arrow["h"], arrow["x"], arrow["y"]), (3, 2, 1, 0))
        self.assertEqual(arrow["rgba"][:4], bytes((127, 0, 255, 128)))  # premultiplied → straight alpha
        self.assertEqual(pointer.read_xcursor(pointer.find_cursor("MyTheme", ("left_ptr",)), 40)["w"], 6)  # nearest size
        self.assertIsNotNone(pointer.find_cursor("MyTheme", pointer.CURSOR_NAMES["pointer"]))  # from Base
        self.assertIsNone(pointer.find_cursor("MyTheme", pointer.CURSOR_NAMES["text"]))
        script = pointer.cursor_js()
        self.assertIn('"arrow"', script)
        self.assertIn('"pointer"', script)
        self.assertNotIn("__SHAPES__", script)

    def test_override_and_fallback_arrow(self):
        with mock.patch.dict(os.environ, {"ASRAR_BROWSER_CURSOR_THEME": "Missing", "ASRAR_BROWSER_CURSOR_SIZE": "32"}):
            self.assertEqual(pointer.cursor_theme(), ("Missing", 32))
            self.assertIn('"d": ""', pointer.cursor_js())  # no theme found: the plain drawn arrow


class BrowserViewMessagesTest(unittest.TestCase):
    def test_only_the_latest_view_is_kept_and_none_is_saved(self):
        messages = [
            {"role": "user", "content": "Open the site"},
            {"role": "assistant", "content": "", "tool_calls": [
                {"id": "c1", "type": "function", "function": {"name": "browser", "arguments": "{}"}}]},
            {"role": "tool", "tool_call_id": "c1", "name": "browser", "content": "Page: https://example.com"},
        ]
        agent._add_browser_view(messages, {"media_type": "image/jpeg", "data": "QUFB", "url": "https://example.com",
                                           "width": 1280, "height": 800})
        agent._add_browser_view(messages, {"media_type": "image/jpeg", "data": "QkJC", "url": "https://example.com",
                                           "width": 1280, "height": 800})
        views = [m for m in messages if m.get("browser_view")]
        self.assertEqual(len(views), 1)
        self.assertEqual(views[0]["content"][0]["data"], "QkJC")
        self.assertIn("1280×800", views[0]["content"][1]["text"])

        saved = agent._turn_for_save(messages, 0, "Open the site")
        self.assertFalse(any(m.get("browser_view") for m in saved))
        self.assertEqual(len(saved), 3)

        # Anthropic: the view rides in the tool-result turn, after the result.
        claude = anthropic.to_messages(agent._provider_messages(messages))
        self.assertEqual([block["type"] for block in claude[-1]["content"]], ["tool_result", "image", "text"])
        self.assertEqual(claude[-1]["content"][1]["source"]["data"], "QkJC")
        # OpenAI-compatible: a user message with an image part after the tool message.
        parts = openai_compat._content(agent._provider_messages(messages)[-1].content)
        self.assertEqual(parts[0]["type"], "image_url")
        self.assertTrue(parts[0]["image_url"]["url"].startswith("data:image/jpeg;base64,"))


class _Site:
    """A local site with a slow endpoint, so fetches take time to land."""

    def __init__(self, root: Path):
        class Handler(SimpleHTTPRequestHandler):
            def do_GET(self):
                if self.path.startswith("/slow"):
                    time.sleep(0.8)
                    body = b'{"ok": true}'
                    self.send_response(200)
                    self.send_header("Content-Type", "application/json")
                    self.send_header("Content-Length", str(len(body)))
                    self.end_headers()
                    self.wfile.write(body)
                    return
                super().do_GET()

            def log_message(self, *args):
                pass

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), partial(Handler, directory=str(root)))
        self.url = f"http://127.0.0.1:{self.server.server_address[1]}"
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def close(self):
        self.server.shutdown()
        self.server.server_close()


@unittest.skipUnless(browser.available()[0], "Playwright is not installed")
class _LiveSetup(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        (self.root / "index.html").write_text(PAGE)
        (self.root / "b.html").write_text(SECOND)
        self.site = _Site(self.root)
        self.key = f"live-{id(self)}"
        self.manager = browser.BrowserManager()
        self.manager.headed = False
        self.manager.wants_headed = lambda: False
        self.original = browser.manager
        browser.manager = self.manager
        self.profile = browser.PROFILE_PATH
        browser.PROFILE_PATH = self.root / "profile.json"  # never the user's real sign-ins
        self.speed = mock.patch.dict(os.environ, {"ASRAR_BROWSER_MOUSE_SPEED": "fast"})
        self.speed.start()

    async def asyncTearDown(self):
        self.speed.stop()
        browser.manager = self.original
        await self.manager.close()
        browser.PROFILE_PATH = self.profile
        self.site.close()
        self.tmp.cleanup()

    async def open(self) -> str:
        result = await browser.view(self.key, {"action": "navigate", "url": self.site.url + "/index.html"}, self.root)
        return result["text"]

    @property
    def page(self):
        return self.manager.sessions[self.key].page


class LiveBrowserTest(_LiveSetup):
    async def test_click_travels_to_the_element_and_says_what_changed(self):
        snapshot = await self.open()
        result = await browser.act(self.key, {"action": "click", "ref": ref_for(snapshot, 'button "Go"')}, self.root)
        self.assertIn("clicked", result["text"])
        self.assertIn("The page changed.", result["text"])
        self.assertGreaterEqual(await self.page.evaluate("window.moves"), 4)  # it moved there, not teleported
        x, y = await self.page.evaluate("window.clickAt")
        box = await self.page.locator("#go").bounding_box()
        self.assertTrue(box["x"] <= x <= box["x"] + box["width"] and box["y"] <= y <= box["y"] + box["height"])

    async def test_off_screen_element_is_scrolled_to_with_the_wheel(self):
        snapshot = await self.open()
        result = await browser.act(self.key, {"action": "click", "ref": ref_for(snapshot, 'button "Far away"')}, self.root)
        self.assertIn("far clicked", result["text"])
        self.assertGreater(await self.page.evaluate("scrollY"), 500)

    async def test_type_presses_keys_and_types_over_the_old_value(self):
        snapshot = await self.open()
        field = ref_for(snapshot, 'textbox "Name"')
        await browser.act(self.key, {"action": "type", "ref": field, "text_value": "Asrar"}, self.root)
        self.assertEqual(await self.page.input_value("#name"), "Asrar")
        self.assertGreaterEqual(await self.page.evaluate("window.keys"), 5)  # one key press per letter
        await browser.act(self.key, {"action": "type", "ref": field, "text_value": " two", "append": True}, self.root)
        self.assertEqual(await self.page.input_value("#name"), "Asrar two")
        await browser.act(self.key, {"action": "type", "text_value": "!", "append": True}, self.root)  # focused field
        self.assertEqual(await self.page.input_value("#name"), "Asrar two!")

    async def test_mistakes_seen_in_a_live_run_are_handled(self):
        """From watching a real run on a todo app: a model put the words in `text`
        (fill emptied the field and Enter deleted the todo), mangled `ref` as
        `ref_at`, and was told a missing favicon was a console error."""
        snapshot = await self.open()
        self.assertNotIn("Console errors", snapshot)  # the site has no favicon: not an error
        field = ref_for(snapshot, 'textbox "Name"')

        result = await browser.act(self.key, {"action": "fill", "ref": field, "text": "Book flights to Oslo"}, self.root)
        self.assertEqual(await self.page.input_value("#name"), "Book flights to Oslo")
        self.assertIn("The field now reads 'Book flights to Oslo'.", result["text"])

        with self.assertRaises(browser.BrowserError):  # no words at all: say so instead of clearing it
            await browser.act(self.key, {"action": "type", "ref": field}, self.root)

        result = await browser.act(self.key, {"action": "type", "ref_at": field, "text_value": "Oslo"}, self.root)
        self.assertEqual(await self.page.input_value("#name"), "Oslo")
        self.assertIn("Done: type " + field, result["text"])

        result = await browser.act(self.key, {"action": "click", "ref": field}, self.root)  # already focused
        self.assertIn("The cursor is in that field now.", result["text"])

    async def test_click_by_a_point_on_the_screenshot(self):
        await self.open()
        box = await self.page.locator("#go").bounding_box()
        result = await browser.act(self.key, {"action": "click", "x": box["x"] + box["width"] / 2,
                                              "y": box["y"] + box["height"] / 2}, self.root)
        self.assertIn("clicked", result["text"])
        self.assertIn("Done: click at (", result["text"])
        with self.assertRaises(browser.BrowserError):
            await browser.act(self.key, {"action": "click", "x": 5000, "y": 10}, self.root)

    async def test_a_click_that_changes_nothing_is_reported(self):
        snapshot = await self.open()
        result = await browser.act(self.key, {"action": "click", "ref": ref_for(snapshot, "Just text")}, self.root)
        self.assertIn("Nothing on the page changed", result["text"])

    async def test_navigate_clicks_the_pages_own_link(self):
        await self.open()
        result = await browser.view(self.key, {"action": "navigate", "url": self.site.url + "/b.html"}, self.root)
        self.assertIn("Followed the page's link", result["text"])
        # A real click sends the referrer; loading the address directly would not.
        self.assertIn(f"from:{self.site.url}/index.html", result["text"])

    async def test_waits_for_a_fetch_to_land_instead_of_a_fixed_sleep(self):
        snapshot = await self.open()
        result = await browser.act(self.key, {"action": "click", "ref": ref_for(snapshot, 'button "Load"')}, self.root)
        self.assertIn("loaded true", result["text"])

    async def test_model_gets_a_look_at_the_page_after_each_step(self):
        snapshot = await self.open()
        self.assertIsNone(browser.take_view(self.key))  # vision off: no screenshots taken
        token = browser.VISION.set(True)
        try:
            await browser.act(self.key, {"action": "click", "ref": ref_for(snapshot, 'button "Go"')}, self.root)
        finally:
            browser.VISION.reset(token)
        view = browser.take_view(self.key)
        self.assertEqual(view["media_type"], "image/jpeg")
        self.assertEqual(base64.b64decode(view["data"])[:2], b"\xff\xd8")
        self.assertEqual((view["width"], view["height"]), (1280, 800))
        self.assertIsNone(browser.take_view(self.key))  # handed over once

    async def test_user_in_the_visible_window_comes_first(self):
        snapshot = await self.open()
        item = self.manager.sessions[self.key]
        item.headed = True  # as if the window were on screen
        await self.page.mouse.click(5, 5)  # the user clicks in the window
        go = ref_for(snapshot, 'button "Go"')
        with self.assertRaises(browser.BrowserError) as raised:
            await browser.act(self.key, {"action": "click", "ref": go}, self.root)
        self.assertIn("user is using the browser window", str(raised.exception))
        result = await browser.act(self.key, {"action": "click", "ref": go}, self.root)  # after asking, go on
        self.assertIn("clicked", result["text"])

    async def test_window_shown_for_a_hand_off_keeps_what_was_typed(self):
        snapshot = await self.open()
        await browser.act(self.key, {"action": "type", "ref": ref_for(snapshot, 'textbox "Name"'),
                                     "text_value": "Typed by Asrar"}, self.root)

        async def fake_launch(headed):
            # Stand-in for the visible window: headless, so the test opens nothing on screen.
            return await self.manager._playwright.chromium.launch(executable_path=browser.chromium_path(),
                                                                  headless=True)

        self.manager._launch = fake_launch
        shown = await self.manager.show(self.key)
        self.assertGreaterEqual(shown.restored, 1)
        self.assertEqual(await shown.page.input_value("#name"), "Typed by Asrar")


COLLEGES = """<!doctype html><title>Colleges</title>
<input id="q" placeholder="Search colleges" aria-label="Search colleges">
<ul id="results"></ul>
<p id="count">0 added</p>
<script>
  const all = ['Pomona College', 'Rice University', 'Rhodes College'];
  const added = []; window.trusted = 0; window.marker = 'first load';
  document.getElementById('q').addEventListener('input', e => {
    const q = e.target.value.toLowerCase();
    setTimeout(() => {  // results come in a moment later, like a real search
      const ul = document.getElementById('results'); ul.innerHTML = '';
      for (const name of all.filter(n => q && n.toLowerCase().includes(q))) {
        const li = document.createElement('li'); li.textContent = name + ' ';
        const b = document.createElement('button'); b.textContent = 'Add'; b.setAttribute('aria-label', 'Add ' + name);
        b.onclick = e => { if (e.isTrusted) window.trusted++; if (!added.includes(name)) added.push(name);
          document.getElementById('count').textContent = added.length + ' added: ' + added.join(', '); };
        li.appendChild(b); ul.appendChild(li);
      }
    }, 300);
  });
</script>"""


REDRAWN = """<!doctype html><title>Redrawn</title><ul id="list"></ul><p id="said"></p>
<script>
  const todos = [{title: 'Call mom', done: false}, {title: 'Book flights', done: false}];
  function render() {  // like many apps: every change rebuilds the whole list
    const list = document.getElementById('list'); list.innerHTML = '';
    for (const todo of todos) {
      const li = document.createElement('li');
      const box = document.createElement('input'); box.type = 'checkbox'; box.checked = todo.done;
      box.setAttribute('aria-label', 'Toggle ' + todo.title);
      box.onchange = () => { todo.done = box.checked; render(); };
      const label = document.createElement('span'); label.textContent = todo.title;
      label.ondblclick = () => { document.getElementById('said').textContent = 'editing ' + todo.title; };
      li.append(box, label); list.appendChild(li);
    }
  }
  render();
</script>"""


class StepsAndRecoveryTest(_LiveSetup):
    """Seen in a real Common App run: the model clicked through scripts, jumped
    pages with location.href and slept in setTimeout because one action per
    call was too slow, and Chromium tabs were killed for memory. Now several
    real steps go in one call, scripts on websites may only read, and a crashed
    tab is reloaded."""

    async def asyncSetUp(self):
        await super().asyncSetUp()
        (self.root / "colleges.html").write_text(COLLEGES)
        (self.root / "redrawn.html").write_text(REDRAWN)

    async def open_colleges(self) -> str:
        result = await browser.view(self.key, {"action": "navigate", "url": self.site.url + "/colleges.html"}, self.root)
        return result["text"]

    async def test_several_real_steps_in_one_call(self):
        await self.open_colleges()
        result = await browser.act(self.key, {"action": "steps", "steps": [
            {"action": "type", "name": "Search colleges", "text_value": "Pomona"},
            {"action": "wait", "text": "Pomona College"},
            {"action": "click", "role": "button", "name": "Add Pomona College"},
            {"action": "type", "name": "Search colleges", "text_value": "Rice"},
            {"action": "wait", "text": "Rice University"},
            {"action": "click", "text": "Add Rice University"},
        ]}, self.root)
        text = result["text"]
        self.assertIn("6. Done: click Add Rice University.", text)
        self.assertEqual(await self.page.inner_text("#count"), "2 added: Pomona College, Rice University")
        self.assertEqual(await self.page.evaluate("window.trusted"), 2)  # real clicks, not script clicks

    async def test_steps_stop_at_the_first_that_fails(self):
        await self.open_colleges()
        result = await browser.act(self.key, {"action": "steps", "steps": [
            {"action": "type", "name": "Search colleges", "text_value": "Rhodes"},
            {"action": "wait", "text": "Nowhere College", "seconds": 1},
            {"action": "click", "role": "button", "name": "Add Rhodes College"},
        ]}, self.root)
        self.assertIn("Step 2 (wait", result["text"])
        self.assertIn("Step 3 was not run.", result["text"])
        self.assertEqual(await self.page.inner_text("#count"), "0 added")
        with self.assertRaises(browser.BrowserError):  # a step that isn't a page action: nothing is done
            await browser.act(self.key, {"action": "steps", "steps": [{"action": "evaluate", "script": "1"}]}, self.root)

    async def test_find_lists_elements_anywhere_on_the_page(self):
        await self.open()
        result = await browser.view(self.key, {"action": "find", "text": "far"}, self.root)
        self.assertIn('button "Far away"', result["text"])
        self.assertIn("[ref=", result["text"])
        result = await browser.view(self.key, {"action": "find", "text": "Nothing like this"}, self.root)
        self.assertIn("Nothing on", result["text"])

    async def test_scripts_on_websites_may_only_read(self):
        await self.open()
        with mock.patch.object(browser, "_local_page", lambda url: False):
            for script, why in (("() => document.querySelector('#go').click()", "click or press things"),
                                ("() => { location.href = '/b.html' }", "change the address"),
                                ("async () => (await fetch('/b.html')).status", "load pages behind"),
                                ("() => new Promise(r => setTimeout(r, 3000))", "sit and wait"),
                                ("() => { document.querySelector('#name').value = 'x' }", "change fields")):
                with self.assertRaises(browser.BrowserError) as caught:
                    await browser.act(self.key, {"action": "evaluate", "script": script}, self.root)
                self.assertIn(why, str(caught.exception))
            result = await browser.act(self.key, {"action": "evaluate", "script": "() => document.title"}, self.root)
            self.assertIn("Live", result["text"])
        self.assertEqual(await self.page.inner_text("#out"), "")  # nothing was clicked

    async def test_navigating_to_the_open_page_does_not_reload_it(self):
        await self.open_colleges()
        await self.page.evaluate("window.marker = 'still here'")
        result = await browser.view(self.key, {"action": "navigate", "url": self.site.url + "/colleges.html"}, self.root)
        self.assertIn("Already on that page", result["text"])
        self.assertEqual(await self.page.evaluate("window.marker"), "still here")

    async def test_a_crashed_tab_is_reloaded_and_the_work_goes_on(self):
        await self.open()
        cdp = await self.page.context.new_cdp_session(self.page)
        try:
            await asyncio.wait_for(cdp.send("Page.crash"), 2)
        except Exception:
            pass  # the renderer dies under the call, which never answers
        item = self.manager.sessions[self.key]
        for _ in range(50):  # Chromium reports the crash a moment later
            if item.crashed:
                break
            await asyncio.sleep(0.1)
        result = await browser.act(self.key, {"action": "click", "role": "button", "name": "Go"}, self.root)
        self.assertIn("The tab had crashed", result["text"])
        self.assertEqual(await self.page.inner_text("#out"), "clicked")
        self.assertEqual(len(self.manager.sessions[self.key].pages), 1)

    async def test_after_a_step_only_the_changes_come_back(self):
        snapshot = await self.open()
        self.assertIn('button "Far away"', snapshot)
        result = await browser.act(self.key, {"action": "click", "ref": ref_for(snapshot, 'button "Go"')}, self.root)
        self.assertIn("Snapshot changes since the last step", result["text"])
        self.assertIn("clicked", result["text"])
        self.assertNotIn("Far away", result["text"])  # unchanged: left out
        whole = await browser.view(self.key, {"action": "snapshot"}, self.root)
        self.assertIn('button "Far away"', whole["text"])

    async def test_a_timed_wait_ends_once_the_page_has_changed_and_settled(self):
        await self.open_colleges()
        await self.page.evaluate("setTimeout(() => document.getElementById('count').textContent = 'late', 600)")
        began = time.monotonic()
        result = await browser.view(self.key, {"action": "wait", "seconds": 8}, self.root)
        self.assertLess(time.monotonic() - began, 4)
        self.assertIn("until the page changed and settled", result["text"])
        began = time.monotonic()
        result = await browser.view(self.key, {"action": "wait", "seconds": 1}, self.root)  # nothing changes
        self.assertIn("Waited 1s.", result["text"])
        self.assertGreaterEqual(time.monotonic() - began, 0.9)

    async def test_an_app_that_redraws_its_list(self):
        """Seen live: checking a todo worked, but the app rebuilt its list and the
        check was reported as a 10-second failure; an old ref then waited 12s."""
        result = await browser.view(self.key, {"action": "navigate", "url": self.site.url + "/redrawn.html"}, self.root)
        box = ref_for(result["text"], 'checkbox "Toggle Call mom"')
        began = time.monotonic()
        result = await browser.act(self.key, {"action": "check", "ref": box}, self.root)
        self.assertLess(time.monotonic() - began, 4)
        self.assertIn("Done: check", result["text"])
        self.assertTrue(await self.page.is_checked("li:first-child input"))
        began = time.monotonic()
        with self.assertRaises(browser.BrowserError) as caught:  # that box was replaced: fail at once
            await browser.act(self.key, {"action": "click", "ref": box}, self.root)
        self.assertLess(time.monotonic() - began, 2)
        self.assertIn("no longer on the page", str(caught.exception))
        # The words on the todo, not the checkbox whose label also says them.
        await browser.act(self.key, {"action": "double_click", "text": "Book flights"}, self.root)
        self.assertEqual(await self.page.inner_text("#said"), "editing Book flights")

    async def test_refs_from_one_snapshot_survive_the_app_redrawing_mid_batch(self):
        """Seen live: steps [check e18, check e26] from one reply; the first check
        rebuilt the list, so e26 was gone. A person would just click the other box."""
        result = await browser.view(self.key, {"action": "navigate", "url": self.site.url + "/redrawn.html"}, self.root)
        first = ref_for(result["text"], 'checkbox "Toggle Call mom"')
        second = ref_for(result["text"], 'checkbox "Toggle Book flights"')
        result = await browser.act(self.key, {"action": "steps", "steps": [
            {"action": "check", "ref": first}, {"action": "check", "ref": second}]}, self.root)
        self.assertIn(f"2. Done: check {second}. ({second} had been redrawn by the page", result["text"])
        self.assertEqual(await self.page.evaluate("[...document.querySelectorAll('input')].map(b => b.checked)"),
                         [True, True])


if __name__ == "__main__":
    unittest.main()
