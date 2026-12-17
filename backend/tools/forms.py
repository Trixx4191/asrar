"""Reading and filling web forms accurately, for the agent's browser.

Real application portals (the Common App, job sites, government forms) are
hard to fill from an accessibility snapshot alone: question text often sits
in a separate element from the input, radio groups share generic names,
dropdowns are type-to-search comboboxes, and answers only count once the
site saves them. This module gives the agent:

  read_form(page)          every field with its question, type, options,
                           current value, limits and validation errors
  fill_form(page, items)   fill many fields by id, each the right way for
                           its type, then read them back and report
  field_options(page, id)  open a combobox and list its choices
  decline_cookies(page)    answer a cookie banner with the most private
                           choice (reject / necessary only), so it stops
                           covering the page

Fields are tagged in the page with data-asrar-field="qN" while reading, so
fill_form targets exactly the field the agent saw.
"""

from __future__ import annotations

import re

FIELD_ATTR = "data-asrar-field"

# Collect visible fields and work out the question each one belongs to.
_READ_JS = r"""
() => {
  const ATTR = "data-asrar-field";
  const clean = s => (s || "").replace(/\s+/g, " ").trim();
  const visible = el => {
    if (!el || !el.isConnected) return false;
    const st = getComputedStyle(el);
    if (st.visibility === "hidden" || st.display === "none") return false;
    const r = el.getBoundingClientRect();
    return r.width > 0 && r.height > 0;
  };
  // Radios and checkboxes are often visually hidden behind a styled wrapper.
  const shown = el => visible(el) || visible(el.closest("label")) || visible(el.parentElement);
  const isControl = el => el.matches("input, textarea, select, button, [role=option], [role=radio], [role=checkbox]");
  const byIds = ids => clean((ids || "").split(/\s+/).map(id => document.getElementById(id)?.innerText || "").join(" "));
  const ownLabel = el => {
    if (el.labels && el.labels.length) return clean([...el.labels].map(l => l.innerText).join(" "));
    const ll = el.getAttribute("aria-labelledby");
    if (ll) return byIds(ll);
    return clean(el.getAttribute("aria-label") || el.getAttribute("placeholder") || el.getAttribute("title") || "");
  };
  // Text that comes before el inside its nearest container that has some:
  // that is where portals put the question when the input has no label.
  const CONTROL = "input:not([type=hidden]), textarea, select, [role=combobox], [contenteditable=true]";
  // Text between the previous field and el: that is where portals put the
  // question when the input has no label. Climb until some is found.
  const precedingText = (el, skip) => {
    const mine = n => n === el || el.contains(n) || (skip && skip.some(s => s === n || s.contains(n)));
    let node = el;
    for (let depth = 0; depth < 7 && node.parentElement; depth++) {
      node = node.parentElement;
      const walker = document.createTreeWalker(node, NodeFilter.SHOW_TEXT | NodeFilter.SHOW_ELEMENT);
      let parts = [];
      while (walker.nextNode()) {
        const t = walker.currentNode;
        if (t === el || !(el.compareDocumentPosition(t) & Node.DOCUMENT_POSITION_PRECEDING) || t.contains?.(el)) {
          if (t === el || t.contains?.(el)) { if (t === el) break; else continue; }
          break;
        }
        if (t.nodeType === 1) {
          if (t.matches(CONTROL) && !mine(t)) parts = [];   // a previous field: its question is not ours
          continue;
        }
        const parent = t.parentElement;
        if (!parent || !visible(parent) || parent.closest("script,style,[aria-hidden=true],select,option,[role=option],[role=listbox]")) continue;
        if (mine(parent)) continue;
        const text = clean(t.textContent);
        if (text) parts.push(text);
      }
      const text = clean(parts.join(" "));
      if (text.replace(/[^a-z0-9]/gi, "").length >= 6) {
        return text.length > 400 ? "…" + text.slice(-400) : text;
      }
    }
    return "";
  };
  const container = el => el.closest("fieldset, [role=group], [role=radiogroup], mat-radio-group, .form-group, .question, [class*=question], [class*=field], li") || el.parentElement;
  // A "12/200 words" counter that belongs to this field alone.
  const counterText = el => {
    for (let n = el.parentElement, d = 0; n && d < 3; n = n.parentElement, d++) {
      const others = [...n.querySelectorAll(CONTROL)].filter(c => c !== el && c.type !== "radio");
      if (others.length) return "";
      const m = (n.innerText || "").match(/\b\d+\s*\/\s*\d+\s*(words?|characters?|chars?)\b/i);
      if (m) return m[0];
    }
    return "";
  };
  const errorText = el => {
    const parts = [];
    const desc = el.getAttribute("aria-describedby");
    if (desc && el.getAttribute("aria-invalid") === "true") parts.push(byIds(desc));
    const box = container(el);
    for (let n = box, d = 0; n && d < 2; n = n.parentElement, d++) {
      n.querySelectorAll("[role=alert], .error, .invalid-feedback, mat-error, [class*=error-message], [class*=errorMessage]")
        .forEach(e => { if (visible(e)) parts.push(clean(e.innerText)); });
      if (parts.length) break;
    }
    return clean([...new Set(parts)].join(" ")).slice(0, 200);
  };
  const stripCounters = t => clean((t || "").replace(/\b\d+\s*\/\s*\d+\s*(words?|characters?|chars?)\b/gi, "").replace(/^[\s—-]+/, ""));
  const required = el => el.required || el.getAttribute("aria-required") === "true";

  document.querySelectorAll(`[${ATTR}]`).forEach(e => e.removeAttribute(ATTR));
  const fields = [];
  let n = 0;
  const tag = el => { const id = "q" + (++n); el.setAttribute(ATTR, id); return id; };
  const groups = new Map();

  const all = document.querySelectorAll(
    "input, textarea, select, [contenteditable=true], [contenteditable=''], [role=combobox], [role=radiogroup], [role=textbox]");
  for (const el of all) {
    if (el.closest(`[${ATTR}]`) && el.matches("input[type=radio], [role=radio]")) continue;
    const type = (el.getAttribute("type") || "").toLowerCase();
    if (el.matches("input") && ["hidden", "submit", "button", "reset", "image", "file"].includes(type)) continue;
    if (el.disabled || el.getAttribute("aria-disabled") === "true") continue;

    if (el.matches("input[type=radio]")) {
      if (!shown(el)) continue;
      const box = el.closest("[role=radiogroup], mat-radio-group, fieldset") ||
                  (el.name ? null : container(el));
      const key = box || ("name:" + el.name + ":" + (el.form ? [...document.forms].indexOf(el.form) : -1));
      if (!groups.has(key)) {
        const radios = box ? [...box.querySelectorAll("input[type=radio]")]
                           : [...document.querySelectorAll(`input[type=radio][name="${CSS.escape(el.name)}"]`)];
        groups.set(key, radios);
        const holder = box || el;
        const opts = radios.map(r => ownLabel(r) || clean(r.value));
        const question = (box && (box.querySelector("legend")?.innerText || byIds(box.getAttribute("aria-labelledby"))
                          || box.getAttribute("aria-label"))) || precedingText(radios[0], radios.map(r => r.closest("label") || r));
        const checked = radios.find(r => r.checked);
        const id = tag(holder);
        radios.forEach((r, i) => r.setAttribute("data-asrar-option", String(i)));
        fields.push({id, kind: "radio", question: stripCounters(question), value: checked ? (ownLabel(checked) || checked.value) : "",
                     options: opts, required: radios.some(required) || required(holder), error: errorText(radios[0])});
      }
      continue;
    }
    if (el.matches("[role=radiogroup]") && !el.querySelector("input[type=radio]")) {
      if (!visible(el)) continue;
      const radios = [...el.querySelectorAll("[role=radio]")];
      const id = tag(el);
      radios.forEach((r, i) => r.setAttribute("data-asrar-option", String(i)));
      const checked = radios.find(r => r.getAttribute("aria-checked") === "true");
      fields.push({id, kind: "radio", question: clean(ownLabel(el) || precedingText(el, radios)),
                   value: checked ? clean(checked.innerText || checked.getAttribute("aria-label")) : "",
                   options: radios.map(r => clean(r.innerText || r.getAttribute("aria-label"))),
                   required: required(el), error: errorText(el)});
      continue;
    }
    if (!shown(el)) continue;

    let kind;
    if (el.matches("select")) kind = el.multiple ? "multiselect" : "select";
    else if (el.matches("textarea")) kind = "textarea";
    else if (el.matches("[contenteditable], [role=textbox]:not(input)")) kind = "richtext";
    else if (type === "checkbox") kind = "checkbox";
    else if (el.getAttribute("role") === "combobox" || el.getAttribute("aria-autocomplete") === "list" ||
             el.getAttribute("aria-haspopup") === "listbox" || el.hasAttribute("matautocomplete") || el.getAttribute("list")) kind = "combobox";
    else kind = type || "text";

    const label = ownLabel(el);
    const before = precedingText(el, el.labels ? [...el.labels] : []);
    // An option-like label ("Yes", "Fall 2027") is not a question: prefer the text before the field.
    const question = kind === "checkbox"
      ? clean((before && label && !before.endsWith(label) && before.length < 200 ? before + " — " : "") + (label || before))
      : (label && label.length > 3 && !/^(type your answer|select|choose|search)/i.test(label) ? label : (before || label));

    const field = {id: tag(el), kind, question: stripCounters(question), required: required(el), error: errorText(el)};
    if (kind === "checkbox") field.value = el.checked ? "checked" : "unchecked";
    else if (kind === "select" || kind === "multiselect") {
      field.options = [...el.options].map(o => clean(o.label || o.text)).filter(Boolean);
      field.value = [...el.selectedOptions].map(o => clean(o.label || o.text)).join(", ");
    } else if (kind === "richtext") field.value = clean(el.innerText);
    else if (kind === "password") field.value = el.value ? "••••••" : "";
    else field.value = el.value || "";
    if (kind === "combobox" && el.getAttribute("list")) {
      field.options = [...(document.getElementById(el.getAttribute("list"))?.options || [])].map(o => clean(o.value || o.label));
    }
    const max = el.maxLength > 0 ? el.maxLength : parseInt(el.getAttribute("maxlength") || "", 10);
    if (max > 0 && max < 100000) field.maxlength = max;
    const counter = counterText(el);
    if (counter) field.counter = counter;
    fields.push(field);
  }
  return fields;
}
"""

# Words that mark the most privacy-preserving answer on a cookie banner.
_COOKIE_JS = r"""
() => {
  const clean = s => (s || "").replace(/\s+/g, " ").trim().toLowerCase();
  const visible = el => { const r = el.getBoundingClientRect(); return r.width > 0 && r.height > 0 && getComputedStyle(el).visibility !== "hidden"; };
  const banner = el => !!el.closest("[id*=cookie i], [class*=cookie i], [id*=consent i], [class*=consent i], [class*=cky], [id*=onetrust i], [class*=gdpr i], [id*=cmp i], [class*=cmp-], [aria-label*=cookie i], [aria-label*=consent i]");
  const want = /^(reject all|reject all cookies|reject|decline all|decline|refuse all|deny all|deny|necessary only|only necessary|necessary cookies only|use necessary cookies only|only essential|essential only|accept only essential|accept necessary|allow necessary only|continue without accepting)$/;
  for (const b of document.querySelectorAll("button, [role=button], a")) {
    const text = clean(b.innerText || b.getAttribute("aria-label"));
    if (visible(b) && want.test(text) && banner(b)) { b.click(); return text; }
  }
  return "";
}
"""


def _norm(text: str) -> str:
    return re.sub(r"\s+", " ", str(text or "")).strip().lower()


def _short(text: str, limit: int) -> str:
    text = str(text or "")
    return text if len(text) <= limit else text[: limit - 1] + "…"


async def read_form(page) -> list[dict]:
    return await page.evaluate(_READ_JS)


def describe(fields: list[dict]) -> str:
    if not fields:
        return "No form fields are visible on this page."
    lines = ["Form fields (fill them with browser_action fill_form using these ids):"]
    for field in fields:
        tags = [field["kind"]]
        if field.get("required"):
            tags.append("required")
        if field.get("maxlength"):
            tags.append(f"max {field['maxlength']} chars")
        if field.get("counter"):
            tags.append(field["counter"])
        line = f"{field['id']} [{', '.join(tags)}] {_short(field.get('question') or '(no question text)', 220)!r}"
        value = field.get("value")
        line += f" = {_short(value, 120)!r}" if value not in (None, "", "unchecked") else (" = (checked)" if value == "checked" else " = (empty)")
        if field.get("options"):
            shown = field["options"][:25]
            line += " options: " + " | ".join(_short(option, 60) for option in shown)
            if len(field["options"]) > 25:
                line += f" | …({len(field['options']) - 25} more)"
        elif field["kind"] == "combobox":
            line += " (choices appear as you type; field_options lists them)"
        if field.get("error"):
            line += f"  ⚠ {field['error']}"
        lines.append(line)
    return "\n".join(lines)


async def decline_cookies(page) -> str:
    try:
        return await page.evaluate(_COOKIE_JS)
    except Exception:
        return ""


def _field(page, field_id: str):
    if not re.fullmatch(r"q\d+", str(field_id or "")):
        raise ValueError(f"{field_id!r} is not a field id from browser form (q1, q2…).")
    return page.locator(f"[{FIELD_ATTR}='{field_id}']").first


async def _visible_options(page):
    options = page.locator("[role=option]:visible, mat-option:visible, .mat-option:visible, li[role=menuitem]:visible")
    count = min(await options.count(), 200)
    return options, [(await options.nth(i).inner_text()).strip() for i in range(count)]


def _pick(choices: list[str], wanted: str) -> int | None:
    """Index of the choice matching wanted: exact, then case/space-insensitive,
    then a unique choice that starts with or contains it."""
    norm = _norm(wanted)
    for i, choice in enumerate(choices):
        if choice == wanted:
            return i
    for i, choice in enumerate(choices):
        if _norm(choice) == norm:
            return i
    for test in (lambda c: _norm(c).startswith(norm), lambda c: norm in _norm(c)):
        hits = [i for i, choice in enumerate(choices) if test(choice)]
        if len(hits) == 1:
            return hits[0]
    return None


async def field_options(page, field_id: str) -> list[str]:
    locator = _field(page, field_id)
    await locator.click()
    await page.wait_for_timeout(400)
    _, choices = await _visible_options(page)
    await page.keyboard.press("Escape")
    return choices


async def _fill_one(page, field: dict, value) -> str:
    """Fill one field; return '' on success or a short problem description."""
    kind, field_id = field["kind"], field["id"]
    locator = _field(page, field_id)
    text = "" if value is None else str(value)

    if kind in {"text", "email", "tel", "url", "number", "search", "password", "date", "time",
                "datetime-local", "month", "week", "textarea"} or kind not in {
                    "radio", "checkbox", "select", "multiselect", "combobox", "richtext"}:
        if field.get("maxlength") and len(text) > field["maxlength"]:
            return f"too long: {len(text)} characters, the field allows {field['maxlength']}. Not filled; shorten it."
        await locator.fill(text)
        return ""
    if kind == "richtext":
        await locator.click()
        await page.keyboard.press("Control+A")
        await page.keyboard.press("Delete")
        await locator.press_sequentially(text) if len(text) < 400 else await page.keyboard.insert_text(text)
        return ""
    if kind == "checkbox":
        want = _norm(text) in {"true", "yes", "checked", "check", "on", "1", "x"}
        await (locator.check(force=True) if want else locator.uncheck(force=True))
        return ""
    if kind in {"select", "multiselect"}:
        wanted = value if isinstance(value, list) else [text]
        options = field.get("options") or []
        labels = []
        for item in wanted:
            index = _pick(options, str(item))
            if index is None:
                return f"no option matches {str(item)!r}. Options: {' | '.join(options[:15])}"
            labels.append(options[index])
        await locator.select_option(label=labels if kind == "multiselect" else labels[0])
        return ""
    if kind == "radio":
        options = field.get("options") or []
        index = _pick(options, text)
        if index is None:
            return f"no option matches {text!r}. Options: {' | '.join(options)}"
        radio = locator.locator(f"[data-asrar-option='{index}']")
        if not await radio.count():  # name-grouped radios: the holder is the first radio itself
            radio = page.locator(f"[{FIELD_ATTR}='{field_id}'][data-asrar-option='{index}']")
        target = radio.first
        try:
            await target.check(force=True, timeout=3000)
        except Exception:
            label = page.locator(f"label:has([data-asrar-option='{index}'])").first
            await (label.click() if await label.count() else target.click(force=True))
        return ""
    if kind == "combobox":
        known = field.get("options") or []
        if known and _pick(known, text) is not None:
            text = known[_pick(known, text)]
        await locator.click()
        await locator.fill("")
        await locator.press_sequentially(text[:60], delay=15)
        await page.wait_for_timeout(500)
        options, choices = await _visible_options(page)
        if choices:
            index = _pick(choices, text)
            if index is None:
                await page.keyboard.press("Escape")
                return f"no choice matches {text!r}. Choices shown: {' | '.join(choices[:15])}"
            await options.nth(index).click()
        else:
            await locator.press("Tab")  # free-text combobox: accept what was typed
        return ""
    return f"cannot fill a {kind} field"


def _matches(field: dict, wanted, now: dict | None) -> bool:
    if now is None:
        return False
    kind = field["kind"]
    if kind == "password":
        return bool(now.get("value"))
    if kind == "checkbox":
        want = _norm(wanted) in {"true", "yes", "checked", "check", "on", "1", "x"}
        return (now.get("value") == "checked") == want
    if kind in {"radio", "select", "combobox"}:
        got = _norm(now.get("value"))
        return got == _norm(wanted) or (bool(got) and (got.startswith(_norm(wanted)) or _norm(wanted) in got))
    if kind == "multiselect":
        return all(_norm(w) in _norm(now.get("value")) for w in (wanted if isinstance(wanted, list) else [wanted]))
    return _norm(now.get("value")) == _norm(wanted)


async def fill_form(page, items: list[dict], reveal=None) -> tuple[list[str], list[dict]]:
    """Fill each {field, value}; read the form back and report per field.
    reveal(value) -> (real_value, shown_value) swaps vault references in."""
    fields = {field["id"]: field for field in await read_form(page)}
    report, problems = [], 0
    for item in items:
        field_id = str(item.get("field") or item.get("id") or "")
        value = item.get("value")
        field = fields.get(field_id)
        if field is None:
            report.append(f"{field_id}: not on the page any more; read the form again.")
            problems += 1
            continue
        shown = value
        if reveal is not None and isinstance(value, str):
            value, shown = reveal(value)
        try:
            problem = await _fill_one(page, field, value)
        except Exception as exc:
            first = str(exc).strip().splitlines()[0] if str(exc).strip() else type(exc).__name__
            if "intercepts pointer events" in first:
                first = "something is covering the field (a banner or dialog); close it first"
            problem = first[:200]
        field["_wanted"], field["_shown"], field["_problem"] = value, shown, problem
        if problem:
            problems += 1
    # Leave the last field so blur-triggered validation and autosave run.
    try:
        await page.keyboard.press("Tab")
    except Exception:
        pass
    await page.wait_for_timeout(600)

    # Re-read in place (ids stay the same unless the page re-rendered).
    after = {}
    try:
        current = await page.evaluate(
            "attr => [...document.querySelectorAll(`[${attr}]`)].map(e => e.getAttribute(attr))", FIELD_ATTR)
        if current:
            fresh = await read_form(page)
            # Map by order and question so re-tagging does not confuse the comparison.
            by_id = {field["id"]: field for field in fresh}
            by_question = {}
            for field in fresh:
                by_question.setdefault((field["kind"], _norm(field.get("question"))), []).append(field)
            for field_id, field in fields.items():
                same_id = by_id.get(field_id)
                if same_id and same_id["kind"] == field["kind"] and _norm(same_id.get("question")) == _norm(field.get("question")):
                    after[field_id] = same_id
                    continue
                same = by_question.get((field["kind"], _norm(field.get("question"))), [])
                if same:
                    after[field_id] = same.pop(0)
    except Exception:
        pass

    for field_id, field in fields.items():
        if "_problem" not in field:
            continue
        name = _short(field.get("question") or field_id, 70)
        if field["_problem"]:
            report.append(f"✗ {field_id} {name!r}: {field['_problem']}")
            continue
        now = after.get(field_id)
        extras = []
        if now and now.get("counter"):
            extras.append(now["counter"])
        if now and now.get("error"):
            extras.append("⚠ " + now["error"])
        if _matches(field, field["_wanted"], now):
            shown = field["_shown"]
            if field["kind"] in {"radio", "select", "combobox", "checkbox", "multiselect"} and now and now.get("value"):
                shown = now["value"]  # the option the page actually holds
            report.append(f"✓ {field_id} {name!r} = {_short(shown, 60)!r}" + (f" ({'; '.join(extras)})" if extras else ""))
        else:
            got = now.get("value") if now else "(could not read back)"
            report.append(f"? {field_id} {name!r}: wanted {_short(field['_shown'], 60)!r}, the page now shows "
                          f"{_short(got, 60)!r}" + (f" ({'; '.join(extras)})" if extras else ""))
            problems += 1
    return report, list(after.values()) or list(fields.values())
