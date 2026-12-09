import { useCallback, useEffect, useRef, useState } from "react";
import Icon from "../Icon";
import { Button, IconButton, Meter, Spinner, StatusPill, Tile } from "../ui/Controls";
import { Cell, FieldCell, Group } from "../ui/List";
import { MenuSelect } from "../ui/Menu";
import { BrandTile } from "../ui/Brand";
import { useConfirm } from "../ui/Sheet";
import { useToast } from "../ui/Toast";
import { DetailHead, SettingsPage, SubStack, useSave, useSubPages } from "./Page";
import { api, openExternal } from "../../api";
import { effortLabel } from "../../catalog";
import { runtimeBrand } from "../../brands";
import { OllamaPage, OpenRouterPage, openModelsStatus } from "./OpenModels";

// Subscription accounts. Each runs that company's own agent on this computer.
// autoOpen: open the sign-in page as soon as the backend reports it,
// remembering what was opened by "loginId" or by "authUrl".
const PROVIDERS = {
  codex: {
    name: "ChatGPT", color: "var(--green)", poll: 2500, autoOpen: null, signIn: "Sign in with ChatGPT",
    device: true, reconnect: true, usage: true, keepLoginResult: true, effort: true,
    missing: <>The Codex runtime is missing. Run <code>npm install</code> in the frontend folder, then refresh.</>,
  },
  claude: {
    name: "Claude", color: "var(--orange)", poll: 2000, autoOpen: "loginId", signIn: "Sign in with Claude",
    reconnect: true, code: true, keepLoginResult: true, effort: true,
    missing: <>The Claude runtime is missing. Install the Python requirements, then refresh.</>,
  },
  muse: {
    name: "Muse", color: "var(--blue)", poll: 2000, autoOpen: "loginId", signIn: "Sign in with Meta",
    reconnect: true, userCode: true, account: "Meta account", effort: true,
    missing: <>The Muse CLI is missing. Set <code>ASRAR_MUSE_BIN</code> or install the CLI, then refresh.</>,
  },
  kimi: {
    name: "Kimi", color: "var(--indigo)", poll: 2000, autoOpen: "authUrl", signIn: "Sign in with Kimi",
    missing: <>The Kimi CLI is missing. Install it with <code>uv tool install kimi-cli</code>, then refresh.</>,
  },
};
const ORDER = ["codex", "claude", "muse", "kimi"];

function accountStatus(connection) {
  if (!connection) return { label: "Checking…", color: "var(--gray)" };
  if (connection.login) return { label: "Signing in…", color: "var(--orange)" };
  if (connection.connected) return { label: "Connected", color: "var(--green)" };
  if (connection.installed === false) return { label: "Not installed", color: "var(--red)" };
  return { label: "Not connected", color: "var(--gray)" };
}

function accountName(id, connection) {
  const account = connection?.account;
  return account?.email || account?.label || PROVIDERS[id].account || `${PROVIDERS[id].name} account`;
}

// Open-model accounts load their own state (see OpenModels.jsx).
function useOpenStates() {
  const [states, setStates] = useState({});
  useEffect(() => {
    let live = true;
    for (const id of ["openrouter", "ollama"]) {
      api(`/open-models/${id}`).then(value => live && setStates(old => ({ ...old, [id]: value })))
        .catch(() => live && setStates(old => ({ ...old, [id]: { connected: false } })));
    }
    return () => { live = false; };
  }, []);
  return states;
}

function AccountList({ connections, runtime, onOpen, onOpenModels, onNavigate }) {
  const open = useOpenStates();
  const ollama = open.ollama?.running ? { label: `${open.ollama.models.length} model${open.ollama.models.length === 1 ? "" : "s"}`, color: "var(--green)" } : openModelsStatus(open.ollama);
  return (
    <SettingsPage title="Accounts">
      <Group header="Subscriptions" footer="Sign in to use a subscription you already have. Asrār runs each company's own agent on this computer.">
        {ORDER.map(id => {
          const provider = PROVIDERS[id];
          const connection = connections[id];
          const status = accountStatus(connection);
          return (
            <Cell key={id} tile={<BrandTile brand={runtimeBrand(id)} />} title={provider.name}
              sub={connection?.connected ? accountName(id, connection) : status.label === "Checking…" ? "" : status.label}
              data-nav-key={`account:${id}`} chevron onClick={() => onOpen(id)}>
              {runtime === id
                ? <span className="in-use"><Icon name="checkmark_circle_fill" />In use</span>
                : <StatusPill color={status.color}>{status.label}</StatusPill>}
            </Cell>
          );
        })}
      </Group>
      <Group header="Open models" footer="Free and open models, including uncensored and abliterated ones. Models you add here appear under API models.">
        <Cell icon="arrow_triangle_branch" color="var(--indigo)" title="OpenRouter" sub="Sign in for free models from many providers"
          data-nav-key="account:openrouter" chevron onClick={() => onOpenModels("openrouter")}>
          <StatusPill color={openModelsStatus(open.openrouter).color}>{openModelsStatus(open.openrouter).label}</StatusPill>
        </Cell>
        <Cell icon="desktopcomputer" color="var(--gray)" title="Ollama" sub="Run open models on this computer, privately"
          data-nav-key="account:ollama" chevron onClick={() => onOpenModels("ollama")}>
          <StatusPill color={ollama.color}>{ollama.label}</StatusPill>
        </Cell>
      </Group>
      <Group header="Your own keys" footer="Qwen Code sign-in isn't available; add a Qwen model under Models instead.">
        <Cell icon="cube_fill" color="var(--indigo)" title="API models" sub="Use provider API keys from your .env file. Provider billing may apply."
          chevron onClick={() => onNavigate("models")}>
          {runtime === "api" && <span className="in-use"><Icon name="checkmark_circle_fill" />In use</span>}
        </Cell>
      </Group>
    </SettingsPage>
  );
}

function CodexUsage() {
  const [usage, setUsage] = useState(null);
  const [error, setError] = useState("");
  const [loading, setLoading] = useState(false);
  const load = useCallback(async () => {
    setLoading(true); setError("");
    try { setUsage(await api("/connections/codex/usage")); }
    catch (e) { setError(e.message); }
    finally { setLoading(false); }
  }, []);
  useEffect(() => { load(); }, [load]);
  const buckets = usage?.rateLimitsByLimitId || (usage?.rateLimits ? { codex: usage.rateLimits } : {});
  const entries = Object.entries(buckets);
  const refresh = <button type="button" className="link-btn" disabled={loading} onClick={load}>{loading ? "Loading…" : "Refresh"}</button>;
  if (!entries.length) {
    return (
      <Group header="Usage" action={refresh}>
        <Cell title={loading ? "Loading usage…" : error || "Usage details aren't available yet."} />
      </Group>
    );
  }
  return entries.map(([key, bucket], index) => (
    <Group key={key} header={bucket.limitName || "Usage"} action={index === 0 ? refresh : null}
      footer={index === entries.length - 1 && error ? error : null}>
      {["primary", "secondary"].filter(name => bucket[name]).map((name, windowIndex) => {
        const quota = bucket[name];
        const percent = Math.min(100, Math.max(0, quota.usedPercent || 0));
        return (
          <div key={name} className="cell-block usage-cell">
            <div className="usage-row">
              <span>{windowIndex === 0 ? "Current window" : "Extended window"}</span>
              <b>{Math.round(percent)}% used</b>
            </div>
            <Meter value={percent} label={`${windowIndex === 0 ? "Current" : "Extended"} window usage`} />
            <small>{quota.resetsAt ? `Resets ${new Date(quota.resetsAt * 1000).toLocaleString([], { dateStyle: "medium", timeStyle: "short" })}` : "Reset time unavailable"}</small>
          </div>
        );
      })}
    </Group>
  ));
}

function DefaultModel({ id, preferences, catalog, save }) {
  const modelKey = `${id}_model`;
  const effortKey = id === "muse" ? "muse_effort" : id === "claude" ? "claude_effort" : "reasoning_effort";
  const current = preferences?.[modelKey] || "";
  const selected = catalog.find(model => (model.model || model.id) === current) || catalog.find(model => model.isDefault);
  const efforts = PROVIDERS[id].effort ? selected?.supportedReasoningEfforts || [] : [];
  const options = [
    { value: "", label: "Account default" },
    ...(current && !catalog.some(model => (model.model || model.id) === current) ? [{ value: current, label: current, sub: "Reconnect to check" }] : []),
    ...catalog.map(model => ({ value: model.model || model.id, label: model.displayName || model.model || model.id })),
  ];
  return (
    <Group header="Default model" footer="Used for new chats with this account. You can also switch from the model menu in a chat.">
      <Cell title="Model" icon="cube" color="var(--indigo)">
        <MenuSelect label="Default model" value={current} options={options} disabled={!preferences}
          onChange={value => save({ [modelKey]: value || null, ...(id === "kimi" ? {} : { [effortKey]: null }) })} />
      </Cell>
      {efforts.length > 0 && (
        <Cell title="Thinking" icon="lightbulb_fill" color="var(--yellow)">
          <MenuSelect label="Thinking effort" value={preferences?.[effortKey] || ""} disabled={!preferences}
            options={[{ value: "", label: "Default" }, ...efforts.map(level => ({ value: level.reasoningEffort, label: effortLabel(level.reasoningEffort), sub: level.description }))]}
            onChange={value => save({ [effortKey]: value || null })} />
        </Cell>
      )}
    </Group>
  );
}

function AccountDetail({ id, connection, catalog, runtime, preferences, savePreferences, refreshAccount, onUseRuntime, onBack }) {
  const provider = PROVIDERS[id];
  const toast = useToast();
  const confirm = useConfirm();
  const save = useSave(savePreferences);
  const [busy, setBusy] = useState("");
  const [error, setError] = useState("");
  const [login, setLogin] = useState(connection?.login || null);
  const [code, setCode] = useState("");
  const [copied, setCopied] = useState(false);
  const opened = useRef(null);
  const refresh = useCallback(() => refreshAccount(id), [refreshAccount, id]);

  useEffect(() => { setLogin(connection?.login || null); }, [connection?.login]);

  // While signing in, keep asking the backend until it finishes.
  useEffect(() => {
    if (!login) return undefined;
    const timer = setInterval(refresh, provider.poll);
    return () => clearInterval(timer);
  }, [!!login, refresh, provider.poll]); // eslint-disable-line react-hooks/exhaustive-deps

  useEffect(() => {
    if (!provider.autoOpen || !login?.authUrl) return;
    const marker = provider.autoOpen === "authUrl" ? login.authUrl : login.loginId;
    if (marker === opened.current) return;
    opened.current = marker;
    openExternal(login.authUrl).catch(e => setError(e.message));
  }, [login?.authUrl, login?.loginId, provider.autoOpen]);

  async function action(name, body) {
    setBusy(name); setError("");
    try {
      const result = await api(`/connections/${id}/${name}`, { method: "POST", body });
      if (name === "login") {
        opened.current = null;
        if (provider.keepLoginResult) setLogin(result);
        if (id === "codex" && result.authUrl) await openExternal(result.authUrl);
      } else if (name === "login/code") setCode("");
      else if (id === "codex") setLogin(null);
      await refresh();
      if (name === "logout") toast({ text: `Signed out of ${provider.name}` });
    } catch (e) { setError(e.message); }
    finally { setBusy(""); }
  }

  async function signOut() {
    const ok = await confirm({
      title: `Sign out of ${provider.name}?`,
      message: id === "codex" ? "You can sign in again, or with a different account, at any time." : "You can sign in again at any time.",
      confirmLabel: "Sign out", destructive: true, icon: "person_crop_circle_badge_minus",
    });
    if (ok) action("logout");
  }

  // Muse starts on Wonder at max effort when the account offers it.
  function useInChat() {
    if (id !== "muse") { onUseRuntime(id); return; }
    const wonder = catalog.find(model => model.id === "muse-wonder-1.0");
    onUseRuntime("muse", {
      muse_model: wonder?.id || null,
      muse_effort: wonder?.supportedReasoningEfforts?.some(level => level.reasoningEffort === "max") ? "max" : null,
    });
  }

  async function copyCode(value) {
    try { await navigator.clipboard.writeText(value); setCopied(true); setTimeout(() => setCopied(false), 1800); }
    catch { setError("Copy the code shown here by hand."); }
  }

  const connected = !!connection?.connected;
  const installed = connection?.installed !== false;
  const status = accountStatus(connection);
  const inUse = runtime === id;
  const message = error || connection?.message;
  const loginUrl = login?.authUrl || login?.verificationUrl;
  const userCode = login?.userCode;

  return (
    <SettingsPage title={provider.name} back={{ label: "Accounts", onClick: onBack }}
      actions={<IconButton icon="arrow_clockwise" label="Refresh" disabled={!!busy} onClick={refresh} />}>
      <DetailHead brand={runtimeBrand(id)} title={provider.name}
        sub={connected ? accountName(id, connection) : null}>
        <StatusPill color={status.color}>{status.label}</StatusPill>
      </DetailHead>

      {connection && !installed && <div className="banner warning"><Icon name="exclamationmark_triangle_fill" /><span className="banner-text">{provider.missing}</span></div>}

      {login && (
        <Group header="Finish signing in" footer={userCode ? "Enter the code on the verification page, then come back here. Asrār notices when you're done." : "Asrār notices when you're done."}>
          {userCode ? (
            <div className="cell-block code-cell">
              <span className="device-code selectable">{userCode}</span>
              {id === "codex" && <Button variant="gray" size="sm" icon={copied ? "checkmark" : "doc_on_doc"} onClick={() => copyCode(userCode)}>{copied ? "Copied" : "Copy"}</Button>}
            </div>
          ) : (
            <Cell title={loginUrl ? "Continue in your browser" : "Preparing sign-in…"} tile={<Tile color="var(--orange)"><Spinner label="Waiting" /></Tile>} />
          )}
          {(loginUrl || provider.userCode) && (
            <Cell title={`Open ${id === "muse" ? "Meta" : provider.name} sign-in page`} tint icon="arrow_up_right_square" color="var(--tint-fill)"
              disabled={!loginUrl} onClick={() => openExternal(loginUrl).catch(e => setError(e.message))} />
          )}
          <Cell title={busy === "login/cancel" ? "Cancelling…" : "Cancel sign-in"} destructive disabled={!!busy} onClick={() => action("login/cancel")} />
        </Group>
      )}

      {login && provider.code && login.authUrl && (
        <form onSubmit={event => { event.preventDefault(); if (code.trim()) action("login/code", { code }); }}>
          <Group header="Verification code" footer="If the page shows a code instead of returning you here, paste it above.">
            <FieldCell label="Code" type="password" value={code} onChange={setCode} maxLength={4096} mono placeholder="Paste the code" />
            <Cell title={busy === "login/code" ? "Submitting…" : "Submit code"} tint center disabled={!!busy || !code.trim()}
              onClick={() => action("login/code", { code })} />
          </Group>
        </form>
      )}

      {!login && !connected && (
        <Group footer={id === "codex" ? "Use a device code if the browser on this computer can't reach the sign-in page." : null}>
          <Cell title={busy === "login" ? "Connecting…" : provider.signIn} icon="person_crop_circle_badge_plus" color={provider.color} tint
            disabled={!!busy || !installed || !connection} onClick={() => action("login", id === "codex" ? { method: "browser" } : undefined)} />
          {provider.device && (
            <Cell title="Use a device code" icon="number" color="var(--gray)" disabled={!!busy || !installed || !connection}
              onClick={() => action("login", { method: "device" })} />
          )}
        </Group>
      )}

      {connected && !login && <>
        <Group footer={inUse ? `New messages use ${provider.name}.` : `Switch new chats to ${provider.name}.`}>
          {inUse
            ? <Cell title="In use" tile={<Tile icon="checkmark" color="var(--green)" />} />
            : <Cell title="Use in chat" tint icon="bubble_left_fill" color="var(--tint-fill)" onClick={useInChat} />}
        </Group>
        <DefaultModel id={id} preferences={preferences} catalog={catalog} save={save} />
        {provider.usage && <CodexUsage />}
        <Group header="Account" footer={connection.active_turns ? "Sign-out is unavailable while a task is running." : null}>
          {connection.account?.plan && <Cell title="Plan" value={connection.account.plan} />}
          {provider.reconnect && (
            <Cell title={busy === "reconnect" ? "Reconnecting…" : "Reconnect"} tint disabled={!!busy || (id === "muse" && !!connection.active_turns)}
              onClick={() => action("reconnect")} />
          )}
          <Cell title={busy === "logout" ? "Signing out…" : id === "codex" ? "Sign out or switch account…" : "Sign out…"} destructive
            disabled={!!busy || !!connection.active_turns} onClick={signOut} />
        </Group>
      </>}

      {message && <div className="banner error" role="alert"><Icon name="exclamationmark_circle_fill" /><span className="banner-text">{message}</span></div>}
    </SettingsPage>
  );
}

export default function Accounts({ sub, connections, catalogs, runtime, preferences, savePreferences, refreshAccount, onUseRuntime, onNavigate, refreshModels }) {
  const nav = useSubPages(PROVIDERS[sub] ? { key: `account:${sub}`, provider: sub } : null);
  const page = nav.current;
  return (
    <SubStack nav={nav}>
      {page?.open === "openrouter" ? <OpenRouterPage onBack={nav.pop} onModelsChanged={refreshModels} />
      : page?.open === "ollama" ? <OllamaPage onBack={nav.pop} onModelsChanged={refreshModels} />
      : page ? (
        <AccountDetail id={page.provider} connection={connections[page.provider]} catalog={catalogs[page.provider] || []}
          runtime={runtime} preferences={preferences} savePreferences={savePreferences} refreshAccount={refreshAccount}
          onUseRuntime={onUseRuntime} onBack={nav.pop} />
      ) : (
        <AccountList connections={connections} runtime={runtime} onNavigate={onNavigate}
          onOpenModels={id => nav.push({ key: `account:${id}`, open: id }, `account:${id}`)}
          onOpen={id => nav.push({ key: `account:${id}`, provider: id }, `account:${id}`)} />
      )}
    </SubStack>
  );
}
