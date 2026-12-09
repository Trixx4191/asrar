import { useCallback, useEffect, useRef, useState } from "react";
import { Button, IconButton, Meter, Spinner, StatusPill, Switch, Tile } from "../ui/Controls";
import { Cell, FieldCell, Group } from "../ui/List";
import { useToast } from "../ui/Toast";
import { DetailHead, SettingsPage } from "./Page";
import { api, openExternal } from "../../api";

// Open-model accounts: OpenRouter (browser sign-in, free models) and Ollama
// (models on this computer). Models added here appear under API models.
const enc = encodeURIComponent;
const gb = bytes => bytes ? `${(bytes / 1e9).toFixed(1)} GB` : "";

function UncensoredPill() {
  return <StatusPill color="var(--purple)">Uncensored</StatusPill>;
}

export function openModelsStatus(state) {
  if (!state) return { label: "Checking…", color: "var(--gray)" };
  if (state.login) return { label: "Signing in…", color: "var(--orange)" };
  if (state.connected) return { label: "Connected", color: "var(--green)" };
  if (state.installed === false) return { label: "Not installed", color: "var(--gray)" };
  return { label: "Not connected", color: "var(--gray)" };
}

export function OpenRouterPage({ onBack, onModelsChanged }) {
  const toast = useToast();
  const [state, setState] = useState(null);
  const [models, setModels] = useState(null);
  const [paid, setPaid] = useState(false);
  const [query, setQuery] = useState("");
  const [busy, setBusy] = useState("");
  const opened = useRef("");
  const load = useCallback(() => api("/open-models/openrouter").then(setState).catch(e => setState({ message: e.message })), []);
  const loadModels = useCallback(() => {
    setModels(null);
    api(`/open-models/openrouter/models?free=${paid ? "false" : "true"}`).then(data => setModels(data.models))
      .catch(e => { setModels([]); toast({ text: e.message, tone: "error" }); });
  }, [paid, toast]);
  useEffect(() => { load(); }, [load]);
  useEffect(() => { loadModels(); }, [loadModels]);
  useEffect(() => {
    if (!state?.login) return undefined;
    if (state.login.authUrl && opened.current !== state.login.loginId) {
      opened.current = state.login.loginId;
      openExternal(state.login.authUrl);
    }
    const timer = setInterval(load, 1500);
    return () => clearInterval(timer);
  }, [state?.login, load]);

  async function act(path) {
    setBusy(path);
    try { const result = await api(`/open-models/openrouter/${path}`, { method: "POST" }); await load(); return result; }
    catch (e) { toast({ text: e.message, tone: "error" }); }
    finally { setBusy(""); }
  }
  async function add(model) {
    setBusy(model.id);
    try {
      await api("/open-models/openrouter/models", { method: "POST", body: { model: model.id } });
      setModels(old => old.map(row => row.id === model.id ? { ...row, added: true } : row));
      onModelsChanged?.();
      toast({ text: `Added ${model.name}. Choose it from the model menu under API models.`, icon: "checkmark_circle_fill" });
    } catch (e) { toast({ text: e.message, tone: "error" }); }
    finally { setBusy(""); }
  }
  const status = openModelsStatus(state);
  const shown = (models || []).filter(row => !query || `${row.id} ${row.name}`.toLowerCase().includes(query.toLowerCase()));
  const account = state?.account;
  return (
    <SettingsPage title="OpenRouter" back={{ label: "Accounts", onClick: onBack }}
      actions={<IconButton icon="arrow_clockwise" label="Refresh" onClick={() => { load(); loadModels(); }} />}>
      <DetailHead icon="arrow_triangle_branch" color="var(--indigo)" title="OpenRouter"
        sub={<><StatusPill color={status.color}>{status.label}</StatusPill></>} />
      <Group footer={state?.connected
        ? "Asrār uses a key on your OpenRouter account, kept in a private file on this computer. Free models cost nothing within OpenRouter's daily limits."
        : "Sign in with your OpenRouter account in the browser. No key to copy. Free models cost nothing within OpenRouter's daily limits."}>
        {state?.login
          ? <Cell title="Cancel sign-in" destructive onClick={() => act("login/cancel")} />
          : state?.connected
            ? <Cell title={busy === "logout" ? "Signing out…" : "Sign out"} destructive disabled={!!busy} onClick={() => act("logout")} />
            : <Cell title={busy === "login" ? "Opening…" : "Sign in with OpenRouter"} tint disabled={!!busy || !state} onClick={() => act("login")} />}
        {account?.label && <Cell title="Key" value={account.label} />}
        {account && account.usage != null && <Cell title="Used" value={`$${Number(account.usage).toFixed(2)}${account.limit != null ? ` of $${account.limit}` : ""}`} />}
      </Group>
      {state?.message && <div className="banner error" role="alert"><span className="banner-text">{state.message}</span></div>}
      <Group header={paid ? "All models" : "Free models"}
        footer={paid ? "Paid models use your OpenRouter credits." : "Turn on paid models to see more, including uncensored ones such as Venice and Hermes."}>
        <Cell title="Show paid models"><Switch checked={paid} label="Show paid models" onChange={setPaid} /></Cell>
        <FieldCell label="Search" value={query} placeholder="Name or ID" onChange={setQuery} />
        {models === null && <Cell title="Loading models…" tile={<Tile color="var(--gray)"><Spinner label="Loading" /></Tile>} />}
        {models !== null && !shown.length && <Cell title="No models match." />}
        {shown.slice(0, 150).map(model => (
          <Cell key={model.id} title={model.name} sub={<span className="mono">{model.id}{model.tools ? "" : " · no tool use"}</span>}>
            {model.uncensored && <UncensoredPill />}
            {model.added
              ? <StatusPill color="var(--green)">Added</StatusPill>
              : <Button size="sm" busy={busy === model.id} disabled={!!busy || !state?.connected} onClick={() => add(model)}>Add</Button>}
          </Cell>
        ))}
      </Group>
    </SettingsPage>
  );
}

export function OllamaPage({ onBack, onModelsChanged }) {
  const toast = useToast();
  const [state, setState] = useState(null);
  const [name, setName] = useState("");
  const [busy, setBusy] = useState("");
  const load = useCallback(() => api("/open-models/ollama").then(setState).catch(e => setState({ message: e.message })), []);
  useEffect(() => { load(); }, [load]);
  const pulling = Object.values(state?.pulls || {}).some(item => !["done", "error"].includes(item.status));
  useEffect(() => {
    if (!pulling) return undefined;
    const timer = setInterval(load, 1500);
    return () => clearInterval(timer);
  }, [pulling, load]);

  async function pull(model) {
    setBusy(`pull:${model}`);
    try { await api("/open-models/ollama/pull", { method: "POST", body: { model } }); setName(""); await load(); }
    catch (e) { toast({ text: e.message, tone: "error" }); }
    finally { setBusy(""); }
  }
  async function add(model) {
    setBusy(`add:${model}`);
    try {
      await api("/open-models/ollama/models", { method: "POST", body: { model } });
      await load(); onModelsChanged?.();
      toast({ text: `Added ${model}. Choose it from the model menu under API models.`, icon: "checkmark_circle_fill" });
    } catch (e) { toast({ text: e.message, tone: "error" }); }
    finally { setBusy(""); }
  }
  async function remove(model) {
    setBusy(`remove:${model}`);
    try { await api("/open-models/ollama/remove", { method: "POST", body: { model } }); await load(); }
    catch (e) { toast({ text: e.message, tone: "error" }); }
    finally { setBusy(""); }
  }
  const status = state?.running ? { label: "Running", color: "var(--green)" } : openModelsStatus(state);
  const installed = new Set((state?.models || []).map(item => item.name));
  const pulls = Object.entries(state?.pulls || {}).filter(([model, item]) => item.status !== "done" || !installed.has(model));
  return (
    <SettingsPage title="Ollama" back={{ label: "Accounts", onClick: onBack }}
      actions={<IconButton icon="arrow_clockwise" label="Refresh" onClick={load} />}>
      <DetailHead icon="desktopcomputer" color="var(--gray)" title="Ollama" sub={<StatusPill color={status.color}>{status.label}</StatusPill>} />
      {state && !state.running && (
        <Group header="Set up" footer={state.installed
          ? "Start Ollama, then refresh this page."
          : <>Install Ollama from <span className="mono selectable">ollama.com/download</span>, start it with <span className="mono selectable">ollama serve</span>, then refresh.</>}>
          <Cell title={state.message || "Ollama runs open models on this computer: free, private, and without an account."} />
        </Group>
      )}
      {state?.running && <>
        <Group header="On this computer" footer="Models here run privately on your computer. Add one to use it in Asrār.">
          {!state.models.length && <Cell title="No models yet" sub="Download one below." />}
          {state.models.map(model => (
            <Cell key={model.name} title={<span className="mono">{model.name}</span>}
              sub={[model.parameters, gb(model.size)].filter(Boolean).join(" · ")}>
              {model.uncensored && <UncensoredPill />}
              {model.added
                ? <StatusPill color="var(--green)">Added</StatusPill>
                : <Button size="sm" busy={busy === `add:${model.name}`} disabled={!!busy} onClick={() => add(model.name)}>Add</Button>}
              <Button size="sm" variant="gray" disabled={!!busy} onClick={() => remove(model.name)}>Delete</Button>
            </Cell>
          ))}
        </Group>
        {!!pulls.length && <Group header="Downloading">
          {pulls.map(([model, item]) => (
            <Cell key={model} title={<span className="mono">{model}</span>}
              sub={item.status === "error" ? item.error : item.status}>
              {item.total ? <Meter value={100 * item.completed / item.total} label={`Downloading ${model}`} /> : item.status !== "error" && <Spinner label="Starting" />}
            </Cell>
          ))}
        </Group>}
        <Group header="Suggested" footer="Abliterated models have their refusal behaviour removed. They answer anything, so judge what you ask and what you use the answers for.">
          {state.suggestions.filter(item => !installed.has(item.name)).map(item => (
            <Cell key={item.name} title={<span className="mono">{item.name}</span>} sub={`${item.about} · ${item.size}`}>
              {item.uncensored && <UncensoredPill />}
              <Button size="sm" busy={busy === `pull:${item.name}`} disabled={!!busy || !!state.pulls?.[item.name] && !["done", "error"].includes(state.pulls[item.name].status)}
                onClick={() => pull(item.name)}>Download</Button>
            </Cell>
          ))}
        </Group>
        <Group header="Any model" footer={<>Names come from <span className="mono">ollama.com/search</span>, for example <span className="mono">huihui_ai/llama3.3-abliterated</span>.</>}>
          <FieldCell label="Model" mono value={name} placeholder="name:tag" onChange={setName} onEnter={() => name.trim() && pull(name.trim())} />
        </Group>
        <div className="form-actions"><Button disabled={!name.trim() || !!busy} onClick={() => pull(name.trim())}>Download</Button></div>
      </>}
    </SettingsPage>
  );
}
