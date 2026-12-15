import { useEffect, useState } from "react";
import Icon from "../Icon";
import { IconButton, Switch } from "../ui/Controls";
import { api } from "../../api";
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

      <BrowserSettings preferences={preferences} save={save} offline={offline} />
    </SettingsPage>
  );
}

// The agent's browser: visible window, remembered sign-ins, and the account
// details the user has handed it (stored encrypted; values never leave the vault).
function BrowserSettings({ preferences, save, offline }) {
  const [accounts, setAccounts] = useState({ entries: [], has_logins: false });
  const [error, setError] = useState("");
  const load = () => api("/browser/accounts").then(setAccounts).catch(e => setError(e.message));
  useEffect(() => { if (!offline) load(); }, [offline]);

  async function remove(path) {
    setError("");
    try { await api(path, { method: "DELETE" }); await load(); } catch (e) { setError(e.message); }
  }

  const sites = {};
  for (const entry of accounts.entries) (sites[entry.site || "Other"] ||= []).push(entry);

  return (
    <>
      <Group header="Browser"
        footer="Show the window to watch Asrār work, and to take over for steps only you should do, like a CAPTCHA or a verification code. Takes effect the next time a chat opens the browser.">
        <Cell icon="macwindow" color="var(--blue)" title="Show the browser window"
          sub="Open the agent's browser on screen instead of in the background.">
          <Switch label="Show the browser window" checked={preferences?.browser_visible === true} disabled={offline}
            onChange={value => save({ browser_visible: value })} />
        </Cell>
        <Cell icon="person_crop_circle_badge_checkmark" color="var(--green)" title="Remember sign-ins"
          sub="Stay signed in to sites between chats.">
          <Switch label="Remember sign-ins" checked={preferences?.browser_remember_logins !== false} disabled={offline}
            onChange={value => save({ browser_remember_logins: value })} />
        </Cell>
        {accounts.has_logins && (
          <Cell icon="square_arrow_left" color="var(--red)" title="Sign out of every site" destructive
            onClick={() => remove("/browser/logins")} disabled={offline} />
        )}
      </Group>

      <Group header="Saved account details"
        footer={error || "Details you gave Asrār for signing up or in. Passwords are encrypted on this computer and are never shown to the AI."}>
        {Object.keys(sites).length === 0 && <Cell title="None yet" sub="Ask Asrār to create an account and it will ask you for the details." />}
        {Object.entries(sites).map(([site, entries]) => (
          <Cell key={site} icon="globe" color="var(--indigo)" title={site}
            sub={entries.map(entry => entry.secret ? `${entry.label} ••••` : entry.label).join(" · ")}>
            <IconButton icon="trash" label={`Forget details for ${site}`} disabled={offline}
              onClick={() => remove(site === "Other" ? `/browser/accounts/${entries[0].id}` : `/browser/accounts?site=${encodeURIComponent(site)}`)} />
          </Cell>
        ))}
      </Group>
    </>
  );
}
