import { useCallback, useLayoutEffect, useState } from "react";
import Toolbar, { useScrollState } from "../shell/Toolbar";
import NavStack from "../ui/NavStack";
import { Tile } from "../ui/Controls";
import { BrandTile } from "../ui/Brand";
import { useToast } from "../ui/Toast";

// One Settings page: a toolbar whose title fades in once the large title
// scrolls under it, over a centred inset-grouped form.
export function SettingsPage({ title, back, actions, className = "", children }) {
  const [scroll, onScroll] = useScrollState(44);
  function onKeyDown(event) {
    if (!back) return;
    const mod = event.metaKey || event.ctrlKey;
    if ((event.altKey && event.key === "ArrowLeft") || (mod && event.key === "[")) {
      event.preventDefault();
      back.onClick();
    }
  }
  return (
    <div className={`page settings-page ${className}`.trim()} onKeyDown={onKeyDown}>
      <Toolbar title={title} back={back} large scroll={scroll}>{actions}</Toolbar>
      <div className="scroll" onScroll={onScroll}>
        <div className="form">
          <h1 className="large-title">{title}</h1>
          {children}
        </div>
      </div>
    </div>
  );
}

// The big centred header on detail pages.
export function DetailHead({ icon, color, monogram, brand, title, sub, children }) {
  return (
    <div className="detail-head">
      {brand ? <BrandTile brand={brand} className="big" /> : <Tile icon={icon} color={color} className="big">{monogram}</Tile>}
      <h2>{title}</h2>
      {sub && <p>{sub}</p>}
      {children}
    </div>
  );
}

function focusLive(selector) {
  const target = [...document.querySelectorAll(`.settings-layer ${selector}`)].find(element => !element.closest(".nav-ghost"));
  target?.focus({ preventScroll: true });
}

// Push and pop inside a Settings section, with the iOS slide. Pages are
// plain objects; `key` must identify each one. A pushed page takes focus on
// its back button; popping returns focus to the row that opened it.
export function useSubPages(initial = null) {
  const [nav, setNav] = useState(() => ({ stack: initial ? [initial] : [], direction: "fade", from: [], restore: null }));
  const push = useCallback((page, fromKey = null) => setNav(old => ({
    stack: [...old.stack, page], direction: "forward", from: [...old.from, fromKey], restore: null,
  })), []);
  const pop = useCallback(() => setNav(old => (old.stack.length ? {
    stack: old.stack.slice(0, -1), direction: "back", from: old.from.slice(0, -1), restore: old.from[old.from.length - 1],
  } : old)), []);
  // Swap the current page without animating back, e.g. "Add model" → the new model.
  const replace = useCallback(page => setNav(old => ({
    stack: [...old.stack.slice(0, -1), page], direction: "forward", from: old.from, restore: null,
  })), []);
  useLayoutEffect(() => {
    if (nav.direction === "forward") focusLive(".toolbar .back-btn");
    else if (nav.direction === "back" && nav.restore) focusLive(`[data-nav-key="${CSS.escape(nav.restore)}"]`);
  }, [nav]);
  const current = nav.stack[nav.stack.length - 1] || null;
  return { current, direction: nav.direction, push, pop, replace, pageKey: current ? current.key : "root" };
}

// A section with a root page and pushed sub-pages.
export function SubStack({ nav, children }) {
  return <NavStack pageKey={nav.pageKey} direction={nav.direction} className="sub-stack">{children}</NavStack>;
}

// Saves preference changes and reports failures as a toast.
export function useSave(savePreferences) {
  const toast = useToast();
  return useCallback(async changes => {
    try { await savePreferences(changes); return true; }
    catch (e) { toast({ text: e.message, tone: "error" }); return false; }
  }, [savePreferences, toast]);
}

export const sleep = ms => new Promise(resolve => setTimeout(resolve, ms));
