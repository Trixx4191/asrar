import { useEffect, useState } from "react";
import Icon from "../Icon";
import Toolbar from "../shell/Toolbar";
import { IconButton } from "../ui/Controls";
import { MenuButton, MenuItem, MenuSection, MenuSeparator } from "../ui/Menu";
import { BrandMark } from "../ui/Brand";
import { useToast } from "../ui/Toast";
import { api } from "../../api";
import { PERMISSION_ICONS, PERMISSION_MODES, permissionMode } from "../../permissions";
import { EFFORTS, RUNTIMES, contextLabel, effortLabel, runtimeLabel } from "../../catalog";
import { modelBrand, providerName, runtimeBrand } from "../../brands";

// A company logo for a menu row, or a plain symbol when there's no logo.
const logo = (brand, fallback = "cube") => brand ? <BrandMark brand={brand} className="mi-icon" /> : fallback;

function subscriptionKeys(runtime) {
  return {
    modelKey: `${runtime}_model`,
    effortKey: runtime === "muse" ? "muse_effort" : runtime === "claude" ? "claude_effort" : "reasoning_effort",
  };
}

function ModelMenu({ runtime, preferences, models, forceModel, onForceModelChange, catalogs, connections, busy, onChangeSettings, onOpenSettings, onModelsChanged }) {
  const toast = useToast();
  const connected = runtime === "api" || !!connections[runtime]?.connected;
  const enabled = models.filter(model => model.enabled !== false);
  const forced = models.find(model => model.key === forceModel);
  const { modelKey, effortKey } = subscriptionKeys(runtime);
  const catalog = catalogs[runtime] || [];
  const current = preferences?.[modelKey];
  const selected = catalog.find(model => (model.model || model.id) === current) || catalog.find(model => model.isDefault);
  const label = runtime === "api"
    ? forced?.display_name || "Auto"
    : catalog.find(model => (model.model || model.id) === current)?.displayName || current || runtimeLabel(runtime);

  const buttonBrand = runtime === "api" ? (forced ? modelBrand(forced) : null) : runtimeBrand(runtime);

  async function setApiEffort(value) {
    try {
      await api(`/models/${encodeURIComponent(forced.key)}`, { method: "PATCH", body: { reasoning_effort: value } });
      onModelsChanged?.();
    } catch (e) { toast({ text: e.message, tone: "error" }); }
  }

  const menu = () => <>
    <MenuSection title="Connection">
      {RUNTIMES.map(item => (
        <MenuItem key={item.id} icon={logo(runtimeBrand(item.id))} checked={runtime === item.id} disabled={busy || !preferences}
          sub={item.id === "api" ? null : connections[item.id]?.connected ? null : "Not connected"}
          onSelect={() => { if (item.id !== runtime) onChangeSettings({ runtime: item.id }); }}>{item.label}</MenuItem>
      ))}
    </MenuSection>
    <MenuSeparator />
    {runtime === "api" ? (
      <MenuSection title="Model">
        <MenuItem icon="wand_stars" checked={!forceModel} disabled={busy} sub="Picks a model for each task" onSelect={() => onForceModelChange(null)}>Auto-select</MenuItem>
        {enabled.map(model => (
          <MenuItem key={model.key} icon={logo(modelBrand(model))} checked={forceModel === model.key} disabled={busy}
            sub={[providerName(model.provider), contextLabel(model.context_window)].filter(Boolean).join(" · ")}
            onSelect={() => onForceModelChange(model.key)}>{model.display_name}</MenuItem>
        ))}
        {forced && (
          <MenuItem icon="lightbulb" value={effortLabel(forced.reasoning_effort)} disabled={busy} submenu={{
            title: "Thinking",
            render: () => EFFORTS.map(item => (
              <MenuItem key={item.value} checked={(forced.reasoning_effort || "") === item.value}
                onSelect={() => setApiEffort(item.value)}>{item.label}</MenuItem>
            )),
          }}>Thinking</MenuItem>
        )}
      </MenuSection>
    ) : (
      <MenuSection title="Model">
        <MenuItem checked={!current} disabled={busy || !connected}
          onSelect={() => onChangeSettings({ [modelKey]: null, ...(runtime === "kimi" ? {} : { [effortKey]: null }) })}>Account default</MenuItem>
        {current && !catalog.some(model => (model.model || model.id) === current) && <MenuItem checked disabled>{current} (unavailable)</MenuItem>}
        {catalog.map(model => {
          const value = model.model || model.id;
          return (
            <MenuItem key={model.id} checked={value === current} disabled={busy || !connected}
              onSelect={() => onChangeSettings({ [modelKey]: value, ...(runtime === "kimi" ? {} : { [effortKey]: null }) })}>
              {model.displayName || model.model}
            </MenuItem>
          );
        })}
        {runtime !== "kimi" && selected?.supportedReasoningEfforts?.length > 0 && (
          <MenuItem icon="lightbulb" value={effortLabel(preferences?.[effortKey])} disabled={busy || !connected} submenu={{
            title: "Thinking",
            render: () => <>
              <MenuItem checked={!preferences?.[effortKey]} onSelect={() => onChangeSettings({ [effortKey]: null })}>Default effort</MenuItem>
              {selected.supportedReasoningEfforts.map(level => (
                <MenuItem key={level.reasoningEffort} checked={preferences?.[effortKey] === level.reasoningEffort} sub={level.description}
                  onSelect={() => onChangeSettings({ [effortKey]: level.reasoningEffort })}>{effortLabel(level.reasoningEffort)}</MenuItem>
              ))}
            </>,
          }}>Thinking</MenuItem>
        )}
        {!connected && <MenuItem icon="person_crop_circle_badge_plus" onSelect={() => onOpenSettings("accounts", runtime)}>Connect {runtimeLabel(runtime)}…</MenuItem>}
      </MenuSection>
    )}
    <MenuSeparator />
    <MenuItem icon="slider_horizontal_3" onSelect={() => onOpenSettings("models")}>Manage models…</MenuItem>
    <MenuItem icon="person_crop_circle" onSelect={() => onOpenSettings("accounts")}>Accounts…</MenuItem>
  </>;

  return (
    <MenuButton className="capsule" label={`Model: ${label}`} title="Connection and model" menu={menu}>
      {buttonBrand ? <BrandMark brand={buttonBrand} /> : <Icon name={runtime === "api" ? "cube" : "person_crop_circle"} />}
      <span className="lbl">{label}</span>
      {!connected && <span className="warn-dot" aria-hidden="true" />}
      <Icon name="chevron_down" className="chev" />
    </MenuButton>
  );
}

function PermissionMenu({ preferences, busy, onChangeSettings }) {
  const mode = permissionMode(preferences?.permission_mode);
  return (
    <MenuButton className="capsule" label={`Permissions: ${mode.label}`} title={mode.description} disabled={busy || !preferences}
      menu={() => (
        <MenuSection title="Permission mode">
          {PERMISSION_MODES.map(item => (
            <MenuItem key={item.value} icon={PERMISSION_ICONS[item.value].icon} checked={mode.value === item.value} sub={item.description}
              onSelect={() => { if (item.value !== mode.value) onChangeSettings({ permission_mode: item.value }); }}>{item.label}</MenuItem>
          ))}
        </MenuSection>
      )}>
      <Icon name={PERMISSION_ICONS[mode.value].icon} />
      <span className="lbl">{mode.label}</span>
      <Icon name="chevron_down" className="chev" />
    </MenuButton>
  );
}

const folderName = path => path?.split(/[\\/]/).filter(Boolean).pop() || path;
// Where a folder is, shortened to its last two parents: "…/Documents/Projects".
function parentFolder(path) {
  const parts = path.split(/[\\/]/).filter(Boolean).slice(0, -1);
  return parts.length > 2 ? `…/${parts.slice(-2).join("/")}` : `/${parts.join("/")}`;
}

// The folder menu's rows, loaded each time the menu opens: this chat's folder,
// the default for new chats, and the folders of recent chats.
function FolderItems({ workspace, onChangeFolder, onBrowseFolder }) {
  const [folders, setFolders] = useState([workspace]);
  useEffect(() => {
    let live = true;
    api("/conversations/folders")
      .then(data => { if (live) setFolders([...new Set([workspace, data.default, ...data.folders])].filter(Boolean).slice(0, 8)); })
      .catch(() => {});
    return () => { live = false; };
  }, [workspace]);
  return <>
    <MenuSection title="Work in">
      {folders.map(path => (
        <MenuItem key={path} icon="folder" checked={path === workspace} sub={parentFolder(path)}
          onSelect={() => { if (path !== workspace) onChangeFolder(path); }}>{folderName(path)}</MenuItem>
      ))}
    </MenuSection>
    <MenuSeparator />
    <MenuItem icon="folder_badge_plus" onSelect={onBrowseFolder}>Choose folder…</MenuItem>
  </>;
}

function FolderMenu({ workspace, busy, onChangeFolder, onBrowseFolder }) {
  return (
    <MenuButton className="capsule" label={`Folder: ${workspace}`} align="start" disabled={busy}
      title={busy ? `${workspace} (wait for the task to finish to change folder)` : `${workspace}\nChange the folder this chat works in`}
      menu={() => <FolderItems workspace={workspace} onChangeFolder={onChangeFolder} onBrowseFolder={onBrowseFolder} />}>
      <Icon name="folder" /><span className="lbl">{folderName(workspace)}</span><Icon name="chevron_down" className="chev" />
    </MenuButton>
  );
}

// Under the message box: where the chat works, how much it may do on its own
// (API models), and the connection and model, with a note while a task runs.
export function ChatPickers({ workspace, runtime, busy, note, onChangeFolder, onBrowseFolder, ...modelProps }) {
  return (
    <div className="pickers">
      {workspace && <FolderMenu workspace={workspace} busy={busy} onChangeFolder={onChangeFolder} onBrowseFolder={onBrowseFolder} />}
      {runtime === "api" && <PermissionMenu preferences={modelProps.preferences} busy={busy} onChangeSettings={modelProps.onChangeSettings} />}
      <span className="pickers-note">{note}</span>
      <ModelMenu runtime={runtime} busy={busy} {...modelProps} />
    </div>
  );
}

export default function ChatToolbar({ title, scroll, busy, canUndo, restoreBusy, onUndo, canExport, onExport, onNewChat, conversationId, onDelete }) {
  return (
    <Toolbar title={title} scroll={scroll}>
      {canUndo && <IconButton icon="arrow_uturn_left" label="Undo the last turn's file changes" disabled={busy || restoreBusy} onClick={onUndo} />}
      <MenuButton className="icon-btn" label="More" menu={() => <>
        <MenuItem icon="square_pencil" shortcut="Ctrl ⇧ O" onSelect={onNewChat}>New chat</MenuItem>
        <MenuItem icon="square_arrow_up" disabled={!canExport || busy} onSelect={onExport}>Export as Markdown</MenuItem>
        {canUndo && <MenuItem icon="arrow_uturn_left" disabled={busy || restoreBusy} onSelect={onUndo}>Undo last turn's changes</MenuItem>}
        {conversationId && <>
          <MenuSeparator />
          <MenuItem icon="trash" destructive disabled={busy} onSelect={() => onDelete(conversationId)}>Delete chat…</MenuItem>
        </>}
      </>}>
        <Icon name="ellipsis" />
      </MenuButton>
    </Toolbar>
  );
}
