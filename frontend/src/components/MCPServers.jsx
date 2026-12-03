import { useEffect, useState } from "react";
import { api } from "../api";

const EMPTY_FORM = {
  name: "",
  transport: "stdio",
  url: "",
  auth: "none",
  tokenEnv: "",
  command: "",
  args: "",
  cwd: "",
  environmentKeys: "",
};

function lines(value) {
  return value.split(/\r?\n/).map(item => item.trim()).filter(Boolean);
}

async function openAuthorizationPage(url) {
  if (window.asrar?.openExternal) {
    await window.asrar.openExternal(url);
    return;
  }
  window.open(url, "_blank", "noopener,noreferrer");
}

export default function MCPServers() {
  const [servers, setServers] = useState([]);
  const [form, setForm] = useState(EMPTY_FORM);
  const [loading, setLoading] = useState(true);
  const [saving, setSaving] = useState(false);
  const [workingServer, setWorkingServer] = useState("");
  const [tests, setTests] = useState({});
  const [authStatus, setAuthStatus] = useState({});
  const [message, setMessage] = useState("");
  const [error, setError] = useState("");

  async function refresh() {
    setError("");
    try {
      const result = await api("/connections/mcp");
      setServers(result.servers || []);
      const oauthServers = (result.servers || []).filter(server => server.auth === "oauth");
      const statuses = await Promise.all(oauthServers.map(async server => {
        try {
          return [server.name, await api(`/connections/mcp/${encodeURIComponent(server.name)}/authorization`)];
        } catch (e) {
          return [server.name, { status: "error", reason: e.message }];
        }
      }));
      setAuthStatus(Object.fromEntries(statuses));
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
          transport: form.transport,
          url: form.transport === "stdio" ? null : form.url.trim(),
          auth: form.transport === "stdio" ? "none" : form.auth,
          token_env: form.auth === "bearer_env" ? form.tokenEnv.trim() : null,
          command: form.transport === "stdio" ? form.command.trim() : null,
          args: lines(form.args),
          cwd: form.cwd.trim() || null,
          environment_keys: lines(form.environmentKeys),
        },
      });
      setServers(result.servers || []);
      setTests({});
      setForm(EMPTY_FORM);
      setMessage("Server saved. It will connect when tested or when a task requests MCP tools.");
      await refresh();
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

  async function authorizeServer(name) {
    setWorkingServer(name);
    setError("");
    try {
      const result = await api(`/connections/mcp/${encodeURIComponent(name)}/authorize`, { method: "POST" });
      setAuthStatus(old => ({ ...old, [name]: result }));
      if (result.authorization_url) {
        await openAuthorizationPage(result.authorization_url);
      }
      for (let attempt = 0; attempt < 300; attempt += 1) {
        await new Promise(resolve => setTimeout(resolve, 1000));
        const status = await api(`/connections/mcp/${encodeURIComponent(name)}/authorization`);
        setAuthStatus(old => ({ ...old, [name]: status }));
        if (status.authorization_url && !result.authorization_url) {
          result.authorization_url = status.authorization_url;
          await openAuthorizationPage(status.authorization_url);
        }
        if (!["pending", "awaiting_authorization"].includes(status.status)) break;
      }
    } catch (e) {
      setAuthStatus(old => ({ ...old, [name]: { status: "error", reason: e.message } }));
    } finally {
      setWorkingServer("");
    }
  }

  async function revokeAuthorization(name) {
    setWorkingServer(name);
    try {
      const result = await api(`/connections/mcp/${encodeURIComponent(name)}/authorization`, { method: "DELETE" });
      setAuthStatus(old => ({ ...old, [name]: result }));
      setMessage(`Removed saved authorization for "${name}".`);
    } catch (e) {
      setError(e.message);
    } finally {
      setWorkingServer("");
    }
  }

  async function cancelAuthorization(name) {
    try {
      const result = await api(`/connections/mcp/${encodeURIComponent(name)}/authorization/cancel`, { method: "POST" });
      setAuthStatus(old => ({ ...old, [name]: result }));
    } catch (e) {
      setError(e.message);
    }
  }

  async function removeServer(name) {
    if (!window.confirm(`Remove "${name}" and its saved MCP authorization from Asrar? This will not uninstall the server.`)) return;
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
      setAuthStatus(old => {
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

  const localTransport = form.transport === "stdio";

  return <div className="panel mcp-page">
    <div className="panel-header">
      <h1>MCP servers</h1>
      <p>Connect trusted local and remote tools through the Model Context Protocol.</p>
    </div>
    <div className="panel-body">
      <section className="connection-card mcp-notice">
        <h2>How connections work</h2>
        <p>Servers connect only when tested or when a task requests MCP tools. Stdio servers run as your operating-system user; remote servers connect over HTTPS.</p>
        <p>OAuth starts only when you choose Authorize. Tokens are stored locally and are never returned to the UI. For bearer-token auth, provide an environment-variable name, not the secret itself.</p>
      </section>

      {error && <div className="error-banner" role="alert">{error}</div>}
      {message && <div className="notice mcp-success" role="status">{message}</div>}

      <section className="connection-card">
        <div className="section-heading">
          <div><h2>Configured servers</h2><p>Discover tools, resources, and prompts when a server supports them.</p></div>
          <button type="button" className="secondary-btn" onClick={refresh} disabled={loading || !!workingServer}>Refresh</button>
        </div>
        {loading ? <p role="status">Loading MCP configuration…</p> :
          servers.length === 0 ? <div className="mcp-empty">
            <strong>No MCP servers configured</strong>
            <span>Add a trusted stdio or remote server below. Asrar connects on demand.</span>
          </div> :
            <div className="mcp-server-list">
              {servers.map(server => {
                const test = tests[server.name];
                const authorization = authStatus[server.name];
                return <article className="mcp-server-row" key={server.name}>
                  <div className="mcp-server-info">
                    <div className="mcp-server-heading">
                      <h3>{server.name}</h3>
                      <span className="connection-status">{server.transport.replace("_", " ")} · {server.auth}</span>
                    </div>
                    {server.url && <p className="mcp-endpoint">{server.url}</p>}
                    {server.environment_keys.length > 0 &&
                      <p>Environment references: {server.environment_keys.join(", ")}</p>}
                    {server.auth === "oauth" && <p role="status">
                      Authorization: {authorization?.status || "checking"}
                      {authorization?.reason ? ` (${authorization.reason})` : ""}
                    </p>}
                    {test?.status === "testing" && <p role="status">Connecting and checking MCP capabilities…</p>}
                    {test?.status === "connected" && <p className="mcp-test-success" role="status">
                      Tools: {test.tools.length ? test.tools.join(", ") : "none"} · Resources: {test.resources_available ? "available" : "not supported"} · Prompts: {test.prompts_available ? "available" : "not supported"}
                    </p>}
                    {test?.status === "authorization_required" &&
                      <p className="mcp-test-error" role="alert">Authorize this server before testing or using its tools.</p>}
                    {(test?.status === "unavailable" || test?.status === "error") &&
                      <p className="mcp-test-error" role="alert">Test failed: {test.reason || "The server could not be reached."}</p>}
                  </div>
                  <div className="mcp-server-actions">
                    {server.auth === "oauth" && (authorization?.status === "pending" || authorization?.status === "awaiting_authorization"
                      ? <button type="button" className="secondary-btn"
                        onClick={() => cancelAuthorization(server.name)}>Cancel authorization</button>
                      : authorization?.status !== "authorized"
                        ? <button type="button" className="secondary-btn" disabled={!!workingServer}
                          onClick={() => authorizeServer(server.name)}>Authorize</button>
                        : <button type="button" className="secondary-btn" disabled={!!workingServer}
                          onClick={() => revokeAuthorization(server.name)}>Forget authorization</button>)}
                    <button type="button" className="secondary-btn" disabled={!!workingServer}
                      onClick={() => testServer(server.name)}>Test</button>
                    <button type="button" className="secondary-btn" disabled={!!workingServer}
                      onClick={() => removeServer(server.name)}>Remove</button>
                  </div>
                </article>;
              })}
            </div>}
      </section>

      <form className="connection-card mcp-form" onSubmit={addServer}>
        <h2>Add an MCP server</h2>
        <div className="mcp-form-grid">
          <label className="field-label">Server name
            <input value={form.name} onChange={event => change("name", event.target.value)}
              pattern="[A-Za-z0-9][A-Za-z0-9_-]{0,40}" maxLength={41} required
              placeholder="my-tools" autoComplete="off" />
          </label>
          <label className="field-label">Transport
            <select value={form.transport} onChange={event => change("transport", event.target.value)}>
              <option value="stdio">Local process (stdio)</option>
              <option value="streamable_http">Remote (Streamable HTTP)</option>
              <option value="sse">Remote (legacy SSE)</option>
            </select>
          </label>
          {localTransport ? <>
            <label className="field-label">Command
              <input value={form.command} onChange={event => change("command", event.target.value)}
                maxLength={512} required placeholder="node" autoComplete="off" />
            </label>
            <label className="field-label">Arguments <span className="field-help">One argument per line; passed without a shell.</span>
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
              <span className="field-help">One name per line; values come from Asrar's local environment.</span>
            </label>
          </> : <>
            <label className="field-label">Server URL
              <input type="url" value={form.url} onChange={event => change("url", event.target.value)}
                maxLength={2048} required placeholder="https://mcp.example.com/mcp" />
              <span className="field-help">HTTPS required; HTTP is limited to localhost.</span>
            </label>
            <label className="field-label">Authentication
              <select value={form.auth} onChange={event => change("auth", event.target.value)}>
                <option value="none">None</option>
                <option value="oauth">OAuth 2.0 (authorize in Asrar)</option>
                <option value="bearer_env">Bearer token from environment</option>
              </select>
            </label>
            {form.auth === "bearer_env" && <label className="field-label">Token environment variable
              <input value={form.tokenEnv} onChange={event => change("tokenEnv", event.target.value)}
                pattern="[A-Za-z_][A-Za-z0-9_]*" required placeholder="MCP_ACCESS_TOKEN" />
              <span className="field-help">Asrar reads this value locally; it is never saved in MCP config.</span>
            </label>}
          </>}
        </div>
        <div className="mcp-form-footer">
          <button type="submit" className="primary-btn" disabled={saving}>{saving ? "Saving…" : "Add server"}</button>
        </div>
      </form>
    </div>
  </div>;
}
