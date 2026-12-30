import { useEffect, useState } from "react";
import Icon from "../Icon";
import { Button, Switch } from "../ui/Controls";
import { Cell, FieldCell, Group, TextAreaCell } from "../ui/List";
import { MenuSelect } from "../ui/Menu";
import { BrandMark } from "../ui/Brand";
import { useToast } from "../ui/Toast";
import { SettingsPage, useSave } from "./Page";
import { RUNTIMES } from "../../catalog";
import { api } from "../../api";
import { runtimeBrand } from "../../brands";

// A text preference edited locally and saved when the field loses focus.
function useDraft(value) {
  const [draft, setDraft] = useState(value ?? "");
  useEffect(() => { setDraft(value ?? ""); }, [value]);
  return [draft, setDraft];
}

export default function General({ preferences, savePreferences, catalogs, connections, onNavigate }) {
  const save = useSave(savePreferences);
  const toast = useToast();
  const [name, setName] = useDraft(preferences?.agent_name);
  const [userName, setUserName] = useDraft(preferences?.user_name);
  const [workspace, setWorkspace] = useDraft(preferences?.workspace);
  const [instructions, setInstructions] = useDraft(preferences?.instructions);
  const offline = !preferences;

  async function commit(key, value, { required = false, label = "" } = {}) {
    const next = key === "instructions" ? value : value.trim();
    const original = preferences?.[key] ?? "";
    if (next === original) return;
    if (required && !next) {
      toast({ text: `${label} can't be empty.`, tone: "warning" });
      ({ agent_name: setName, workspace: setWorkspace })[key]?.(original);
      return;
    }
    if (await save({ [key]: next })) toast({ text: "Saved", tone: "success", duration: 1600 });
  }

  const [browsing, setBrowsing] = useState(false);
  async function browse() {
    if (browsing) return;
    setBrowsing(true);
    try {
      // The desktop window has a native dialog; in a browser tab, Asrār's local
      // backend opens the system folder picker instead.
      const folder = window.asrar?.chooseWorkspace
        ? await window.asrar.chooseWorkspace()
        : (await api("/connections/choose-folder", { method: "POST" }))?.path;
      if (folder && await save({ workspace: folder })) {
        setWorkspace(folder);
        toast({ text: "Workspace changed", tone: "success", duration: 1600 });
      }
    } catch (e) {
      toast({ text: e.message || "Could not open a folder picker", tone: "error" });
    } finally { setBrowsing(false); }
  }

  const runtime = preferences?.runtime || "codex";
  const modelKey = `${runtime}_model`;
  const catalog = catalogs?.[runtime] || [];
  const currentModel = preferences?.[modelKey] || "";
  const modelOptions = [
    { value: "", label: "Account default" },
    ...(currentModel && !catalog.some(model => (model.model || model.id) === currentModel)
      ? [{ value: currentModel, label: currentModel, sub: "Not offered by the account right now" }] : []),
    ...catalog.map(model => ({ value: model.model || model.id, label: model.displayName || model.model || model.id })),
  ];
  const effortKey = runtime === "muse" ? "muse_effort" : runtime === "claude" ? "claude_effort" : "reasoning_effort";

  return (
    <SettingsPage title="General">
      {offline && <div className="banner warning"><Icon name="wifi_exclamationmark" /><span className="banner-text">Connecting to the local backend… Settings will appear when it responds.</span></div>}

      <Group header="You" footer="Shown at the top of a new chat and on your row in the sidebar. Leave it empty to see “How can I help?” instead.">
        <FieldCell label="Your name" value={userName} onChange={setUserName} maxLength={40} placeholder="Add your name" disabled={offline}
          onCommit={() => commit("user_name", userName)} />
      </Group>

      <Group header="Assistant" footer="The name shown in chat and used when Asrār refers to itself.">
        <FieldCell label="Name" value={name} onChange={setName} maxLength={40} disabled={offline}
          onCommit={() => commit("agent_name", name, { required: true, label: "The name" })} />
      </Group>

      <Group header="Workspace" footer="Asrār reads, searches and changes files in this folder. Approvals and sandboxing follow Permissions and safety.">
        <FieldCell label="Folder" value={workspace} onChange={setWorkspace} mono disabled={offline}
          onCommit={() => commit("workspace", workspace, { required: true, label: "The workspace folder" })}>
          <Button variant="gray" size="sm" icon="folder" busy={browsing} disabled={offline || browsing}
            onClick={event => { event.preventDefault(); browse(); }}>Choose…</Button>
        </FieldCell>
      </Group>

      <Group header="Connection" footer={runtime === "api"
        ? <>API models are picked per task. Manage them in <button type="button" className="inline-link" onClick={() => onNavigate("models")}>Models</button>.</>
        : <>New chats use this connection. Sign in or out in <button type="button" className="inline-link" onClick={() => onNavigate("accounts")}>Accounts</button>.</>}>
        <Cell title="Use" icon="link" color="var(--blue)">
          <MenuSelect label="Connection" value={runtime} disabled={offline}
            options={RUNTIMES.map(item => ({
              value: item.id, label: item.label,
              icon: runtimeBrand(item.id) ? <BrandMark brand={runtimeBrand(item.id)} className="mi-icon" /> : "cube",
              sub: item.id === "api" ? "Your provider keys" : connections?.[item.id]?.connected ? "Connected" : "Not connected",
            }))}
            onChange={value => save({ runtime: value })} />
        </Cell>
        {runtime !== "api" && (
          <Cell title="Default model" icon="cube" color="var(--indigo)">
            <MenuSelect label="Default model" value={currentModel} options={modelOptions}
              disabled={offline || !connections?.[runtime]?.connected}
              onChange={value => save({ [modelKey]: value || null, ...(runtime === "kimi" ? {} : { [effortKey]: null }) })} />
          </Cell>
        )}
      </Group>

      <Group header="Custom instructions" footer={`Added to every task, whichever connection runs it. ${instructions.length.toLocaleString()} of 12,000 characters.`}>
        <TextAreaCell label="Custom instructions" value={instructions} onChange={setInstructions} rows={6} maxLength={12000}
          placeholder="For example: prefer small commits, explain changes briefly, use British spelling." disabled={offline}
          onCommit={() => commit("instructions", instructions)} />
      </Group>

      <Group header="Chat">
        <Cell title="Show activity" sub="Tool steps, thinking, routing and timing under each answer.">
          <Switch label="Show activity" checked={preferences?.show_activity !== false} disabled={offline}
            onChange={value => save({ show_activity: value })} />
        </Cell>
        <Cell title="Return sends" sub="Shift Return adds a new line. Ctrl Return always sends.">
          <Switch label="Return sends" checked={!!preferences?.enter_to_send} disabled={offline}
            onChange={value => save({ enter_to_send: value })} />
        </Cell>
      </Group>
    </SettingsPage>
  );
}
