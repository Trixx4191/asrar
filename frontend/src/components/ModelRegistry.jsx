import { useState, useEffect } from "react";
import Icon from "./Icon";

const API = "http://127.0.0.1:8000";
// Per-model reasoning effort; each provider receives it in its own format.
const EFFORTS = [["", "Default"], ["off", "Off"], ["low", "Low"], ["medium", "Medium"], ["high", "High"], ["xhigh", "Extra high"], ["max", "Max"]];

export default function ModelRegistry() {
  const [models, setModels] = useState([]);
  const [lookupVal, setLookupVal] = useState("");
  const [lookupStatus, setLookupStatus] = useState("");
  const [loading, setLoading] = useState(false);
  const [provider, setProvider] = useState("");
  const [apiBase, setApiBase] = useState("");
  const [apiKeyEnv, setApiKeyEnv] = useState("");
  const [protocol, setProtocol] = useState("openai_compatible");
  const [testing, setTesting] = useState(null);
  const [providerOptions, setProviderOptions] = useState({});
  const selfHostedModels = models.filter(model => model.small_model === true);
  const apiModels = models.filter(model => model.small_model !== true);

  async function fetchModels() {
    try {
      const r = await fetch(`${API}/models`);
      if (!r.ok) throw new Error(`Could not load models (${r.status})`);
      const d = await r.json();
      setModels(d.models || []);
    } catch (error) {
      setLookupStatus(`Error: ${error.message}`);
    }
  }

  useEffect(() => { fetchModels(); }, []);
  useEffect(() => {
    fetch(`${API}/models/providers`).then(r => r.json()).then(d => setProviderOptions(d.providers || {})).catch(() => {});
  }, []);

  async function testModel(key) {
    setTesting(key);
    try {
      const r = await fetch(`${API}/models/${encodeURIComponent(key)}/test`, { method: "POST" });
      const d = await r.json();
      if (!r.ok) throw new Error(d.detail || "Connection test failed");
      setLookupStatus(`Ready · ${d.message || key}`);
      await fetchModels();
    } catch (e) { setLookupStatus(`Error: ${e.message}`); }
    finally { setTesting(null); }
  }

  async function toggleModel(key, current) {
    try {
      const response = await fetch(`${API}/models/${encodeURIComponent(key)}/toggle`, {
        method: "PATCH",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ enabled: !current }),
      });
      if (!response.ok) throw new Error(`Could not update model (${response.status})`);
      await fetchModels();
    } catch (error) { setLookupStatus(`Error: ${error.message}`); }
  }

  async function setEffort(key, value) {
    try {
      const response = await fetch(`${API}/models/${encodeURIComponent(key)}`, {
        method: "PATCH",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ reasoning_effort: value }),
      });
      const data = await response.json().catch(() => ({}));
      if (!response.ok) throw new Error(typeof data.detail === "string" ? data.detail : `Could not update model (${response.status})`);
      await fetchModels();
    } catch (error) { setLookupStatus(`Error: ${error.message}`); }
  }

  async function removeModel(key) {
    if (!confirm(`Remove model "${key}"?`)) return;
    try {
      const response = await fetch(`${API}/models/${encodeURIComponent(key)}`, { method: "DELETE" });
      if (!response.ok) throw new Error(`Could not remove model (${response.status})`);
      await fetchModels();
    } catch (error) { setLookupStatus(`Error: ${error.message}`); }
  }

  async function lookupModel() {
    if (!lookupVal.trim()) return;
    setLoading(true);
    setLookupStatus("Looking up model...");
    try {
      const r = await fetch(`${API}/models/lookup`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ name_or_url: lookupVal.trim(),
          ...(provider && { provider }),
          ...(provider === "custom" && { protocol,
            ...(apiBase && { api_base: apiBase }), ...(apiKeyEnv && { api_key_env: apiKeyEnv }),
          }),
        }),
      });
      const d = await r.json();
      if (d.success) {
        const validation = d.model.validation || {};
        setLookupStatus(`${validation.ready ? "Ready" : "Added"} · ${d.model.display_name}`);
        setLookupVal("");
        fetchModels();
      } else {
        setLookupStatus(d.detail || "Could not register model. Check its exact ID and provider.");
      }
    } catch (e) {
      setLookupStatus(`Error: ${e.message}`);
    } finally {
      setLoading(false);
    }
  }

  function renderModel(m) {
    const context = `${(m.context_window / 1000).toFixed(0)}k`;
    return (
      <div key={m.key} className={`model-card ${m.enabled === false ? "disabled" : ""}`}>
        <Icon name={m.small_model ? "models" : "connections"} size={21} className="model-provider-icon" />
        <div className="model-card-info">
          <div className="model-card-name">{m.display_name}</div>
          <div className="model-card-meta">{`${m.provider} · ${context} · ${m.validation?.status || "untested"}`}</div>
          <div className="model-card-meta">{m.configured ? "Key set" : `Set ${m.api_key_env || "provider key"} in .env`}</div>
          {m.validation?.message && <div className="model-card-meta">{m.validation.message}</div>}
          <div className="model-card-tags">
            {(m.strengths || []).slice(0, 3).map(s => <span key={s} className="tag">{s.replace("_", " ")}</span>)}
          </div>
          <label className="model-effort">Thinking
            <select value={m.reasoning_effort || ""} onChange={e => setEffort(m.key, e.target.value)} title="How much the model reasons before answering">
              {EFFORTS.map(([value, label]) => <option key={value} value={value}>{label}</option>)}
              {m.reasoning_effort && !EFFORTS.some(([value]) => value === m.reasoning_effort) && <option value={m.reasoning_effort}>{m.reasoning_effort}</option>}
            </select>
          </label>
        </div>
        <div className="model-card-actions">
          <button className="primary-btn" disabled={testing !== null} onClick={() => testModel(m.key)}>{testing === m.key ? "Testing…" : "Test"}</button>
          <button className={`toggle-btn ${m.enabled !== false ? "active" : ""}`} onClick={() => toggleModel(m.key, m.enabled !== false)}>{m.enabled !== false ? "on" : "off"}</button>
          <button className="remove-btn" onClick={() => removeModel(m.key)} aria-label={`Remove ${m.display_name}`}><Icon name="close" size={15} /></button>
        </div>
      </div>
    );
  }

  return (
    <div className="panel">
      <div className="panel-header">
        <div className="panel-title">Models</div>
        <div className="panel-subtitle">{models.length}</div>
      </div>

      <div className="panel-body">
        {lookupStatus && <div className={lookupStatus.startsWith("Error:") ? "error-banner" : "model-registry-status"} role={lookupStatus.startsWith("Error:") ? "alert" : "status"}>{lookupStatus}</div>}
        <details className="registry-group" open>
          <summary><span><strong>Self-hosted</strong></span><span className="registry-count">{selfHostedModels.length}</span><Icon name="chevron" size={16} /></summary>
          {selfHostedModels.length ? selfHostedModels.map(renderModel) : <p className="empty-state">No self-hosted models.</p>}
        </details>
        <details className="registry-group">
          <summary><span><strong>API</strong></span><span className="registry-count">{apiModels.length}</span><Icon name="chevron" size={16} /></summary>
          {apiModels.length ? apiModels.map(renderModel) : <p className="empty-state">No API models.</p>}
        </details>
        <details className="registry-group">
          <summary><span><strong>Add model</strong></span><Icon name="chevron" size={16} /></summary>
          <div className="add-model-box">
          <h4>Add model</h4>
          <input
            className="add-model-input"
            placeholder="Model ID or URL"
            value={lookupVal}
            onChange={e => setLookupVal(e.target.value)}
            onKeyDown={e => e.key === "Enter" && lookupModel()}
          />
          <select className="model-select" aria-label="Model provider" value={provider} onChange={e => setProvider(e.target.value)}>
            <option value="">Detect provider</option>
            {Object.keys(providerOptions).map(name => <option key={name} value={name}>{name}</option>)}
            <option value="custom">Custom endpoint</option>
          </select>
          {provider === "custom" && <>
            <input aria-label="API base URL" placeholder="https://your-provider.example/v1" value={apiBase} onChange={e => setApiBase(e.target.value)} />
            <input aria-label="API key environment variable name" placeholder="CUSTOM_API_KEY (variable name only)" value={apiKeyEnv} onChange={e => setApiKeyEnv(e.target.value)} />
            <select aria-label="API protocol" value={protocol} onChange={e => setProtocol(e.target.value)}>
              <option value="openai_compatible">OpenAI compatible</option>
              <option value="anthropic">Anthropic Messages</option>
              <option value="google">Google Generate Content</option>
            </select>
          </>}
          <p style={{ fontSize: 12, color: "var(--text-muted)" }}>Tests may use provider credits.</p>
          <button className="primary-btn" onClick={lookupModel} disabled={loading || !lookupVal.trim()}>
            {loading ? "Looking up…" : "Add model"}
          </button>
        </div>
        </details>
      </div>
    </div>
  );
}
