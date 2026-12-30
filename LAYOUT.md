# Asrār — Project Layout

```
asrar/
├── ASRAR.md                        ← Identity & config (start here)
├── .env                            ← API keys (never commit)
├── .env.example                    ← Key template
├── requirements.txt                ← Python deps
├── package.json                    ← Electron/React deps
│
├── config/
│   └── models.json                 ← Live model registry
│
├── backend/
│   ├── main.py                     ← App entry point
│   ├── core/
│   │   ├── classifier.py           ← Task type detection ✅
│   │   ├── router.py               ← Model selection ✅
│   │   ├── registry.py             ← Add/remove models ✅
│   │   ├── agent.py                ← Main agent loop (Phase 2)
│   │   ├── orchestrator.py         ← Circuit breaker, retry/backoff, concurrent tools (v0.11) ✅
│   │   ├── mcp_tools.py            ← On-demand MCP transports, OAuth, resources & prompts
│   │   └── memory.py               ← Conversation history (Phase 4)
│   │
│   ├── tools/
│   │   ├── web.py                  ← Search & browse (Phase 2)
│   │   ├── files.py                ← Read/write docs (Phase 2)
│   │   ├── shell.py                ← Run commands (Phase 2)
│   │   ├── testing.py              ← Run test suites / snippets to verify edits (v0.8) ✅
│   │   ├── codesearch.py           ← Grep/glob the project before editing (v0.9) ✅
│   │   └── diagnosis.py            ← PC fault detection (Phase 2)
│   │
│   ├── providers/
│   │   ├── base.py                 ← Base provider class
│   │   ├── anthropic.py            ← Claude calls
│   │   ├── groq.py                 ← Llama via Groq
│   │   ├── google.py               ← Gemini calls
│   │   ├── deepseek.py             ← DeepSeek calls
│   │   └── openrouter.py           ← Any new model
│   │
│   └── api/
│       ├── server.py               ← FastAPI server (Phase 3)
│       └── routes/
│           ├── chat.py             ← /chat endpoint
│           ├── models.py           ← /models CRUD
│           └── tasks.py            ← /tasks history
│
├── frontend/
│   ├── electron/
│   │   ├── main.js                 ← Electron entry
│   │   └── preload.js              ← IPC bridge
│   └── src/
│       ├── App.jsx                 ← Root component: window, sidebar, chat, Settings
│       ├── components/
│       │   ├── shell/              ← Sidebar and toolbar
│       │   ├── chat/               ← Chat UI: messages, activity, message box, approvals
│       │   ├── settings/           ← Settings pages (models, accounts, MCP, skills…)
│       │   └── ui/                 ← Shared controls: lists, menus, sheets, toasts
│       └── styles/                 ← tokens, base, controls, shell, chat, settings
│
└── logs/
    └── actions.log                 ← All agent actions logged
```
Asrār is a local agentic AI desktop application. The backend owns routing,
tool execution, persistence, safety gates, and streaming; the frontend is a
React/Electron client for those APIs.

```text
asrar/
├── main.py                         Backend entry point
├── ASRAR.md                        Agent identity, behavior, and scope
├── README.md                       Setup, API, and operating guide
├── config/
│   └── models.json                 Enabled models, providers, priorities, task map
├── skills/                         Markdown workflow playbooks
│   ├── code-review/SKILL.md
│   ├── commit/SKILL.md
│   ├── fix-ci/SKILL.md
│   ├── troubleshoot/SKILL.md
│   └── ...                         Git, PR, sync, feedback, and run-command workflows
├── AGENT_ENGINE.md                 Permissions, sandbox, checkpoints, plan mode, CLI, evals
├── scripts/asrar                   Headless CLI wrapper (exec, models, eval)
├── scripts/open-asrar              Opens the desktop app (rebuilds a changed interface first)
├── scripts/install-launcher        Adds Asrār to the Linux app menu and desktop
├── evals/
│   ├── runner.py                   Eval harness: temp workspaces, checks, reports
│   └── tasks/*.json                Eval tasks (files, prompt, checks)
├── backend/
│   ├── cli.py                      Headless CLI: one task per run, approvals in the terminal
│   ├── messaging_setup.py          scripts/connect-messaging: install and log in messaging MCP servers
│   ├── api/
│   │   ├── server.py               FastAPI app and SQLite initialization
│   │   └── routes/
│   │       ├── chat.py             Non-streaming chat, SSE chat, approvals, steering notes
│   │       ├── conversations.py    Conversation, plan, execution-log, checkpoint and undo APIs
│   │       ├── connections.py      Account runtimes, preferences, API-engine approval answers
│   │       ├── models.py           Model registry CRUD and lookup
│   │       ├── routines.py         Routine CRUD, activity, run/stop, and the web-trigger hook
│   │       ├── open_models.py      OpenRouter sign-in and local Ollama models
│   │       ├── plugins.py          Claude Code-compatible plugins and marketplaces
│   │       ├── skills.py           Skill catalog listing and inspection
│   │       ├── uploads.py          Files dropped into the message box, image previews
│   │       ├── downloads.py        Files a tool offered to the user as downloads
│   │       ├── browser.py          Agent browser screenshots shown in chat
│   │       ├── voice.py            Voice mode status and WebSocket: mic in, transcripts and speech out
│   │       ├── tasks.py            Action-log history
│   │       └── debug.py            Local diagnostic endpoints
│   ├── core/
│   │   ├── agent.py                LLM/tool loops and tool schemas
│   │   ├── classifier.py           Keyword + model-backed task classification
│   │   ├── router.py               Model selection and fallback chain
│   │   ├── supervisor.py            Sticky routing across clarification turns
│   │   ├── orchestrator.py          Retry, circuit breaker, races, tool concurrency
│   │   ├── context.py               Per-model context budget, compaction and summaries
│   │   ├── memory.py                SQLite conversations, transcripts, plans, logs, checkpoints
│   │   ├── hooks.py                 Pre/post tool safety and plan hooks
│   │   ├── plan_manager.py          Plan checkpoints and rollback
│   │   ├── permissions.py           Permission modes: allow, sandbox, ask or refuse each tool call
│   │   ├── sandbox.py               bubblewrap command sandbox
│   │   ├── approvals.py             Pending approvals answered from the UI
│   │   ├── checkpoints.py           Shadow-git workspace snapshots and restore
│   │   ├── steering.py              Notes queued for a running task
│   │   ├── instructions.py          AGENTS.md / CLAUDE.md project instructions
│   │   ├── workspace.py             Task-scoped workspace and path resolution
│   │   ├── runtime.py               Task-scoped tool menus and usage accounting
│   │   ├── routines.py              Routine scheduler, run engine, triggers and web tokens
│   │   ├── telegram_bridge.py       Talk to Asrār from Telegram: bot polling, pairing, turns, approval buttons
│   │   ├── brain/                   Asrār-Brain: per-session vault slice, BM25 search, fixes, notes
│   │   └── skills.py                Skill discovery and Markdown loading
│   ├── providers/                   Provider adapters and shared API helpers
│   └── tools/
│       ├── files.py                 read_file paging, write_file, edit_file
│       ├── patching.py              multi_edit and Codex-format apply_patch
│       ├── bash_session.py          Persistent per-chat bash sessions
│       ├── codesearch.py            ripgrep-backed search_code / find_files
│       ├── diagnostics.py           Syntax checks after edits
│       ├── browser.py               browser / browser_action over a real Chromium
│       ├── dev_server.py            dev_server: start/stop the project's dev server
│       └── ...                      shell, web, testing, Git, packages, diagnosis
├── frontend/
│   ├── electron/                    Desktop process and IPC bridge
│   ├── design/redesign-preview.html Static prototype of the current look
│   ├── src/App.jsx                  Window shell: data loading, health, theme, navigation, shortcuts
│   ├── src/motion.js                SwiftUI-style springs as CSS linear() curves, view transitions
│   ├── src/appearance.js            Look, accent, background, text size and motion (per device)
│   ├── src/catalog.js               Runtime, reasoning-effort and model-status labels
│   ├── src/permissions.js           Permission-mode labels, descriptions and icons
│   ├── src/components/
│   │   ├── shell/                   Sidebar (New chat, Search, chats grouped by folder, the
│   │   │                            user's row that opens Settings) and toolbar
│   │   ├── chat/                    SSE chat, plans, tool activity, diffs, approvals, plan mode,
│   │   │                            steering, checkpoints and undo; folder, permission and model
│   │   │                            pickers under the message box
│   │   ├── settings/                The Settings overlay (sections list and pages): General,
│   │   │                            Appearance, Permissions, Models, Accounts, MCP, Skills,
│   │   │                            Activity and About
│   │   └── ui/                      Inset lists, menus, sheets, toasts, switches, page stack
│   └── src/styles/                  tokens.css (colours), base, controls, shell, chat, settings
├── tests/                           unittest/pytest coverage for tools and agent behavior
├── data/asrar.db                    Runtime SQLite database, created on startup
└── logs/actions.log                 Runtime action and verification log
```

## Request flow

1. The React client sends a message to `POST /chat/stream`.
2. The supervisor and router classify the task and choose an available model.
3. The provider adapter performs the LLM call with native tool schemas.
4. The permission mode decides each tool call: run, run sandboxed, ask the user, or refuse.
   Before the turn's first file change, the workspace is snapshotted.
5. The agent executes tool calls through hooks and the orchestrator.
   Read-only calls may run concurrently; mutations remain ordered.
6. Tool results, diffs, plans, approvals, checkpoints, steering notes, and verification nudges
   stream back as SSE events.
7. The conversation, tool calls, plan state, and execution events are persisted in SQLite.

## Skills

Skills are guidance-only Markdown resources. `backend/core/skills.py` validates
the folder name and frontmatter, `list_skills` exposes the catalog, and
`use_skill` loads a selected playbook into the agent context. The loaded text
does not execute anything; all side effects still use the normal tools and
approval hooks.

## Development commands

```bash
python main.py
cd frontend && npm run dev
python -m unittest discover -s tests -v
cd frontend && npm run build
```

**Build order:**
1. ✅ Phase 1 — `core/` (done)
2. 🔜 Phase 2 — `tools/` + `providers/` + `agent.py`
3. 🔜 Phase 3 — `api/`
4. 🔜 Phase 4 — `frontend/`
