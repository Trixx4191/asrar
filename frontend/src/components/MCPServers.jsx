import { useEffect, useState } from "react";
import { api } from "../api";

const EMPTY_FORM = {
  name: "",
  command: "",
  args: "",
  cwd: "",
  environmentKeys: "",
};

function lines(value) {
  return value.split(/\r?\n/).map(item => item.trim()).filter(Boolean);
}

export default function MCPServers() {
  const [servers, setServers] = useState([]);
  const [form, setForm] = useState(EMPTY_FORM);
  const [loading, setLoading] = useState(true);
  const [saving, setSaving] = useState(false);
  const [workingServer, setWorkingServer] = useState("");
  const [tests, setTests] = useState({});
  const [message, setMessage] = useState("");
  const [error, setError] = useState("");

  async function refresh() {
    setError("");
    try {
      const result = await api("/connections/mcp");
      setServers(result.servers || []);
    } catch (e) {
      setError(e.message);
    } finally {
      setLoading(false);
    }
  }

  useEffect(() => { refresh(); }, []);

  function change(key, value) {
    setForm(old => ({ ...old, [key]: value }));
    setMessage("");
  }

  async function addServer(event) {
    event.preventDefault();
    setSaving(true);
    setError("");
    setMessage("");
    try {
      const result = await api("/connections/mcp", {
        method: "POST",
        body: {
          name: form.name.trim(),
          command: form.command.trim(),
          args: lines(form.args),
          cwd: form.cwd.trim() || null,
          environment_keys: lines(form.environmentKeys),
        },
      });
      setServers(result.servers || []);
      setTests({});
      setForm(EMPTY_FORM);
      setMessage("Server saved. It will start when tested or when a task requests MCP tools.");
    } catch (e) {
      setError(e.message);
    } finally {
      setSaving(false);
    }
  }

  async function testServer(name) {
    setWorkingServer(name);
    setError("");
    setTests(old => ({ ...old, [name]: { status: "testing" } }));
    try {
      const result = await api(`/connections/mcp/${encodeURIComponent(name)}/test`, { method: "POST" });
      setTests(old => ({ ...old, [name]: result }));
    } catch (e) {
      setTests(old => ({ ...old, [name]: { status: "error", reason: e.message } }));
    } finally {
      setWorkingServer("");
    }
  }

  async function removeServer(name) {
    if (!window.confirm(`Remove the local configuration for "${name}"? This will not uninstall the server.`)) return;
    setWorkingServer(name);
    setError("");
    setMessage("");
    try {
      const result = await api(`/connections/mcp/${encodeURIComponent(name)}`, { method: "DELETE" });
      setServers(result.servers || []);
      setTests(old => {
        const next = { ...old };
        delete next[name];
        return next;
      });
      setMessage(`Removed "${name}" from Asrar's MCP configuration.`);
    } catch (e) {
      setError(e.message);
    } finally {
      setWorkingServer("");
    }
  }

  return <div className="panel mcp-page">
    <div className="panel-header">
      <h1>MCP servers</h1>
      <p>Connect trusted local tools to Asrar through the Model Context Protocol.</p>
    </div>
    <div className="panel-body">
      <section className="connection-card mcp-notice">
        <h2>How connections work</h2>
        <p>Configured servers start only when you test them here or ask Asrar to discover MCP tools in a chat. They run as your operating-system user.</p>
        <p>Environment values stay local. Add their variable names below, then set the values in Asrar's environment or local <code>.env</code> file and restart Asrar.</p>
      </section>

      {error && <div className="error-banner" role="alert">{error}</div>}
      {message && <div className="notice mcp-success" role="status">{message}</div>}

      <section className="connection-card">
        <div className="section-heading">
          <div><h2>Configured servers</h2><p>Only configured state is shown here; test a server to verify it and list its tools.</p></div>
          <button type="button" className="secondary-btn" onClick={refresh} disabled={loading || !!workingServer}>Refresh</button>
        </div>
        {loading ? <p role="status">Loading MCP configuration…</p> :
          servers.length === 0 ? <div className="mcp-empty">
            <strong>No MCP servers configured</strong>
            <span>Add a trusted stdio server below. Asrar will expose its tools on demand.</span>
          </div> :
            <div className="mcp-server-list">
              {servers.map(server => {
                const test = tests[server.name];
                return <article className="mcp-server-row" key={server.name}>
                  <div className="mcp-server-info">
                    <div className="mcp-server-heading">
                      <h3>{server.name}</h3>
                      <span className="connection-status">{test?.status === "connected" ? "Test passed" : "Configured · on demand"}</span>
                    </div>
                    <p>{server.environment_keys.length
                      ? `Environment references: ${server.environment_keys.join(", ")}`
                      : "No environment references configured."}</p>
                    {test?.status === "testing" && <p role="status">Starting server and checking its MCP tool list…</p>}
                    {test?.status === "connected" && <p className="mcp-test-success" role="status">
                      {test.tools.length ? `Available tools: ${test.tools.join(", ")}` : "Connected, but this server exposes no tools."}
                    </p>}
                    {(test?.status === "unavailable" || test?.status === "error") &&
                      <p className="mcp-test-error" role="alert">Test failed: {test.reason || "The server could not be reached."}</p>}
                  </div>
                  <div className="mcp-server-actions">
                    <button type="button" className="secondary-btn" disabled={!!workingServer}
                      onClick={() => testServer(server.name)}>
                      {workingServer === server.name && test?.status === "testing" ? "Testing…" : "Test"}
                    </button>
                    <button type="button" className="secondary-btn" disabled={!!workingServer}
                      onClick={() => removeServer(server.name)}>Remove</button>
                  </div>
                </article>;
              })}
            </div>}
      </section>

      <form className="connection-card mcp-form" onSubmit={addServer}>
        <h2>Add a stdio server</h2>
        <p>Use an executable and separate arguments; Asrar does not pass this through a shell.</p>
        <div className="mcp-form-grid">
          <label className="field-label">Server name
            <input value={form.name} onChange={event => change("name", event.target.value)}
              pattern="[A-Za-z0-9][A-Za-z0-9_-]{0,40}" maxLength={41} required
              placeholder="my-tools" autoComplete="off" />
          </label>
          <label className="field-label">Command
            <input value={form.command} onChange={event => change("command", event.target.value)}
              maxLength={512} required placeholder="node" autoComplete="off" />
          </label>
          <label className="field-label">Arguments <span className="field-help">One argument per line; leave blank if none.</span>
            <textarea rows="4" value={form.args} onChange={event => change("args", event.target.value)}
              placeholder={"/path/to/server.js\n--mode\nlocal"} />
          </label>
          <label className="field-label">Working directory <span className="field-help">Optional. Must already exist.</span>
            <input value={form.cwd} onChange={event => change("cwd", event.target.value)}
              placeholder="/path/to/project" autoComplete="off" />
          </label>
          <label className="field-label mcp-env-field">Environment variable names
            <textarea rows="3" value={form.environmentKeys}
              onChange={event => change("environmentKeys", event.target.value)}
              placeholder={"SERVICE_TOKEN\nANOTHER_KEY"} />
            <span className="field-help">One name per line. Values are read from Asrar's local environment and are never sent back to this UI.</span>
          </label>
        </div>
        <div className="mcp-form-footer">
          <button type="submit" className="primary-btn" disabled={saving}>{saving ? "Saving…" : "Add server"}</button>
        </div>
      </form>
    </div>
  </div>;
}
