import { forwardRef, useMemo, useState } from "react";
import Icon from "../Icon";
import { Tile } from "../ui/Controls";
import { ShellContext, useShell } from "../shell/Toolbar";
import SettingsView from "./SettingsView";
import { SETTINGS_SECTIONS } from "./sections";

// Up and Down move between the sections; Home and End jump to the ends.
function arrowFocus(event) {
  if (!["ArrowDown", "ArrowUp", "Home", "End"].includes(event.key)) return;
  const items = [...event.currentTarget.querySelectorAll(".cell")];
  const index = items.indexOf(document.activeElement);
  if (index < 0) return;
  event.preventDefault();
  const next = event.key === "Home" ? 0 : event.key === "End" ? items.length - 1 : index + (event.key === "ArrowDown" ? 1 : -1);
  items[Math.max(0, Math.min(items.length - 1, next))].focus();
}

function SettingsNav({ section, onSection, searchRef }) {
  const [query, setQuery] = useState("");
  const needle = query.trim().toLowerCase();
  const groups = SETTINGS_SECTIONS
    .map(group => group.filter(item => !needle || `${item.label} ${item.keywords}`.toLowerCase().includes(needle)))
    .filter(group => group.length);
  return (
    <div className="settings-side">
      <div className="sb-title" id="settings-title">Settings</div>
      <label className="search">
        <Icon name="search" />
        <input ref={searchRef} value={query} onChange={event => setQuery(event.target.value)} placeholder="Search" aria-label="Search settings"
          onKeyDown={event => {
            if (event.key === "Escape" && query) { event.preventDefault(); event.stopPropagation(); setQuery(""); }
            else if (event.key === "ArrowDown") { event.preventDefault(); event.currentTarget.closest(".settings-side").querySelector(".cell")?.focus(); }
            else if (event.key === "Enter" && groups.length) { event.preventDefault(); onSection(groups[0][0].id); }
          }} />
        {query && <button type="button" className="search-clear" aria-label="Clear search" onClick={() => setQuery("")}><Icon name="xmark_circle" /></button>}
      </label>
      <nav className="sb-scroll settings-nav" aria-label="Settings sections" onKeyDown={arrowFocus}>
        {!groups.length && <div className="sb-empty">No matching settings</div>}
        {groups.map((group, index) => (
          <div key={index} className="sb-group">
            {group.map(item => (
              <button key={item.id} type="button" className={`cell has-tile${section === item.id ? " selected" : ""}`}
                aria-current={section === item.id ? "page" : undefined} onClick={() => onSection(item.id)}>
                <Tile icon={item.icon} color={item.color} />
                <span className="txt">{item.label}</span>
              </button>
            ))}
          </div>
        ))}
      </nav>
    </div>
  );
}

// Settings as a window over the app: the sections on the left, the chosen
// page on the right. The scrim, the close button and Esc all close it; Esc
// first closes any menu or sheet open inside it.
const SettingsOverlay = forwardRef(function SettingsOverlay({ open, section, sub, token, onNavigate, onClose, searchRef, ...pageProps }, ref) {
  const shell = useShell();
  // Pages inside draw a close button where the sidebar toggle and window controls go.
  const overlayShell = useMemo(() => ({ ...shell, overlayClose: onClose }), [shell, onClose]);
  return (
    <div className="settings-overlay" ref={ref} inert={open ? undefined : ""}
      onKeyDown={event => { if (event.key === "Escape" && !event.defaultPrevented) { event.preventDefault(); onClose(); } }}>
      <div className="settings-scrim" onClick={onClose} aria-hidden="true" />
      <div className="settings-panel" role="dialog" aria-modal="true" aria-labelledby="settings-title" tabIndex={-1}>
        <SettingsNav section={section} onSection={id => onNavigate(id)} searchRef={searchRef} />
        <div className="settings-layer">
          <ShellContext.Provider value={overlayShell}>
            <SettingsView section={section} sub={sub} token={token} onNavigate={onNavigate} {...pageProps} />
          </ShellContext.Provider>
        </div>
      </div>
    </div>
  );
});

export default SettingsOverlay;
