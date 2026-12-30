import { useCallback, useEffect, useLayoutEffect, useMemo, useRef, useState } from "react";
import Chat from "./components/chat/Chat";
import Sidebar from "./components/shell/Sidebar";
import { ShellContext } from "./components/shell/Toolbar";
import SettingsOverlay from "./components/settings/SettingsOverlay";
import Icon from "./components/Icon";
import { ToastProvider, useToast } from "./components/ui/Toast";
import { ConfirmProvider, useConfirm } from "./components/ui/Sheet";
import { api } from "./api";
import { readWallpapers, importWallpaper, deleteWallpaper } from "./wallpaperStore";
import { BUILTIN_WALLPAPERS, DEFAULT_APPEARANCE, loadAppearance } from "./appearance";
import { animate, viewTransition } from "./motion";
import { runtimeLabel } from "./catalog";
import { hideSplash } from "./splash";

export default function App() {
  return (
    <ToastProvider>
      <ConfirmProvider>
        <Workspace />
      </ConfirmProvider>
    </ToastProvider>
  );
}

function Workspace() {
  const toast = useToast();
  const confirm = useConfirm();
  // One mounted Chat per open conversation ("slot"): hidden slots keep
  // streaming, so switching chats never stops a run.
  const chatRefs = useRef({});
  const slotSeq = useRef(0);
  const [slots, setSlots] = useState(() => [{ key: "slot-0", initialId: null }]);
  const [activeKey, setActiveKey] = useState("slot-0");
  const [slotState, setSlotState] = useState({});
  const activeKeyRef = useRef(activeKey);
  activeKeyRef.current = activeKey;
  const chatRef = useMemo(() => ({ get current() { return chatRefs.current[activeKeyRef.current] || null; } }), []);
  const searchRef = useRef(null);
  const settingsLayerRef = useRef(null);
  const settingsSearchRef = useRef(null);

  // Appearance (per device)
  const [appearance, setAppearance] = useState(loadAppearance);
  useEffect(() => { localStorage.setItem("asrar_appearance", JSON.stringify(appearance)); }, [appearance]);
  const [wallpaper, setWallpaper] = useState(() => localStorage.getItem("asrar_wallpaper") || "lilies");
  useEffect(() => { localStorage.setItem("asrar_wallpaper", wallpaper); }, [wallpaper]);
  const [uploadedWallpapers, setUploadedWallpapers] = useState([]);
  const [wallpaperStorageError, setWallpaperStorageError] = useState("");
  const wallpapers = useMemo(() => [...BUILTIN_WALLPAPERS, ...uploadedWallpapers], [uploadedWallpapers]);
  const [systemLight, setSystemLight] = useState(() => matchMedia("(prefers-color-scheme: light)").matches);

  // Backend state
  const [backendOk, setBackendOk] = useState(null);
  const [preferences, setPreferences] = useState(null);
  const [models, setModels] = useState([]);
  const [connections, setConnections] = useState({ codex: null, claude: null, kimi: null, muse: null });
  const [catalogs, setCatalogs] = useState({ codex: [], claude: [], kimi: [], muse: [] });
  const [conversations, setConversations] = useState([]);
  const [error, setError] = useState("");

  // Shell state
  const activeId = slotState[activeKey]?.conversationId ?? null;
  const busy = !!slotState[activeKey]?.busy;

  const onSlotState = useCallback((key, state) => {
    setSlotState(old => {
      const previous = old[key];
      if (previous && previous.conversationId === state.conversationId && previous.busy === state.busy && previous.waiting === state.waiting) return old;
      return { ...old, [key]: state };
    });
  }, []);
  // Show a slot, and let go of hidden slots that are idle (their chats reload from the server).
  const showSlot = useCallback((key, extra = null) => {
    setSlots(old => {
      const next = extra ? [...old, extra] : old;
      return next.filter(slot => slot.key === key || slotStateRef.current[slot.key]?.busy || slotStateRef.current[slot.key]?.waiting);
    });
    setSlotState(old => Object.fromEntries(Object.entries(old).filter(([slotKey, state]) => slotKey === key || state.busy || state.waiting)));
    setActiveKey(key);
  }, []);
  const slotStateRef = useRef(slotState);
  slotStateRef.current = slotState;
  const [forceModel, setForceModel] = useState(() => localStorage.getItem("asrar_force_model") || null);
  useEffect(() => { localStorage.setItem("asrar_force_model", forceModel || ""); }, [forceModel]);
  const [mode, setMode] = useState("chat");
  const [settings, setSettings] = useState({ section: "general", sub: null, token: 0 });
  const [settingsMounted, setSettingsMounted] = useState(false);
  const [sidebarHidden, setSidebarHidden] = useState(() => localStorage.getItem("asrar_sidebar") === "hidden");
  useEffect(() => { localStorage.setItem("asrar_sidebar", sidebarHidden ? "hidden" : "shown"); }, [sidebarHidden]);

  const runtime = preferences?.runtime || "codex";
  const selectedConnection = runtime === "api" ? null : connections[runtime];
  const agentName = preferences?.agent_name || "Asrār";

  // Loading
  const refreshModels = useCallback(async () => {
    try { const data = await api("/models"); setModels(data.models || []); }
    catch (e) { setError(e.message); }
  }, []);
  const refreshAccount = useCallback(async name => {
    try {
      const result = await api(`/connections/${name}`);
      setConnections(old => ({ ...old, [name]: result }));
      const wantsCatalog = name === "kimi" ? result.connected : result.connected && !result.login;
      const catalog = wantsCatalog ? await api(`/connections/${name}/models`) : { models: [] };
      setCatalogs(old => ({ ...old, [name]: catalog.models || [] }));
      return result;
    } catch (e) { setError(e.message); }
  }, []);
  const refreshAccounts = useCallback(() => Promise.all(["codex", "claude", "kimi", "muse"].map(refreshAccount)), [refreshAccount]);
  const fetchConversations = useCallback(async () => {
    try { const data = await api("/conversations"); setConversations(data.conversations || []); }
    catch { /* offline: keep the list we have */ }
  }, []);
  const load = useCallback(async () => {
    try {
      await api("/health"); setBackendOk(true);
      setPreferences(await api("/connections/preferences")); setError("");
      await Promise.all([refreshModels(), refreshAccounts(), fetchConversations()]);
    } catch (e) { setBackendOk(false); setError(e.message); }
  }, [refreshModels, refreshAccounts, fetchConversations]);
  useEffect(() => { load(); }, [load]);
  // The opening screen stays until the backend's preferences (and so the theme)
  // are in, or the backend is known to be down, so nothing changes under it.
  useEffect(() => { if (preferences || backendOk === false) hideSplash(); }, [preferences, backendOk]);

  // Routine runs work in their own chats in the background: show them in the
  // sidebar, let an open chat follow along, and alert when one finishes or waits.
  const [routineRuns, setRoutineRuns] = useState({}); // conversation_id -> status
  const selectConversationRef = useRef(null);
  const seenRuns = useRef(null); // ids of finished runs already reported
  const knownActive = useRef({});
  useEffect(() => {
    if (!backendOk) return undefined;
    let stopped = false;
    const notify = (title, body, conversationId) => {
      toast({ text: `${title}: ${body}`, icon: "alarm_fill" });
      if (document.hasFocus() || typeof Notification === "undefined") return;
      const show = () => {
        const note = new Notification(title, { body });
        note.onclick = () => { window.focus(); selectConversationRef.current?.(conversationId); };
      };
      if (Notification.permission === "granted") show();
      else if (Notification.permission !== "denied") Notification.requestPermission().then(result => { if (result === "granted") show(); });
    };
    const LABELS = { done: "finished", incomplete: "finished, but incomplete", failed: "failed", timed_out: "hit its time limit", stopped: "was stopped" };
    async function poll() {
      try {
        const data = await api("/routines/activity");
        if (stopped) return;
        const active = Object.fromEntries((data.active || []).map(run => [run.conversation_id, run]));
        const finished = (data.recent || []).filter(run => LABELS[run.status]);
        if (seenRuns.current === null) {
          seenRuns.current = new Set(finished.map(run => run.id)); // don't replay old results at startup
        } else {
          for (const run of finished) {
            if (seenRuns.current.has(run.id)) continue;
            seenRuns.current.add(run.id);
            notify(run.routine_name, LABELS[run.status], run.conversation_id);
          }
        }
        let changed = false;
        for (const [id, run] of Object.entries(active)) {
          const before = knownActive.current[id];
          if (!before) changed = true;
          if (run.status === "needs_you" && before?.status !== "needs_you") notify(run.name, "waiting for your approval", id);
        }
        if (Object.keys(knownActive.current).some(id => !active[id])) changed = true;
        knownActive.current = active;
        if (changed) fetchConversations();
        setRoutineRuns(old => {
          const next = Object.fromEntries(Object.entries(active).map(([id, run]) => [id, run.status]));
          return JSON.stringify(old) === JSON.stringify(next) ? old : next;
        });
      } catch { /* offline: the health check reports it */ }
    }
    poll();
    const timer = setInterval(poll, 4000);
    return () => { stopped = true; clearInterval(timer); };
  }, [backendOk, toast, fetchConversations]);
  const runningIds = useMemo(() => new Set([
    ...Object.values(slotState).filter(state => state.busy && state.conversationId).map(state => state.conversationId),
    ...Object.keys(routineRuns),
  ]), [slotState, routineRuns]);
  const waitingIds = useMemo(() => new Set([
    ...Object.values(slotState).filter(state => state.waiting && state.conversationId).map(state => state.conversationId),
    ...Object.entries(routineRuns).filter(([, status]) => status === "needs_you").map(([id]) => id),
  ]), [slotState, routineRuns]);

  const backendRef = useRef(backendOk);
  backendRef.current = backendOk;
  useEffect(() => {
    const timer = setInterval(async () => {
      try {
        await api("/health");
        if (backendRef.current === false) load(); else setBackendOk(true);
      } catch { setBackendOk(false); }
    }, 15000);
    return () => clearInterval(timer);
  }, [load]);
  useEffect(() => { if (runtime === "kimi" && !busy) refreshAccount("kimi"); }, [runtime, busy, refreshAccount]);
  useEffect(() => {
    readWallpapers().then(setUploadedWallpapers).catch(e => setWallpaperStorageError(e.message));
  }, []);

  // Theme: applied to <html> so menus and sheets in portals pick it up too.
  useEffect(() => {
    const media = matchMedia("(prefers-color-scheme: light)");
    const update = () => setSystemLight(media.matches);
    media.addEventListener("change", update);
    return () => media.removeEventListener("change", update);
  }, []);
  const themeChoice = appearance.mode || preferences?.theme || "dark";
  // Carbon and Grain are dark looks with surfaces of their own: matte black with
  // a carbon-fibre weave, or the opening screen's near-black with film grain.
  const surfaceLook = themeChoice === "carbon" || themeChoice === "grain";
  const resolvedTheme = themeChoice === "system" ? (systemLight ? "light" : "dark") : surfaceLook ? "dark" : themeChoice;
  useLayoutEffect(() => {
    const root = document.documentElement;
    root.dataset.theme = resolvedTheme;
    root.dataset.surface = surfaceLook ? themeChoice : "plain";
    root.dataset.accent = appearance.accent;
    root.dataset.bg = appearance.background;
    root.dataset.motion = appearance.motion;
    root.style.setProperty("--text-size", `${appearance.textSize}px`);
    root.style.setProperty("--wall-dim", String(appearance.dim / 100));
  }, [resolvedTheme, themeChoice, surfaceLook, appearance]);
  const changeAppearance = useCallback((changes, { transition = false } = {}) => {
    const apply = () => setAppearance(old => ({ ...old, ...changes }));
    if (transition) viewTransition(apply); else apply();
  }, []);
  const resetAppearance = useCallback(() => {
    viewTransition(() => { setAppearance({ ...DEFAULT_APPEARANCE }); setWallpaper("lilies"); });
  }, []);
  async function uploadWallpaper(file) {
    const record = await importWallpaper(file);
    setUploadedWallpapers(old => [...old, record]);
    setWallpaper(record.id);
    setWallpaperStorageError("");
    changeAppearance({ background: "wallpaper" });
  }
  async function removeWallpaper(id) {
    await deleteWallpaper(id);
    setUploadedWallpapers(old => old.filter(image => image.id !== id));
    setWallpaper(old => (old === id ? "lilies" : old));
  }
  const wallImage = (wallpapers.find(item => item.id === wallpaper) || BUILTIN_WALLPAPERS[0]).image;

  // Preferences
  const savePreferences = useCallback(async changes => {
    const result = await api("/connections/preferences", { method: "PATCH", body: changes });
    setPreferences(result);
    return result;
  }, []);
  const changeSettings = useCallback(async changes => {
    try { await savePreferences(changes); return true; }
    catch (e) { toast({ text: e.message, tone: "error" }); return false; }
  }, [savePreferences, toast]);

  // Navigation
  const openSettings = useCallback((section, sub = null) => {
    setSettings(old => ({ section: section || old.section, sub, token: old.token + 1 }));
    setMode("settings");
  }, []);
  const closeSettings = useCallback(() => setMode("chat"), []);
  const switchRuntime = useCallback(async (value, extra = {}) => {
    if (await changeSettings({ runtime: value, ...extra })) setMode("chat");
  }, [changeSettings]);

  // Settings opens over the app: the scrim fades in and the panel rises a
  // little; closing fades both and returns focus to the message box.
  useEffect(() => { if (mode === "settings") setSettingsMounted(true); }, [mode]);
  useLayoutEffect(() => {
    const overlay = settingsLayerRef.current;
    if (!overlay) return;
    const panel = overlay.querySelector(".settings-panel");
    for (const running of overlay.getAnimations({ subtree: true })) running.cancel();
    if (mode === "settings") {
      overlay.animate([{ opacity: 0 }, { opacity: 1 }], { duration: 180, easing: "ease-out" });
      animate(panel, [{ transform: "translateY(10px) scale(.985)" }, { transform: "none" }], "smooth");
      requestAnimationFrame(() => { if (!overlay.contains(document.activeElement)) panel.focus({ preventScroll: true }); });
    } else {
      const exit = overlay.animate([{ opacity: 1 }, { opacity: 0 }], { duration: 160, easing: "ease-in", fill: "forwards" });
      exit.onfinish = () => setSettingsMounted(false);
      chatRef.current?.focusComposer();
    }
  }, [mode, settingsMounted]);

  // Conversations
  const selectConversation = useCallback(id => {
    setMode("chat");
    const states = slotStateRef.current;
    const existing = slots.find(slot => (states[slot.key]?.conversationId ?? slot.initialId) === id);
    if (existing) { showSlot(existing.key); return; }
    const current = states[activeKeyRef.current];
    if (current && !current.busy && !current.waiting) {
      // The shown chat is idle: load the other chat into it, as before.
      chatRefs.current[activeKeyRef.current]?.open(id);
      showSlot(activeKeyRef.current);
      return;
    }
    const key = `slot-${++slotSeq.current}`;
    showSlot(key, { key, initialId: id });
  }, [slots, showSlot]);
  selectConversationRef.current = selectConversation;
  const newChat = useCallback(() => {
    setMode("chat");
    const states = slotStateRef.current;
    const current = states[activeKeyRef.current];
    if (current && !current.busy && !current.waiting) {
      chatRefs.current[activeKeyRef.current]?.newChat();
      showSlot(activeKeyRef.current);
    } else {
      const key = `slot-${++slotSeq.current}`;
      showSlot(key, { key, initialId: null });
    }
    requestAnimationFrame(() => requestAnimationFrame(() => chatRef.current?.focusComposer()));
  }, [showSlot, chatRef]);
  const deleteConversation = useCallback(async id => {
    const item = conversations.find(conversation => conversation.id === id);
    const ok = await confirm({
      title: "Delete this chat?",
      message: `“${item?.title || "This chat"}” and its messages will be removed. This can't be undone.`,
      confirmLabel: "Delete chat", destructive: true, icon: "trash",
    });
    if (!ok) return;
    try {
      await api(`/conversations/${id}`, { method: "DELETE" });
      if (id === activeId) chatRef.current?.newChat();
      setSlots(old => old.filter(slot => slot.key === activeKeyRef.current || (slotStateRef.current[slot.key]?.conversationId ?? slot.initialId) !== id));
      toast({ text: "Chat deleted", icon: "trash" });
    } catch (e) { toast({ text: e.message, tone: "error" }); }
    fetchConversations();
  }, [conversations, activeId, confirm, toast, fetchConversations]);

  // A file dropped outside the chat must not make the window open it in place.
  useEffect(() => {
    const guard = event => { if (Array.from(event.dataTransfer?.types || []).includes("Files")) event.preventDefault(); };
    window.addEventListener("dragover", guard);
    window.addEventListener("drop", guard);
    return () => { window.removeEventListener("dragover", guard); window.removeEventListener("drop", guard); };
  }, []);

  // Shortcuts
  const toggleSidebar = useCallback(() => setSidebarHidden(value => !value), []);
  useEffect(() => {
    function onKey(event) {
      const mod = event.metaKey || event.ctrlKey;
      if (!mod || event.altKey) return;
      const key = event.key.toLowerCase();
      if (event.shiftKey && key === "o") { event.preventDefault(); newChat(); }
      else if (event.shiftKey && key === "s") { event.preventDefault(); toggleSidebar(); }
      else if (!event.shiftKey && key === ",") { event.preventDefault(); if (mode === "settings") closeSettings(); else openSettings(); }
      else if (!event.shiftKey && key === "k") {
        event.preventDefault();
        if (mode === "settings") { settingsSearchRef.current?.focus(); return; }
        setSidebarHidden(false);
        requestAnimationFrame(() => searchRef.current?.focus());
      }
    }
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [busy, mode, newChat, toggleSidebar, openSettings, closeSettings]);

  // Sidebar status line
  const account = selectedConnection?.account;
  const status = backendOk === false
    ? { state: "off", label: "Offline", detail: "Click to reconnect", title: "The local backend is not responding" }
    : backendOk === null
      ? { state: "wait", label: "Connecting…", detail: "Local backend", title: "Connecting to the local backend" }
      : runtime === "api"
        ? { state: "on", label: "API models", detail: forceModel ? models.find(m => m.key === forceModel)?.display_name || "Auto-select" : "Auto-select", title: "Open account settings" }
        : selectedConnection?.connected
          ? { state: "on", label: runtimeLabel(runtime), detail: account?.email || account?.label || "Connected", title: "Open account settings" }
          : { state: "warn", label: runtimeLabel(runtime), detail: "Not connected", title: "Open account settings" };

  const shell = useMemo(() => ({ sidebarHidden, toggleSidebar, isElectron: !!window.asrar }), [sidebarHidden, toggleSidebar]);

  return (
    <ShellContext.Provider value={shell}>
      <div className="wallpaper" aria-hidden="true" style={{ backgroundImage: `url("${wallImage}")` }} />
      <div className={`app${sidebarHidden ? " sidebar-hidden" : ""}`} inert={mode === "settings" ? "" : undefined}>
        <Sidebar
          mode={mode} agentName={agentName} conversations={conversations} activeId={activeId} runningIds={runningIds} waitingIds={waitingIds}
          onSelect={selectConversation} onNew={newChat} onDelete={deleteConversation} searchRef={searchRef}
          settingsSection={settings.section} onSettingsSection={section => openSettings(section)}
          onOpenSettings={() => openSettings()} onCloseSettings={closeSettings}
          status={status} onStatus={() => (backendOk === false ? load() : openSettings("accounts", runtime === "api" ? null : runtime))} />
        <main className="detail">
          <div className="layer chat-layer">
            {slots.map(slot => (
              <div key={slot.key} className="chat-slot" hidden={slot.key !== activeKey} inert={slot.key === activeKey ? undefined : ""}>
                <Chat ref={instance => { if (instance) chatRefs.current[slot.key] = instance; else delete chatRefs.current[slot.key]; }}
                  slotKey={slot.key} initialId={slot.initialId} active={slot.key === activeKey && mode === "chat"}
                  onStateChange={onSlotState} onNewChat={newChat}
                  backgroundRun={routineRuns[slotState[slot.key]?.conversationId ?? slot.initialId] || null}
                  preferences={preferences} runtime={runtime} agentName={agentName}
                  models={models} forceModel={forceModel} onForceModelChange={setForceModel} onModelsChanged={refreshModels}
                  connections={connections} catalogs={catalogs}
                  conversations={conversations} onConversationsChanged={fetchConversations}
                  onDeleteConversation={deleteConversation}
                  onChangeSettings={changeSettings} onOpenSettings={openSettings}
                  onConnect={() => openSettings("accounts", runtime === "api" ? null : runtime)}
                  onUseApi={() => changeSettings({ runtime: "api" })} />
              </div>
            ))}
          </div>
          {error && (
            <div className="app-banner" role="alert">
              <Icon name="exclamationmark_triangle_fill" />
              <span className="app-banner-text">{error}</span>
              <button type="button" className="link-btn" onClick={load}>Retry</button>
              <button type="button" className="icon-btn sm" aria-label="Dismiss" onClick={() => setError("")}><Icon name="xmark" /></button>
            </div>
          )}
        </main>
      </div>
      {settingsMounted && (
        <SettingsOverlay ref={settingsLayerRef} open={mode === "settings"} onClose={closeSettings} searchRef={settingsSearchRef}
          section={settings.section} sub={settings.sub} token={settings.token} onNavigate={openSettings}
          preferences={preferences} savePreferences={savePreferences} runtime={runtime}
          appearance={appearance} resolvedTheme={resolvedTheme} onAppearanceChange={changeAppearance} onAppearanceReset={resetAppearance}
          wallpapers={wallpapers} wallpaper={wallpaper} onWallpaperChange={setWallpaper}
          onWallpaperUpload={uploadWallpaper} onWallpaperRemove={removeWallpaper} wallpaperStorageError={wallpaperStorageError}
          models={models} refreshModels={refreshModels}
          connections={connections} catalogs={catalogs} refreshAccount={refreshAccount} refreshAccounts={refreshAccounts}
          onUseRuntime={switchRuntime} backendOk={backendOk} onOpenChat={selectConversation} />
      )}
    </ShellContext.Provider>
  );
}
