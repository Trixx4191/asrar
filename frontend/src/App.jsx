import { useCallback, useEffect, useLayoutEffect, useMemo, useRef, useState } from "react";
import Chat from "./components/chat/Chat";
import Sidebar from "./components/shell/Sidebar";
import { ShellContext } from "./components/shell/Toolbar";
import SettingsView from "./components/settings/SettingsView";
import Icon from "./components/Icon";
import { ToastProvider, useToast } from "./components/ui/Toast";
import { ConfirmProvider, useConfirm } from "./components/ui/Sheet";
import { api } from "./api";
import { readWallpapers, importWallpaper, deleteWallpaper } from "./wallpaperStore";
import { BUILTIN_WALLPAPERS, DEFAULT_APPEARANCE, loadAppearance } from "./appearance";
import { animate, viewTransition } from "./motion";

export const RUNTIMES = [
  { id: "codex", label: "ChatGPT" },
  { id: "claude", label: "Claude" },
  { id: "muse", label: "Muse" },
  { id: "kimi", label: "Kimi" },
  { id: "api", label: "API models" },
];
export const runtimeLabel = id => RUNTIMES.find(item => item.id === id)?.label || "ChatGPT";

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
  const chatRef = useRef(null);
  const searchRef = useRef(null);
  const settingsLayerRef = useRef(null);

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
  const [activeId, setActiveId] = useState(null);
  const [busy, setBusy] = useState(false);
  const [waiting, setWaiting] = useState(false);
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
  const resolvedTheme = themeChoice === "system" ? (systemLight ? "light" : "dark") : themeChoice;
  useLayoutEffect(() => {
    const root = document.documentElement;
    root.dataset.theme = resolvedTheme;
    root.dataset.accent = appearance.accent;
    root.dataset.bg = appearance.background;
    root.dataset.motion = appearance.motion;
    root.style.setProperty("--text-size", `${appearance.textSize}px`);
    root.style.setProperty("--wall-dim", String(appearance.dim / 100));
  }, [resolvedTheme, appearance]);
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

  useEffect(() => { if (mode === "settings") setSettingsMounted(true); }, [mode]);
  useLayoutEffect(() => {
    const layer = settingsLayerRef.current;
    if (!layer) return;
    for (const running of layer.getAnimations()) running.cancel();
    if (mode === "settings") {
      animate(layer, [{ opacity: 0, transform: "translateY(8px)" }, { opacity: 1, transform: "none" }], "smooth");
    } else {
      const exit = layer.animate([{ opacity: 1 }, { opacity: 0 }], { duration: 160, easing: "ease-in", fill: "forwards" });
      exit.onfinish = () => setSettingsMounted(false);
      chatRef.current?.focusComposer();
    }
  }, [mode, settingsMounted]);

  // Conversations
  const selectConversation = useCallback(id => {
    setMode("chat");
    chatRef.current?.open(id);
  }, []);
  const newChat = useCallback(() => {
    setMode("chat");
    chatRef.current?.newChat();
    requestAnimationFrame(() => chatRef.current?.focusComposer());
  }, []);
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
      toast({ text: "Chat deleted", icon: "trash" });
    } catch (e) { toast({ text: e.message, tone: "error" }); }
    fetchConversations();
  }, [conversations, activeId, confirm, toast, fetchConversations]);

  // Shortcuts
  const toggleSidebar = useCallback(() => setSidebarHidden(value => !value), []);
  useEffect(() => {
    function onKey(event) {
      const mod = event.metaKey || event.ctrlKey;
      if (!mod || event.altKey) return;
      const key = event.key.toLowerCase();
      if (event.shiftKey && key === "o") { event.preventDefault(); if (!busy) newChat(); }
      else if (event.shiftKey && key === "s") { event.preventDefault(); toggleSidebar(); }
      else if (!event.shiftKey && key === ",") { event.preventDefault(); if (mode === "settings") closeSettings(); else openSettings(); }
      else if (!event.shiftKey && key === "k") {
        event.preventDefault();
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
      <div className={`app${sidebarHidden ? " sidebar-hidden" : ""}`}>
        <Sidebar
          mode={mode} agentName={agentName} conversations={conversations} activeId={activeId} busy={busy} waiting={waiting}
          onSelect={selectConversation} onNew={newChat} onDelete={deleteConversation} searchRef={searchRef}
          settingsSection={settings.section} onSettingsSection={section => openSettings(section)}
          onOpenSettings={() => openSettings()} onCloseSettings={closeSettings}
          status={status} onStatus={() => (backendOk === false ? load() : openSettings("accounts", runtime === "api" ? null : runtime))} />
        <main className="detail">
          <div className="layer chat-layer" data-active={mode === "chat"} inert={mode === "chat" ? undefined : ""}>
            <Chat ref={chatRef}
              preferences={preferences} runtime={runtime} agentName={agentName}
              models={models} forceModel={forceModel} onForceModelChange={setForceModel} onModelsChanged={refreshModels}
              connection={selectedConnection} connections={connections} catalogs={catalogs}
              conversations={conversations} onConversationChange={setActiveId} onConversationsChanged={fetchConversations}
              onDeleteConversation={deleteConversation} onBusyChange={setBusy} onWaitingChange={setWaiting}
              onChangeSettings={changeSettings} onOpenSettings={openSettings}
              onConnect={() => openSettings("accounts", runtime === "api" ? null : runtime)}
              onUseApi={() => changeSettings({ runtime: "api" })} />
          </div>
          {settingsMounted && (
            <div className="layer settings-layer" ref={settingsLayerRef} inert={mode === "settings" ? undefined : ""}>
              <SettingsView
                section={settings.section} sub={settings.sub} token={settings.token} onNavigate={openSettings}
                preferences={preferences} savePreferences={savePreferences} runtime={runtime}
                appearance={appearance} resolvedTheme={resolvedTheme} onAppearanceChange={changeAppearance} onAppearanceReset={resetAppearance}
                wallpapers={wallpapers} wallpaper={wallpaper} onWallpaperChange={setWallpaper}
                onWallpaperUpload={uploadWallpaper} onWallpaperRemove={removeWallpaper} wallpaperStorageError={wallpaperStorageError}
                models={models} refreshModels={refreshModels}
                connections={connections} catalogs={catalogs} refreshAccount={refreshAccount} refreshAccounts={refreshAccounts}
                onUseRuntime={switchRuntime} backendOk={backendOk} />
            </div>
          )}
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
    </ShellContext.Provider>
  );
}
