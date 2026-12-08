import { useEffect, useState } from "react";
import Appearance from "./Appearance";
import Icon from "./Icon";
import { PERMISSION_MODES, permissionMode } from "../permissions";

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
    try { await onSave(draft); setMessage("Saved"); }
    catch (e) { setError(e.message); }
    finally { setBusy(false); }
  }
  async function browse() {
    const result = await window.asrar?.chooseWorkspace?.();
    if (result) change("workspace", result);
  }
  return <div className="panel settings-page"><div className="panel-header"><h1>Settings</h1></div><form className="panel-body" onSubmit={save}>
    <Appearance {...appearanceProps} preferredMode={preferences?.theme} />
    <section className="connection-card"><h2>Workspace</h2>
      <label className="field-label">Workspace folder<div className="inline-field"><input value={draft.workspace} onChange={e => change("workspace", e.target.value)} required />{window.asrar?.chooseWorkspace && <button type="button" className="secondary-btn" onClick={browse}>Browse…</button>}</div></label>
    </section>
    <details className="connection-card settings-group">
      <summary className="settings-group-summary"><strong>Models & instructions</strong><Icon name="chevron" size={16} /></summary>
      <div className="settings-group-body">
        <label className="field-label">Runtime<select value={draft.runtime} onChange={e => change("runtime", e.target.value)}><option value="codex">ChatGPT</option><option value="claude">Claude</option><option value="muse">Muse</option><option value="kimi">Kimi</option><option value="api">API</option></select></label>
        {draft.runtime === "codex" && <label className="field-label">Default Codex model<select value={draft.codex_model || ""} onChange={e => { change("codex_model", e.target.value || null); change("reasoning_effort", null); }}><option value="">Account default</option>{draft.codex_model && !models.some(m => (m.model || m.id) === draft.codex_model) && <option value={draft.codex_model}>{draft.codex_model} (reconnect to check)</option>}{models.map(m => <option key={m.id} value={m.model || m.id}>{m.displayName || m.model}</option>)}</select></label>}
        {draft.runtime === "muse" && <label className="field-label">Default Muse model<select value={draft.muse_model || ""} onChange={e => { change("muse_model", e.target.value || null); change("muse_effort", null); }}><option value="">Account default</option>{draft.muse_model && !museModels.some(m => m.id === draft.muse_model) && <option value={draft.muse_model}>{draft.muse_model} (refresh account to check)</option>}{museModels.map(m => <option key={m.id} value={m.id}>{m.displayName}</option>)}</select></label>}
        {draft.runtime === "claude" && <label className="field-label">Default Claude model<select value={draft.claude_model || ""} onChange={e => { change("claude_model", e.target.value || null); change("claude_effort", null); }}><option value="">Account default</option>{draft.claude_model && !claudeModels.some(m => m.id === draft.claude_model) && <option value={draft.claude_model}>{draft.claude_model} (reconnect to check)</option>}{claudeModels.map(m => <option key={m.id} value={m.id}>{m.displayName}</option>)}</select></label>}
        {draft.runtime === "kimi" && <label className="field-label">Default Kimi model<select value={draft.kimi_model || ""} onChange={e => change("kimi_model", e.target.value || null)}><option value="">Account default</option>{draft.kimi_model && !kimiModels.some(m => m.id === draft.kimi_model) && <option value={draft.kimi_model}>{draft.kimi_model} (refresh account to check)</option>}{kimiModels.map(m => <option key={m.id} value={m.id}>{m.displayName}</option>)}</select></label>}
        <label className="field-label">Custom instructions<textarea rows="5" maxLength={12000} placeholder="Optional" value={draft.instructions} onChange={e => change("instructions", e.target.value)} /></label>
      </div>
    </details>
    <details className="connection-card settings-group">
      <summary className="settings-group-summary"><strong>Agent permissions & safety</strong><Icon name="chevron" size={16} /></summary>
      <div className="settings-group-body">
        <p className="field-help">For API models run by Asrār. ChatGPT, Claude, Kimi and Muse connections follow their own app's approval rules.</p>
        <fieldset className="permission-modes">
          <legend className="field-label">Permission mode</legend>
          {PERMISSION_MODES.map(mode => <label key={mode.value} className="check-row"><input type="radio" name="permission_mode" value={mode.value} checked={permissionMode(draft.permission_mode).value === mode.value} onChange={() => change("permission_mode", mode.value)} /><span>{mode.label}<small>{mode.description}</small></span></label>)}
        </fieldset>
        <label className="check-row"><input type="checkbox" checked={draft.checkpoints !== false} onChange={e => change("checkpoints", e.target.checked)} /><span>Snapshot files before the agent changes them<small>Lets you restore a turn's files from the chat, or with Undo. Snapshots stay in Asrār's data folder.</small></span></label>
        <label className="check-row"><input type="checkbox" checked={draft.command_network !== false} onChange={e => change("command_network", e.target.checked)} /><span>Allow network access in the command sandbox<small>Applies to commands sandboxed in Read only and Workspace modes. Turn off to block downloads and web requests from them.</small></span></label>
      </div>
    </details>
    <details className="connection-card settings-group">
      <summary className="settings-group-summary"><strong>Appearance & interaction</strong><Icon name="chevron" size={16} /></summary>
      <div className="settings-group-body"><label className="field-label">Assistant name<input value={draft.agent_name} maxLength={40} required onChange={e => change("agent_name", e.target.value)} /></label><label className="check-row"><input type="checkbox" checked={draft.show_activity} onChange={e => change("show_activity", e.target.checked)} /><span>Show task activity, routing, and timing</span></label><label className="check-row"><input type="checkbox" checked={draft.enter_to_send} onChange={e => change("enter_to_send", e.target.checked)} /><span>Enter sends messages<small>Shift+Enter adds a new line. Ctrl/Cmd+Enter always sends.</small></span></label></div>
    </details>
    <div className="settings-save"><button className="primary-btn" disabled={busy}>{busy ? "Saving…" : "Save settings"}</button><span role="status">{message}</span></div>{error && <div className="error-banner" role="alert">{error}</div>}
  </form></div>;
}
