# Plugins

Asrār runs **Claude Code plugins** in their own format: a plugin from a Claude
Code marketplace installs and works without changes. A plugin can bring:

| Part | Where in the plugin | In Asrār |
|---|---|---|
| Skills | `skills/<name>/SKILL.md` | `/plugin:name` in chat; the agent also loads them with `use_skill` |
| Commands | `commands/**/*.md` | `/plugin:name` (sub-folders add `:` segments, e.g. `/plugin:db:migrate`) |
| Agents | `agents/*.md` | subagents: `spawn_agent` with `subagent_type: "plugin:name"` |
| Hooks | `hooks/hooks.json` | run on Asrār's tool calls and turns, with Claude Code's protocol |
| MCP servers | `.mcp.json` | listed under **Settings → MCP servers**, used like your own servers |

## Installing

**Settings → Plugins**: add a marketplace (two of Anthropic's are suggested),
open it, and choose **Install**. Or on the command line:

```
scripts/asrar plugin marketplace add anthropics/claude-plugins-official
scripts/asrar plugin marketplace add anthropics/knowledge-work-plugins
scripts/asrar plugin marketplace browse claude-plugins-official
scripts/asrar plugin install feature-dev@claude-plugins-official
scripts/asrar plugin install ~/code/my-plugin          # a plugin folder
scripts/asrar plugin list | show | enable | disable | update | uninstall <plugin>
scripts/asrar plugin validate ~/code/my-plugin
```

A marketplace source can be a GitHub `owner/repo`, a git URL, a URL to a
`marketplace.json`, or a local folder. Plugin sources in a marketplace may be
relative paths, `github`, `url`, `git-subdir`, `npm` or `archive`. Sources of
type `command` are refused, because they run a build command from the
marketplace.

**Plugins that run programs start disabled.** If a plugin has hooks or local
(stdio) MCP servers, it is installed but left off. Its page lists every command
it would run. Enabling it asks you to confirm. Plugins that only add skills,
commands, agents or remote MCP servers are enabled on install, as in Claude Code.

`ASRAR_PLUGIN_DIRS=/path/a:/path/b` loads plugin folders in place, without
installing them (like `claude --plugin-dir`). Edits show up within a few seconds.

## Where things live

Everything is under `~/.asrar` (set `ASRAR_HOME` to move it). The layout
matches `~/.claude/plugins`:

```
~/.asrar/settings.json                    enabledPlugins, and your own hooks
~/.asrar/plugins/known_marketplaces.json
~/.asrar/plugins/marketplaces/<name>/
~/.asrar/plugins/cache/<marketplace>/<plugin>/<version>/   ${CLAUDE_PLUGIN_ROOT}
~/.asrar/plugins/data/<plugin>-<marketplace>/              ${CLAUDE_PLUGIN_DATA}
~/.asrar/plugins/installed_plugins.json
~/.asrar/plugins/config/<plugin>-<marketplace>.json        userConfig values
~/.asrar/transcripts/<session>.jsonl                        transcripts that hooks read
```

## How Claude Code's names map onto Asrār

Asrār's tools have their own names and arguments. Hooks and agent tool lists
are written for Claude Code's tools, so Asrār translates both ways:

| Claude Code | Asrār |
|---|---|
| `Bash {command, timeout(ms)}` | `run_command`; also `git_commit`, `git_status`, `run_tests`, `pip_install`, `npm_install` and `kill_process`, described as the equivalent shell command |
| `Read {file_path, offset, limit}` | `read_file` |
| `Write {file_path, content}` | `write_file`, `create_project` |
| `Edit {file_path, old_string, new_string}` | `edit_file`, `apply_patch` (patches are described as an Edit of the first file) |
| `MultiEdit {file_path, edits}` | `multi_edit` |
| `Grep` / `Glob` / `LS` | `search_code` / `find_files` / `list_dir` |
| `WebFetch` / `WebSearch` | `fetch_page` / `web_search` |
| `Task` / `Agent` | `spawn_agent` |
| `TodoWrite` | `update_plan` |
| `mcp__plugin_<plugin>_<server>__<tool>` | that plugin server's tools |

Hook matchers and `if` rules (`Bash(git commit:*)`, `Edit(src/**)`) can use
either name. `updatedInput` from a PreToolUse hook is translated back into
Asrār's arguments for the main tools.

## Hooks

Events that run: `SessionStart` (the first turn of a chat in this backend
process; `startup` for a new chat, `resume` otherwise), `UserPromptSubmit`,
`PreToolUse`, `PostToolUse`, `PostToolUseFailure`, `Stop`, `SubagentStart`
and `SubagentStop`. Other events in a plugin are accepted but not run.

The protocol is Claude Code's:

- The event arrives as JSON on stdin, with `session_id`, `transcript_path`,
  `cwd`, `permission_mode`, `hook_event_name`, `tool_name` and `tool_input`.
- **Exit code 2** blocks: it denies the tool call, rejects the prompt, or keeps
  the agent working (Stop). Stderr is the reason.
- **Exit code 0 with JSON** on stdout can return `permissionDecision`
  (`allow` / `ask` / `deny`), `updatedInput`, `additionalContext`,
  `decision: "block"`, `continue: false` and `systemMessage`.
- Plain stdout from `SessionStart` and `UserPromptSubmit` becomes context.
- `async` hooks run in the background. A background `asyncRewake` hook that
  exits 2 sends its output to the agent at its next step.
- Hook processes get `CLAUDE_PLUGIN_ROOT`, `CLAUDE_PLUGIN_DATA`,
  `CLAUDE_PROJECT_DIR` and `CLAUDE_PLUGIN_OPTION_<KEY>` for each userConfig value.

A PreToolUse `allow` skips an approval prompt the permission mode would show.
It never overrides Read only or plan mode. `deny` always wins.

Your own hooks go in `~/.asrar/settings.json` under `"hooks"`, in the same format.

## Commands and skills

- `$ARGUMENTS`, `$ARGUMENTS[N]` and `$1`…`$9` take the text after the command
  name. If a body has no placeholder, the arguments are appended.
- `${CLAUDE_PLUGIN_ROOT}`, `${CLAUDE_SKILL_DIR}` and `${user_config.KEY}` are
  replaced.
- `` !`command` `` and ` ```! ` blocks run before the model sees the text,
  following Claude Code's rule: in Full access they run; otherwise only
  commands allowed by the command's `allowed-tools` (for example
  `Bash(git status:*)`) run. In Read only mode, none run.
- `disable-model-invocation: true` keeps a skill out of the model's catalog.
  You can still run it with `/name`.

## Agents

A plugin agent's Markdown body becomes the subagent's instructions. Its
`tools:` list (Claude Code names) limits the subagent's tools. Agents with only
read tools run read-only, like `explore`. Agents that can write inherit your
permission mode, like `worker`.

An agent's `model:` (`sonnet`, `opus`, …) is ignored: subagents use the
parent's model, so a plugin never moves you onto a different (possibly paid)
provider.

## MCP servers

Plugin servers appear on **Settings → MCP servers** as `<server> · <plugin>`.
`${VAR}` and `${VAR:-default}` in URLs, headers, commands and env come from your
environment. A server that needs an unset variable is listed as not configured.
Remote servers without headers connect without credentials when the server
allows it. Otherwise **Authorize** runs the OAuth sign-in, with dynamic client
registration.

Each plugin's page checks its servers and shows what each one needs:

| Status | Meaning | What to do |
|---|---|---|
| Ready / Installed | connects, or its local program is installed | nothing |
| Sign in | the service supports app sign-in | open the server, choose **Sign in…** |
| Needs a token | the service only accepts apps registered in advance (Slack, GitHub, Asana, PagerDuty, HubSpot, Box…) | paste a personal access token or API key, or add your own OAuth app with redirect `http://127.0.0.1:<port>/oauth/callback` |
| Needs setup | an address or environment variable is missing (Gmail, Google Calendar, Snowflake…) | paste the server URL, or fill in the plugin's environment variables |
| Program missing | a local server's command (often `bun`) is not installed | install it |
| Shared | another plugin has the same server | one sign-in covers both |

`scripts/asrar plugin doctor [plugin]` prints the same check. Tokens and
environment variables stay on this computer (files with 0600 permissions) and
are never shown again.

## Not supported yet

LSP servers (`.lsp.json`), output styles, themes, monitors, workflows,
channels, `bin/` executables, and `prompt`, `agent` and `mcp_tool` hook types.
A plugin's page lists any of these it contains, and they are ignored.
