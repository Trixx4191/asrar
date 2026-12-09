import { useLayoutEffect, useMemo, useRef, useState } from "react";
import Icon from "../Icon";
import NavStack from "../ui/NavStack";
import { IconButton, Spinner, Tile } from "../ui/Controls";
import { Menu, MenuItem } from "../ui/Menu";
import { SETTINGS_SECTIONS } from "../settings/sections";

const DAY = 86400000;

function startOfToday() {
  const now = new Date();
  return new Date(now.getFullYear(), now.getMonth(), now.getDate()).getTime();
}

function groupLabel(time, today) {
  if (!Number.isFinite(time)) return "Older";
  if (time >= today) return "Today";
  if (time >= today - DAY) return "Yesterday";
  if (time >= today - 7 * DAY) return "Previous 7 days";
  if (time >= today - 30 * DAY) return "Previous 30 days";
  const date = new Date(time);
  return date.getFullYear() === new Date().getFullYear()
    ? date.toLocaleDateString([], { month: "long" })
    : String(date.getFullYear());
}

function shortTime(time, today) {
  if (!Number.isFinite(time)) return "";
  const date = new Date(time);
  if (time >= today - DAY) return date.toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" });
  if (time >= today - 6 * DAY) return date.toLocaleDateString([], { weekday: "short" });
  return date.toLocaleDateString([], { month: "short", day: "numeric", ...(date.getFullYear() === new Date().getFullYear() ? {} : { year: "2-digit" }) });
}

// Up and Down move between rows; Home and End jump to the ends.
function arrowFocus(event, selector) {
  if (!["ArrowDown", "ArrowUp", "Home", "End"].includes(event.key)) return;
  const items = [...event.currentTarget.querySelectorAll(selector)].filter(item => !item.disabled);
  const index = items.indexOf(document.activeElement);
  if (index < 0) return;
  event.preventDefault();
  const next = event.key === "Home" ? 0 : event.key === "End" ? items.length - 1 : index + (event.key === "ArrowDown" ? 1 : -1);
  items[Math.max(0, Math.min(items.length - 1, next))].focus();
}

function focusFirst(selector) {
  const target = [...document.querySelectorAll(`.sidebar ${selector}`)].find(item => !item.disabled && !item.closest(".nav-ghost"));
  target?.focus();
}

function ChatList({ conversations, activeId, runningIds = new Set(), waitingIds = new Set(), query, onSelect, onDelete }) {
  const listRef = useRef(null);
  const glideRef = useRef(null);
  const placed = useRef(false);
  const [menu, setMenu] = useState(null);

  const groups = useMemo(() => {
    const today = startOfToday();
    const needle = query.trim().toLowerCase();
    const sorted = [...conversations]
      .filter(item => !needle || (item.title || "").toLowerCase().includes(needle))
      .map(item => ({ ...item, time: new Date(item.updated_at || item.created_at).getTime() }))
      .sort((a, b) => (b.time || 0) - (a.time || 0));
    const result = [];
    for (const item of sorted) {
      const label = groupLabel(item.time, today);
      let group = result[result.length - 1];
      if (!group || group.label !== label) result.push(group = { label, items: [] });
      group.items.push({ ...item, short: shortTime(item.time, today) });
    }
    return result;
  }, [conversations, query]);

  useLayoutEffect(() => {
    const glide = glideRef.current;
    if (!glide) return;
    const row = activeId == null ? null : listRef.current?.querySelector(`[data-chat="${CSS.escape(String(activeId))}"]`);
    if (!row) { glide.style.opacity = 0; return; }
    const first = !placed.current || glide.style.opacity === "0";
    if (first) glide.style.transition = "none";
    glide.style.transform = `translateY(${row.offsetTop}px)`;
    glide.style.height = `${row.offsetHeight}px`;
    glide.style.opacity = 1;
    if (first) { void glide.offsetHeight; glide.style.transition = ""; placed.current = true; }
  }, [activeId, groups]);

  const empty = !groups.length;
  return (
    <div className="chat-list" ref={listRef} role="list" onKeyDown={event => arrowFocus(event, ".chat-open")}>
      <div className="sel-glide" ref={glideRef} aria-hidden="true" />
      {empty && <div className="sb-empty">{query ? "No matching chats" : "No chats yet. Start one from the message box."}</div>}
      {groups.map(group => (
        <div key={group.label} role="presentation">
          <div className="sb-section" role="presentation">{group.label}</div>
          {group.items.map(item => {
            const active = item.id === activeId;
            const running = runningIds.has(item.id);
            const state = waitingIds.has(item.id) ? "waiting" : running ? "running" : null;
            return (
              <div key={item.id} className={`chat-row${active ? " selected" : ""}`} data-chat={item.id} role="listitem"
                onContextMenu={event => { event.preventDefault(); if (!running) setMenu({ id: item.id, anchor: { x: event.clientX, y: event.clientY } }); }}>
                <button type="button" className="chat-open" aria-current={active ? "page" : undefined}
                  title={item.title} onClick={() => { if (!active) onSelect(item.id); }}>
                  <span className="title">{item.title || "Untitled chat"}</span>
                  <span className="meta">
                    {state === "running" ? <Spinner label="Running" /> : state === "waiting"
                      ? <Icon name="hand_raised_fill" label="Waiting for your approval" />
                      : item.short}
                  </span>
                </button>
                <button type="button" className="row-more" aria-label={`More for ${item.title || "chat"}`} disabled={running}
                  onClick={event => {
                    const rect = event.currentTarget.getBoundingClientRect();
                    setMenu({ id: item.id, anchor: { x: rect.right, y: rect.bottom } });
                  }}>
                  <Icon name="ellipsis" />
                </button>
              </div>
            );
          })}
        </div>
      ))}
      <Menu anchor={menu?.anchor} open={!!menu} onClose={() => setMenu(null)} label="Chat actions">
        <MenuItem icon="trash" destructive onSelect={() => onDelete(menu.id)}>Delete chat…</MenuItem>
      </Menu>
    </div>
  );
}

function ChatsPage({ agentName, onNew, searchRef, ...listProps }) {
  const [query, setQuery] = useState("");
  return <>
    <div className="sb-top">
      <div className="brand"><span className="ar" lang="ar">أسرار</span><span className="name">{agentName}</span></div>
      <span className="spacer" />
      <IconButton icon="square_pencil" label="New chat" title="New chat (Ctrl Shift O)" onClick={onNew} />
    </div>
    <label className="search">
      <Icon name="search" />
      <input ref={searchRef} value={query} onChange={event => setQuery(event.target.value)} placeholder="Search" aria-label="Search chats"
        onKeyDown={event => {
          if (event.key === "Escape" && query) { event.stopPropagation(); setQuery(""); }
          else if (event.key === "ArrowDown") { event.preventDefault(); focusFirst(".chat-open"); }
        }} />
      {query && <button type="button" className="search-clear" aria-label="Clear search" onClick={() => setQuery("")}><Icon name="xmark_circle_fill" /></button>}
    </label>
    <div className="sb-scroll">
      <ChatList query={query} {...listProps} />
    </div>
  </>;
}

function SettingsNav({ section, onSection, onBack, searchRef }) {
  const [query, setQuery] = useState("");
  const needle = query.trim().toLowerCase();
  const groups = SETTINGS_SECTIONS
    .map(group => group.filter(item => !needle || `${item.label} ${item.keywords}`.toLowerCase().includes(needle)))
    .filter(group => group.length);
  return <>
    <div className="sb-top">
      <button type="button" className="back-btn" onClick={onBack}><Icon name="chevron_left" />Chats</button>
    </div>
    <div className="sb-title">Settings</div>
    <label className="search">
      <Icon name="search" />
      <input ref={searchRef} value={query} onChange={event => setQuery(event.target.value)} placeholder="Search" aria-label="Search settings"
        onKeyDown={event => {
          if (event.key === "Escape" && query) { event.stopPropagation(); setQuery(""); }
          else if (event.key === "ArrowDown") { event.preventDefault(); focusFirst(".settings-nav .cell"); }
          else if (event.key === "Enter" && groups.length) { event.preventDefault(); onSection(groups[0][0].id); }
        }} />
    </label>
    <nav className="sb-scroll settings-nav" aria-label="Settings" onKeyDown={event => arrowFocus(event, ".cell")}>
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
  </>;
}

export default function Sidebar({ mode, settingsSection, onSettingsSection, onOpenSettings, onCloseSettings, status, onStatus, searchRef, ...chatProps }) {
  const inSettings = mode === "settings";
  return (
    <aside className="sidebar" aria-label="Sidebar">
      <NavStack pageKey={inSettings ? "settings" : "chats"} direction={inSettings ? "forward" : "back"} className="sb-stack">
        {inSettings
          ? <SettingsNav section={settingsSection} onSection={onSettingsSection} onBack={onCloseSettings} searchRef={searchRef} />
          : <ChatsPage searchRef={searchRef} {...chatProps} />}
      </NavStack>
      <footer className="sb-foot">
        <button type="button" className="status" onClick={onStatus} title={status.title}>
          <span className="dot" data-state={status.state} />
          <span className="status-text">{status.label}<small>{status.detail}</small></span>
        </button>
        <span className="spacer" />
        <IconButton icon="gear_alt" label={inSettings ? "Close settings" : "Settings"} title="Settings (Ctrl ,)" active={inSettings}
          onClick={inSettings ? onCloseSettings : () => onOpenSettings()} />
      </footer>
    </aside>
  );
}
