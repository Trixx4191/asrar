import { createContext, useCallback, useContext, useEffect, useLayoutEffect, useRef, useState } from "react";
import { createPortal } from "react-dom";
import Icon from "../Icon";
import { animate } from "../../motion";

// One capsule at the top of the window for short confirmations.
// toast("Saved") or toast({ text, tone: "error", action: { label, onClick } })
const ToastContext = createContext(() => {});

const TONES = {
  success: { icon: "checkmark_circle_fill", color: "var(--green)" },
  info: { icon: "info_circle_fill", color: "var(--blue)" },
  warning: { icon: "exclamationmark_triangle_fill", color: "var(--orange)" },
  error: { icon: "exclamationmark_circle_fill", color: "var(--red)" },
};

export function ToastProvider({ children }) {
  const [toast, setToast] = useState(null);
  const [visible, setVisible] = useState(false);
  const [hovered, setHovered] = useState(false);
  const ref = useRef(null);
  const shown = useRef(false);
  const visibleRef = useRef(false);
  visibleRef.current = visible;

  const show = useCallback(options => {
    const item = typeof options === "string" ? { text: options } : options;
    setToast({ tone: "success", ...item, key: `${Date.now()}-${Math.random()}` });
    setVisible(true);
  }, []);
  const hide = useCallback(() => setVisible(false), []);

  useEffect(() => {
    if (!visible || !toast || hovered) return;
    const wait = toast.duration ?? (toast.action ? 7000 : toast.tone === "error" ? 6500 : 3800);
    const timer = setTimeout(hide, wait);
    return () => clearTimeout(timer);
  }, [toast, visible, hovered, hide]);

  useLayoutEffect(() => {
    const element = ref.current;
    if (!element) return;
    for (const running of element.getAnimations()) running.cancel();
    if (visible) {
      if (!shown.current) animate(element, [{ opacity: 0, transform: "translateY(-16px) scale(.96)" }, { opacity: 1, transform: "none" }], "bouncy");
      else animate(element, [{ transform: "scale(.97)" }, { transform: "none" }], "bouncy");
      shown.current = true;
    } else if (shown.current) {
      const exit = element.animate([{ opacity: 1 }, { opacity: 0, transform: "translateY(-10px)" }], { duration: 180, easing: "ease-in", fill: "forwards" });
      exit.onfinish = () => {
        if (visibleRef.current) return;
        shown.current = false;
        setToast(null);
      };
    }
  }, [toast, visible]);

  const tone = TONES[toast?.tone] || TONES.success;
  return (
    <ToastContext.Provider value={show}>
      {children}
      {toast && createPortal(
        <div ref={ref} className="toast" role={toast.tone === "error" ? "alert" : "status"} aria-live={toast.tone === "error" ? "assertive" : "polite"}
          data-open={visible} onMouseEnter={() => setHovered(true)} onMouseLeave={() => setHovered(false)}>
          <Icon name={toast.icon || tone.icon} style={{ color: tone.color }} />
          <span className="toast-text">{toast.text}</span>
          {toast.action && <button type="button" className="link-btn" onClick={() => { hide(); toast.action.onClick(); }}>{toast.action.label}</button>}
        </div>,
        document.body,
      )}
    </ToastContext.Provider>
  );
}

export function useToast() {
  return useContext(ToastContext);
}
