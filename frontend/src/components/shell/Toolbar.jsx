import { createContext, useCallback, useContext, useState } from "react";
import Icon from "../Icon";
import { IconButton } from "../ui/Controls";

// overlayClose is set inside the Settings overlay: toolbars there show a close
// button instead of the sidebar toggle and the window controls.
export const ShellContext = createContext({ sidebarHidden: false, toggleSidebar() {}, isElectron: false, overlayClose: null });
export const useShell = () => useContext(ShellContext);

export function WindowControls() {
  if (!window.asrar) return null;
  return (
    <div className="win-controls" role="group" aria-label="Window">
      <button type="button" aria-label="Minimize" title="Minimize" onClick={() => window.asrar.minimize()}><Icon name="minus" weight="bold" /></button>
      <button type="button" aria-label="Maximize" title="Maximize" onClick={() => window.asrar.maximize()}><Icon name="square" weight="bold" /></button>
      <button type="button" className="close" aria-label="Close" title="Close" onClick={() => window.asrar.close()}><Icon name="xmark" weight="bold" /></button>
    </div>
  );
}

// The unified toolbar at the top of the detail area. It doubles as the
// window's drag region in the desktop app; its buttons stay clickable.
export default function Toolbar({ title, subtitle, back, large = false, scroll, children }) {
  const { sidebarHidden, toggleSidebar, overlayClose } = useShell();
  const scrolled = scroll?.scrolled;
  const showTitle = !large || scroll?.past;
  return (
    <header className={`toolbar${scrolled ? " scrolled" : ""}`} data-title={showTitle ? "shown" : "hidden"}>
      {!overlayClose && <IconButton icon="sidebar_left" label={sidebarHidden ? "Show sidebar" : "Hide sidebar"} title={`${sidebarHidden ? "Show" : "Hide"} sidebar (Ctrl Shift S)`}
        onClick={toggleSidebar} />}
      {back && <button type="button" className="back-btn" onClick={back.onClick}>
        <Icon name="chevron_left" /><span>{back.label}</span>
      </button>}
      <div className="tb-title" aria-hidden={showTitle ? undefined : "true"}>
        <div className="t1">{title}</div>
        {subtitle && <div className="t2">{subtitle}</div>}
      </div>
      <span className="spacer" />
      {children && <div className="tb-items">{children}</div>}
      {overlayClose
        ? <IconButton icon="xmark" label="Close settings" title="Close (Esc)" className="overlay-close" onClick={overlayClose} />
        : <WindowControls />}
    </header>
  );
}

// Tracks a scroll container: `scrolled` once content moves under the
// toolbar, `past` once the large title has scrolled away.
export function useScrollState(titleOffset = 44) {
  const [state, setState] = useState({ scrolled: false, past: false });
  const onScroll = useCallback(event => {
    const top = event.currentTarget.scrollTop;
    const next = { scrolled: top > 2, past: top > titleOffset };
    setState(old => (old.scrolled === next.scrolled && old.past === next.past ? old : next));
  }, [titleOffset]);
  return [state, onScroll];
}
