import { useLayoutEffect, useMemo, useRef, useState } from "react";
import Icon from "../Icon";
import { Menu, MenuItem } from "../ui/Menu";

const folderName = path => path?.split(/[\\/]/).filter(Boolean).pop() || path || "Chats";

// Folders the user folded away, kept between launches.
const COLLAPSED_KEY = "asrar_sidebar_collapsed";
function loadCollapsed() {
  try { return new Set(JSON.parse(localStorage.getItem(COLLAPSED_KEY)) || []); } catch { return new Set(); }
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
  [...document.querySelectorAll(`.sidebar ${selector}`)].find(item => !item.disabled)?.focus();
}

// Chats grouped under the folder each one works in, the most recently used
// folder first. A chat with no folder of its own works in the default one.
function ChatList({ conversations, activeId, runningIds = new Set(), waitingIds = new Set(), query, defaultFolder, onSelect, onDelete }) {
  const listRef = useRef(null);
  const glideRef = useRef(null);
  const placed = useRef(false);
  const [menu, setMenu] = useState(null);
  const [collapsed, setCollapsed] = useState(loadCollapsed);

  const groups = useMemo(() => {
    const needle = query.trim().toLowerCase();
    const sorted = [...conversations]
      .filter(item => !needle || (item.title || "").toLowerCase().includes(needle))
      .map(item => ({ ...item, time: new Date(item.updated_at || item.created_at).getTime() || 0 }))
      .sort((a, b) => b.time - a.time);
    const byFolder = new Map();
    for (const item of sorted) {
      const folder = item.workspace || defaultFolder || "";
      if (!byFolder.has(folder)) byFolder.set(folder, { folder, label: folderName(folder), items: [] });
      byFolder.get(folder).items.push(item);
    }
    return [...byFolder.values()];
  }, [conversations, query, defaultFolder]);

  const searching = !!query.trim();
  const isOpen = folder => searching || !collapsed.has(folder);
  function toggle(folder) {
    setCollapsed(old => {
      const next = new Set(old);
      if (next.has(folder)) next.delete(folder); else next.add(folder);
      localStorage.setItem(COLLAPSED_KEY, JSON.stringify([...next]));
      return next;
    });
  }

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
  }, [activeId, groups, collapsed]);

  return (
    <div className="chat-list" ref={listRef} role="list" onKeyDown={event => arrowFocus(event, ".chat-open, .sb-folder")}>
      <div className="sel-glide" ref={glideRef} aria-hidden="true" />
      {!groups.length && <div className="sb-empty">{query ? "No matching chats" : "No chats yet. Start one from the message box."}</div>}
      {groups.map(group => {
        const open = isOpen(group.folder);
        return (
          <div key={group.folder} role="presentation">
            <button type="button" className="sb-folder" aria-expanded={open} title={group.folder} disabled={searching}
              onClick={() => toggle(group.folder)}>
              <span>{group.label}</span><Icon name="chevron_down" className="chev" />
            </button>
            {open && group.items.map(item => {
              const active = item.id === activeId;
              const running = runningIds.has(item.id);
              const state = waitingIds.has(item.id) ? "waiting" : running ? "running" : null;
              return (
                <div key={item.id} className={`chat-row${active ? " selected" : ""}`} data-chat={item.id} role="listitem"
                  onContextMenu={event => { event.preventDefault(); if (!running) setMenu({ id: item.id, anchor: { x: event.clientX, y: event.clientY } }); }}>
                  <button type="button" className="chat-open" aria-current={active ? "page" : undefined}
                    title={item.title} onClick={() => { if (!active) onSelect(item.id); }}>
                    <span className="title">{item.title || "Untitled chat"}</span>
                    {state && <span className="chat-dot" data-state={state} role="img"
                      aria-label={state === "waiting" ? "Waiting for your approval" : "Running"}
                      title={state === "waiting" ? "Waiting for your approval" : "Running"} />}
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
        );
      })}
      <Menu anchor={menu?.anchor} open={!!menu} onClose={() => setMenu(null)} label="Chat actions">
        <MenuItem icon="trash" destructive onSelect={() => onDelete(menu.id)}>Delete chat…</MenuItem>
      </Menu>
    </div>
  );
}

// The sidebar: Asrār's name, two plain rows (New chat, and Search, which is
// the search field itself), the chats, and the user's row, which opens Settings.
export default function Sidebar({ agentName, userName, onNew, searchRef, status, onOpenSettings, onReconnect, ...listProps }) {
  const [query, setQuery] = useState("");
  const offline = status.state === "off";
  const shownName = userName || "You";
  return (
    <aside className="sidebar" aria-label="Sidebar">
      <div className="sb-top">
        <div className="brand"><span className="ar" lang="ar">أسرار</span><span className="name">{agentName}</span></div>
      </div>
      <nav className="sb-nav" aria-label="Chats">
        <button type="button" className="nav-row" title="New chat (Ctrl Shift O)" onClick={onNew}>
          <Icon name="square_pencil" /><span>New chat</span>
        </button>
        <label className={`nav-row nav-search${query ? " has-query" : ""}`} title="Search chats (Ctrl K)">
          <Icon name="search" />
          <input ref={searchRef} value={query} onChange={event => setQuery(event.target.value)} placeholder="Search" aria-label="Search chats"
            onKeyDown={event => {
              if (event.key === "Escape") { if (query) { event.stopPropagation(); setQuery(""); } else event.currentTarget.blur(); }
              else if (event.key === "ArrowDown") { event.preventDefault(); focusFirst(".chat-open"); }
            }} />
          {query && <button type="button" className="search-clear" aria-label="Clear search" onClick={() => setQuery("")}><Icon name="xmark_circle" /></button>}
        </label>
      </nav>
      <div className="sb-scroll">
        <ChatList query={query} {...listProps} />
      </div>
      <footer className="sb-foot">
        <button type="button" className="account" onClick={offline ? onReconnect : onOpenSettings}
          title={offline ? `${status.title}. Click to reconnect.` : `${status.label} · ${status.detail}\nSettings (Ctrl ,)`}>
          <span className="avatar" aria-hidden="true">
            {userName ? userName.trim()[0].toUpperCase() : <Icon name="person" />}
            <span className="dot" data-state={status.state} />
          </span>
          <span className="account-text">{offline ? "Offline" : shownName}<small>{offline ? "Click to reconnect" : status.label}</small></span>
          <Icon name="gear_alt" className="account-gear" />
        </button>
      </footer>
    </aside>
  );
}
