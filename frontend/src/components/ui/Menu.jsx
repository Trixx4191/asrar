import { createContext, useCallback, useContext, useEffect, useLayoutEffect, useRef, useState } from "react";
import { createPortal } from "react-dom";
import Icon from "../Icon";
import { animate } from "../../motion";

// Pull-down menus: frosted, spring in from their button, keyboard driven,
// with checkmarks for choices and nested pages for submenus. They replace
// every native <select> in the app.

const MenuContext = createContext(null);

function anchorRect(anchor) {
  if (!anchor) return null;
  if ("current" in anchor) return anchor.current?.getBoundingClientRect() || null;
  if (typeof anchor.x === "number") return { left: anchor.x, right: anchor.x, top: anchor.y, bottom: anchor.y, width: 0, height: 0 };
  return null;
}

function place(menu, rect, align) {
  menu.style.maxHeight = "";
  const margin = 8;
  const width = menu.offsetWidth;
  const height = menu.offsetHeight;
  let left = align === "start" ? rect.left : rect.right - width;
  left = Math.max(margin, Math.min(left, innerWidth - width - margin));
  const below = innerHeight - rect.bottom - 6 - margin;
  const above = rect.top - 6 - margin;
  let top = rect.bottom + 6;
  let originY = "top";
  if (height > below && above > below) {
    const fitted = Math.min(height, above);
    top = rect.top - 6 - fitted;
    if (height > above) menu.style.maxHeight = `${above}px`;
    originY = "bottom";
  } else if (height > below) {
    menu.style.maxHeight = `${Math.max(120, below)}px`;
  }
  menu.style.left = `${Math.round(left)}px`;
  menu.style.top = `${Math.round(top)}px`;
  const originX = Math.max(0, Math.min(width, rect.left + rect.width / 2 - left));
  menu.style.transformOrigin = `${originX}px ${originY}`;
}

const ITEMS = '[role^="menuitem"]:not(:disabled)';

export function Menu({ anchor, open, onClose, align = "end", label, className = "", children }) {
  const [mounted, setMounted] = useState(open);
  const [pages, setPages] = useState([]);
  const ref = useRef(null);
  const openRef = useRef(open);
  openRef.current = open;

  useEffect(() => {
    if (open) { setMounted(true); setPages([]); }
  }, [open]);

  useLayoutEffect(() => {
    const menu = ref.current;
    if (!mounted || !menu) return;
    for (const running of menu.getAnimations()) running.cancel();
    if (open) {
      const rect = anchorRect(anchor);
      if (rect) place(menu, rect, align);
      animate(menu, [{ opacity: 0, transform: "scale(.9) translateY(-6px)" }, { opacity: 1, transform: "none" }], "bouncy");
      const first = menu.querySelector(`${ITEMS}[aria-checked="true"]`) || menu.querySelector(ITEMS);
      first?.focus({ preventScroll: true });
    } else {
      const exit = menu.animate([{ opacity: 1 }, { opacity: 0, transform: "scale(.97)" }], { duration: 120, easing: "ease-in", fill: "forwards" });
      exit.onfinish = () => { if (!openRef.current) setMounted(false); };
    }
  }, [open, mounted]); // eslint-disable-line react-hooks/exhaustive-deps

  useLayoutEffect(() => {
    const menu = ref.current;
    if (!open || !mounted || !menu) return;
    const rect = anchorRect(anchor);
    if (rect) place(menu, rect, align);
    (menu.querySelector(`${ITEMS}[aria-checked="true"]`) || menu.querySelector(ITEMS))?.focus({ preventScroll: true });
  }, [pages]); // eslint-disable-line react-hooks/exhaustive-deps

  useEffect(() => {
    if (!open) return;
    function outside(event) {
      if (ref.current?.contains(event.target)) return;
      if (anchor && "current" in anchor && anchor.current?.contains(event.target)) return;
      onClose();
    }
    const dismiss = () => onClose();
    document.addEventListener("pointerdown", outside, true);
    window.addEventListener("resize", dismiss);
    window.addEventListener("blur", dismiss);
    return () => {
      document.removeEventListener("pointerdown", outside, true);
      window.removeEventListener("resize", dismiss);
      window.removeEventListener("blur", dismiss);
    };
  }, [open, onClose, anchor]);

  const close = useCallback(({ restoreFocus = true } = {}) => {
    onClose();
    if (restoreFocus && anchor && "current" in anchor) anchor.current?.focus({ preventScroll: true });
  }, [onClose, anchor]);
  const push = useCallback(page => setPages(stack => [...stack, page]), []);
  const pop = useCallback(() => setPages(stack => stack.slice(0, -1)), []);

  function onKeyDown(event) {
    const items = [...ref.current.querySelectorAll(ITEMS)];
    const index = items.indexOf(document.activeElement);
    const move = target => { event.preventDefault(); items[target]?.focus(); };
    switch (event.key) {
      case "ArrowDown": move((index + 1) % items.length); break;
      case "ArrowUp": move((index - 1 + items.length) % items.length); break;
      case "Home": move(0); break;
      case "End": move(items.length - 1); break;
      case "ArrowLeft": if (pages.length) { event.preventDefault(); pop(); } break;
      case "Escape":
        event.preventDefault();
        event.stopPropagation();
        if (pages.length) pop(); else close();
        break;
      case "Tab": event.preventDefault(); close(); break;
      default:
        if (event.key.length === 1 && /\S/.test(event.key) && !event.ctrlKey && !event.metaKey && !event.altKey) {
          const key = event.key.toLowerCase();
          const ordered = [...items.slice(index + 1), ...items.slice(0, index + 1)];
          const match = ordered.find(item => item.textContent.trim().toLowerCase().startsWith(key));
          if (match) { event.preventDefault(); match.focus(); }
        }
    }
  }

  if (!mounted) return null;
  const page = pages[pages.length - 1];
  return createPortal(
    <MenuContext.Provider value={{ close, push, pop }}>
      <div ref={ref} className={`menu ${className}`.trim()} role="menu" aria-label={page?.title || label} onKeyDown={onKeyDown}
        onContextMenu={event => event.preventDefault()}>
        {page ? <>
          <button type="button" role="menuitem" className="mi mi-back" onClick={pop}><Icon name="chevron_left" /><span className="txt">{page.title}</span></button>
          <hr />
          {page.render()}
        </> : children}
      </div>
    </MenuContext.Provider>,
    document.body,
  );
}

export function MenuItem({ icon, sub, checked, onSelect, destructive = false, disabled = false, submenu, shortcut, value, children }) {
  const menu = useContext(MenuContext);
  const radio = checked !== undefined;
  return (
    <button type="button" role={radio ? "menuitemradio" : "menuitem"} aria-checked={radio ? !!checked : undefined}
      aria-haspopup={submenu ? "menu" : undefined} className={`mi${destructive ? " destructive" : ""}`} disabled={disabled}
      onClick={() => {
        if (submenu) { menu?.push({ title: typeof children === "string" ? children : submenu.title, render: submenu.render || submenu }); return; }
        menu?.close();
        onSelect?.();
      }}>
      {icon && (typeof icon === "string" ? <Icon name={icon} className="mi-icon" /> : icon)}
      <span className="txt">{children}{sub && <small>{sub}</small>}</span>
      {value && <span className="mi-value">{value}</span>}
      {shortcut && <kbd>{shortcut}</kbd>}
      {submenu && <Icon name="chevron_right" className="mi-chev" />}
      {radio && <Icon name="checkmark" className="check" />}
    </button>
  );
}

export function MenuSection({ title, children }) {
  return <div role="group" aria-label={title}>{title && <h6>{title}</h6>}{children}</div>;
}

export function MenuSeparator() {
  return <hr />;
}

// A button that opens a menu. `menu` is rendered only while the menu is shown.
export function MenuButton({ className = "", label, title, disabled = false, menu, align = "end", menuLabel, children, ...props }) {
  const [open, setOpen] = useState(false);
  const ref = useRef(null);
  const close = useCallback(() => setOpen(false), []);
  return <>
    <button ref={ref} type="button" className={className} aria-haspopup="menu" aria-expanded={open} aria-label={label}
      title={title ?? label} disabled={disabled} onClick={() => setOpen(value => !value)}
      onKeyDown={event => {
        if ((event.key === "ArrowDown" || event.key === "ArrowUp") && !open) { event.preventDefault(); setOpen(true); }
      }} {...props}>
      {children}
    </button>
    <Menu anchor={ref} open={open} onClose={close} align={align} label={menuLabel || label || title}>
      {typeof menu === "function" ? menu() : menu}
    </Menu>
  </>;
}

// A drop-in for <select>: shows the current choice and opens a checked menu.
export function MenuSelect({ value, onChange, options, label, placeholder = "Choose", disabled = false, className = "", align = "end", title }) {
  const current = options.find(option => option.value === value);
  return (
    <MenuButton className={`select-btn ${className}`.trim()} label={`${label}: ${current?.label ?? placeholder}`} title={title ?? label}
      disabled={disabled} align={align} menuLabel={label}
      menu={() => <>
        {title && <h6>{title}</h6>}
        {options.map(option => (
          <MenuItem key={String(option.value)} checked={option.value === value} sub={option.sub} icon={option.icon}
            disabled={option.disabled} onSelect={() => { if (option.value !== value) onChange(option.value); }}>
            {option.label}
          </MenuItem>
        ))}
      </>}>
      <span className="select-value">{current?.label ?? placeholder}</span>
      <Icon name="chevron_up_chevron_down" className="select-chev" />
    </MenuButton>
  );
}

// Context menus open at the pointer.
export function useContextMenu() {
  const [point, setPoint] = useState(null);
  const open = useCallback(event => { event.preventDefault(); setPoint({ x: event.clientX, y: event.clientY }); }, []);
  const close = useCallback(() => setPoint(null), []);
  return { point, open, close, isOpen: !!point };
}
