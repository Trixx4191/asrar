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

WATCH_JS runs in every page: it records when the DOM last changed and counts
real (trusted) input, so the browser can tell what an action changed and notice
when the user takes over a visible window. cursor_js() draws the agent's pointer
in a visible window with the desktop's own cursor theme (KDE, GTK or
XCURSOR_THEME; ASRAR_BROWSER_CURSOR_THEME/SIZE override), so the user can watch
where it works.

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

# The agent's pointer, drawn in a window the user can see with the user's own
# desktop cursor theme (arrow, hand over links, I-beam over text), so it looks
# like their mouse, not a marker. The pixels are painted on canvases with
# putImageData, which no Content-Security-Policy blocks (an <img> with a data:
# URL would be), inside a closed shadow root that is aria-hidden and ignores the
# pointer, so it never shows up in snapshots or gets in the way of a click.
_CURSOR_TEMPLATE = r"""
(() => {
  if (window !== window.top || window.__asrarCursor) return;
  window.__asrarCursor = true;
  const SHAPES = __SHAPES__;
  const mount = () => {
    const host = document.createElement('asrar-cursor');
    host.setAttribute('aria-hidden', 'true');
    Object.assign(host.style, { position: 'fixed', inset: '0', pointerEvents: 'none', zIndex: '2147483647' });
    const root = host.attachShadow({ mode: 'closed' });
    const canvases = {};
    for (const [name, shape] of Object.entries(SHAPES)) {
      const canvas = document.createElement('canvas');
      canvas.width = shape.w; canvas.height = shape.h;
      Object.assign(canvas.style, { position: 'fixed', left: '0', top: '0', width: shape.w + 'px',
                                    height: shape.h + 'px', display: 'none', transformOrigin: shape.x + 'px ' + shape.y + 'px' });
      const context = canvas.getContext('2d');
      if (shape.d) {
        const bytes = Uint8ClampedArray.from(atob(shape.d), c => c.charCodeAt(0));
        context.putImageData(new ImageData(bytes, shape.w, shape.h), 0, 0);
      } else {  // no cursor theme found: a plain arrow
        context.beginPath(); context.moveTo(1, 1); context.lineTo(1, 17); context.lineTo(5, 13); context.lineTo(8, 20);
        context.lineTo(11, 19); context.lineTo(8, 12); context.lineTo(13, 12); context.closePath();
        context.fillStyle = '#000'; context.fill(); context.strokeStyle = '#fff'; context.lineWidth = 1.2; context.stroke();
      }
      root.appendChild(canvas);
      canvases[name] = canvas;
    }
    let shown = null, x = -100, y = -100, pressed = false;
    const place = () => {
      if (!shown) return;
      const s = SHAPES[shown.dataset.shape];
      shown.style.transform = `translate(${x - s.x}px, ${y - s.y}px)` + (pressed ? ' scale(0.9)' : '');
    };
    const shapeFor = el => {
      if (!el || el.nodeType !== 1) return 'arrow';
      let style = '';
      try { style = getComputedStyle(el).cursor; } catch (e) {}
      if (style === 'pointer' && SHAPES.pointer) return 'pointer';
      if (style === 'text' && SHAPES.text) return 'text';
      if (style === 'auto' && SHAPES.text && (el.isContentEditable || el.tagName === 'TEXTAREA' ||
          (el.tagName === 'INPUT' && !/^(button|submit|reset|checkbox|radio|range|color|file|image)$/i.test(el.type)))) return 'text';
      return 'arrow';
    };
    const show = name => {
      const next = canvases[name] || canvases.arrow;
      next.dataset.shape = canvases[name] ? name : 'arrow';
      if (next !== shown) { if (shown) shown.style.display = 'none'; next.style.display = 'block'; shown = next; }
    };
    addEventListener('mousemove', e => { x = e.clientX; y = e.clientY; show(shapeFor(e.target)); place(); }, true);
    addEventListener('mousedown', () => { pressed = true; place(); }, true);
    addEventListener('mouseup', () => { pressed = false; place(); }, true);
    // Like a real cursor, change shape when the page moves under a still pointer
    // (a list re-renders, the page scrolls).
    setInterval(() => { if (shown) { show(shapeFor(document.elementFromPoint(x, y))); place(); } }, 300);
    document.documentElement.appendChild(host);
  };
  if (document.documentElement) mount(); else document.addEventListener('DOMContentLoaded', mount);
})();
"""

# The shapes the page needs, and the Xcursor names themes use for them.
CURSOR_NAMES = {
    "arrow": ("default", "left_ptr", "arrow", "top_left_arrow"),
    "pointer": ("pointer", "hand2", "pointing_hand", "hand1", "hand"),
    "text": ("text", "xterm", "ibeam"),
}
_cursor_js_cache: dict[tuple, str] = {}


def _ini_value(path: Path, section: str, key: str) -> str:
    """A value from an INI-style file (kcminputrc, settings.ini, index.theme)."""
    try:
        current = None
        for line in path.read_text(errors="replace").splitlines():
            line = line.strip()
            if line.startswith("[") and line.endswith("]"):
                current = line[1:-1]
            elif current == section and "=" in line:
                name, value = line.split("=", 1)
                if name.strip() == key:
                    return value.strip().strip('"')
    except OSError:
        pass
    return ""


def cursor_theme() -> tuple[str, int]:
    """The desktop's cursor theme and size: ASRAR_BROWSER_CURSOR_THEME/SIZE,
    then KDE (kcminputrc), XCURSOR_THEME/SIZE, GTK settings, the default theme."""
    home = Path.home()
    config = Path(os.environ.get("XDG_CONFIG_HOME") or home / ".config")
    kde = config / "kcminputrc"
    gtk = [config / "gtk-3.0" / "settings.ini", config / "gtk-4.0" / "settings.ini"]
    theme = (os.environ.get("ASRAR_BROWSER_CURSOR_THEME") or _ini_value(kde, "Mouse", "cursorTheme")
             or os.environ.get("XCURSOR_THEME")
             or next((v for v in (_ini_value(p, "Settings", "gtk-cursor-theme-name") for p in gtk) if v), "")
             or _ini_value(home / ".icons" / "default" / "index.theme", "Icon Theme", "Inherits")
             or "breeze_cursors")
    size_text = (os.environ.get("ASRAR_BROWSER_CURSOR_SIZE") or _ini_value(kde, "Mouse", "cursorSize")
                 or os.environ.get("XCURSOR_SIZE")
                 or next((v for v in (_ini_value(p, "Settings", "gtk-cursor-theme-size") for p in gtk) if v), ""))
    try:
        size = int(size_text) if size_text else 24
    except ValueError:
        size = 24
    return theme, max(8, min(size, 256))


def _theme_dirs() -> list[Path]:
    home = Path.home()
    data = os.environ.get("XDG_DATA_DIRS") or "/usr/local/share:/usr/share"
    dirs = [Path(os.environ.get("XDG_DATA_HOME") or home / ".local" / "share") / "icons", home / ".icons"]
    return dirs + [Path(item) / "icons" for item in data.split(":") if item] + [Path("/usr/share/pixmaps")]


def find_cursor(theme: str, names: tuple[str, ...], seen: set | None = None) -> Path | None:
    """The Xcursor file for one of `names` in the theme or a theme it inherits."""
    seen = seen if seen is not None else set()
    if theme in seen:
        return None
    seen.add(theme)
    for base in _theme_dirs():
        folder = base / theme
        for name in names:
            path = folder / "cursors" / name
            if path.is_file():
                return path
    for base in _theme_dirs():
        inherits = _ini_value(base / theme / "index.theme", "Icon Theme", "Inherits")
        for parent in (item.strip() for item in inherits.split(",") if item.strip()):
            found = find_cursor(parent, names, seen)
            if found:
                return found
    return None


def read_xcursor(path: Path, size: int) -> dict | None:
    """The first frame nearest `size` from an Xcursor file, as straight
    (not premultiplied) RGBA: {w, h, x, y (hotspot), rgba (bytes)}."""
    import struct
    try:
        data = path.read_bytes()
        if data[:4] != b"Xcur":
            return None
        header, _version, count = struct.unpack_from("<III", data, 4)
        images = []
        for index in range(count):
            kind, subtype, position = struct.unpack_from("<III", data, header + index * 12)
            if kind == 0xFFFD0002:
                images.append((abs(subtype - size), subtype, position))
        if not images:
            return None
        _, _, position = min(images)  # nearest size; the first frame of an animation
        _chunk, _kind, _subtype, _v, width, height, hot_x, hot_y, _delay = struct.unpack_from("<IIIIIIIII", data, position)
        if not (0 < width <= 512 and 0 < height <= 512):
            return None
        pixels = data[position + 36: position + 36 + width * height * 4]
        rgba = bytearray(len(pixels))
        for i in range(0, len(pixels), 4):
            b, g, r, a = pixels[i], pixels[i + 1], pixels[i + 2], pixels[i + 3]
            if a and a < 255:  # Xcursor pixels are premultiplied; ImageData wants straight alpha
                r, g, b = min(255, r * 255 // a), min(255, g * 255 // a), min(255, b * 255 // a)
            rgba[i:i + 4] = bytes((r, g, b, a))
        return {"w": width, "h": height, "x": hot_x, "y": hot_y, "rgba": bytes(rgba)}
    except (OSError, struct.error):
        return None


def cursor_js() -> str:
    """The init script that draws the agent's pointer with the desktop's cursor theme."""
    import base64
    import json
    theme, size = cursor_theme()
    key = (theme, size)
    if key not in _cursor_js_cache:
        shapes = {}
        for shape, names in CURSOR_NAMES.items():
            path = find_cursor(theme, names)
            image = read_xcursor(path, size) if path else None
            if image:
                shapes[shape] = {"w": image["w"], "h": image["h"], "x": image["x"], "y": image["y"],
                                 "d": base64.b64encode(image["rgba"]).decode("ascii")}
        if "arrow" not in shapes:
            shapes["arrow"] = {"w": 16, "h": 22, "x": 1, "y": 1, "d": ""}  # drawn as a plain arrow
        _cursor_js_cache[key] = _CURSOR_TEMPLATE.replace("__SHAPES__", json.dumps(shapes))
    return _cursor_js_cache[key]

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
