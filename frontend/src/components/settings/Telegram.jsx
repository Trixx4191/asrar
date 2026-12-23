import { useCallback, useEffect, useRef, useState } from "react";
import Icon from "../Icon";
import { Button, Spinner, StatusPill, Switch, Tile } from "../ui/Controls";
import { MenuSelect } from "../ui/Menu";
import { Cell, FieldCell, Group } from "../ui/List";
import { useToast } from "../ui/Toast";
import { api, openExternal } from "../../api";
import { PERMISSION_MODES, permissionMode } from "../../permissions";
import { SettingsPage } from "./Page";

// Talk to Asrār from Telegram (backend/core/telegram_bridge.py): your own bot
// relays messages to this computer; only paired accounts get through.
const STATES = {
  running: { label: "Connected", color: "var(--green)" },
  connecting: { label: "Connecting", color: "var(--orange)" },
  offline: { label: "Offline", color: "var(--orange)" },
  conflict: { label: "In use elsewhere", color: "var(--orange)" },
  error: { label: "Error", color: "var(--red)" },
  bad_token: { label: "Token rejected", color: "var(--red)" },
  not_configured: { label: "Not set up", color: "var(--gray)" },
  stopped: { label: "Not running", color: "var(--gray)" },
  off: { label: "Off", color: "var(--gray)" },
};

function minutesLeft(iso) {
  const ms = new Date(iso).getTime() - Date.now();
  if (ms <= 0) return "expired";
  const minutes = Math.ceil(ms / 60000);
  return minutes === 1 ? "1 minute left" : `${minutes} minutes left`;
}

function userTitle(user) {
  return user.name || (user.username ? `@${user.username}` : `Telegram account ${user.id}`);
}

export default function Telegram({ onOpenChat }) {
  const toast = useToast();
  const [status, setStatus] = useState(null);
  const [error, setError] = useState("");
  const [token, setToken] = useState("");
  const [busy, setBusy] = useState("");
  const knownUsers = useRef(null);

  const load = useCallback(async () => {
    try {
      const next = await api("/telegram");
      setStatus(next);
      setError("");
    } catch (e) { setError(e.message); }
  }, []);
  const pairing = !!status?.pairing;
  useEffect(() => {
    load();
    const timer = setInterval(load, pairing ? 2000 : 5000);
    return () => clearInterval(timer);
  }, [load, pairing]);

  // Say so when a phone pairs while the code is on screen.
  useEffect(() => {
    if (!status) return;
    const ids = status.users.map(user => user.id);
    if (knownUsers.current) {
      const added = status.users.find(user => !knownUsers.current.includes(user.id));
      if (added) toast({ text: `Paired with ${userTitle(added)}`, tone: "success" });
    }
    knownUsers.current = ids;
  }, [status, toast]);

  async function act(name, request, success) {
    setBusy(name);
    try {
      const next = await request();
      setStatus(next);
      if (success) toast({ text: success, tone: "success" });
      return true;
    } catch (e) {
      toast({ text: e.message, tone: "error" });
      return false;
    } finally { setBusy(""); }
  }

  async function connect(event) {
    event.preventDefault();
    if (!token.trim()) return;
    if (await act("token", () => api("/telegram/token", { method: "PUT", body: { token: token.trim() } }), "Bot connected")) setToken("");
  }

  const state = STATES[status?.state] || STATES.stopped;
  const bot = status?.bot;
  const mode = permissionMode(status?.permission_mode || "workspace-write");

  return (
    <SettingsPage title="Telegram">
      <p className="form-note top">
        Message Asrār from your phone. Your own Telegram bot passes your messages, voice notes, photos and files to
        Asrār on this computer, and the replies come back in the chat. Asrār has to be running (it can start at login
        from Settings → Routines).
      </p>
      {error && <div className="banner error" role="alert"><Icon name="exclamationmark_circle_fill" /><span className="banner-text">{error}</span></div>}
      {!status && !error && <Group><Cell title="Loading…" tile={<Tile color="var(--gray)"><Spinner label="Loading" /></Tile>} /></Group>}

      {status && (
        <Group header="Bot" footer={status.token_source === "env" ? "The token comes from TELEGRAM_BOT_TOKEN in Asrār's .env file." : undefined}>
          <Cell icon="paperplane_fill" color="var(--blue)" title={bot?.username ? `@${bot.username}` : "Telegram bot"}
            sub={status.detail || (bot?.name ? bot.name : undefined)}>
            <StatusPill color={state.color}>{state.label}</StatusPill>
          </Cell>
          {bot?.link && <Cell icon="arrow_up_right_square" color="var(--teal)" title="Open the bot in Telegram" chevron
            onClick={() => openExternal(bot.link).catch(e => toast({ text: e.message, tone: "error" }))} />}
          {status.configured && (
            <Cell title="Answer messages from Telegram" sub="Turn off to stop the bot without removing it.">
              <Switch label="Answer messages from Telegram" checked={status.enabled} disabled={busy === "enabled"}
                onChange={value => act("enabled", () => api("/telegram", { method: "PATCH", body: { enabled: value } }))} />
            </Cell>
          )}
          {status.token_source === "saved" && (
            <Cell title="Remove the bot's token" destructive disabled={busy === "token"}
              onClick={() => act("token", () => api("/telegram/token", { method: "PUT", body: { token: "" } }), "Token removed")} />
          )}
        </Group>
      )}

      {status && status.token_source !== "saved" && (
        <form onSubmit={connect}>
          <Group header={status.configured ? "Use a different bot" : "Connect your bot"}
            footer="In Telegram, open @BotFather, send /newbot and follow the steps. It replies with a token like 123456789:AAH…; paste it here. The token is kept on this computer only.">
            <Cell icon="person_crop_circle_badge_plus" color="var(--blue)" title="Open @BotFather" chevron
              onClick={() => openExternal("https://t.me/BotFather").catch(e => toast({ text: e.message, tone: "error" }))} />
            <FieldCell label="Token" type="password" value={token} onChange={setToken} placeholder="123456789:AA…" mono maxLength={200} />
          </Group>
          <div className="form-actions">
            <Button type="submit" size="lg" busy={busy === "token"} disabled={busy === "token" || !token.trim()}>Connect bot</Button>
          </div>
        </form>
      )}

      {status?.configured && (
        <Group header="Who can talk to Asrār"
          footer="Only these Telegram accounts get through. Anyone else who finds the bot is told it's private, and nothing they send reaches Asrār.">
          {status.users.map(user => (
            <Cell key={user.id} icon="person_crop_circle_fill" color="var(--green)" title={userTitle(user)}
              sub={user.source === "env" ? "Allowed by TELEGRAM_ALLOWED_USERS in .env"
                : [user.username && user.name ? `@${user.username}` : null, user.paired_at ? `paired ${new Date(user.paired_at).toLocaleDateString()}` : null].filter(Boolean).join(" · ") || undefined}>
              {user.source !== "env" && (
                <Button variant="plain" size="sm" busy={busy === `user:${user.id}`} disabled={!!busy}
                  onClick={() => act(`user:${user.id}`, () => api(`/telegram/users/${user.id}`, { method: "DELETE" }), "Unpaired")}>Unpair</Button>
              )}
            </Cell>
          ))}
          {status.pairing ? <>
            <Cell icon="number" color="var(--orange)" title={`Send the bot:  /pair ${status.pairing.code}`}
              sub={`Or open the pairing link on your phone. One use, ${minutesLeft(status.pairing.expires_at)}.`} />
            {status.pairing.link && <Cell icon="link" color="var(--teal)" title="Open the pairing link" chevron
              onClick={() => openExternal(status.pairing.link).catch(e => toast({ text: e.message, tone: "error" }))} />}
            <Cell title="Cancel pairing" tint disabled={busy === "pair"}
              onClick={() => act("pair", () => api("/telegram/pair", { method: "DELETE" }))} />
          </> : (
            <Cell icon="plus" color="var(--blue)" title={status.users.length ? "Pair another phone" : "Pair your phone"} tint
              disabled={busy === "pair"} onClick={() => act("pair", () => api("/telegram/pair", { method: "POST" }))} />
          )}
        </Group>
      )}

      {status?.configured && (
        <Group header="Tasks from Telegram"
          footer={`${mode.description} Steps that need your OK show Allow and Deny buttons in Telegram; forms asking for passwords or other details wait for you here in the app.`}>
          <Cell icon="lock_shield_fill" color="var(--green)" title="Permissions">
            <MenuSelect label="Permissions for Telegram tasks" value={mode.value} disabled={busy === "mode"}
              options={PERMISSION_MODES.map(item => ({ value: item.value, label: item.label }))}
              onChange={value => act("mode", () => api("/telegram", { method: "PATCH", body: { permission_mode: value } }))} />
          </Cell>
          {status.running.map(run => (
            <Cell key={run.chat_id} icon="hourglass" color="var(--orange)" title="Working on a Telegram message" sub={run.step}
              chevron={!!run.conversation_id} onClick={run.conversation_id ? () => onOpenChat?.(run.conversation_id) : undefined} />
          ))}
        </Group>
      )}

      {status?.configured && (
        <p className="form-note">
          Messages travel through Telegram's servers, and bot chats aren't end-to-end encrypted, so don't send passwords.
          Send /new in the chat to start a fresh conversation, /stop to stop a task, /status to see what Asrār is doing.
        </p>
      )}
    </SettingsPage>
  );
}
