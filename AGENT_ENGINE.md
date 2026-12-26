# Asrār's agent engine (API models)

This guide covers how Asrār runs **API models** (Connection: **API** in the
toolbar): permissions and the sandbox, file checkpoints, plan mode, steering,
project instructions, subagents, the tools, per-model settings, and the
headless CLI and eval harness.

ChatGPT, Claude, Kimi and Muse **account connections** run in their own
official runtimes and follow those apps' approval rules, so most of this page
does not apply to them.

---

## Permission modes

Choose a mode from the toolbar next to the model picker, or under
**Settings → Permissions and safety**. The engine applies the mode
before every tool call. The model cannot override it.

| Mode | Reading and searching | File changes | Commands |
|---|---|---|---|
| **Read only** | allowed | refused | run in a read-only sandbox |
| **Ask first** | allowed | each one asks you | each one asks you |
| **Workspace** | allowed | allowed inside the workspace and `/tmp`; anything else asks | run sandboxed to the workspace; package installs and process kills ask |
| **Full access** (default) | allowed | allowed | allowed, no sandbox |

When an action needs approval, a sheet shows the command, code, patch or new
file content and offers three choices:

- **Allow once** runs this one action.
- **Allow for this chat** stops asking about this tool for the rest of the
  conversation. The grant ends when you delete the chat or restart the
  backend.
- **Deny** tells the agent the action was refused, so it can change course.

**Esc** denies. The sheet takes focus away from the message box, so an
Enter you meant for the composer cannot approve anything.

## Command sandbox

In **Read only** and **Workspace** modes, `run_command`, `run_tests` and
`execute_code` run inside [bubblewrap](https://github.com/containers/bubblewrap)
(`bwrap`):

- The whole filesystem is visible but read-only.
- In **Workspace** mode, the workspace and `/tmp` are writable.
- In **Read only** mode nothing is writable. `/tmp` is a private, empty
  folder.
- Network access is allowed unless you turn off **Allow network access in
  the command sandbox** in Settings.

If a command fails because of the sandbox (for example writing to `~/.cache`),
the agent is told why and can ask to run that one command outside the
sandbox. The request goes through the approval sheet.

Install bubblewrap with `sudo apt install bubblewrap`. Without it, Read only
mode refuses commands, and Workspace mode asks before every command.

## Checkpoints and undo

Before the agent first changes files in a turn, Asrār snapshots the
workspace into a private Git store under `data/checkpoints/`. Your own Git
repository, index and branches are never touched.

- **Restore files** under an answer puts the workspace back the way it was
  before that turn. Changes from later turns are undone too.
- **Undo changes ↶** in the chat toolbar restores the latest turn that has not
  been restored yet. Press it again to go further back.
- Every restore first snapshots the current files. **Undo restore** in the
  notice that follows brings them back.

The following are not snapshotted and are not restored: dependencies, caches
and build output (`node_modules/`, `venv/`, `dist/`, `build/`, `target/`,
`__pycache__/` and so on), plus `*.log`, `*.db` and model weights. Asrār also
skips snapshots for your home folder and for `/`. If a snapshot takes longer
than about 45 seconds, that workspace is skipped from then on.

To turn checkpoints off, untick **Snapshot files before the agent changes
them** in Settings. `ASRAR_CHECKPOINTS=0` disables them for the whole
process.

## Plan mode

Click **○ Plan mode** under the message box before sending. The agent then
investigates with read-only tools and replies with a plan: the goal, the
files to change, the order of steps, the risks, and how it will verify the
result. Nothing is changed. **Implement this plan** under the answer turns
plan mode off and asks the agent to carry the plan out.

## Steering a running task

While an API task is running, you can still type in the message box. Press
Enter or **↑** and your note is queued; the agent reads it before its next
step. The note shows **Note queued**, then **Note delivered**.

A note that arrives after the agent's last step is not delivered. It is
marked **Not delivered** and returned to the message box, so you can send it
as a normal message. **■** stops the task.

## Project instructions

Asrār adds instruction files from the workspace and its parent folders to
the system prompt, the same way Codex and Claude Code do:

- Files are read from the outermost folder inward, so nested files refine
  broader ones.
- In each folder only one file is used. The order of preference is
  `AGENTS.override.md`, then `AGENTS.md`, then `CLAUDE.md`.
- Personal instructions in `~/.asrar/AGENTS.md` come first.
- Each file is capped at 12,000 characters and all files together at
  24,000. When files are trimmed, the nearest ones are kept.

**Settings → General → Custom instructions** still applies on top.

## Subagents

For broad searches or self-contained pieces of work, the agent can start a
subagent with `spawn_agent`. The subagent gets its own context and returns
only its report.

- `explore` subagents are always read-only.
- `worker` subagents inherit your permission mode. If that mode is Read only
  or Ask first, a worker runs read-only.
- Subagents cannot start more subagents. Their token usage counts toward
  the turn.

## Browser testing

The agent has a real browser (Playwright driving the system's Chromium) and can run dev servers:

- `dev_server` starts a project's server in the background, waits until it answers, and returns the URL. It also reads the server's logs and stops it. Servers stop when their chat ends.
- `browser` opens pages and reads them as an accessibility snapshot. Each element has a ref (`e12`). It also takes screenshots (shown in the chat), reads console errors and failed requests, waits, and manages tabs.
- `browser_action` clicks, types, presses keys, selects, uploads, resizes to mobile, tablet or desktop, and runs JavaScript, by ref or by a point (x, y) on the latest screenshot.

### Working the page like a person (after OpenAI's Skydive)

`backend/tools/pointer.py` gives the browser human habits instead of jumping straight to elements and setting values:

- **Seeing.** When the model on duty can see images, a viewport screenshot (JPEG) goes to it after every browser step, next to the snapshot. Only the latest one stays in the conversation, and none are saved to chat history. Claude Code connections get it in the tool result. The model can click by x/y anything the snapshot doesn't name.
- **Pointer.** Clicks travel along a slightly curved, eased path from where the pointer was to a point inside the element (not its exact centre), hover a moment, then press and release. Elements off screen are scrolled to with the wheel. Hidden, disabled or covered elements fall back to Playwright's own click, which waits and explains failures.
- **Keys.** `type` clicks into the field, selects what's there and presses the keys with a typist's rhythm; text over 160 characters is pasted. `fill` still sets a value at once. Both report what the field reads afterwards (secrets stay hidden), and a type or fill with no words is refused instead of clearing the field.
- **Watching.** After each step the page is watched until the DOM has been quiet for 300 ms with no navigation or fetch in flight (capped at a few seconds), instead of fixed sleeps or a network-idle wait. The result says what changed: a new tab, a new URL, a reload, page changes, focus, or that nothing changed (a missed click).
- **Getting around.** `navigate` to a URL that is linked on the current page clicks that link (a single-page app's `#/route` counts), and `navigate` to the page already open doesn't reload it. The address bar is used only for a new site or a page nothing on screen links to, as a person would type it. The tool descriptions tell the model to move through sites by clicking and not to reload.
- **Several steps at once.** `browser_action` `steps` takes a list of page actions (click, type, press, select, check, scroll, drag, hover, and `wait` for text) and does each one for real, watching the page settle in between and stopping at the first that fails. One call can search, wait for the result and click it, over and over, which is what used to drive models to script clicks for speed. Elements can be named by role and name (`button` "Add Pomona College") or by the words on them, their label or placeholder, so later steps can target things that only appear after earlier ones.
- **Pages that redraw.** Many apps rebuild a list on every change, which replaces the elements behind refs. A ref the page has redrawn is found again by its role and name (or its words) from the snapshot it came from, when exactly one element matches, and the result says so; a ref that's truly gone fails at once instead of waiting out a timeout. Words given as `text` match what an element says before its label, so "Book flights" means the todo, not the checkbox labelled "Toggle Book flights".
- **Finding things.** `browser` `find` lists every element on the page (off screen too) whose role, name or text mentions some words, with refs: a person's Ctrl+F, instead of reading a long snapshot or running a script.
- **Scripts only read on websites.** On real sites `evaluate` refuses scripts that click, dispatch events, submit, change the address, fetch, set fields or page text, or sleep, and says which tool does it for real. On local test sites (localhost, 127.0.0.1, `.localhost`, `.test`, files) scripts may do anything, for testing your own app.
- **Shorter replies.** After a navigation the model gets the whole snapshot; after an action on the same page only what changed (each change under the elements that hold it, plus what disappeared), because refs stay valid. `snapshot` always returns the whole page. A step on Wikipedia comes back in about a quarter of the text, so the model answers faster.
- **Crashes.** When Chromium loses a tab (on Linux, earlyoom or the kernel kills renderers first when memory runs out), the next step reloads it at the same address and tells the model that unsaved typing is gone; if the whole browser died, it is restarted with the saved sign-ins and tabs.
- **Taking over.** In a visible window the agent's pointer is drawn with your desktop's own cursor theme (KDE `kcminputrc`, GTK settings or `XCURSOR_THEME`; override with `ASRAR_BROWSER_CURSOR_THEME`/`ASRAR_BROWSER_CURSOR_SIZE`): the arrow, the hand over links, the I-beam over text, pressing in slightly on a click. If the user clicks, types or scrolls in the window between steps, the next action stops and the agent is told to ask them first. A hand-off window (`show_window`/`hand_off`) carries over what was typed and the scroll position.

`ASRAR_BROWSER_MOUSE_SPEED` sets the pace: `slow`, `normal` (default), `fast`, `instant`, or a number (2 = twice normal).

Each chat gets its own browser profile. The browser runs headless; set `ASRAR_BROWSER_HEADED=1` to watch it, or `ASRAR_BROWSER_PATH` to pick a browser. The `browser-testing` skill is the routine the agent follows when asked to test. In Read only mode the agent can look at pages but not act on them; acting on a page needs the same permission as running a command.

## Plugins

Claude Code plugins add skills, commands, subagent types, hooks and MCP
servers. See [PLUGINS.md](PLUGINS.md) for installing them, the hook protocol,
and how Claude Code's tool names map onto Asrār's.

## Tools the agent uses

Each task starts with a small, task-sized menu — the tools it is likely to reach
for first — plus `discover_tools`, which enables a named category (browser,
agents, routines, git, …) or `all` when a task needs more. This keeps every
request's tool payload small without hiding any capability; the full set below is
always one discovery call away.

| Tool | Behaviour |
|---|---|
| `read_file` | Line-numbered output with paging. A file longer than 2,000 lines (or 60,000 characters) ends with the `offset` to continue from. PDF, DOCX and notebooks are converted to text; binary files are reported rather than decoded. |
| `search_code`, `find_files` | Use [ripgrep](https://github.com/BurntSushi/ripgrep) when `rg` is installed (it respects `.gitignore`), and fall back to a slower built-in search otherwise. |
| `edit_file`, `multi_edit` | Exact replacements. `multi_edit` applies several edits to one file all-or-nothing. On a miss, the error shows the closest matching lines, for example when only whitespace or quote characters differ. |
| `apply_patch` | Codex-format patches (`*** Begin Patch` … `*** End Patch`) that add, update, move and delete files in one step. Nothing is written unless every hunk applies. |
| `run_command` | A persistent bash session per chat: the working directory, exported variables and functions carry over between calls. stdin is closed, so prompts fail instead of hanging. Variables whose names contain KEY, SECRET, TOKEN, PASSWORD or CREDENTIAL are removed from its environment unless `ASRAR_SHELL_KEEP_SECRETS=1`. |
| Diagnostics | After an edit, Python (syntax check plus ruff, if installed), JSON, YAML, TOML, JavaScript (`node --check`) and shell (`bash -n`) files are checked. Problems are reported to the agent straight away. |

**Verification.** After changing code, the agent must run a check before
finishing. That can be `run_tests`, `execute_code`, or a test, build, type
check or script run through `run_command` (for example `pytest`, `npm test`,
`cargo check` or `python3 script.py`). Reading or listing files does not
count. If the agent tries to finish without checking, it is reminded once.
If it still has not checked, the answer is marked as not verified.

## Models: context, caching, reasoning

- **Context budget.** The transcript sent to a model uses up to 60% of that
  model's `context_window` from `config/models.json`, capped at 160k tokens.
  A model without a `context_window` gets 48,000 characters. Change the cap
  with `ASRAR_CONTEXT_MAX_TOKENS`, or force an exact character budget with
  `ASRAR_CONTEXT_MAX_CHARS`. When a chat outgrows the budget, earlier
  messages are replaced by a summary and the answer carries a notice saying
  so.
- **Model pinning.** Once a model has used tools in a conversation, the
  router keeps that model for the rest of the conversation. This preserves
  its prompt cache and avoids switching models in the middle of a task.
  Picking a model manually always wins. Set `ASRAR_PIN_MODEL=0` to turn
  pinning off.
- **Prompt caching.** The tool list, the system prompt and the conversation so
  far are cached between rounds. For Claude the system block and last tool carry
  an explicit cache marker; for hosted API providers the prefix is kept
  byte-stable so their automatic prefix caching lands — the daily date rides a
  per-turn preamble on the user message rather than sitting in the system block,
  and tool menus are task-sized so the cached prefix stays small. Each answer's
  activity line (and the `cache_read` field in `logs/actions.log`) shows how many
  input tokens came from the cache.
- **Reasoning effort and reply length.** These are per-model settings: use
  the **Thinking** menu on a model's card in the Models panel, ask in chat
  ("configure model claude-haiku with reasoning effort high"), or use
  `PATCH /models/{key}`. See [Model connections](MODEL_CONNECTIONS.md#reasoning-effort-and-reply-length).
  With **Show task activity** on, Claude's thinking appears in a collapsible
  **Thought process** block above the answer. Other providers keep their
  reasoning hidden.
- **Rate limits and dropped connections.** When a provider answers 429, 503
  or 529 and says how long to wait (a `Retry-After` header, or "try again in
  3.7s" in the message), the engine waits that long and sends the same
  request again. It waits at most 30 seconds per retry and 60 seconds per
  request. A longer requested wait usually means a daily quota is used up, so
  the engine does not wait, and falls back to another model. A connection that
  fails to open is retried once at the stream level. Only the model request is
  ever repeated, never a tool, so retries are safe after tools have run.
  Each retry shows a notice in the chat, for example "GPT-OSS 120B (Groq) is
  rate-limited; retrying in 4s."
  If a connection still drops *after* tools have run this turn, the engine
  **resumes** the turn: it waits with backoff and re-calls the same model with
  the tool results already in the message history, so a flaky self-hosted tunnel
  no longer discards a long run's work. It resumes up to `ASRAR_MAX_TURN_RESUMES`
  times (default 5, `0` = off); once that budget is spent it stops and marks the
  task incomplete, and a fallback to another model never replays a mutating tool.

---

## Headless CLI

`scripts/asrar` runs the same engine from a terminal, for scripts, cron jobs
and CI:

```bash
scripts/asrar exec "Fix the failing test in tests/test_calc.py" -w ~/code/myproject -p workspace-write
{ echo "Review this change:"; git diff; } | scripts/asrar exec --plan -m claude-haiku -
scripts/asrar exec --json "List the TODOs in src/" > events.jsonl
scripts/asrar models
```

| Option | Meaning |
|---|---|
| `-m MODEL` | Registered model key (see `scripts/asrar models`); default: the router decides |
| `-w DIR` | Workspace; default: the one in Settings |
| `-p MODE` | `read-only`, `ask`, `workspace-write` or `full-access` for this run |
| `--plan` | Plan mode |
| `-y` | Approve everything the mode would ask about |
| `--json` | Print every engine event as one JSON line |
| `-v` | Also print thinking summaries |
| `-c ID` | Continue an existing chat and save this turn to it |
| prompt `-` or omitted | Read the task from stdin |

The answer goes to stdout. Tool activity and approval prompts go to stderr.
In a terminal, approvals ask `[y]es / [a]lways for this run / [N]o`. When
there is no terminal, or the task came from stdin, they are denied unless you
pass `-y`. Exit codes: **0** finished, **2**
finished but incomplete or unverified, **1** error.

## Eval harness

`scripts/asrar eval` measures how well a model drives Asrār on real tasks.
Each run uses a fresh temporary workspace and database, then scores what
actually happened to the files:

```bash
scripts/asrar eval --list
scripts/asrar eval -m groq-code
scripts/asrar eval -m claude-haiku --only fix-off-by-one --repeat 3 --keep
```

Evals call the model for real and cost tokens on paid providers.

Tasks are JSON files in `evals/tasks/`. The format and every check type
(`command`, `file_contains`, `file_lacks`, `file_exists`, `file_absent`,
`unchanged`, `no_changes`, `response_contains`, `max_tool_calls`) are
documented at the top of `evals/runner.py`.

A run passes only when every check passes and the engine did not mark the
answer incomplete or unverified. Reports go to
`evals/results/<time>-<model>/report.md` and `report.json`, with pass rate,
tool calls, tokens (including cache reads) and time. Notices raised during a
run, such as rate-limit retries, are listed under the table. Approvals are
denied during evals unless you pass `--allow-all`.

---

## Environment variables

| Variable | Default | Effect |
|---|---|---|
| `ASRAR_MAX_TOOL_ROUNDS` | `100` | Tool rounds per task before the engine stops (`0` = no cap) |
| `ASRAR_MAX_TURN_RESUMES` | `5` | Times a turn re-calls the model after a dropped connection, once tools have run (`0` = off) |
| `ASRAR_CHECKPOINTS` | `1` | `0` disables workspace snapshots |
| `ASRAR_PIN_MODEL` | `1` | `0` lets the router switch models mid-conversation |
| `ASRAR_CONTEXT_MAX_TOKENS` | `160000` | Cap on the per-model context budget |
| `ASRAR_CONTEXT_MAX_CHARS` | unset | Forces an exact transcript budget in characters |
| `ASRAR_SHELL_KEEP_SECRETS` | unset | `1` keeps secret-looking variables in the agent's shell |
| `ASRAR_ROUTING_MODE` | `fast` | `hybrid` adds a model classifier for routing |
| `ASRAR_ROUTINES` | `1` | `0` disables the routine scheduler (always off in tests) |
| `ASRAR_BRAIN` | vault path | Points Asrār-Brain at a vault; the brain is on when the vault exists |
| `ASRAR_BRAIN_DISABLED` | unset | `1` turns Asrār-Brain off |
