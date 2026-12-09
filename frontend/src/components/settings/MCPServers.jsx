import { useCallback, useEffect, useRef, useState } from "react";
import Icon from "../Icon";
import { Button, IconButton, Spinner, StatusPill, Tile } from "../ui/Controls";
import { Cell, FieldCell, Group, TextAreaCell } from "../ui/List";
import { MenuSelect } from "../ui/Menu";
import { useConfirm } from "../ui/Sheet";
import { useToast } from "../ui/Toast";
import { DetailHead, SettingsPage, SubStack, sleep, useSubPages } from "./Page";
import { api } from "../../api";

const TRANSPORTS = [
  { value: "stdio", label: "Local process", sub: "stdio" },
  { value: "streamable_http", label: "Remote", sub: "Streamable HTTP" },
  { value: "sse", label: "Remote (legacy)", sub: "Server-sent events" },
];
const AUTH = [
  { value: "none", label: "None" },
  { value: "oauth", label: "OAuth 2.0", sub: "Authorize in Asrār" },
  { value: "bearer_env", label: "Bearer token", sub: "From an environment variable" },
];
const AUTH_LABELS = { none: "No sign-in", oauth: "OAuth", bearer_env: "Bearer token", auto: "OAuth if required", headers: "Headers from the plugin" };
const usesOAuth = server => server.auth === "oauth" || server.auth === "auto";
const AUTH_STATES = {
  authorized: { label: "Authorized", color: "var(--green)" },
  pending: { label: "Waiting…", color: "var(--orange)" },
  awaiting_authorization: { label: "Waiting for you", color: "var(--orange)" },
  unauthorized: { label: "Not authorized", color: "var(--gray)" },
  not_authorized: { label: "Not authorized", color: "var(--gray)" },
  error: { label: "Error", color: "var(--red)" },
};
const EMPTY_FORM = { name: "", transport: "stdio", url: "", auth: "none", tokenEnv: "", command: "", args: "", cwd: "", environmentKeys: "" };
const lines = value => value.split(/\r?\n/).map(item => item.trim()).filter(Boolean);
const isRemote = server => server.transport !== "stdio";
const authState = status => AUTH_STATES[status?.status] || (status?.status ? { label: status.status.replace(/_/g, " "), color: "var(--gray)" } : { label: "Checking…", color: "var(--gray)" });

// The authorization page may be on the server's own host, so this does not
// insist on https the way other links do.
async function openAuthorizationPage(url) {
  if (window.asrar?.openExternal) { await window.asrar.openExternal(url); return; }
  window.open(url, "_blank", "noopener,noreferrer");
}

function serverStatus(server, test, authorization) {
  if (test?.status === "testing") return { label: "Testing…", color: "var(--orange)" };
  if (test?.status === "connected") return { label: `${test.tools.length} tool${test.tools.length === 1 ? "" : "s"}`, color: "var(--green)" };
  if (test?.status === "authorization_required") return { label: "Needs authorization", color: "var(--orange)" };
  if (test?.status === "unavailable" || test?.status === "error") return { label: "Failed", color: "var(--red)" };
  if (server.error) return { label: "Not configured", color: "var(--orange)" };
  if (server.auth === "oauth" || (server.auth === "auto" && authorization?.status === "authorized")) return authState(authorization);
  return { label: "On demand", color: "var(--gray)" };
}

function ServerList({ servers, loading, tests, authStatus, onOpen, onAdd, onRefresh, working }) {
  return (
    <SettingsPage title="MCP servers" actions={<>
      <IconButton icon="arrow_clockwise" label="Refresh" disabled={loading || !!working} onClick={onRefresh} />
      <IconButton icon="plus" label="Add server" onClick={onAdd} />
    </>}>
      <Group header="Servers" footer="Servers connect only when you test them or a task asks for MCP tools. Local servers run as your user; remote ones connect over HTTPS.">
        {loading && !servers.length && <Cell title="Loading…" tile={<Tile color="var(--gray)"><Spinner label="Loading" /></Tile>} />}
        {!loading && !servers.length && <Cell title="No MCP servers yet" sub="Add a trusted local or remote server to give Asrār more tools." />}
        {servers.map(server => {
          const status = serverStatus(server, tests[server.name], authStatus[server.name]);
          return (
            <Cell key={server.name} icon={isRemote(server) ? "globe" : "terminal"} color={isRemote(server) ? "var(--blue)" : "var(--gray)"}
              title={server.plugin ? `${server.plugin_server} · ${server.plugin.split("@")[0]}` : server.name}
              sub={server.error || (isRemote(server) ? server.url : [server.command, ...(server.args || [])].filter(Boolean).join(" ") || "Local process")}
              data-nav-key={`mcp:${server.name}`} chevron onClick={() => onOpen(server.name)}>
              <StatusPill color={status.color}>{status.label}</StatusPill>
            </Cell>
          );
        })}
        <Cell icon="plus" color="var(--tint-fill)" title="Add server…" tint data-nav-key="add" onClick={onAdd} />
      </Group>
      <p className="form-note">OAuth starts only when you choose Authorize. Tokens are stored on this computer and never shown here. For bearer tokens, give the name of an environment variable, not the secret itself.</p>
    </SettingsPage>
  );
}

function TestResult({ test }) {
  if (!test) return null;
  if (test.status === "testing") return <Cell title="Connecting and checking capabilities…" tile={<Tile color="var(--orange)"><Spinner label="Testing" /></Tile>} />;
  if (test.status === "connected") {
    return <>
      <Cell title="Connected" tile={<Tile icon="checkmark" color="var(--green)" />}
        sub={`Resources ${test.resources_available ? "available" : "not supported"} · Prompts ${test.prompts_available ? "available" : "not supported"}`} />
      <div className="cell-block">
        <div className="tool-chips" aria-label="Tools">
          {test.tools.length ? test.tools.map(tool => <span key={tool} className="tool-chip mono">{tool}</span>) : <span className="muted">No tools</span>}
        </div>
      </div>
    </>;
  }
  if (test.status === "authorization_required") return <Cell title="Authorize this server before testing or using its tools." tile={<Tile icon="lock_fill" color="var(--orange)" />} />;
  return <Cell title="Test failed" sub={test.reason || "The server could not be reached."} tile={<Tile icon="xmark" color="var(--red)" />} />;
}

function ServerDetail({ server, test, authorization, working, onTest, onAuthorize, onCancelAuthorization, onRevoke, onRemove, onBack }) {
  if (!server) {
    return (
      <SettingsPage title="Server" back={{ label: "MCP servers", onClick: onBack }}>
        <Group><Cell title="This server is no longer configured." /></Group>
      </SettingsPage>
    );
  }
  const remote = isRemote(server);
  const auth = authState(authorization);
  const waiting = authorization?.status === "pending" || authorization?.status === "awaiting_authorization";
  const transport = TRANSPORTS.find(item => item.value === server.transport);
  return (
    <SettingsPage title={server.name} back={{ label: "MCP servers", onClick: onBack }}>
      <DetailHead icon={remote ? "globe" : "terminal"} color={remote ? "var(--blue)" : "var(--gray)"} title={server.name}
        sub={transport ? `${transport.label} · ${transport.sub}` : server.transport} />

      <Group header="Connection">
        {remote
          ? <Cell title="URL" value={server.url} mono className="wrap-val" />
          : <Cell title="Command" value={[server.command, ...(server.args || [])].filter(Boolean).join(" ")} mono className="wrap-val" />}
        {server.cwd && <Cell title="Folder" value={server.cwd} mono className="wrap-val" />}
        {server.environment_keys?.length > 0 && <Cell title="Environment" value={server.environment_keys.join(", ")} mono className="wrap-val" />}
        <Cell title="Sign-in" value={AUTH_LABELS[server.auth] || server.auth} />
        {server.plugin && <Cell title="From plugin" value={server.plugin} mono />}
        {server.error && <Cell title="Problem" value={server.error} className="wrap-val" />}
        {server.auth === "bearer_env" && server.token_env && <Cell title="Token variable" value={server.token_env} mono />}
      </Group>

      {usesOAuth(server) && (
        <Group header="Authorization" footer={waiting ? "Finish in the page that opened. Asrār checks every second for up to five minutes." : authorization?.reason || null}>
          <Cell title="Status" tile={<Tile icon="lock_shield_fill" color={auth.color} />}>
            <StatusPill color={auth.color}>{auth.label}</StatusPill>
          </Cell>
          {waiting
            ? <Cell title="Cancel authorization" destructive onClick={onCancelAuthorization} />
            : authorization?.status !== "authorized"
              ? <Cell title={working === "authorize" ? "Opening…" : "Authorize…"} tint disabled={!!working} onClick={onAuthorize} />
              : <Cell title="Forget authorization" destructive disabled={!!working} onClick={onRevoke} />}
        </Group>
      )}

      <Group header="Test" footer="Connects, lists the server's tools, then disconnects.">
        <TestResult test={test} />
        <Cell title={test?.status === "testing" ? "Testing…" : "Test connection"} tint center disabled={!!working} onClick={onTest} />
      </Group>

      {server.plugin
        ? <p className="form-note">This server comes from the {server.plugin} plugin. Disable the plugin under Plugins to remove it.</p>
        : <Group footer="Removes the server and its saved authorization from Asrār. Nothing is uninstalled.">
          <Cell title="Remove server…" destructive disabled={!!working} onClick={onRemove} />
        </Group>}
    </SettingsPage>
  );
}

function AddServer({ onBack, onAdded }) {
  const [form, setForm] = useState(EMPTY_FORM);
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState("");
  const change = (key, value) => setForm(old => ({ ...old, [key]: value }));
  const local = form.transport === "stdio";

  async function submit(event) {
    event.preventDefault();
    setSaving(true); setError("");
    try {
      const result = await api("/connections/mcp", { method: "POST", body: {
        name: form.name.trim(),
        transport: form.transport,
        url: local ? null : form.url.trim(),
        auth: local ? "none" : form.auth,
        token_env: !local && form.auth === "bearer_env" ? form.tokenEnv.trim() : null,
        command: local ? form.command.trim() : null,
        args: local ? lines(form.args) : [],
        cwd: local ? form.cwd.trim() || null : null,
        environment_keys: local ? lines(form.environmentKeys) : [],
      } });
      onAdded(form.name.trim(), result.servers || []);
    } catch (e) { setError(e.message); }
    finally { setSaving(false); }
  }

  return (
    <SettingsPage title="Add server" back={{ label: "MCP servers", onClick: onBack }}>
      <form onSubmit={submit}>
        <Group footer="Letters, numbers, - and _. Tools appear to the agent as mcp_name_tool.">
          <FieldCell label="Name" value={form.name} onChange={value => change("name", value)} placeholder="my-tools" mono required
            pattern="[A-Za-z0-9][A-Za-z0-9_\-]{0,40}" maxLength={41} autoFocus />
          <Cell title="Transport">
            <MenuSelect label="Transport" value={form.transport} options={TRANSPORTS} onChange={value => change("transport", value)} />
          </Cell>
        </Group>
        {local ? <>
          <Group header="Process" footer="Arguments go one per line and are passed without a shell. The folder must already exist.">
            <FieldCell label="Command" value={form.command} onChange={value => change("command", value)} placeholder="node" mono required maxLength={512} />
            <TextAreaCell label="Arguments" value={form.args} onChange={value => change("args", value)} rows={3} mono placeholder={"/path/to/server.js\n--mode\nlocal"} />
            <FieldCell label="Folder" value={form.cwd} onChange={value => change("cwd", value)} placeholder="Optional" mono />
          </Group>
          <Group header="Environment variables" footer="Names only, one per line. Values come from Asrār's own environment.">
            <TextAreaCell label="Environment variable names" value={form.environmentKeys} onChange={value => change("environmentKeys", value)} rows={2} mono placeholder={"SERVICE_TOKEN\nANOTHER_KEY"} />
          </Group>
        </> : (
          <Group header="Server" footer={form.auth === "bearer_env" ? "Asrār reads the token from this variable when it connects. It is never saved in the MCP config." : "HTTPS is required; plain HTTP works only for localhost."}>
            <FieldCell label="URL" type="url" value={form.url} onChange={value => change("url", value)} placeholder="https://mcp.example.com/mcp" mono required maxLength={2048} />
            <Cell title="Sign-in">
              <MenuSelect label="Sign-in" value={form.auth} options={AUTH} onChange={value => change("auth", value)} />
            </Cell>
            {form.auth === "bearer_env" && (
              <FieldCell label="Token variable" value={form.tokenEnv} onChange={value => change("tokenEnv", value)} placeholder="MCP_ACCESS_TOKEN" mono required pattern="[A-Za-z_][A-Za-z0-9_]*" />
            )}
          </Group>
        )}
        {error && <div className="banner error" role="alert"><Icon name="exclamationmark_circle_fill" /><span className="banner-text">{error}</span></div>}
        <div className="form-actions">
          <Button type="submit" size="lg" busy={saving} disabled={saving}>{saving ? "Saving…" : "Add server"}</Button>
        </div>
      </form>
    </SettingsPage>
  );
}

export default function MCPServers() {
  const toast = useToast();
  const confirm = useConfirm();
  const nav = useSubPages();
  const [servers, setServers] = useState([]);
  const [loading, setLoading] = useState(true);
  const [working, setWorking] = useState("");
  const [tests, setTests] = useState({});
  const [authStatus, setAuthStatus] = useState({});
  const alive = useRef(true);
  useEffect(() => () => { alive.current = false; }, []);

  const refresh = useCallback(async () => {
    try {
      const result = await api("/connections/mcp");
      const list = result.servers || [];
      setServers(list);
      const statuses = await Promise.all(list.filter(usesOAuth).map(async server => {
        try { return [server.name, await api(`/connections/mcp/${encodeURIComponent(server.name)}/authorization`)]; }
        catch (e) { return [server.name, { status: "error", reason: e.message }]; }
      }));
      setAuthStatus(Object.fromEntries(statuses));
    } catch (e) { toast({ text: e.message, tone: "error" }); }
    finally { setLoading(false); }
  }, [toast]);
  useEffect(() => { refresh(); }, [refresh]);

  const path = name => `/connections/mcp/${encodeURIComponent(name)}`;
  const forget = (setter, name) => setter(old => { const next = { ...old }; delete next[name]; return next; });

  async function test(name) {
    setWorking("test");
    setTests(old => ({ ...old, [name]: { status: "testing" } }));
    try { const result = await api(`${path(name)}/test`, { method: "POST" }); setTests(old => ({ ...old, [name]: result })); }
    catch (e) { setTests(old => ({ ...old, [name]: { status: "error", reason: e.message } })); }
    finally { setWorking(""); }
  }

  async function authorize(name) {
    setWorking("authorize");
    try {
      const result = await api(`${path(name)}/authorize`, { method: "POST" });
      setAuthStatus(old => ({ ...old, [name]: result }));
      let openedUrl = result.authorization_url || null;
      if (openedUrl) await openAuthorizationPage(openedUrl);
      for (let attempt = 0; attempt < 300 && alive.current; attempt += 1) {
        await sleep(1000);
        if (!alive.current) break;
        const status = await api(`${path(name)}/authorization`);
        setAuthStatus(old => ({ ...old, [name]: status }));
        if (status.authorization_url && !openedUrl) {
          openedUrl = status.authorization_url;
          await openAuthorizationPage(openedUrl);
        }
        if (!["pending", "awaiting_authorization"].includes(status.status)) {
          if (status.status === "authorized") toast({ text: `${name} is authorized`, tone: "success" });
          break;
        }
      }
    } catch (e) { setAuthStatus(old => ({ ...old, [name]: { status: "error", reason: e.message } })); }
    finally { if (alive.current) setWorking(""); }
  }

  async function revoke(name) {
    setWorking("revoke");
    try {
      const result = await api(`${path(name)}/authorization`, { method: "DELETE" });
      setAuthStatus(old => ({ ...old, [name]: result }));
      toast({ text: `Forgot the authorization for ${name}` });
    } catch (e) { toast({ text: e.message, tone: "error" }); }
    finally { setWorking(""); }
  }

  async function cancelAuthorization(name) {
    try {
      const result = await api(`${path(name)}/authorization/cancel`, { method: "POST" });
      setAuthStatus(old => ({ ...old, [name]: result }));
    }
    catch (e) { toast({ text: e.message, tone: "error" }); }
  }

  async function remove(name) {
    const ok = await confirm({
      title: `Remove ${name}?`, message: "The server and its saved authorization are removed from Asrār. The server itself is not uninstalled.",
      confirmLabel: "Remove server", destructive: true, icon: "trash",
    });
    if (!ok) return;
    setWorking("remove");
    try {
      const result = await api(path(name), { method: "DELETE" });
      setServers(result.servers || []);
      forget(setTests, name);
      forget(setAuthStatus, name);
      nav.pop();
      toast({ text: `Removed ${name}`, icon: "trash" });
    } catch (e) { toast({ text: e.message, tone: "error" }); }
    finally { setWorking(""); }
  }

  const page = nav.current;
  const open = name => nav.push({ id: "detail", key: `mcp:${name}`, name }, `mcp:${name}`);
  return (
    <SubStack nav={nav}>
      {page?.id === "detail" ? (
        <ServerDetail server={servers.find(server => server.name === page.name)} test={tests[page.name]} authorization={authStatus[page.name]}
          working={working} onBack={nav.pop} onTest={() => test(page.name)} onAuthorize={() => authorize(page.name)}
          onCancelAuthorization={() => cancelAuthorization(page.name)} onRevoke={() => revoke(page.name)} onRemove={() => remove(page.name)} />
      ) : page?.id === "add" ? (
        <AddServer onBack={nav.pop} onAdded={(name, list) => {
          setServers(list);
          toast({ text: `Added ${name}. It connects when tested or when a task needs it.`, tone: "success" });
          nav.replace({ id: "detail", key: `mcp:${name}`, name });
          refresh();
        }} />
      ) : (
        <ServerList servers={servers} loading={loading} tests={tests} authStatus={authStatus} working={working}
          onOpen={open} onAdd={() => nav.push({ id: "add", key: "add" }, "add")} onRefresh={() => { setLoading(true); refresh(); }} />
      )}
    </SubStack>
  );
}
