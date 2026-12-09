import { useEffect, useState } from "react";
import Icon from "../Icon";
import { Button, IconButton, Spinner, StatusPill, Switch, Tile } from "../ui/Controls";
import { Cell, FieldCell, Group } from "../ui/List";
import { MenuSelect } from "../ui/Menu";
import { BrandMark, BrandTile } from "../ui/Brand";
import { useConfirm } from "../ui/Sheet";
import { useToast } from "../ui/Toast";
import { DetailHead, SettingsPage, SubStack, useSubPages } from "./Page";
import { api } from "../../api";
import { EFFORTS, contextLabel, effortLabel, modelStatus, providerColor } from "../../catalog";
import { modelBrand, providerBrand, providerName } from "../../brands";

const PROTOCOLS = { openai_compatible: "OpenAI compatible", anthropic: "Anthropic Messages", google: "Google Generate Content" };
const monogram = provider => (provider || "?").replace(/[^A-Za-z0-9]/g, "").charAt(0).toUpperCase() || "?";

// The maker's logo, or the provider's initial when the logo isn't known.
function ModelTile({ model }) {
  const brand = modelBrand(model);
  return brand ? <BrandTile brand={brand} /> : <Tile color={providerColor(model.provider)}>{monogram(model.provider)}</Tile>;
}

function ModelCell({ model, onOpen }) {
  const status = modelStatus(model);
  return (
    <Cell tile={<ModelTile model={model} />}
      title={model.display_name} sub={[providerName(model.provider), contextLabel(model.context_window)].filter(Boolean).join(" · ")}
      className={model.enabled === false ? "dimmed" : ""} data-nav-key={`model:${model.key}`} chevron
      onClick={() => onOpen(model.key)}>
      <StatusPill color={status.color}>{status.label}</StatusPill>
    </Cell>
  );
}

function ModelList({ models, onOpen, onAdd, refreshModels }) {
  const [refreshing, setRefreshing] = useState(false);
  const hosted = models.filter(model => model.small_model === true);
  const apiModels = models.filter(model => model.small_model !== true);
  const ready = models.filter(model => model.enabled !== false && model.validation?.ready).length;
  async function refresh() { setRefreshing(true); await refreshModels(); setRefreshing(false); }
  return (
    <SettingsPage title="Models" actions={<>
      <IconButton icon="arrow_clockwise" label="Refresh" disabled={refreshing} onClick={refresh} />
      <IconButton icon="plus" label="Add model" onClick={onAdd} />
    </>}>
      <Group header="API models" action={<span className="group-h-value">{ready} ready</span>}
        footer="With API models, Asrār picks a model for each task from the ones that are on. Keys come from your .env file; provider billing may apply.">
        {apiModels.map(model => <ModelCell key={model.key} model={model} onOpen={onOpen} />)}
        {!apiModels.length && <Cell title="No API models yet" sub="Add one by its model ID or page URL." />}
        <Cell icon="plus" color="var(--tint-fill)" title="Add model…" tint data-nav-key="add" onClick={onAdd} />
      </Group>
      {hosted.length > 0 && (
        <Group header="Self-hosted" footer="Models you run yourself, for example on Kaggle.">
          {hosted.map(model => <ModelCell key={model.key} model={model} onOpen={onOpen} />)}
        </Group>
      )}
    </SettingsPage>
  );
}

function testedLabel(iso) {
  if (!iso) return "";
  try { return `Tested ${new Date(iso).toLocaleString([], { dateStyle: "medium", timeStyle: "short" })}`; }
  catch { return ""; }
}

function ModelDetail({ model, onBack, refreshModels }) {
  const toast = useToast();
  const confirm = useConfirm();
  const [testing, setTesting] = useState(false);
  const [maxTokens, setMaxTokens] = useState(model?.max_output_tokens ? String(model.max_output_tokens) : "");
  useEffect(() => { setMaxTokens(model?.max_output_tokens ? String(model.max_output_tokens) : ""); }, [model?.max_output_tokens]);

  if (!model) {
    return (
      <SettingsPage title="Model" back={{ label: "Models", onClick: onBack }}>
        <Group><Cell title="This model is no longer registered." /></Group>
      </SettingsPage>
    );
  }

  const path = `/models/${encodeURIComponent(model.key)}`;
  const status = modelStatus(model);
  async function patch(body, done) {
    try { await api(path, { method: "PATCH", body }); await refreshModels(); if (done) toast({ text: done, tone: "success", duration: 1800 }); }
    catch (e) { toast({ text: e.message, tone: "error" }); }
  }
  async function toggle(enabled) {
    try { await api(`${path}/toggle`, { method: "PATCH", body: { enabled } }); await refreshModels(); }
    catch (e) { toast({ text: e.message, tone: "error" }); }
  }
  async function test() {
    setTesting(true);
    try {
      const result = await api(`${path}/test`, { method: "POST" });
      const validation = result.validation || {};
      toast(validation.ready
        ? { text: `${model.display_name} is ready`, tone: "success" }
        : { text: validation.message || "The test did not pass", tone: "warning" });
      await refreshModels();
    } catch (e) { toast({ text: e.message, tone: "error" }); }
    finally { setTesting(false); }
  }
  async function remove() {
    const ok = await confirm({
      title: `Remove ${model.display_name}?`, message: "Asrār stops using this model. Your API key stays in .env; you can add the model again later.",
      confirmLabel: "Remove model", destructive: true, icon: "trash",
    });
    if (!ok) return;
    try {
      await api(path, { method: "DELETE" });
      onBack();
      await refreshModels();
      toast({ text: `Removed ${model.display_name}`, icon: "trash" });
    } catch (e) { toast({ text: e.message, tone: "error" }); }
  }
  function commitMaxTokens() {
    const value = maxTokens.trim();
    const number = value ? Number.parseInt(value, 10) : 0;
    if (value && (!Number.isFinite(number) || number < 1)) {
      toast({ text: "Enter a whole number of tokens, or leave it empty.", tone: "warning" });
      setMaxTokens(model.max_output_tokens ? String(model.max_output_tokens) : "");
      return;
    }
    if (number === (model.max_output_tokens || 0)) return;
    patch({ max_output_tokens: number }, number ? `Output limited to ${number.toLocaleString()} tokens` : "Using the provider's output limit");
  }

  const effortOptions = [
    ...EFFORTS,
    ...(model.reasoning_effort && !EFFORTS.some(item => item.value === model.reasoning_effort)
      ? [{ value: model.reasoning_effort, label: effortLabel(model.reasoning_effort) }] : []),
  ];
  const validation = model.validation || {};

  return (
    <SettingsPage title={model.display_name} back={{ label: "Models", onClick: onBack }}>
      <DetailHead brand={modelBrand(model)} color={providerColor(model.provider)} monogram={monogram(model.provider)} title={model.display_name}
        sub={<span className="mono selectable">{model.id}</span>}>
        <StatusPill color={status.color}>{status.label}</StatusPill>
      </DetailHead>

      <Group footer="Turned-off models are never picked, and can't be chosen in chat.">
        <Cell title="Use this model">
          <Switch label="Use this model" checked={model.enabled !== false} onChange={toggle} />
        </Cell>
      </Group>

      <Group header="Thinking" footer="How much the model reasons before it answers. Each provider receives this in its own format; models without reasoning ignore it.">
        <Cell title="Effort">
          <MenuSelect label="Thinking effort" value={model.reasoning_effort || ""} options={effortOptions}
            onChange={value => patch({ reasoning_effort: value }, `Thinking: ${effortLabel(value)}`)} />
        </Cell>
        <FieldCell label="Max output" value={maxTokens} onChange={value => setMaxTokens(value.replace(/[^\d]/g, ""))} inputMode="numeric"
          placeholder="Provider default" mono onCommit={commitMaxTokens} />
      </Group>

      <Group header="Connection test" footer="Sends a short request, including a tool call. Tests may use provider credits.">
        <Cell title={status.label} sub={validation.message || testedLabel(validation.tested_at) || "Not tested yet."}
          tile={<Tile icon={validation.ready ? "checkmark_seal_fill" : "bolt_horizontal_fill"} color={status.color} />} />
        <Cell title={testing ? "Testing…" : "Test connection"} tint center disabled={testing} onClick={test}>
          {testing && <Spinner label="Testing" />}
        </Cell>
      </Group>

      <Group header="Details">
        <Cell title="Provider" value={providerName(model.provider)} />
        {model.protocol && <Cell title="Protocol" value={PROTOCOLS[model.protocol] || model.protocol} />}
        {model.context_window > 0 && <Cell title="Context window" value={`${Number(model.context_window).toLocaleString()} tokens`} />}
        {model.api_base && <Cell title="Endpoint" value={model.api_base} mono className="wrap-val" />}
        <Cell title="API key" value={model.configured === false
          ? <span className="warn-text">Set {model.api_key_env || "the provider key"} in .env</span>
          : model.api_key_env ? <span className="mono">{model.api_key_env}</span> : "Not needed"} />
        {model.strengths?.length > 0 && <Cell title="Good at" value={model.strengths.map(item => item.replace(/_/g, " ")).join(", ")} className="wrap-val" />}
        {model.configuration_error && <Cell title="Problem" sub={model.configuration_error} tile={<Tile icon="exclamationmark_triangle_fill" color="var(--orange)" />} />}
      </Group>

      <Group>
        <Cell title="Remove model…" destructive onClick={remove} />
      </Group>
    </SettingsPage>
  );
}

function AddModel({ onBack, onAdded }) {
  const toast = useToast();
  const [name, setName] = useState("");
  const [provider, setProvider] = useState("");
  const [apiBase, setApiBase] = useState("");
  const [apiKeyEnv, setApiKeyEnv] = useState("");
  const [protocol, setProtocol] = useState("openai_compatible");
  const [providers, setProviders] = useState([]);
  const [protocols, setProtocols] = useState(Object.keys(PROTOCOLS));
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");

  useEffect(() => {
    api("/models/providers").then(data => {
      setProviders(Object.keys(data.providers || {}));
      if (Array.isArray(data.protocols) && data.protocols.length) setProtocols(data.protocols);
    }).catch(() => {});
  }, []);

  async function add(event) {
    event?.preventDefault();
    if (!name.trim() || busy) return;
    setBusy(true); setError("");
    try {
      const result = await api("/models/lookup", { method: "POST", body: {
        name_or_url: name.trim(),
        ...(provider && { provider }),
        ...(provider === "custom" && { protocol, ...(apiBase && { api_base: apiBase.trim() }), ...(apiKeyEnv && { api_key_env: apiKeyEnv.trim() }) }),
      } });
      if (!result.success) throw new Error(result.detail || "Could not register the model. Check its exact ID and provider.");
      const validation = result.model.validation || {};
      toast({ text: `${validation.ready ? "Ready" : "Added"}: ${result.model.display_name}`, tone: validation.ready ? "success" : "info" });
      onAdded(result.model.key);
    } catch (e) { setError(e.message); }
    finally { setBusy(false); }
  }

  return (
    <SettingsPage title="Add model" back={{ label: "Models", onClick: onBack }}>
      <form onSubmit={add}>
        <Group footer="Asrār looks the model up, registers it and runs a short test, which may use provider credits.">
          <FieldCell label="Model" value={name} onChange={setName} placeholder="Model ID or URL" mono required autoFocus />
          <Cell title="Provider">
            <MenuSelect label="Provider" value={provider}
              options={[
                { value: "", label: "Detect automatically", icon: "wand_stars" },
                ...providers.map(item => {
                  const brand = providerBrand(item);
                  return { value: item, label: providerName(item), icon: brand ? <BrandMark brand={brand} className="mi-icon" /> : "cube" };
                }),
                { value: "custom", label: "Custom endpoint", icon: "link" },
              ]}
              onChange={setProvider} />
          </Cell>
        </Group>
        {provider === "custom" && (
          <Group header="Custom endpoint" footer="Give the name of the environment variable that holds the key, not the key itself.">
            <FieldCell label="Base URL" value={apiBase} onChange={setApiBase} placeholder="https://provider.example/v1" mono type="url" />
            <FieldCell label="Key variable" value={apiKeyEnv} onChange={setApiKeyEnv} placeholder="CUSTOM_API_KEY" mono pattern="[A-Za-z_][A-Za-z0-9_]*" />
            <Cell title="Protocol">
              <MenuSelect label="Protocol" value={protocol} options={protocols.map(item => ({ value: item, label: PROTOCOLS[item] || item }))} onChange={setProtocol} />
            </Cell>
          </Group>
        )}
        {error && <div className="banner error" role="alert"><Icon name="exclamationmark_circle_fill" /><span className="banner-text">{error}</span></div>}
        <div className="form-actions">
          <Button type="submit" size="lg" busy={busy} disabled={busy || !name.trim()}>{busy ? "Adding…" : "Add model"}</Button>
        </div>
      </form>
    </SettingsPage>
  );
}

export default function Models({ models, refreshModels }) {
  const nav = useSubPages();
  const page = nav.current;
  return (
    <SubStack nav={nav}>
      {page?.id === "detail" ? (
        <ModelDetail model={models.find(model => model.key === page.modelKey)} onBack={nav.pop} refreshModels={refreshModels} />
      ) : page?.id === "add" ? (
        <AddModel onBack={nav.pop} onAdded={async key => { await refreshModels(); nav.replace({ id: "detail", key: `model:${key}`, modelKey: key }); }} />
      ) : (
        <ModelList models={models} refreshModels={refreshModels}
          onOpen={key => nav.push({ id: "detail", key: `model:${key}`, modelKey: key }, `model:${key}`)}
          onAdd={() => nav.push({ id: "add", key: "add" }, "add")} />
      )}
    </SubStack>
  );
}
