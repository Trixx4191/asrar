import { useCallback, useEffect, useState } from "react";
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

function PluginList({ plugins, marketplaces, suggested, loading, onOpen, onBrowse, onAdd, onRefresh, onAddSuggested, adding }) {
  return (
    <SettingsPage title="Plugins" actions={<>
      <IconButton icon="arrow_clockwise" label="Refresh" disabled={loading} onClick={onRefresh} />
      <IconButton icon="plus" label="Add marketplace or plugin" onClick={onAdd} />
    </>}>
      <Group header="Installed" footer={<>Plugins use Claude Code's format. Run a plugin command with <code>/plugin:command</code> in chat; Asrār also picks skills and agents by itself.</>}>
        {loading && !plugins.length && <Cell title="Loading…" tile={<Tile color="var(--gray)"><Spinner label="Loading" /></Tile>} />}
        {!loading && !plugins.length && <Cell title="No plugins yet" sub="Add a marketplace below, then install plugins from it." />}
        {plugins.map(plugin => {
          const state = stateOf(plugin);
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

function PluginDetail({ id, onBack, onChanged, onRemoved }) {
  const toast = useToast();
  const confirm = useConfirm();
  const [plugin, setPlugin] = useState(null);
  const [error, setError] = useState("");
  const [values, setValues] = useState({});
  const [busy, setBusy] = useState("");
  const load = useCallback(() => api(`/plugins/${enc(id)}`).then(data => { setPlugin(data.plugin); setValues(data.plugin.user_config_values || {}); })
    .catch(e => setError(e.message)), [id]);
  useEffect(() => { load(); }, [load]);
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
  const config = Object.entries(plugin.user_config || {});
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
      {!!plugin.mcp_servers?.length && <Group header="MCP servers" footer="These appear under MCP servers, where remote ones can be authorized.">
        {plugin.mcp_servers.map(server => <Cell key={server.name} icon="rectangle_3_offgrid_fill" color="var(--teal)" title={server.name}
          sub={server.url || server.command || "Not configured"} value={server.type} />)}
      </Group>}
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
