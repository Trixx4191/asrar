"""How the agent's hands and eyes work in the browser, after OpenAI's Skydive.

Skydive watches the screen continuously and works the computer the way a person
does: the pointer travels to what it clicks, keys are pressed one by one, the
wheel scrolls. This module gives Asrār's browser the same habits:

  move / click / drag   the pointer travels along a slightly curved, eased path
                        from where it was to a point inside the target, hovers a
                        moment, then presses and releases
  type_text             real key presses with a human rhythm (long text is
                        pasted, as a person would)
  wheel                 scrolling in wheel notches over the part of the page the
                        pointer is on
  settle                watch the page after an action until it stops changing
                        (DOM quiet, no navigation or fetch in flight) instead of
                        sleeping a fixed time or waiting for network idle

Speed follows ASRAR_BROWSER_MOUSE_SPEED: slow, normal (default), fast, instant,
or a number (2 = twice normal speed).
"""
from __future__ import annotations

import asyncio
import math
import os
import random
import sys
import time
from pathlib import Path

SPEEDS = {"slow": 0.55, "normal": 1.0, "fast": 1.8, "instant": 0.0}
LONG_TEXT = 160  # longer text is pasted in one go, as a person would

WATCH_JS = r"""
(() => {
  if (window.__asrar) return;
  const state = window.__asrar = {
    doc: Math.random().toString(36).slice(2), changed: performance.now(), mutations: 0, input: 0, lastInput: ''
  };
  const observe = () => {
    try {
      new MutationObserver(list => { state.mutations += list.length; state.changed = performance.now(); })
        .observe(document, { subtree: true, childList: true, attributes: true, characterData: true });
    } catch (e) {}
  };
  observe();
  for (const type of ['mousedown', 'keydown', 'wheel', 'touchstart']) {
    window.addEventListener(type, e => { if (e.isTrusted) { state.input++; state.lastInput = type; } }, true);
  }
})();
"""

# focus and fields catch what isn't a DOM mutation: a click that only moved
# the cursor into a field, or toggled a checkbox, radio or dropdown.
STATE_JS = r"""
() => {
  const s = window.__asrar;
  const a = document.activeElement;
  const focus = a && a !== document.body
    ? [a.tagName, a.id || '', a.getAttribute('name') || '', a.getAttribute('aria-label') || ''].join('|') : '';
  const els = document.querySelectorAll('input, select, textarea');
  let fields = '';
  for (let i = 0; i < els.length && i < 300; i++) {
    const e = els[i];
    fields += e.tagName === 'SELECT' ? e.selectedIndex + ',' : (e.checked ? '1' : '0');
  }
  const editing = !!a && (a.isContentEditable || /^(INPUT|TEXTAREA|SELECT)$/.test(a.tagName));
  if (!s) return { doc: '', quiet: 1e9, mutations: 0, input: 0, lastInput: '', ready: document.readyState, focus, fields, editing };
  return { doc: s.doc, quiet: performance.now() - s.changed, mutations: s.mutations, input: s.input,
           lastInput: s.lastInput, ready: document.readyState, focus, fields, editing };
}
"""

# Whether a click at (x, y) would land on the element (or its label), and if
# not, what covers it. Elements inside iframes are not checked (their
# coordinates are the frame's own).
COVER_JS = r"""
(el, [x, y]) => {
  if (window !== window.top) return '';
  const hit = document.elementFromPoint(x, y);
  if (!hit || hit === el || el.contains(hit)) return '';
  if (el.labels && [...el.labels].some(label => label === hit || label.contains(hit))) return '';
  const text = (hit.innerText || hit.getAttribute('aria-label') || '').trim().replace(/\s+/g, ' ').slice(0, 60);
  return hit.tagName.toLowerCase() + (hit.id ? '#' + hit.id : '') + (text ? ' "' + text + '"' : '');
}
"""

EDITABLE_JS = r"""
() => {
  const a = document.activeElement;
  if (!a || a === document.body) return false;
  return a.isContentEditable || /^(input|textarea|select|iframe)$/i.test(a.tagName) || a.getAttribute('role') === 'textbox';
}
"""


def speed() -> float:
    """Pointer and typing speed: 1 is normal, 0 is instant."""
    value = (os.environ.get("ASRAR_BROWSER_MOUSE_SPEED") or "normal").strip().lower()
    if value in SPEEDS:
        return SPEEDS[value]
    try:
        return max(0.0, float(value))
    except ValueError:
        return 1.0


async def _pause(low: float, high: float, rate: float) -> None:
    if rate > 0:
        await asyncio.sleep(random.uniform(low, high) / rate)


def _ease(t: float) -> float:
    return 0.5 - math.cos(math.pi * t) / 2  # slow start, fast middle, slow finish


def path(start: tuple[float, float], end: tuple[float, float], rng: random.Random | None = None) -> list[tuple[float, float]]:
    """Points from start to end along a gently bowed curve, eased in and out.
    The last point is exactly `end`."""
    rng = rng or random
    (x0, y0), (x1, y1) = start, end
    distance = math.hypot(x1 - x0, y1 - y0)
    if distance < 3:
        return [(float(x1), float(y1))]
    steps = int(min(28, max(6, distance / 22)))
    nx, ny = -(y1 - y0) / distance, (x1 - x0) / distance  # perpendicular to the straight line
    bow = max(-90.0, min(90.0, rng.uniform(-0.16, 0.16) * distance))
    c1 = (x0 + (x1 - x0) * 0.3 + nx * bow, y0 + (y1 - y0) * 0.3 + ny * bow)
    c2 = (x0 + (x1 - x0) * 0.75 + nx * bow * 0.5, y0 + (y1 - y0) * 0.75 + ny * bow * 0.5)
    points = []
    for index in range(1, steps + 1):
        t = _ease(index / steps)
        u = 1 - t
        points.append((u ** 3 * x0 + 3 * u * u * t * c1[0] + 3 * u * t * t * c2[0] + t ** 3 * x1,
                       u ** 3 * y0 + 3 * u * u * t * c1[1] + 3 * u * t * t * c2[1] + t ** 3 * y1))
    points[-1] = (float(x1), float(y1))
    return points


def travel_seconds(distance: float, rate: float) -> float:
    """How long a person takes to move that far (Fitts-style), at this speed."""
    if rate <= 0 or distance < 3:
        return 0.0
    return (0.08 + 0.05 * math.log2(1 + distance / 12)) / rate


def point_in(box: dict, rng: random.Random | None = None) -> tuple[float, float]:
    """A point inside an element's box, near its middle, never on the edge."""
    rng = rng or random
    width, height = box["width"], box["height"]
    x, y = box["x"] + width / 2, box["y"] + height / 2
    if width >= 8:
        x += max(-0.28, min(0.28, rng.gauss(0, 0.11))) * width
    if height >= 8:
        y += max(-0.22, min(0.22, rng.gauss(0, 0.09))) * height
    return x, y


async def move(page, start: tuple[float, float] | None, x: float, y: float, rate: float | None = None) -> tuple[float, float]:
    """Travel the pointer to (x, y). Returns where it ended."""
    rate = speed() if rate is None else rate
    if start is None:
        size = page.viewport_size or {"width": 1280, "height": 800}
        start = (size["width"] * random.uniform(0.4, 0.6), size["height"] * random.uniform(0.45, 0.7))
        await page.mouse.move(*start)
    points = path(start, (x, y)) if rate > 0 else [(float(x), float(y))]
    total = travel_seconds(math.hypot(x - start[0], y - start[1]), rate)
    began = time.monotonic()
    for index, (px, py) in enumerate(points, 1):
        await page.mouse.move(px, py)
        # Keep to the schedule: the time each move takes to reach the browser
        # counts toward the travel time instead of adding to it.
        wait = began + total * index / len(points) - time.monotonic()
        if wait > 0:
            await asyncio.sleep(wait)
    return float(x), float(y)


async def click(page, start, x: float, y: float, *, button: str = "left", count: int = 1,
                modifiers: list[str] | None = None, rate: float | None = None) -> tuple[float, float]:
    """Travel to (x, y), settle on it for a moment, then press and release."""
    rate = speed() if rate is None else rate
    end = await move(page, start, x, y, rate)
    command = "Meta" if sys.platform == "darwin" else "Control"
    held = [command if key == "ControlOrMeta" else key for key in (modifiers or [])]
    for key in held:
        await page.keyboard.down(key)
    try:
        await _pause(0.04, 0.09, rate)
        for index in range(max(1, count)):
            await page.mouse.down(button=button, click_count=index + 1)
            await _pause(0.035, 0.08, rate)
            await page.mouse.up(button=button, click_count=index + 1)
            if index + 1 < count:
                await _pause(0.06, 0.1, rate)
    finally:
        for key in reversed(held):
            await page.keyboard.up(key)
    return end


async def drag(page, start, source: tuple[float, float], target: tuple[float, float], rate: float | None = None) -> tuple[float, float]:
    rate = speed() if rate is None else rate
    await move(page, start, *source, rate=rate)
    await _pause(0.05, 0.1, rate)
    await page.mouse.down()
    await _pause(0.08, 0.14, rate)
    end = await move(page, source, *target, rate=rate * 0.8 if rate else 0)
    await _pause(0.06, 0.12, rate)
    await page.mouse.up()
    return end


async def type_text(page, text: str, rate: float | None = None) -> None:
    """Press the keys one by one with a human rhythm. Long text is pasted."""
    rate = speed() if rate is None else rate
    if rate <= 0 or len(text) > LONG_TEXT:
        await page.keyboard.insert_text(text)
        return
    for char in text:
        if char == "\n":
            await page.keyboard.press("Enter")
        else:
            await page.keyboard.type(char)
        # A little slower after a word or sentence, like a typist.
        await _pause(0.05, 0.12, rate) if char in " .,;:!?" else await _pause(0.018, 0.065, rate)


async def wheel(page, dy: float, dx: float = 0.0, rate: float | None = None) -> None:
    """Scroll in wheel notches, over wherever the pointer is."""
    rate = speed() if rate is None else rate
    if rate <= 0:
        await page.mouse.wheel(dx, dy)
        return
    steps = max(1, math.ceil(max(abs(dy), abs(dx)) / 110))
    for _ in range(steps):
        await page.mouse.wheel(dx / steps, dy / steps)
        await _pause(0.016, 0.045, rate)


async def page_state(page) -> dict | None:
    try:
        return await page.evaluate(STATE_JS)
    except Exception:
        return None  # navigating: the old document is gone and the new one isn't ready


async def settle(page, busy=lambda: False, *, quiet: float = 0.3, cap: float = 4.0, floor: float = 0.15) -> dict:
    """Watch the page until it stops changing: the DOM quiet for `quiet`
    seconds, no navigation or fetch in flight (`busy()`), the document past
    loading. Gives up after `cap` seconds. Returns the last state seen, with
    settled=False if it was still changing."""
    started = time.monotonic()
    await asyncio.sleep(floor)  # let a click's navigation or fetch begin
    last: dict | None = None
    while True:
        state = await page_state(page)
        if state is not None:
            last = state
        elapsed = time.monotonic() - started
        calm = (state is not None and state["ready"] != "loading" and state["quiet"] >= quiet * 1000 and not busy())
        if calm or elapsed >= cap:
            result = dict(last or {"doc": "", "quiet": 0, "mutations": 0, "input": 0, "lastInput": "", "ready": ""})
            result["settled"] = bool(calm)
            return result
        await asyncio.sleep(0.05)
