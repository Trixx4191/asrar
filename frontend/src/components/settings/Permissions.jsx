import { useEffect, useState } from "react";
import Icon from "../Icon";
import { Switch } from "../ui/Controls";
import { Cell, FieldCell, Group } from "../ui/List";
import { SettingsPage, useSave } from "./Page";
import { PERMISSION_ICONS, PERMISSION_MODES, permissionMode } from "../../permissions";

const DEFAULT_TOR_PROXY = "socks5://127.0.0.1:9050";

export default function Permissions({ preferences, savePreferences }) {
  const save = useSave(savePreferences);
  const offline = !preferences;
  const mode = permissionMode(preferences?.permission_mode);

  // Local draft for the proxy field; committed on blur/Enter, not per keystroke.
  const [proxy, setProxy] = useState(preferences?.tor_proxy ?? DEFAULT_TOR_PROXY);
  useEffect(() => { setProxy(preferences?.tor_proxy ?? DEFAULT_TOR_PROXY); }, [preferences?.tor_proxy]);
  const commitProxy = () => {
    const next = proxy.trim() || DEFAULT_TOR_PROXY;
    if (next !== (preferences?.tor_proxy ?? DEFAULT_TOR_PROXY)) save({ tor_proxy: next });
    else if (next !== proxy) setProxy(next);
  };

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

      <Group header="Dark web (Tor)"
        footer=".onion addresses always go through Tor automatically. Turn this on to route all web traffic — and the in-app browser — through Tor for anonymity. Needs a local Tor daemon running (e.g. install with “sudo apt install tor”, then start it).">
        <Cell icon="lock_shield" color="var(--purple)" title="Route all traffic through Tor"
          sub="Send every web request and the browser through the Tor proxy, not only .onion sites.">
          <Switch label="Route all traffic through Tor" checked={preferences?.tor_enabled === true} disabled={offline}
            onChange={value => save({ tor_enabled: value })} />
        </Cell>
        <FieldCell label="Tor proxy" value={proxy} onChange={setProxy} onCommit={commitProxy}
          placeholder={DEFAULT_TOR_PROXY} mono disabled={offline} />
      </Group>
    </SettingsPage>
  );
}
