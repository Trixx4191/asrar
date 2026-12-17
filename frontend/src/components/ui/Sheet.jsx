import { createContext, useCallback, useContext, useEffect, useLayoutEffect, useRef, useState } from "react";
import { createPortal } from "react-dom";
import Icon from "../Icon";
import { Button } from "./Controls";
import { animate } from "../../motion";

const FOCUSABLE = 'button:not(:disabled), [href], input:not(:disabled), textarea:not(:disabled), select:not(:disabled), [tabindex]:not([tabindex="-1"])';

// A centred modal sheet over a dimmed scrim. It springs in, eases out, keeps
// focus inside while open and hands focus back when it closes.
// dismissible=false makes a scrim click nudge the sheet instead of closing it.
export function Sheet({ open, onClose, onEscape, onScrim, dismissible = true, role = "dialog", labelledBy, describedBy,
  className = "", initialFocus, busy = false, children }) {
  const [mounted, setMounted] = useState(open);
  const sheetRef = useRef(null);
  const scrimRef = useRef(null);
  const returnFocus = useRef(null);
  const openRef = useRef(open);
  openRef.current = open;

  useEffect(() => { if (open) setMounted(true); }, [open]);

  useLayoutEffect(() => {
    const sheet = sheetRef.current;
    const scrim = scrimRef.current;
    if (!mounted || !sheet || !scrim) return;
    for (const running of [...sheet.getAnimations(), ...scrim.getAnimations()]) running.cancel();
    if (open) {
      if (!sheet.contains(document.activeElement)) returnFocus.current = document.activeElement;
      animate(scrim, [{ opacity: 0 }, { opacity: 1 }], "smooth");
      animate(sheet, [{ opacity: 0, transform: "translateY(28px) scale(.96)" }, { opacity: 1, transform: "none" }], "bouncy");
      const target = initialFocus ? sheet.querySelector(initialFocus) : null;
      (target || sheet).focus({ preventScroll: true });
    } else {
      scrim.animate([{ opacity: 1 }, { opacity: 0 }], { duration: 180, easing: "ease-in", fill: "forwards" });
      const exit = sheet.animate([{ opacity: 1, transform: "none" }, { opacity: 0, transform: "translateY(14px) scale(.98)" }],
        { duration: 180, easing: "ease-in", fill: "forwards" });
      exit.onfinish = () => {
        if (openRef.current) return;
        setMounted(false);
        const back = returnFocus.current;
        const active = document.activeElement;
        if (back?.isConnected && (!active || active === document.body || sheet.contains(active))) back.focus({ preventScroll: true });
      };
    }
  }, [open, mounted]); // eslint-disable-line react-hooks/exhaustive-deps

  function nudge() {
    animate(sheetRef.current, [{ transform: "scale(1)" }, { transform: "scale(1.03)" }, { transform: "scale(1)" }], "bouncy");
  }

  function onKeyDown(event) {
    if (event.key === "Escape") {
      event.preventDefault();
      event.stopPropagation();
      (onEscape || onClose)?.();
      return;
    }
    if (event.key !== "Tab") return;
    const items = [...sheetRef.current.querySelectorAll(FOCUSABLE)].filter(item => item.offsetParent !== null);
    if (!items.length) { event.preventDefault(); return; }
    const first = items[0];
    const last = items[items.length - 1];
    if (event.shiftKey && (document.activeElement === first || document.activeElement === sheetRef.current)) { event.preventDefault(); last.focus(); }
    else if (!event.shiftKey && document.activeElement === last) { event.preventDefault(); first.focus(); }
  }

  if (!mounted) return null;
  return createPortal(
    <div className="sheet-layer" data-open={open}>
      <div ref={scrimRef} className="scrim" onClick={() => {
        if (!open) return;
        if (onScrim) onScrim();
        else if (dismissible) onClose?.();
        else nudge();
      }} />
      <div ref={sheetRef} className={`sheet ${className}`.trim()} role={role} aria-modal="true" aria-labelledby={labelledBy}
        aria-describedby={describedBy} aria-busy={busy || undefined} tabIndex={-1} onKeyDown={onKeyDown}>
        {children}
      </div>
    </div>,
    document.body,
  );
}

// confirm() as a sheet: const ok = await confirm({ title, message, confirmLabel, destructive })
const ConfirmContext = createContext(async () => false);

export function ConfirmProvider({ children }) {
  const [request, setRequest] = useState(null);
  const [open, setOpen] = useState(false);
  const confirm = useCallback(options => new Promise(resolve => {
    setRequest({ ...options, resolve });
    setOpen(true);
  }), []);
  function finish(value) {
    if (!open) return;
    request?.resolve(value);
    setOpen(false);
  }
  return (
    <ConfirmContext.Provider value={confirm}>
      {children}
      <Sheet open={open} onClose={() => finish(false)} role="alertdialog" labelledBy="confirm-title"
        describedBy={request?.message ? "confirm-message" : undefined} className="confirm-sheet" initialFocus="[data-autofocus]">
        {request && <>
          {request.icon && <div className={`big-tile ${request.destructive ? "danger" : /--(red|orange)\b/.test(request.color || "") ? "caution" : "quiet"}`}>
            <Icon name={request.icon} />
          </div>}
          <h2 id="confirm-title">{request.title}</h2>
          {request.message && <p id="confirm-message">{request.message}</p>}
          <div className="actions">
            <Button variant={request.destructive ? "danger" : "tint"} size="lg" data-autofocus={request.destructive ? undefined : ""}
              onClick={() => finish(true)}>{request.confirmLabel || "OK"}</Button>
            <Button variant="gray" size="lg" data-autofocus={request.destructive ? "" : undefined}
              onClick={() => finish(false)}>{request.cancelLabel || "Cancel"}</Button>
          </div>
        </>}
      </Sheet>
    </ConfirmContext.Provider>
  );
}

export function useConfirm() {
  return useContext(ConfirmContext);
}
