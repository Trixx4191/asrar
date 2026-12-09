import { useCallback, useEffect, useRef, useState } from "react";
import Icon from "../Icon";
import { Button, IconButton, Spinner, StatusPill, Switch, Tile } from "../ui/Controls";
import { Cell, FieldCell, Group } from "../ui/List";
import { useConfirm } from "../ui/Sheet";
import { useToast } from "../ui/Toast";
import { DetailHead, SettingsPage, SubStack, useSubPages } from "./Page";
import { api } from "../../api";

// Claude Code-format plugins: skills and commands, agents, hooks and MCP servers.
const enc = encodeURIComponent;
const plural = (n, word) => `${n} ${word}${n === 1 ? "" : "s"}`;

function contents(plugin) {
  const parts = [];
  const commands = (plugin.skills || []).length;
  if (commands) parts.push(plural(commands, "command"));
  if ((plugin.agents || []).length) parts.push(plural(plugin.agents.length, "agent"));
  const hooks = Object.values(plugin.hooks || {}).reduce((a, b) => a + b, 0);
  if (hooks) parts.push(plural(hooks, "hook"));
  if ((plugin.mcp_servers || []).length) parts.push(plural(plugin.mcp_servers.length, "MCP server"));
  return parts.join(" · ");
}

function stateOf(plugin) {
  if (plugin.errors?.length && !plugin.enabled) return { label: "Error", color: "var(--red)" };
  if (plugin.enabled) return { label: "On", color: "var(--green)" };
  if (plugin.runs_code) return { label: "Review", color: "var(--orange)" };
  return { label: "Off", color: "var(--gray)" };
}

// What enabling a plugin lets it run, for the confirmation sheet.
function runsMessage(plugin) {
  const lines = [];
  for (const command of plugin.hook_commands || []) lines.push(command);
  for (const server of plugin.mcp_servers || []) if (server.type === "stdio") lines.push(`${server.command} (MCP server)`);
  const short = text => text.replaceAll('"${CLAUDE_PLUGIN_ROOT}/', "").replaceAll("${CLAUDE_PLUGIN_ROOT}/", "").replaceAll('"', "");
  return <>
    This plugin starts programs on your computer, as your user, without asking each time:
    {lines.map(line => <span key={line} className="mono selectable plugin-run-line" title={line}>{short(line)}</span>)}
    Only enable plugins you trust.
  </>;
}

function useEnable(onChanged) {
  const confirm = useConfirm();
  const toast = useToast();
  return useCallback(async (plugin, enabled) => {
    if (enabled && plugin.runs_code) {
      const ok = await confirm({ title: `Enable ${plugin.display_name || plugin.name}?`, message: runsMessage(plugin),
        confirmLabel: "Enable", icon: "bolt_fill", color: "var(--orange)" });
      if (!ok) return;
    }
    try {
      const result = await api(`/plugins/${enc(plugin.id)}/enabled`, { method: "POST", body: { enabled } });
      onChanged(result.plugin);
      toast({ text: `${result.plugin.name} ${enabled ? "enabled" : "disabled"}`, icon: enabled ? "checkmark_circle_fill" : "minus_circle" });
    } catch (e) { toast({ text: e.message, tone: "error" }); }
  }, [confirm, toast, onChanged]);
}

const ATTENTION = {
  needs_sign_in: { label: "Sign in", color: "var(--orange)" },
  needs_setup: { label: "Setup", color: "var(--orange)" },
  problem: { label: "Problem", color: "var(--red)" },
};

function PluginList({ plugins, marketplaces, suggested, loading, onOpen, onBrowse, onAdd, onRefresh, onAddSuggested, adding }) {
  // Enabled plugins whose servers still need a sign-in or setup.
  const [attention, setAttention] = useState({});
  const enabledIds = plugins.filter(plugin => plugin.enabled).map(plugin => plugin.id).join(",");
  useEffect(() => {
    if (!enabledIds) { setAttention({}); return; }
    let live = true;
    api("/plugins/health?enabled_only=true")
      .then(data => { if (live) setAttention(Object.fromEntries((data.plugins || []).map(item => [item.id, item.overall]))); })
      .catch(() => {});
    return () => { live = false; };
  }, [enabledIds]);
  return (
    <SettingsPage title="Plugins" actions={<>
      <IconButton icon="arrow_clockwise" label="Refresh" disabled={loading} onClick={onRefresh} />
      <IconButton icon="plus" label="Add marketplace or plugin" onClick={onAdd} />
    </>}>
      <Group header="Installed" footer={<>Plugins use Claude Code's format. Run a plugin command with <code>/plugin:command</code> in chat; Asrār also picks skills and agents by itself.</>}>
        {loading && !plugins.length && <Cell title="Loading…" tile={<Tile color="var(--gray)"><Spinner label="Loading" /></Tile>} />}
        {!loading && !plugins.length && <Cell title="No plugins yet" sub="Add a marketplace below, then install plugins from it." />}
        {plugins.map(plugin => {
          const state = (plugin.enabled && ATTENTION[attention[plugin.id]]) || stateOf(plugin);
          return (
            <Cell key={plugin.id} icon="square_stack_3d_up_fill" color={plugin.enabled ? "var(--indigo)" : "var(--gray)"}
              title={plugin.display_name || plugin.name} sub={contents(plugin) || plugin.description}
              data-nav-key={`plugin:${plugin.id}`} chevron onClick={() => onOpen(plugin.id)}>
              <StatusPill color={state.color}>{state.label}</StatusPill>
            </Cell>
          );
        })}
      </Group>
      <Group header="Marketplaces">
        {!marketplaces.length && <Cell title="No marketplaces added" sub="A marketplace is a catalog of plugins, usually a GitHub repository." />}
        {marketplaces.map(market => (
          <Cell key={market.name} icon="shippingbox_fill" color="var(--orange)" title={market.name}
            sub={market.error || `${plural(market.plugins, "plugin")} · ${market.source}`}
            data-nav-key={`market:${market.name}`} chevron onClick={() => onBrowse(market.name)} />
        ))}
      </Group>
      {!!suggested.length && <Group header="Suggested" footer="Adding a marketplace downloads its catalog from GitHub. Nothing is installed until you choose a plugin.">
        {suggested.map(item => (
          <Cell key={item.name} icon="shippingbox_fill" color="var(--gray)" title={item.name} sub={item.description}>
            <Button size="sm" busy={adding === item.source} disabled={!!adding} onClick={() => onAddSuggested(item.source)}>Add</Button>
          </Cell>
        ))}
      </Group>}
    </SettingsPage>
  );
}

function AddPage({ onBack, onAdded, onInstalled }) {
  const toast = useToast();
  const [source, setSource] = useState("");
  const [folder, setFolder] = useState("");
  const [busy, setBusy] = useState("");
  async function addMarketplace(event) {
    event.preventDefault();
    if (!source.trim()) return;
    setBusy("market");
    try {
      const result = await api("/plugins/marketplaces", { method: "POST", body: { source: source.trim() } });
      toast({ text: `Added ${result.marketplace.name} (${plural(result.marketplace.plugins, "plugin")})`, icon: "checkmark_circle_fill" });
      onAdded(result.marketplace.name);
    } catch (e) { toast({ text: e.message, tone: "error" }); }
    finally { setBusy(""); }
  }
  async function installFolder(event) {
    event.preventDefault();
    if (!folder.trim()) return;
    setBusy("folder");
    try {
      const result = await api("/plugins/install-local", { method: "POST", body: { path: folder.trim() } });
      onInstalled(result.plugin);
    } catch (e) { toast({ text: e.message, tone: "error" }); }
    finally { setBusy(""); }
  }
  return (
    <SettingsPage title="Add" back={{ label: "Plugins", onClick: onBack }}>
      <form onSubmit={addMarketplace}>
        <Group header="Marketplace" footer={<>A GitHub <code>owner/repo</code>, a git URL, a URL to a <code>marketplace.json</code>, or a folder on this computer.</>}>
          <FieldCell label="Source" value={source} onChange={setSource} placeholder="anthropics/claude-plugins-official" mono autoFocus />
        </Group>
        <div className="form-actions"><Button type="submit" size="lg" busy={busy === "market"} disabled={!!busy || !source.trim()}>Add marketplace</Button></div>
      </form>
      <form onSubmit={installFolder}>
        <Group header="Plugin folder" footer="Installs one plugin from a folder on this computer, for plugins you are writing or were given directly.">
          <FieldCell label="Folder" value={folder} onChange={setFolder} placeholder="~/code/my-plugin" mono />
        </Group>
        <div className="form-actions"><Button type="submit" size="lg" variant="gray" busy={busy === "folder"} disabled={!!busy || !folder.trim()}>Install plugin</Button></div>
      </form>
    </SettingsPage>
  );
}

function MarketplacePage({ name, onBack, onOpen, onInstalled, onRemoved }) {
  const toast = useToast();
  const confirm = useConfirm();
  const [rows, setRows] = useState(null);
  const [query, setQuery] = useState("");
  const [busy, setBusy] = useState("");
  const load = useCallback(() => api(`/plugins/marketplaces/${enc(name)}/plugins`)
    .then(data => setRows(data.plugins || [])).catch(e => { setRows([]); toast({ text: e.message, tone: "error" }); }), [name, toast]);
  useEffect(() => { load(); }, [load]);
  async function install(row) {
    setBusy(row.id);
    try {
      const result = await api("/plugins/install", { method: "POST", body: { plugin: row.id } });
      await load();
      onInstalled(result.plugin);
    } catch (e) { toast({ text: e.message, tone: "error" }); }
    finally { setBusy(""); }
  }
  async function refresh() {
    setBusy("update");
    try { await api(`/plugins/marketplaces/${enc(name)}/update`, { method: "POST" }); await load(); toast({ text: `Updated ${name}`, icon: "arrow_clockwise" }); }
    catch (e) { toast({ text: e.message, tone: "error" }); }
    finally { setBusy(""); }
  }
  async function remove() {
    const ok = await confirm({ title: `Remove ${name}?`, message: "Installed plugins from it stay installed.", confirmLabel: "Remove", destructive: true, icon: "trash" });
    if (!ok) return;
    try { await api(`/plugins/marketplaces/${enc(name)}`, { method: "DELETE" }); onRemoved(); }
    catch (e) { toast({ text: e.message, tone: "error" }); }
  }
  const needle = query.trim().toLowerCase();
  const shown = (rows || []).filter(row => !needle || `${row.name} ${row.display_name} ${row.description} ${row.category || ""}`.toLowerCase().includes(needle));
  return (
    <SettingsPage title={name} back={{ label: "Plugins", onClick: onBack }} actions={<>
      <IconButton icon="arrow_clockwise" label="Update marketplace" disabled={!!busy} onClick={refresh} />
      <IconButton icon="trash" label="Remove marketplace" onClick={remove} />
    </>}>
      <Group><FieldCell label="Search" value={query} onChange={setQuery} placeholder="Filter plugins" /></Group>
      <Group header={rows ? plural(shown.length, "plugin") : ""}>
        {!rows && <Cell title="Loading…" tile={<Tile color="var(--gray)"><Spinner label="Loading" /></Tile>} />}
        {shown.map(row => (
          <Cell key={row.id} icon="square_stack_3d_up_fill" color={row.installed ? "var(--indigo)" : "var(--gray)"}
            title={row.display_name} sub={row.description}>
            {row.installed
              ? <Button size="sm" variant="gray" onClick={() => onOpen(row.id)}>Open</Button>
              : <Button size="sm" busy={busy === row.id} disabled={!!busy} onClick={() => install(row)}>Install</Button>}
          </Cell>
        ))}
      </Group>
    </SettingsPage>
  );
}

// Health of a plugin's MCP servers (see core/plugin_health.py).
const HEALTH = {
  ready: { label: "Ready", color: "var(--green)" },
  program_found: { label: "Installed", color: "var(--green)" },
  shared: { label: "Shared", color: "var(--green)" },
  needs_sign_in: { label: "Sign in", color: "var(--orange)" },
  sign_in_blocked: { label: "Needs a token", color: "var(--orange)" },
  needs_setup: { label: "Needs setup", color: "var(--orange)" },
  needs_program: { label: "Program missing", color: "var(--red)" },
  token_rejected: { label: "Token refused", color: "var(--red)" },
  unreachable: { label: "Unreachable", color: "var(--gray)" },
};
const healthOf = status => HEALTH[status] || { label: status || "Checking…", color: "var(--gray)" };
const sleep = ms => new Promise(resolve => setTimeout(resolve, ms));

async function openExternal(url) {
  if (window.asrar?.openExternal) { await window.asrar.openExternal(url); return; }
  window.open(url, "_blank", "noopener,noreferrer");
}

function ServerPage({ plugin, row, onBack, onChanged }) {
  const toast = useToast();
  const name = row.duplicate_of || row.key;
  const mcpPath = `/connections/mcp/${enc(name)}`;
  const [creds, setCreds] = useState(null);
  const [form, setForm] = useState({ url: "", token: "", header: "Authorization", scheme: "Bearer", client_id: "", client_secret: "", port: "" });
  const [busy, setBusy] = useState("");
  const [signIn, setSignIn] = useState(null);
  const alive = useRef(true);
  useEffect(() => () => { alive.current = false; }, []);
  const remote = row.transport !== "stdio";
  useEffect(() => {
    if (!plugin.enabled || !remote && !row.missing_url) return;
    api(`${mcpPath}/credentials`).then(data => {
      setCreds(data);
      setForm(old => ({ ...old, url: data.url_override || "", header: data.token_header || "Authorization", client_id: data.client_id || "",
        port: data.redirect_uri ? String(new URL(data.redirect_uri).port) : "" }));
    }).catch(() => {});
  }, [mcpPath, plugin.enabled, remote, row.missing_url]);
  const set = key => value => setForm(old => ({ ...old, [key]: value }));

  async function save(kind, body) {
    setBusy(kind);
    try {
      const result = await api(`${mcpPath}/credentials`, { method: "PUT", body });
      setCreds(result);
      toast({ text: "Saved", icon: "checkmark_circle_fill" });
      onChanged();
    } catch (e) { toast({ text: e.message, tone: "error" }); }
    finally { if (alive.current) setBusy(""); }
  }

  async function startSignIn() {
    setBusy("signin");
    try {
      const result = await api(`${mcpPath}/authorize`, { method: "POST" });
      setSignIn(result);
      let opened = result.authorization_url || null;
      if (opened) await openExternal(opened);
      for (let attempt = 0; attempt < 300 && alive.current; attempt += 1) {
        await sleep(1000);
        const status = await api(`${mcpPath}/authorization`);
        if (!alive.current) break;
        setSignIn(status);
        if (status.authorization_url && !opened) { opened = status.authorization_url; await openExternal(opened); }
        if (!["pending", "awaiting_authorization"].includes(status.status)) {
          if (status.status === "authorized") { toast({ text: `Signed in to ${row.server}`, tone: "success" }); onChanged(); }
          break;
        }
      }
    } catch (e) { setSignIn({ status: "error", reason: e.message }); }
    finally { if (alive.current) setBusy(""); }
  }
  async function cancelSignIn() { try { await api(`${mcpPath}/authorization/cancel`, { method: "POST" }); } catch { /* ignore */ } setSignIn(null); }
  async function signOut() {
    try { await api(`${mcpPath}/authorization`, { method: "DELETE" }); toast({ text: `Signed out of ${row.server}` }); onChanged(); }
    catch (e) { toast({ text: e.message, tone: "error" }); }
  }

  const health = healthOf(row.status);
  const waiting = ["pending", "awaiting_authorization"].includes(signIn?.status);
  const canSignIn = remote && ["needs_sign_in", "unreachable", "shared", "ready"].includes(row.status) || creds?.client_id;
  return (
    <SettingsPage title={row.server} back={{ label: plugin.display_name || plugin.name, onClick: onBack }}>
      <DetailHead icon="rectangle_3_offgrid_fill" color={health.color} title={row.server} sub={row.url || row.command || row.detail} />
      <Group footer={row.detail}>
        <Cell title="Status" value={<StatusPill color={health.color}>{health.label}</StatusPill>} />
        {row.duplicate_of && <Cell title="Shared with" value={row.duplicate_of} />}
      </Group>
      {!plugin.enabled && <Group><Cell icon="exclamationmark_triangle_fill" color="var(--orange)" title="Enable the plugin to sign in or save credentials for its servers." /></Group>}
      {plugin.enabled && remote && (canSignIn || row.signed_in || creds?.signed_in) && (
        <Group header="Sign in" footer={waiting ? "Finish in the page that opened. Asrār checks every second for up to five minutes."
          : signIn?.reason || "Opens the service's sign-in page in your browser. Asrār keeps the sign-in on this computer."}>
          {waiting ? <Cell title="Cancel sign-in" destructive onClick={cancelSignIn} />
            : (row.signed_in || creds?.signed_in || signIn?.status === "authorized")
              ? <Cell title="Sign out" destructive onClick={signOut} />
              : <Cell title={busy === "signin" ? "Opening…" : "Sign in…"} tint disabled={!!busy} onClick={startSignIn} />}
        </Group>
      )}
      {plugin.enabled && (row.missing_url || creds?.url_override) && (
        <>
          <Group header="Server address" footer="The plugin leaves this server's address blank. Paste the MCP URL of a server you use for it.">
            <FieldCell label="URL" mono value={form.url} placeholder="https://…/mcp" onChange={set("url")} />
          </Group>
          <div className="form-actions"><Button busy={busy === "url"} disabled={!!busy} onClick={() => save("url", { url: form.url })}>Save address</Button></div>
        </>
      )}
      {plugin.enabled && remote && !row.missing_url && (
        <>
          <Group header="Access token" footer={creds?.token
            ? `A token is saved and sent as the ${creds.token_header} header. Leave the field empty and save to remove it.`
            : "For services that only let their own apps sign in: create a personal access token or API key in the service's settings and paste it here."}>
            <FieldCell label="Token" type="password" mono value={form.token} placeholder={creds?.token ? "•••••• saved" : "Paste a token"} onChange={set("token")} />
            <FieldCell label="Header" mono value={form.header} onChange={set("header")} />
            <FieldCell label="Prefix" mono value={form.scheme} placeholder="none" onChange={set("scheme")} />
          </Group>
          <div className="form-actions"><Button busy={busy === "token"} disabled={!!busy} onClick={() => save("token", { token: form.token, header: form.header, scheme: form.scheme })}>Save token</Button></div>
          {(row.status !== "needs_sign_in" || creds?.client_id) && <><Group header="Your own OAuth app" footer={`For services that need a registered app. Create one in the service's developer settings with the redirect URL http://127.0.0.1:${form.port || 33418}/oauth/callback, then sign in.`}>
            <FieldCell label="Client ID" mono value={form.client_id} onChange={set("client_id")} />
            <FieldCell label="Client secret" type="password" mono value={form.client_secret} placeholder="Optional" onChange={set("client_secret")} />
            <FieldCell label="Callback port" mono inputMode="numeric" value={form.port} placeholder="33418" onChange={set("port")} />
          </Group>
          <div className="form-actions"><Button busy={busy === "app"} disabled={!!busy}
            onClick={() => save("app", { client_id: form.client_id, client_secret: form.client_secret, port: form.port ? Number(form.port) : null })}>Save app</Button></div></>}
        </>
      )}
      {row.status === "needs_program" && <Group header="Program" footer="Install it, then check again.">
        <Cell title={<span className="mono selectable">{row.command}</span>} />
      </Group>}
    </SettingsPage>
  );
}

function PluginDetail({ id, onBack, onChanged, onRemoved }) {
  const toast = useToast();
  const confirm = useConfirm();
  const [plugin, setPlugin] = useState(null);
  const [error, setError] = useState("");
  const [values, setValues] = useState({});
  const [busy, setBusy] = useState("");
  const [health, setHealth] = useState(null);
  const [serverKey, setServerKey] = useState("");
  const [env, setEnv] = useState({});
  const load = useCallback(() => api(`/plugins/${enc(id)}`).then(data => { setPlugin(data.plugin); setValues(data.plugin.user_config_values || {}); })
    .catch(e => setError(e.message)), [id]);
  const check = useCallback((refresh = false) => api(`/plugins/${enc(id)}/health${refresh ? "?refresh=true" : ""}`)
    .then(data => setHealth(data.health)).catch(() => setHealth({ servers: [], problems: [] })), [id]);
  useEffect(() => { load(); check(); }, [load, check]);
  const changed = useCallback(next => { setPlugin(old => ({ ...old, ...next })); onChanged(); }, [onChanged]);
  const enable = useEnable(changed);
  async function update() {
    setBusy("update");
    try { await api(`/plugins/${enc(id)}/update`, { method: "POST" }); await load(); onChanged(); toast({ text: "Plugin updated", icon: "arrow_clockwise" }); }
    catch (e) { toast({ text: e.message, tone: "error" }); }
    finally { setBusy(""); }
  }
  async function uninstall() {
    const ok = await confirm({ title: `Uninstall ${plugin.name}?`, message: "Its files, saved data and settings are removed.", confirmLabel: "Uninstall", destructive: true, icon: "trash" });
    if (!ok) return;
    try { await api(`/plugins/${enc(id)}`, { method: "DELETE" }); onRemoved(); toast({ text: `Uninstalled ${plugin.name}`, icon: "trash" }); }
    catch (e) { toast({ text: e.message, tone: "error" }); }
  }
  async function saveEnv() {
    setBusy("env");
    try {
      const result = await api(`/plugins/${enc(id)}/env`, { method: "PUT", body: { values: env } });
      setPlugin(result.plugin); setEnv({}); check(true);
      toast({ text: "Variables saved", icon: "checkmark_circle_fill" });
    } catch (e) { toast({ text: e.message, tone: "error" }); }
    finally { setBusy(""); }
  }
  async function saveConfig() {
    setBusy("config");
    try {
      const body = Object.fromEntries(Object.entries(values).filter(([key, value]) => !(plugin.user_config[key]?.sensitive && value === "••••••")));
      const result = await api(`/plugins/${enc(id)}/config`, { method: "PUT", body: { values: body } });
      setPlugin(result.plugin); toast({ text: "Settings saved", icon: "checkmark_circle_fill" });
    } catch (e) { toast({ text: e.message, tone: "error" }); }
    finally { setBusy(""); }
  }
  if (!plugin) return (
    <SettingsPage title="Plugin" back={{ label: "Plugins", onClick: onBack }}>
      {error ? <div className="banner error" role="alert"><Icon name="exclamationmark_circle_fill" /><span className="banner-text">{error}</span></div>
        : <Group><Cell title="Loading…" tile={<Tile color="var(--gray)"><Spinner label="Loading" /></Tile>} /></Group>}
    </SettingsPage>
  );
  const openRow = health?.servers?.find(row => row.key === serverKey);
  if (openRow) return <ServerPage plugin={plugin} row={openRow} onBack={() => setServerKey("")} onChanged={() => check(true)} />;
  const config = Object.entries(plugin.user_config || {});
  const variables = plugin.variables || [];
  const hooks = Object.entries(plugin.hooks || {});
  return (
    <SettingsPage title={plugin.display_name || plugin.name} back={{ label: "Plugins", onClick: onBack }}>
      <DetailHead icon="square_stack_3d_up_fill" color={plugin.enabled ? "var(--indigo)" : "var(--gray)"} title={plugin.display_name || plugin.name}
        sub={plugin.description} />
      <Group footer={plugin.runs_code ? "This plugin runs programs through hooks or local MCP servers." : undefined}>
        <Cell title="Enabled" sub={`${plugin.id}${plugin.version ? ` · ${plugin.version}` : ""}`}>
          <Switch checked={plugin.enabled} label="Enabled" onChange={next => enable(plugin, next)} />
        </Cell>
      </Group>
      {!!plugin.errors?.length && <Group header="Problems">{plugin.errors.map(item => <Cell key={item} icon="exclamationmark_triangle_fill" color="var(--red)" title={item} />)}</Group>}
      {!!plugin.skills?.length && <Group header="Commands and skills">
        {plugin.skills.map(skill => <Cell key={skill.name} icon={skill.kind === "command" ? "chevron_left_slash_chevron_right" : "wand_stars"} color="var(--purple)"
          title={<span className="mono">/{skill.name}</span>} sub={skill.description} />)}
      </Group>}
      {!!plugin.agents?.length && <Group header="Agents" footer="Asrār can hand work to these agents as subagents.">
        {plugin.agents.map(agent => <Cell key={agent.name} icon="person_2_fill" color="var(--teal)" title={<span className="mono">{agent.name}</span>} sub={agent.description} />)}
      </Group>}
      {!!hooks.length && <Group header="Hooks">
        {hooks.map(([event, count]) => <Cell key={event} icon="bolt_fill" color="var(--orange)" title={event} value={plural(count, "hook")} />)}
        {(plugin.hook_commands || []).map(command => <Cell key={command} title={<span className="mono selectable">{command}</span>} />)}
      </Group>}
      {!!health?.problems?.length && <Group header="Needs attention">
        {health.problems.map(item => <Cell key={item} icon="exclamationmark_triangle_fill" color="var(--orange)" title={item} />)}
      </Group>}
      {!!plugin.mcp_servers?.length && <Group header="MCP servers"
        footer={health ? "Open a server to sign in, add a token or set its address." : "Checking each server…"}>
        {(health?.servers || plugin.mcp_servers.map(server => ({ key: server.name, server: server.name, url: server.url, command: server.command }))).map(row => {
          const state = health ? healthOf(row.status) : null;
          return <Cell key={row.key} icon="rectangle_3_offgrid_fill" color="var(--teal)" title={row.server}
            sub={health ? row.detail : row.url || row.command} chevron={!!health} onClick={health ? () => setServerKey(row.key) : undefined}
            value={state ? <StatusPill color={state.color}>{state.label}</StatusPill> : <Spinner label="Checking" />} />;
        })}
        {health && <Cell title="Check again" tint icon="arrow_clockwise" color="var(--blue)" onClick={() => { setHealth(null); check(true); }} />}
      </Group>}
      {!!variables.length && <Group header="Environment variables"
        footer="The plugin's servers and hooks read these. Saved values stay on this computer and are never shown again.">
        {variables.map(item => <FieldCell key={item.name} label={<span className="mono">{item.name}</span>} type="password" mono
          value={env[item.name] ?? ""} placeholder={item.saved ? "•••••• saved" : item.in_environment ? "Set in your environment" : "Not set"}
          onChange={value => setEnv(old => ({ ...old, [item.name]: value }))} />)}
      </Group>}
      {!!variables.length && <div className="form-actions"><Button busy={busy === "env"} disabled={!!busy || !Object.keys(env).length} onClick={saveEnv}>Save variables</Button></div>}
      {!!config.length && <Group header="Settings" footer="Passed to the plugin's hooks and servers.">
        {config.map(([key, spec]) => (
          <FieldCell key={key} label={spec.title || key} value={values[key] === undefined || values[key] === null ? "" : String(values[key])}
            type={spec.sensitive ? "password" : "text"} placeholder={spec.description}
            onChange={value => setValues(old => ({ ...old, [key]: spec.type === "boolean" ? value === "true" : spec.type === "number" ? Number(value) : value }))} />
        ))}
      </Group>}
      {!!config.length && <div className="form-actions"><Button busy={busy === "config"} disabled={!!busy} onClick={saveConfig}>Save settings</Button></div>}
      {!!plugin.unsupported?.length && <Group header="Not supported yet" footer="Asrār ignores these parts of the plugin.">
        {plugin.unsupported.map(item => <Cell key={item} title={item} />)}
      </Group>}
      <Group>
        <Cell title="Folder" sub={<span className="mono selectable">{plugin.path}</span>} />
        {plugin.homepage && <Cell title="Homepage" sub={plugin.homepage} />}
      </Group>
      <Group>
        {plugin.marketplace !== "inline" && <Cell title="Update" tint icon="arrow_clockwise" color="var(--blue)" disabled={!!busy} onClick={update} />}
        {plugin.marketplace !== "inline" && <Cell title="Uninstall" destructive icon="trash" color="var(--red)" onClick={uninstall} />}
      </Group>
    </SettingsPage>
  );
}

export default function Plugins() {
  const nav = useSubPages();
  const toast = useToast();
  const [plugins, setPlugins] = useState([]);
  const [marketplaces, setMarketplaces] = useState([]);
  const [suggested, setSuggested] = useState([]);
  const [loading, setLoading] = useState(true);
  const [adding, setAdding] = useState("");
  const load = useCallback(async () => {
    setLoading(true);
    try {
      const [installed, markets] = await Promise.all([api("/plugins"), api("/plugins/marketplaces")]);
      setPlugins(installed.plugins || []);
      setMarketplaces(markets.marketplaces || []);
      setSuggested(markets.suggested || []);
    } catch (e) { toast({ text: e.message, tone: "error" }); }
    finally { setLoading(false); }
  }, [toast]);
  useEffect(() => { load(); }, [load]);
  const open = id => nav.push({ key: `plugin:${id}`, kind: "plugin", id }, `plugin:${id}`);
  const browse = name => nav.push({ key: `market:${name}`, kind: "market", name }, `market:${name}`);
  function installed(plugin) {
    load();
    toast({ text: plugin.needs_review ? `Installed ${plugin.name}. Review it before enabling.` : `Installed ${plugin.name}`,
      icon: plugin.needs_review ? "exclamationmark_triangle_fill" : "checkmark_circle_fill",
      action: { label: "Open", onClick: () => open(plugin.id) } });
  }
  async function addSuggested(source) {
    setAdding(source);
    try {
      const result = await api("/plugins/marketplaces", { method: "POST", body: { source } });
      await load();
      browse(result.marketplace.name);
    } catch (e) { toast({ text: e.message, tone: "error" }); }
    finally { setAdding(""); }
  }
  const current = nav.current;
  let page;
  if (current?.kind === "plugin") page = <PluginDetail id={current.id} onBack={nav.pop} onChanged={load} onRemoved={() => { load(); nav.pop(); }} />;
  else if (current?.kind === "market") page = <MarketplacePage name={current.name} onBack={nav.pop} onOpen={open} onInstalled={installed} onRemoved={() => { load(); nav.pop(); }} />;
  else if (current?.kind === "add") page = <AddPage onBack={nav.pop} onAdded={name => { load(); nav.pop(); browse(name); }} onInstalled={plugin => { nav.pop(); installed(plugin); }} />;
  else page = <PluginList plugins={plugins} marketplaces={marketplaces} suggested={suggested} loading={loading} adding={adding}
    onOpen={open} onBrowse={browse} onRefresh={load} onAddSuggested={addSuggested}
    onAdd={() => nav.push({ key: "add", kind: "add" }, "add")} />;
  return <SubStack nav={nav}>{page}</SubStack>;
}
