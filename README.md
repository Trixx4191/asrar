# Asrār

> *أسرار* — Arabic for "Secrets / Mysteries"

A local agentic AI assistant. It routes each task to a configured model,
plans multi-step work, edits files with reviewable diffs, and routes tool
requests to API, self-hosted, or subscription-backed models. API models run
under a permission mode you choose, from read-only to full access (the
default, with no approval prompts). Each turn's file changes can be undone.

How the API agent engine works (permissions, sandbox, checkpoints, plan mode,
steering, CLI, evals): [`AGENT_ENGINE.md`](./AGENT_ENGINE.md).
Full behavior spec and version history: [`ASRAR.md`](./ASRAR.md).
Codebase map: [`LAYOUT.md`](./LAYOUT.md).
Model setup, chat registration, and key troubleshooting: [`MODEL_CONNECTIONS.md`](./MODEL_CONNECTIONS.md).

---

## What it does

| Capability | |
|---|---|
| ChatGPT subscription sign-in | Connect through the official Codex App Server with browser or device-code sign-in; no API key required for Codex tasks |
| Claude subscription sign-in | Connect Claude Code with an eligible Claude plan through the official Agent SDK; separate from Anthropic API billing |
| Workspace controls | Choose a starting folder and custom instructions; `AGENTS.md` / `CLAUDE.md` files in the project are read automatically |
| Account and model controls | Discover available Codex models and reasoning efforts, view subscription usage, reconnect, or switch accounts |
| Multi-model routing | Routes locally by default, honors manual selection, and falls back after provider failures |
| Agentic tool loop | Reads/writes files, greps the codebase, runs shell commands, browses the web; keeps going until the task is done (safety cap of 100 tool rounds, set `ASRAR_MAX_TOOL_ROUNDS`, `0` = no cap) and stops early only when tool calls repeat in a loop |
| Self-verification | Runs the project's tests (or a quick script check) after code edits, before saying a task is done |
| Codebase awareness | Searches file contents and filenames before editing, instead of guessing at structure |
| Diff review | Shows the exact unified diff for every file edit, not just "done" |
| Permission modes | Read only, Ask first, Workspace (sandboxed commands with bubblewrap) or Full access; approvals offer Allow once / Allow for this chat / Deny |
| Checkpoints and undo | Snapshots the workspace before each turn's first change; restore any turn's files, undo the latest turn, or undo a restore |
| Plan mode and steering | Plan without changing anything, then implement the plan in one click; add notes to a running task |
| Headless CLI and evals | `scripts/asrar exec` runs the same engine from a terminal; `scripts/asrar eval` scores models on real tasks |
| Circuit breaker + retry | Backs off a provider after repeated failures; retries transient errors before falling back to a worse model |
| Concurrent tools | Runs independent reads (search/grep/list) in parallel instead of one at a time |
| Persistent memory | Every conversation, plan, and tool call is stored in SQLite and survives a restart |
| Workflow skills | Loads reusable Markdown playbooks from `skills/` through agent tools |

---

## Requirements

- Python 3.11+
- Node.js 18+ (for the Electron/React frontend)
- A ChatGPT account eligible for Codex, an eligible Claude plan for Claude Code, or a provider API key for optional API mode

## Setup

**Backend**
```bash
pip install -r requirements.txt   #  use a venv
```

**Frontend**
```bash
cd frontend
npm install
```

### Remote model on a free Kaggle GPU

`remote-qwen` (**Qwen3.5 9B Abliterated (Kaggle GPU)**) runs an abliterated
Qwen model on Kaggle's free T4 GPUs and reaches Asrār over an authenticated
HTTPS tunnel. Choose **API models** in the chat's model menu, then pick it there. Import `scripts/kaggle/asrar_remote_qwen.ipynb` into
Kaggle, then use `scripts/remote_model.py` locally. Setup and per-session steps
are in [Model connections → Remote model on Kaggle](MODEL_CONNECTIONS.md#remote-model-on-kaggle).

The frontend dependencies include the official Codex CLI. After starting Asrār,
open **Settings → Accounts → ChatGPT → Sign in with ChatGPT**, finish sign-in in
your browser, then choose **Use in chat**. Device-code sign-in is also available if your account
permits it. Your existing VS Code sign-in remains separate.

The default connection is **ChatGPT subscription**, with full Asrār tool access.
Choose a starting workspace in **Settings → General**. Available models
and reasoning efforts come from the connected account. API providers remain
an explicit, separately billed mode; subscription tasks never fall back to them.

For Claude, open **Settings → Accounts → Claude → Sign in with Claude**, then choose
**Use in chat**. The Python requirements include its SDK and bundled runtime.
See [Claude subscription setup](CLAUDE_CONNECTIONS.md) and
[subscription setup and v0.14 validation](UPGRADE_NOTES_v0.14.md).

**Workflow skills**

Reusable repository workflows live in `skills/*/SKILL.md`. The agent can
discover them with its internal `list_skills` tool and load one with
`use_skill`. Skills provide task procedures; filesystem, shell, Git, and
package operations run through the agent tools under the chat's permission mode.

**Settings → Skills** shows the catalog and full instructions. Names and
descriptions are included in the agent prompt so it can select a relevant
playbook without an extra discovery round trip. Request a particular skill
with `$code-review` or `/code-review`; its body loads before the first model
call. Otherwise the model chooses whether to call `use_skill`.

All 13 bundled skills are adapted for Asrār’s tools. GitHub workflows use an
installed authenticated `gh` CLI; they do not assume Codex or Copilot APIs.

**MCP integrations** — Asrār connects stdio, Streamable HTTP, and legacy SSE
MCP servers from the shared API agent loop. Use **Settings → MCP servers**
or copy `config/mcp_servers.json.example` to
`config/mcp_servers.json`. Stdio arguments are passed directly (not through a
shell). Local environment references use `${NAME}`; remote bearer auth uses a
`token_env` name. Secret values remain in Asrār's process environment.

Remote OAuth is started explicitly from the server's page in **Settings → MCP servers**. The SDK performs
OAuth discovery, PKCE, and token refresh; the browser returns to a temporary
loopback listener. Tokens and OAuth client metadata are stored in Asrār's
per-user application-data directory (`%LOCALAPPDATA%\Asrar` on Windows,
`~/Library/Application Support/Asrar` on macOS, or `$XDG_DATA_HOME/Asrar`
with `~/.local/share/Asrar` as the Linux default). Files use owner-only
permissions on Unix-like systems and are never returned by the local API.
Remove a server or choose **Forget authorization** to delete its saved
credentials. Use only servers you trust: MCP tools can
perform actions as the authenticated user. MCP resources and prompts are made
available to the agent as task-scoped tools when the server advertises them.
Connections are opened on demand and closed when the task ends.

**Platform checks** — GitHub Actions runs the MCP/prompt regression tests and
builds the web UI on Linux, macOS, and Windows for pushes and pull requests.

**Optional API mode** — create a `.env` file in the project root:
```bash
ANTHROPIC_API_KEY=...
GROQ_API_KEY=...
GOOGLE_API_KEY=...
DEEPSEEK_API_KEY=...
MISTRAL_API_KEY=...
# Optional, only needed for the paid-tier models in config/models.json:
OPENROUTER_API_KEY=...
QWEN_API_KEY=...
QWEN_API_BASE=...
KIMI_API_KEY=...
KIMI_API_BASE=...
# Optional: tool rounds per task before Asrār stops (default 100, 0 = no cap).
# Repeating tool loops are stopped earlier regardless of this value.
ASRAR_MAX_TOOL_ROUNDS=100
```
You don't need all of them — Asrār only routes to providers whose key is
set. See `config/models.json` for the full model registry and which
provider each one needs.

## Running

**Backend** (from the project root):
```bash
python main.py                  # http://127.0.0.1:8000
python main.py --port 8080      # custom port
python main.py --reload         # auto-reload on code changes, for development
```

**Frontend** (Electron desktop app + Vite dev server):
```bash
cd frontend
npm run dev
```

## Testing

```bash
python -m unittest discover -s tests -v
cd frontend && npx vite build
```

Measure how well a model drives the agent on real tasks (makes real,
billable model calls; see [`AGENT_ENGINE.md`](./AGENT_ENGINE.md#eval-harness)):

```bash
scripts/asrar eval --list
scripts/asrar eval -m groq-code
```

Run a real, read-only API/tool/provider smoke test using a configured key:

```bash
python scripts/smoke.py --model groq-code --timeout 25
python scripts/check_models.py groq
```

The smoke test uses a temporary conversation database, permits only skill
discovery/loading, and verifies the assistant reply was persisted. It makes
real provider requests, so normal provider billing and rate limits apply.
The catalog check reports exact model IDs; provider aliases may still work
without appearing as exact matches.

Routing defaults to `ASRAR_ROUTING_MODE=fast`: local keyword/intent detection
with short-follow-up context. To experiment with a model classifier, set
`ASRAR_ROUTING_MODE=hybrid` and optionally `ASRAR_ROUTING_TIMEOUT=1.5` in `.env`
and restart. The deadline caps at five seconds; manual model selection skips
that request. Local history compaction also avoids a separate LLM call by
default. `ASRAR_SPECULATIVE_RACE=1` enables experimental buffered dual-model
racing, which makes extra requests; it is off by default.

Streaming displays routing and first-token timings. A stalled provider has a
15-second first-event deadline, and transient HTTP errors retry once before
any output. Rate limits and overloads (429/503/529) wait as long as the
provider asks: up to 30 seconds per retry and 60 seconds per request. A failed
connection retries once. A retry re-sends only the model request, never a
tool. Automatic fallback stops after mutating tool execution to avoid
replaying side effects. In Read only and Workspace permission modes, commands
also run in a bubblewrap sandbox (see [`AGENT_ENGINE.md`](./AGENT_ENGINE.md)).

Independent filesystem, search, and Git reads run off the streaming event loop.
Three identical inspection/tool-result rounds stop API and Claude tasks with an
explicit incomplete result; successful commands and process polling remain allowed.
Clear hybrid-routing requests and short continuations avoid classifier requests.
Claude task startup reuses its verified account for model discovery, and streaming
chat reuses rendered historical messages instead of reparsing them on every token.

See [v0.13 upgrade notes](UPGRADE_NOTES_v0.13.md) for validation, sources, and
remaining limitations.

API tasks now use task-scoped tool menus with `discover_tools` for additional
capabilities, bounded tool context on every request, and shared HTTP connections.
Codex follow-ups reuse loaded threads; Claude default turns avoid unused model
discovery. Activity details show request counts and estimated input tokens.
See [runtime efficiency changes](RUNTIME_OPTIMIZATION.md) for the architecture,
configuration, offline benchmark and verification limits.

```bash
python3 scripts/benchmark_runtime.py  # offline; no provider calls
```

---

## API

Base URL: `http://127.0.0.1:8000`

| Method | Path | What it does |
|---|---|---|
| `POST` | `/chat` | Send a message, get the full response back (non-streaming) |
| `POST` | `/chat/stream` | Same, but streamed token-by-token over SSE — see event format below |
| `POST` | `/chat/approve` | Resolve a pending destructive-command approval (`{conversation_id, action_id, approved}`) |
| `POST` | `/chat/steer` | Queue a note for the task running in a chat (`{conversation_id, message}`); 409 when nothing is running |
| `POST` | `/connections/api/answer` | Answer an API-engine approval (`{conversation_id, action_id, answers: {decision: "Allow once"}}`) |
| `GET` | `/connections/api/pending?conversation_id=` | Approvals still waiting in a chat |
| `GET` | `/conversations` | List all conversations |
| `POST` | `/conversations` | Create a new conversation |
| `GET` | `/conversations/{id}` | Get a conversation's full message history |
| `PATCH` | `/conversations/{id}` | Rename/update a conversation |
| `DELETE` | `/conversations/{id}` | Delete a conversation |
| `GET` | `/conversations/{id}/plan` | Current step-by-step plan for that conversation, if any |
| `GET` | `/conversations/{id}/log` | Raw execution log (routing decisions, tool calls, retries) |
| `GET` | `/conversations/{id}/checkpoints` | Workspace snapshots taken in that chat, newest first |
| `GET` | `/conversations/{id}/checkpoints/{checkpoint_id}` | Files that differ between a snapshot and the workspace now |
| `POST` | `/conversations/{id}/checkpoints/{checkpoint_id}/restore` | Put the files back; returns what changed and an `undo_checkpoint` |
| `POST` | `/conversations/{id}/undo` | Restore the latest turn not yet restored |
| `GET` | `/models` | List the model registry |
| `GET` | `/skills` | List discoverable workflow skills |
| `GET` | `/skills/{name}` | Inspect one skill and its instructions |
| `POST` | `/models` | Add a model to the registry |
| `POST` | `/models/lookup` | Resolve/register a model and test its connection |
| `GET` | `/models/providers` | Supported provider presets and protocols |
| `PATCH` | `/models/{key}` | Update an existing model connection |
| `POST` | `/models/{key}/test` | Test authentication, completion, and streamed tool results |
| `DELETE` | `/models/{key}` | Remove a model from the registry |
| `PATCH` | `/models/{key}/toggle` | Enable/disable a model |
| `GET` | `/tasks` | Task-history endpoint |
| `DELETE` | `/tasks` | Clear task history |
| `GET` | `/debug/test-file-creation` | Sanity-check that write_file works on this machine |
| `GET` | `/debug/test-project-creation` | Sanity-check that create_project works on this machine |
| `GET` | `/debug/check-file/{path}` | Check whether a given path exists |
| `GET` | `/debug/env-keys` | Which provider API keys are currently set (booleans, not the values) |
| `GET` | `/health` | Liveness check |

### `/chat/stream` SSE event format
```
data: {"meta": true, "model": "...", "task_type": "...", "reason": "...", "permission_mode": "...", "plan_mode": false}
data: {"token": "..."}
data: {"reasoning": "..."}                      Claude thinking text
data: {"tool_start": "tool_name", "args": {...}}
data: {"tool_result": "tool_name", "preview": "...", "success": true}
data: {"diff": true, "path": "...", "unified_diff": "..."}
data: {"checkpoint": {"id": 7, "label": "..."}}  workspace snapshot before the first change
data: {"question_required": true, "kind": "approval", "action_id": "...", "tool": "...", "summary": "...", "detail": "...", "questions": [...]}
data: {"approval_resolved": true, "action_id": "...", "decision": "allow"}
data: {"steer": true, "messages": [...]}       queued notes reached the agent
data: {"notice": "..."}                         e.g. context compacted
data: {"nudge": true, "files": [...]}
data: {"done": true, "tool_calls": [...], "unsent_steering": [...]}
data: {"error": "..."}
```

`/chat/stream` requests accept `plan_mode` (bool) and `permission_mode`
(overrides the saved mode for one message) for the API runtime.

---

## Architecture

```
backend/
  api/routes/     FastAPI routes (chat, models, tasks, debug, conversations)
  core/           agent loop, router, classifier, supervisor, hooks, memory, orchestrator
  providers/      one thin adapter per model provider (anthropic, groq, google, ...)
  tools/          what the agent can actually do (files, shell, web, testing, codesearch, ...)
skills/           reusable workflow playbooks (review, CI, Git, sync, troubleshooting, ...)
frontend/
  src/            React + Electron desktop UI
config/
  models.json     the model registry — add a model here to make it routable
tests/            pytest suite covering the agent loop, tools, and orchestrator
```

See [`LAYOUT.md`](./LAYOUT.md) for the annotated file-by-file breakdown, and
[`ASRAR.md`](./ASRAR.md) for the full behavior spec and version changelog.

### Kimi and Qwen account connections

Kimi Code browser sign-in is available in **Settings → Accounts**, alongside ChatGPT and Claude. Install the Python `kimi-cli` runtime first; see [Kimi connection setup](KIMI_CONNECTIONS.md). Existing Kimi and Qwen API options remain available in API mode. Qwen account OAuth is unavailable according to its current official documentation; the Accounts page notes this.

### Meta Muse Code

**Settings → Accounts → Muse** supports Meta account sign-in and coding tasks through the official Muse runtime. The chat model selector shows account-available Muse models and reasoning efforts, including `max`. Wonder Full requires an eligible subscription. A separate Meta API provider is also available. See [Muse connection setup](MUSE_CONNECTIONS.md).
