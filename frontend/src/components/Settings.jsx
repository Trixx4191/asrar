import { useEffect, useState } from "react";
import Appearance from "./Appearance";
import Icon from "./Icon";

export default function Settings({ preferences, onSave, models = [], claudeModels = [], museModels = [], kimiModels = [], ...appearanceProps }) {
  const [draft, setDraft] = useState(preferences);
  const [busy, setBusy] = useState(false);
  const [message, setMessage] = useState("");
  const [error, setError] = useState("");
  useEffect(() => { setDraft(preferences); }, [preferences]);
  if (!draft) return <div className="panel"><div className="panel-header"><h1>Settings</h1></div><div className="panel-body"><Appearance {...appearanceProps} preferredMode={preferences?.theme} /><p>Connecting to workspace settings…</p></div></div>;
  const change = (key, value) => { setDraft(old => ({ ...old, [key]: value })); setMessage(""); };
  async function save(e) {
    e.preventDefault(); setBusy(true); setError("");
    try { await onSave(draft); setMessage("Settings saved. Workspace and access changes apply to the next task."); }
    catch (e) { setError(e.message); }
    finally { setBusy(false); }
  }
  async function browse() {
    const result = await window.asrar?.chooseWorkspace?.();
    if (result) change("workspace", result);
  }
  return <div className="panel settings-page"><div className="panel-header"><div className="eyebrow">MAKE IT YOURS</div><h1>Settings</h1><p>Your workspace, your preferred models, your controls.</p></div><form className="panel-body" onSubmit={save}>
    <Appearance {...appearanceProps} preferredMode={preferences?.theme} />
    <section className="connection-card"><h2>Workspace & access</h2><p>Subscription tasks run in the selected folder. Start a new chat after changing workspaces.</p>
      <label className="field-label">Workspace folder<div className="inline-field"><input value={draft.workspace} onChange={e => change("workspace", e.target.value)} required />{window.asrar?.chooseWorkspace && <button type="button" className="secondary-btn" onClick={browse}>Browse…</button>}</div></label>
      <p className="field-help">Asrār does not ask before running tools or accessing files. The selected folder sets the starting location; the connected model runtime and operating system may still enforce their own limits.</p>
    </section>
    <details className="connection-card settings-group">
      <summary className="settings-group-summary"><span><strong>Models & instructions</strong><small>Runtime, preferred model & custom guidance</small></span><Icon name="chevron" size={16} /></summary>
      <div className="settings-group-body">
        <label className="field-label">Default connection<select value={draft.runtime} onChange={e => change("runtime", e.target.value)}><option value="codex">ChatGPT subscription · Codex</option><option value="claude">Claude subscription · Claude Code</option><option value="muse">Meta account · Muse Code</option><option value="kimi">Kimi account · Kimi Code</option><option value="api">Local models + optional paid APIs</option></select></label>
        {draft.runtime === "codex" && <label className="field-label">Default Codex model<select value={draft.codex_model || ""} onChange={e => { change("codex_model", e.target.value || null); change("reasoning_effort", null); }}><option value="">Account default</option>{draft.codex_model && !models.some(m => (m.model || m.id) === draft.codex_model) && <option value={draft.codex_model}>{draft.codex_model} (reconnect to check)</option>}{models.map(m => <option key={m.id} value={m.model || m.id}>{m.displayName || m.model}</option>)}</select></label>}
        {draft.runtime === "muse" && <label className="field-label">Default Muse model<select value={draft.muse_model || ""} onChange={e => { change("muse_model", e.target.value || null); change("muse_effort", null); }}><option value="">Account default</option>{draft.muse_model && !museModels.some(m => m.id === draft.muse_model) && <option value={draft.muse_model}>{draft.muse_model} (refresh account to check)</option>}{museModels.map(m => <option key={m.id} value={m.id}>{m.displayName}</option>)}</select></label>}
        {draft.runtime === "claude" && <label className="field-label">Default Claude model<select value={draft.claude_model || ""} onChange={e => { change("claude_model", e.target.value || null); change("claude_effort", null); }}><option value="">Account default</option>{draft.claude_model && !claudeModels.some(m => m.id === draft.claude_model) && <option value={draft.claude_model}>{draft.claude_model} (reconnect to check)</option>}{claudeModels.map(m => <option key={m.id} value={m.id}>{m.displayName}</option>)}</select></label>}
        {draft.runtime === "kimi" && <label className="field-label">Default Kimi model<select value={draft.kimi_model || ""} onChange={e => change("kimi_model", e.target.value || null)}><option value="">Account default</option>{draft.kimi_model && !kimiModels.some(m => m.id === draft.kimi_model) && <option value={draft.kimi_model}>{draft.kimi_model} (refresh account to check)</option>}{kimiModels.map(m => <option key={m.id} value={m.id}>{m.displayName}</option>)}</select></label>}
        <p className="field-help">Web and network access are enabled for Asrār tasks. Connected runtimes or the operating system may apply their own policies.</p>
        <label className="field-label">Custom instructions<textarea rows="5" maxLength={12000} placeholder="How should Asrār approach your work?" value={draft.instructions} onChange={e => change("instructions", e.target.value)} /></label><p className="field-help">Applied to agent tasks, including local-model requests. Avoid including passwords or API keys.</p>
      </div>
    </details>
    <details className="connection-card settings-group">
      <summary className="settings-group-summary"><span><strong>Appearance & interaction</strong><small>Assistant name, activity & keyboard behavior</small></span><Icon name="chevron" size={16} /></summary>
      <div className="settings-group-body"><label className="field-label">Assistant name<input value={draft.agent_name} maxLength={40} required onChange={e => change("agent_name", e.target.value)} /></label><label className="check-row"><input type="checkbox" checked={draft.show_activity} onChange={e => change("show_activity", e.target.checked)} /><span>Show task activity, routing, and timing</span></label><label className="check-row"><input type="checkbox" checked={draft.enter_to_send} onChange={e => change("enter_to_send", e.target.checked)} /><span>Enter sends messages<small>Shift+Enter adds a new line. Ctrl/Cmd+Enter always sends.</small></span></label></div>
    </details>
    <div className="settings-save"><button className="primary-btn" disabled={busy}>{busy ? "Saving…" : "Save settings"}</button><span role="status">{message}</span></div>{error && <div className="error-banner" role="alert">{error}</div>}
  </form></div>;
}
