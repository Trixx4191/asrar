import Icon from "../Icon";
import { Switch } from "../ui/Controls";
import { Cell, Group } from "../ui/List";
import { SettingsPage, useSave } from "./Page";
import { PERMISSION_ICONS, PERMISSION_MODES, permissionMode } from "../../permissions";

export default function Permissions({ preferences, savePreferences }) {
  const save = useSave(savePreferences);
  const offline = !preferences;
  const mode = permissionMode(preferences?.permission_mode);

  function onKeyDown(event) {
    const index = PERMISSION_MODES.findIndex(item => item.value === mode.value);
    const step = event.key === "ArrowDown" || event.key === "ArrowRight" ? 1 : event.key === "ArrowUp" || event.key === "ArrowLeft" ? -1 : 0;
    if (!step || offline) return;
    event.preventDefault();
    const next = PERMISSION_MODES[(index + step + PERMISSION_MODES.length) % PERMISSION_MODES.length];
    save({ permission_mode: next.value });
    requestAnimationFrame(() => document.querySelector(`.settings-layer [data-mode-value="${next.value}"]`)?.focus());
  }

  return (
    <SettingsPage title="Permissions and safety">
      {offline && <div className="banner warning"><Icon name="wifi_exclamationmark" /><span className="banner-text">Connecting to the local backend…</span></div>}
      <Group header="Permission mode"
        footer="For API models run by Asrār. ChatGPT, Claude, Kimi and Muse follow their own app's approval rules.">
        <div role="radiogroup" aria-label="Permission mode" className="radio-cells" onKeyDown={onKeyDown}>
          {PERMISSION_MODES.map(item => (
            <Cell key={item.value} check checked={mode.value === item.value} disabled={offline}
              icon={PERMISSION_ICONS[item.value].icon} color={PERMISSION_ICONS[item.value].color}
              title={item.label} sub={item.description} data-mode-value={item.value} tabIndex={mode.value === item.value ? 0 : -1}
              onClick={() => { if (item.value !== mode.value) save({ permission_mode: item.value }); }} />
          ))}
        </div>
      </Group>

      <Group header="Safety">
        <Cell icon="clock_fill" color="var(--indigo)" title="Snapshot files before changes"
          sub="Restore a turn's files from the chat, or with Undo. Snapshots stay in Asrār's data folder.">
          <Switch label="Snapshot files before changes" checked={preferences?.checkpoints !== false} disabled={offline}
            onChange={value => save({ checkpoints: value })} />
        </Cell>
        <Cell icon="globe" color="var(--teal)" title="Network for sandboxed commands"
          sub="Applies to commands sandboxed in Read only and Workspace modes. Turn off to block downloads and web requests from them.">
          <Switch label="Network for sandboxed commands" checked={preferences?.command_network !== false} disabled={offline}
            onChange={value => save({ command_network: value })} />
        </Cell>
      </Group>
    </SettingsPage>
  );
}
