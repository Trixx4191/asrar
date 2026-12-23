# Messaging: Telegram chat and messaging MCP servers

Two separate features:

| | What it does | Set up in |
|---|---|---|
| **Talk to Asrār from Telegram** | You message your own bot; Asrār runs the task on this computer and answers in the chat | Settings → Telegram |
| **Messaging MCP servers** | Asrār's agent can read and send messages in Telegram, Discord, Slack, Signal and WhatsApp for you | `scripts/connect-messaging` |

## Talk to Asrār from Telegram

1. In Telegram, open [@BotFather](https://t.me/BotFather), send `/newbot` and follow the steps.
   It replies with a token like `123456789:AAH…`.
2. In Asrār, open **Settings → Telegram**, paste the token and choose **Connect bot**.
3. Choose **Pair your phone**. Send the bot `/pair <code>`, or open the pairing link on your phone.
   The code works once and expires after 10 minutes.

Then just message the bot. You can send text, voice notes (transcribed with Groq Whisper, so a
Groq key is needed), photos and files up to 20 MB. Files Asrār offers come back as documents.

| Command | |
|---|---|
| `/new` | start a new conversation |
| `/stop` | stop the running task |
| `/status` | what Asrār is doing now |
| `/help` | the list of commands |

Each Telegram chat is one Asrār conversation. It shows in the sidebar as "Telegram · …", so you
can carry on from the desktop. A message sent while a task runs is added to that task, the same
as typing in the desktop app while it works.

**Safety**

- Only paired Telegram accounts get through. Anyone else is told the bot is private, and
  nothing they send reaches the agent. Telegram itself sets the sender's account ID, so it can't
  be faked.
- The bot answers private chats only. It leaves any group it is added to.
- Tasks from Telegram use their own permission mode, **Workspace** by default, not the
  desktop's. A step that needs approval shows **Allow once / Allow for this chat / Deny**
  buttons. Forms that ask for passwords or other details are never answered over Telegram; they
  wait for you in the desktop app.
- The token, the pairings and the chat list are kept in `~/.local/share/Asrar/telegram.json`
  (owner-only). The token is never sent back to the app and is removed from HTTP logs.
- Bot chats go through Telegram's servers and aren't end-to-end encrypted. Don't send passwords.

**Running it**

The bot only works while Asrār's backend is running. Turn on **Start Asrār when I log in**
(Settings → Routines) to keep it available. Only the real server process polls the bot
(`main.py`); tests, the CLI and commands the agent runs never do. If two copies of Asrār use
the same bot, the status shows "In use elsewhere".

| Variable (`.env`) | |
|---|---|
| `TELEGRAM_BOT_TOKEN` | the token, instead of pasting it in Settings |
| `TELEGRAM_ALLOWED_USERS` | numeric Telegram account IDs to allow without pairing, comma-separated |
| `TELEGRAM_PERMISSION_MODE` | `read-only`, `ask`, `workspace-write` or `full-access` |
| `TELEGRAM_PROXY` | e.g. `socks5://127.0.0.1:9050`, where Telegram is blocked |
| `ASRAR_TELEGRAM=0` | never start the bot |

Code: `backend/core/telegram_bridge.py`, routes in `backend/api/routes/telegram.py`, page in
`frontend/src/components/settings/Telegram.jsx`.

## Messaging MCP servers

```bash
scripts/connect-messaging prepare      # download and build every server, no questions
scripts/connect-messaging telegram     # then connect each one you want
scripts/connect-messaging discord
scripts/connect-messaging slack
scripts/connect-messaging signal
scripts/connect-messaging whatsapp
scripts/connect-messaging status --check
```

Each command installs the server under `~/.local/share/Asrar/mcp-servers`. It walks you through
the one step only you can do, adds the server to `config/mcp_servers.json` and checks that it
connects. Run a command again to update the server, or add `--again` to log in again. The
agent sees the tools as `mcp_<name>_<tool>`. They are listed in Settings → MCP servers.

| App | Server | What you need | Signs in as |
|---|---|---|---|
| Telegram | [chigwell/telegram-mcp](https://github.com/chigwell/telegram-mcp) | api_id and api_hash from [my.telegram.org/apps](https://my.telegram.org/apps), then a QR or phone-code login | your account |
| Discord | [SaseQ/discord-mcp](https://github.com/SaseQ/discord-mcp) (built with Java) | a bot token from the [Developer Portal](https://discord.com/developers/applications), with the bot added to your server | a bot |
| Slack | [korotovsky/slack-mcp-server](https://github.com/korotovsky/slack-mcp-server) | a user token (`xoxp-`) from your own Slack app; a bot token (`xoxb-`) works with less access | you, or a bot |
| Signal | [signal-mcp](https://pypi.org/project/signal-mcp/) + [signal-cli](https://github.com/AsamK/signal-cli) | scan a QR code (Signal → Linked devices) | a linked device |
| WhatsApp | [verygoodplugins/whatsapp-mcp](https://github.com/verygoodplugins/whatsapp-mcp) | Go 1.26+ (`sudo apt install golang-go`), then scan a QR code | a linked device (unofficial) |

Notes:

- **Slack's official server** (`mcp.slack.com`) only works with apps Slack has approved, and it
  doesn't let clients register themselves. The token-based server above works with an app you
  create in your own workspace.
- **WhatsApp** has no official API for personal accounts. The bridge connects through WhatsApp
  Web, which breaks WhatsApp's terms and can get the number banned. The command asks before
  going ahead. It runs the bridge as the user service `asrar-whatsapp-bridge`. You have to
  scan the QR code again every few weeks.
- **Signal**: signal-cli must stay up to date (releases older than about two months stop working).
  Run `scripts/connect-messaging signal` to update it.
- Each command offers read-only access, which is the safest choice. Messages from other people
  are text the agent reads, so a message can try to tell it what to do. Asrār treats every MCP
  tool as one that runs a program. In the **Ask** and **Workspace** modes each call waits for
  your approval (from Telegram, as Allow/Deny buttons). **Full access** runs them without asking.
  **Read only** refuses them.
- Where credentials live: Discord and Slack tokens are in Asrār's `.env`. The Telegram session
  is in the server's own `.env`. Signal and WhatsApp keep their linked-device keys in their own
  folders. Keep all of these private.
- A server whose token isn't set yet is skipped and listed as not configured. The others still
  work. Tokens added to `.env` are picked up without restarting Asrār.

`scripts/connect-messaging remove <name>` takes a server out of Asrār. It keeps its files and
login, and prints where they are.
