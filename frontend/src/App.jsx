import { useState, useEffect, useCallback } from "react";
import Chat from "./components/Chat";
import ModelRegistry from "./components/ModelRegistry";
import TaskHistory from "./components/TaskHistory";
import Settings from "./components/Settings";
import Skills from "./components/Skills";
import Connections from "./components/Connections";
import MCPServers from "./components/MCPServers";
import Icon from "./components/Icon";
import { api } from "./api";
import { readWallpapers, importWallpaper, deleteWallpaper } from "./wallpaperStore";
import { DEFAULT_APPEARANCE, normalizeAppearance, themeStyle } from "./appearance";
import lilyWallpaper from "./assets/wallpapers/4tyfpm.jpeg";
import floralWallpaper from "./assets/wallpapers/4bfb4.jpeg";
import portraitWallpaper from "./assets/wallpapers/424.jpeg";

const WALLPAPERS = [
  { id: "lilies", name: "Midnight lilies", image: lilyWallpaper },
  { id: "floral", name: "Ivory bloom", image: floralWallpaper },
  { id: "portrait", name: "Lace portrait", image: portraitWallpaper },
];

function loadAppearance() {
  try { return normalizeAppearance(JSON.parse(localStorage.getItem("asrar_appearance") || "{}")); }
  catch { return { ...DEFAULT_APPEARANCE }; }
}

const NAV = [
  { id: "chat", icon: "workspace", label: "Workspace" },
  { id: "skills", icon: "skills", label: "Skills" },
  { id: "history", icon: "activity", label: "Activity" },
  { id: "settings", icon: "settings", label: "Settings" },
];

function SubscriptionControls({ runtime, models, preferences, connected, busy, onChange }) {
  const modelKey = `${runtime}_model`;
  const effortKey = runtime === "muse" ? "muse_effort" : runtime === "claude" ? "claude_effort" : "reasoning_effort";
  const current = preferences?.[modelKey];
  const selected = models.find(m => (m.model || m.id) === current) || models.find(m => m.isDefault);
  const label = runtime === "muse" ? "Muse" : runtime === "kimi" ? "Kimi" : runtime === "claude" ? "Claude" : "Codex";
  return <>
    <select aria-label={`${label} model`} disabled={busy || !connected} value={current || ""}
      onChange={e => onChange({ [modelKey]: e.target.value || null, ...(runtime === "kimi" ? {} : { [effortKey]: null }) })}>
      <option value="">Account default</option>
      {current && !models.some(m => (m.model || m.id) === current) && <option value={current}>{current} (unavailable)</option>}
      {models.map(m => <option key={m.id} value={m.model || m.id}>{m.displayName || m.model}</option>)}
    </select>
    {runtime !== "kimi" && <select aria-label={`${label} reasoning effort`} disabled={busy || !selected || !connected}
      value={preferences?.[effortKey] || ""} onChange={e => onChange({ [effortKey]: e.target.value || null })}>
      <option value="">Default effort</option>
      {(selected?.supportedReasoningEfforts || []).map(level => <option key={level.reasoningEffort} value={level.reasoningEffort}>{level.reasoningEffort}</option>)}
    </select>}
  </>;
}

export default function App() {
  const [resolvedTheme, setResolvedTheme] = useState("dark");
  const [view, setView] = useState("chat");
  const [setupExpanded, setSetupExpanded] = useState(false);
  const [appearance, setAppearance] = useState(loadAppearance);
  useEffect(() => { localStorage.setItem("asrar_appearance", JSON.stringify(appearance)); }, [appearance]);
  const [wallpaper, setWallpaper] = useState(() => localStorage.getItem("asrar_wallpaper") || "lilies");
  useEffect(() => { localStorage.setItem("asrar_wallpaper", wallpaper); }, [wallpaper]);
  const [uploadedWallpapers, setUploadedWallpapers] = useState([]);
  const [wallpaperStorageError, setWallpaperStorageError] = useState("");
  const wallpapers = [...WALLPAPERS, ...uploadedWallpapers];
  useEffect(() => {
    let active = true;
    readWallpapers().then(images => { if (active) setUploadedWallpapers(images); })
      .catch(e => { if (active) setWallpaperStorageError(e.message); });
    return () => { active = false; };
  }, []);
  async function uploadWallpaper(file) {
    const record = await importWallpaper(file);
    setUploadedWallpapers(old => [...old, record]); setWallpaper(record.id);
    setWallpaperStorageError("");
  }
  async function removeWallpaper(id) {
    await deleteWallpaper(id);
    setUploadedWallpapers(old => old.filter(image => image.id !== id));
    setWallpaper(old => old === id ? "lilies" : old);
  }
  const [backendOk, setBackendOk] = useState(null);
  const [models, setModels] = useState([]);
  const [codexModels, setCodexModels] = useState([]);
  const [claudeModels, setClaudeModels] = useState([]);
  const [museModels, setMuseModels] = useState([]);
  const [museConnection, setMuseConnection] = useState(null);
  const [kimiModels, setKimiModels] = useState([]);
  const [kimiConnection, setKimiConnection] = useState(null);
  const [preferences, setPreferences] = useState(null);
  const [connection, setConnection] = useState(null);
  const [claudeConnection, setClaudeConnection] = useState(null);
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);
  const [forceModel, setForceModel] = useState(() => localStorage.getItem("asrar_force_model") || null);
  const [localModelStarting, setLocalModelStarting] = useState(false);
  const [localModelStatus, setLocalModelStatus] = useState(null);
  const [localModelStopping, setLocalModelStopping] = useState(false);
  const runtime = preferences?.runtime || "codex";

  const refreshLocalModelStatus = useCallback(async () => {
    try { setLocalModelStatus(await api("/models/local/status")); }
    catch { setLocalModelStatus(null); }
  }, []);

  const refreshConnection = useCallback(async () => {
    try {
      const result = await api("/connections/codex");
      setConnection(result);
      if (result.connected && !result.login) {
        const catalog = await api("/connections/codex/models");
        setCodexModels(catalog.models || []);
      } else setCodexModels([]);
      return result;
    } catch (e) { setError(e.message); }
  }, []);
  const refreshClaude = useCallback(async () => {
    try {
      const result = await api("/connections/claude");
      setClaudeConnection(result);
      if (result.connected && !result.login) {
        const catalog = await api("/connections/claude/models");
        setClaudeModels(catalog.models || []);
      } else setClaudeModels([]);
      return result;
    } catch (e) { setError(e.message); }
  }, []);
  const refreshMuse = useCallback(async () => {
    try {
      const result = await api("/connections/muse");
      setMuseConnection(result);
      const catalog = result.connected && !result.login ? await api("/connections/muse/models") : { models: [] };
      setMuseModels(catalog.models || []);
      return result;
    } catch (e) { setError(e.message); }
  }, []);
  const refreshKimi = useCallback(async () => {
    try {
      const result = await api("/connections/kimi");
      setKimiConnection(result);
      const catalog = result.connected ? await api("/connections/kimi/models") : { models: [] };
      setKimiModels(catalog.models || []);
      return result;
    } catch (e) { setError(e.message); }
  }, []);
  useEffect(() => {
    if (runtime === "kimi" && !busy) refreshKimi();
  }, [runtime, busy, refreshKimi]);
  const refreshModels = useCallback(async () => {
    try { const data = await api("/models"); setModels(data.models || []); }
    catch (e) { setError(e.message); }
  }, []);
  const load = useCallback(async () => {
    try {
      await api("/health"); setBackendOk(true);
      const settings = await api("/connections/preferences");
      setPreferences(settings); setError("");
      await Promise.all([refreshModels(), refreshConnection(), refreshClaude(), refreshKimi(), refreshMuse(), refreshLocalModelStatus()]);
    } catch (e) { setBackendOk(false); setError(e.message); }
  }, [refreshModels, refreshConnection, refreshClaude, refreshKimi, refreshMuse, refreshLocalModelStatus]);
  useEffect(() => { load(); }, [load]);
  useEffect(() => {
    const timer = setInterval(async () => {
      try {
        await api("/health");
        setBackendOk(true);
        await refreshLocalModelStatus();
      }
      catch { setBackendOk(false); }
    }, 15000);
    return () => clearInterval(timer);
  }, [refreshLocalModelStatus]);
  useEffect(() => {
    if (view === "models") refreshModels();
    if (view === "connections") { refreshConnection(); refreshClaude(); refreshKimi(); refreshMuse(); }
  }, [view, refreshModels, refreshConnection, refreshClaude, refreshKimi, refreshMuse]);
  useEffect(() => { localStorage.setItem("asrar_force_model", forceModel || ""); }, [forceModel]);
  useEffect(() => {
    const selected = models.find(model => model.key === forceModel);
    if (runtime !== "api" || selected?.provider !== "local-llama" || selected.local_runtime_available !== true) {
      setLocalModelStarting(false);
      return;
    }

    let active = true;
    setLocalModelStarting(true);
    api(`/models/${encodeURIComponent(selected.key)}/start`, { method: "POST" })
      .catch(e => {
        if (active) setError(`Could not start ${selected.display_name}: ${e.message}`);
      })
      .finally(() => {
        if (active) {
          setLocalModelStarting(false);
          refreshLocalModelStatus();
        }
      });
    return () => { active = false; };
  }, [forceModel, models, runtime, refreshLocalModelStatus]);
  useEffect(() => {
    const media = matchMedia("(prefers-color-scheme: light)");
    const apply = () => {
      const choice = appearance.mode || preferences?.theme || "dark";
      const resolved = choice === "system" ? (media.matches ? "light" : "dark") : choice;
      document.documentElement.dataset.theme = resolved; setResolvedTheme(resolved);
    };
    apply(); media.addEventListener("change", apply);
    return () => media.removeEventListener("change", apply);
  }, [preferences?.theme, appearance.mode]);

  async function saveSettings(changes) {
    const result = await api("/connections/preferences", { method: "PATCH", body: changes });
    setPreferences(result); return result;
  }
  async function changeSettings(changes) {
    try { await saveSettings(changes); setError(""); return true; }
    catch (e) { setError(e.message); return false; }
  }
  async function useRuntime(value) {
    if (await changeSettings({ runtime: value })) setView("chat");
  }
  const localModel = models.find(model => model.provider === "local-llama"
    && model.enabled !== false && model.local_runtime_available !== false);
  async function stopLocalModel() {
    setLocalModelStopping(true);
    try {
      await api("/models/local/stop", { method: "POST" });
      await refreshLocalModelStatus();
    } catch (e) {
      setError(`Could not stop the local model: ${e.message}`);
    } finally {
      setLocalModelStopping(false);
    }
  }
  async function useLocalAgent() {
    if (!localModel) {
      setView("models");
      setError("No local model found. Check Models.");
      return;
    }
    if (await changeSettings({ runtime: "api" })) {
      setForceModel(localModel.key);
      setView("chat");
    }
  }
  const selectedConnection = runtime === "muse" ? museConnection : runtime === "kimi" ? kimiConnection : runtime === "claude" ? claudeConnection : runtime === "codex" ? connection : null;
  const subscriptionName = runtime === "muse" ? "Meta" : runtime === "kimi" ? "Kimi" : runtime === "claude" ? "Claude" : "ChatGPT";
  const agentName = preferences?.agent_name || "Asrār";
  const isElectron = !!window.asrar;

  return <div className="app-shell" data-wallpaper={wallpaper} style={{ ...themeStyle(appearance, resolvedTheme), "--wallpaper": `url("${(wallpapers.find(item => item.id === wallpaper) || WALLPAPERS[0]).image}")`,
    "--glass-alpha": 1 - appearance.transparency / 100,
    "--surface-alpha": Math.min(1, 1 - appearance.transparency / 100 + .10),
    "--strong-alpha": Math.min(1, 1 - appearance.transparency / 100 + .24),
    "--glass-blur": `${appearance.blur}px`, "--wallpaper-dim": appearance.dim / 100 }}>
    <div className="workspace-wallpaper" aria-hidden="true" />
    <div className="titlebar">
      <span className="titlebar-wordmark">أسرار</span><span>{agentName}</span><span className="titlebar-caption">Local workspace</span>
      {isElectron && <div className="titlebar-controls">
        <button className="titlebar-btn" aria-label="Minimize" onClick={() => window.asrar.minimize()}><Icon name="minimize" size={15} /></button>
        <button className="titlebar-btn" aria-label="Maximize" onClick={() => window.asrar.maximize()}><Icon name="maximize" size={13} /></button>
        <button className="titlebar-btn close" aria-label="Close" onClick={() => window.asrar.close()}><Icon name="close" size={15} /></button>
      </div>}
    </div>
    <div className="app-body">
      <aside className="sidebar">
        <div className="sidebar-logo"><div className="logo-name">{agentName}<span className="version-tag">WORKSPACE</span></div></div>
        <nav className="sidebar-nav" aria-label="Main navigation">
          {NAV.slice(0, 1).map(n => <button key={n.id} title={n.label} aria-current={view === n.id ? "page" : undefined} className={`nav-item ${view === n.id ? "active" : ""}`} onClick={() => setView(n.id)}><Icon name={n.icon} className="nav-icon" /><span className="nav-label">{n.label}</span></button>)}
          <details className="nav-group" open={setupExpanded} onToggle={event => setSetupExpanded(event.currentTarget.open)}>
            <summary className={`nav-item nav-group-toggle ${["connections", "models", "mcp"].includes(view) ? "active" : ""}`}>
            <Icon name="connections" className="nav-icon" /><span className="nav-label">Models & accounts</span>
              <Icon name="chevron" size={14} className="nav-chevron" />
            </summary>
            <div className="nav-submenu">
              {[{ id: "connections", icon: "connections", label: "Accounts" }, { id: "models", icon: "models", label: "Models" }, { id: "mcp", icon: "connections", label: "MCP servers" }].map(n => (
                <button key={n.id} title={n.label} aria-current={view === n.id ? "page" : undefined} className={`nav-item nav-nested ${view === n.id ? "active" : ""}`} onClick={() => { setView(n.id); setSetupExpanded(false); }}>
                  <Icon name={n.icon} className="nav-icon" /><span className="nav-label">{n.label}</span>
                </button>
              ))}
            </div>
          </details>
          {NAV.slice(1).map(n => <button key={n.id} title={n.label} aria-current={view === n.id ? "page" : undefined} className={`nav-item ${view === n.id ? "active" : ""}`} onClick={() => setView(n.id)}><Icon name={n.icon} className="nav-icon" /><span className="nav-label">{n.label}</span></button>)}
        </nav>
        <div className="sidebar-footer">
          <div className="wallpaper-picker" role="group" aria-label="Workspace wallpaper">
            <span className="eyebrow">WALLPAPER</span>
            <div>{wallpapers.map(item => <button key={item.id} className={`wallpaper-swatch ${wallpaper === item.id ? "selected" : ""}`} style={{ backgroundImage: `url("${item.image}")` }} title={item.name} aria-label={item.name} aria-pressed={wallpaper === item.id} onClick={() => setWallpaper(item.id)}>{wallpaper === item.id && <span>✓</span>}</button>)}</div>
          </div>
          <button className="sidebar-account" onClick={() => setView("connections")}>
            <span className={`status-dot ${selectedConnection?.connected ? "online" : ""}`} />
            <span>{selectedConnection?.connected ? selectedConnection.account?.email || `${subscriptionName} connected` : runtime === "api" ? "Models & accounts" : "Connect account"}</span>
            <Icon name="external" size={14} />
          </button>
          <span className="version-label">Asrār 0.14 · Local first</span>
        </div>
      </aside>
      <main className="main-content">
        {error && <div className="app-error" role="alert"><span>{error}</span><button onClick={load}>Retry connection</button><button aria-label="Dismiss error" onClick={() => setError("")}>✕</button></div>}
        <div className="chat-workspace" style={{ display: view === "chat" ? "flex" : "none" }}>
          <div className="workspace-toolbar">
            <div><span className="workspace-path" title={preferences?.workspace}>{preferences?.workspace?.split(/[\\/]/).pop() || "Loading…"}</span></div>
            <div className="toolbar-controls">
              <select aria-label="Connection" disabled={busy || !preferences} value={runtime} onChange={e => changeSettings({ runtime: e.target.value })}>
                <option value="codex">ChatGPT</option><option value="claude">Claude</option><option value="muse">Muse</option><option value="kimi">Kimi</option><option value="api">Local / API</option>
              </select>
              {runtime !== "api" ? <SubscriptionControls runtime={runtime} models={runtime === "muse" ? museModels : runtime === "kimi" ? kimiModels : runtime === "claude" ? claudeModels : codexModels} preferences={preferences} connected={selectedConnection?.connected} busy={busy} onChange={changeSettings} /> :
                <>
                  <select aria-label="API model" disabled={busy} value={forceModel || ""} onChange={e => setForceModel(e.target.value || null)}>
                    <option value="">Auto-select model</option>{models.filter(m => m.enabled !== false).map(m => <option key={m.key} value={m.key} disabled={m.provider === "local-llama" && m.local_runtime_available === false}>{m.display_name}{m.provider === "local-llama" && m.local_runtime_available === false ? " · GGUF missing" : ""}</option>)}
                  </select>
                  {localModelStarting && <span className="model-start-status" role="status">Starting…</span>}
                  {localModelStatus?.running && <button className="local-model-stop" aria-label="Stop local model" title={`Stop ${models.find(model => model.key === localModelStatus.model_key)?.display_name || "local model"}`} disabled={localModelStopping} onClick={stopLocalModel}>
                    <Icon name="stop" size={13} /><span>{localModelStopping ? "Stopping" : "Stop"}</span>
                  </button>}
                </>}
              <button className="access-chip" onClick={() => setView("settings")}>Settings</button>
            </div>
          </div>
          {runtime !== "api" && !selectedConnection?.connected && <div className="onboarding-strip"><span>Choose how to work</span><div className="onboarding-actions"><button className="secondary-btn" onClick={() => setView("connections")}>Connect</button><button className="primary-btn" disabled={!localModel} onClick={useLocalAgent}>Use local</button></div></div>}
          <Chat forceModel={forceModel} models={models} onForceModelChange={setForceModel} onModelsChanged={refreshModels} preferences={preferences} connection={selectedConnection} onConnect={() => setView("connections")} onBusyChange={setBusy} />
        </div>
        {view === "connections" && <Connections connection={connection} refresh={refreshConnection} onUseCodex={() => useRuntime("codex")} onOpenModels={() => setView("models")} claudeConnection={claudeConnection} refreshClaude={refreshClaude} onUseClaude={() => useRuntime("claude")} kimiConnection={kimiConnection} refreshKimi={refreshKimi} onUseKimi={() => useRuntime("kimi")} museConnection={museConnection} refreshMuse={refreshMuse} onUseMuse={async () => {
          const wonder = museModels.find(m => m.id === "muse-wonder-1.0");
          if (await changeSettings({ runtime: "muse", muse_model: wonder?.id || null,
            muse_effort: wonder?.supportedReasoningEfforts?.some(e => e.reasoningEffort === "max") ? "max" : null })) setView("chat");
        }} />}
        {view === "mcp" && <MCPServers />}
        {view === "models" && <ModelRegistry />}
        {view === "skills" && <Skills />}
        {view === "history" && <TaskHistory />}
        {view === "settings" && <Settings resolvedTheme={resolvedTheme} appearance={appearance} onAppearanceChange={changes => setAppearance(old => ({ ...old, ...changes }))} onAppearanceReset={() => { setAppearance(DEFAULT_APPEARANCE); setWallpaper("lilies"); }} wallpaperStorageError={wallpaperStorageError} onWallpaperUpload={uploadWallpaper} onWallpaperRemove={removeWallpaper} wallpapers={wallpapers} wallpaper={wallpaper} onWallpaperChange={setWallpaper} preferences={preferences} onSave={saveSettings} models={codexModels} claudeModels={claudeModels} museModels={museModels} kimiModels={kimiModels} />}
      </main>
    </div>
    <div className="status-bar"><span className="status-dot" style={{ background: backendOk === false ? "var(--red)" : backendOk ? "var(--green)" : "var(--yellow)" }} /><span>{backendOk === false ? "Offline" : backendOk ? "Connected" : "Connecting…"}</span><span className="status-runtime">{runtime !== "api" ? subscriptionName : forceModel === localModel?.key ? "Local" : "Local / API"}</span></div>
  </div>;
}
