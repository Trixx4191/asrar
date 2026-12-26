// How each tool call is shown in a run's activity list: a symbol on a
// coloured tile, a past-tense verb once done, a present-tense one while it
// runs, and the argument that best says what it touched.

const tool = (icon, color, done, doing) => ({ icon, color, done, doing });

const READ = tool("doc_text", "var(--blue)", "Read", "Reading");
const LIST = tool("folder", "var(--blue)", "Listed", "Listing");
const SEARCH = tool("doc_text_search", "var(--indigo)", "Searched", "Searching");
const EDIT = tool("pencil", "var(--orange)", "Edited", "Editing");
const WRITE = tool("square_pencil", "var(--orange)", "Wrote", "Writing");
const RUN = tool("chevron_left_slash_chevron_right", "var(--gray)", "Ran", "Running");
const WEB = tool("globe", "var(--teal)", "Searched the web", "Searching the web");
const FETCH = tool("globe", "var(--teal)", "Fetched", "Fetching");
const PLAN = tool("list_bullet", "var(--indigo)", "Updated the plan", "Updating the plan");
const GIT = icon => tool("arrow_branch", "var(--orange)", icon[0], icon[1]);
const MODEL = (done, doing) => tool("cube", "var(--indigo)", done, doing);

const TOOLS = {
  read_file: READ, Read: READ,
  list_dir: LIST, LS: LIST,
  find_files: tool("doc_text_search", "var(--indigo)", "Found files", "Finding files"), Glob: tool("doc_text_search", "var(--indigo)", "Found files", "Finding files"),
  search_code: SEARCH, Grep: SEARCH,
  semantic_search: tool("sparkles", "var(--indigo)", "Searched", "Searching"),
  write_file: WRITE, Write: WRITE,
  edit_file: EDIT, multi_edit: EDIT, Edit: EDIT, MultiEdit: EDIT, NotebookEdit: EDIT, "File changes": EDIT,
  apply_patch: tool("pencil", "var(--orange)", "Patched", "Patching"),
  run_command: RUN, Bash: RUN, Terminal: RUN,
  execute_code: tool("play_fill", "var(--gray)", "Ran code", "Running code"),
  run_tests: tool("checkmark_seal_fill", "var(--green)", "Ran tests", "Running tests"),
  git_status: GIT(["Checked git status", "Checking git status"]),
  git_diff: GIT(["Viewed the diff", "Viewing the diff"]),
  git_log: GIT(["Viewed history", "Viewing history"]),
  git_commit: GIT(["Committed", "Committing"]),
  web_search: WEB, WebSearch: WEB, "Web search": WEB,
  fetch_page: FETCH, WebFetch: FETCH,
  download_url: tool("arrow_down_circle", "var(--teal)", "Downloaded", "Downloading"),
  pip_install: tool("cube_box", "var(--brown)", "Installed", "Installing"),
  npm_install: tool("cube_box", "var(--brown)", "Installed", "Installing"),
  list_processes: tool("speedometer", "var(--gray)", "Listed processes", "Listing processes"),
  inspect_process: tool("speedometer", "var(--gray)", "Inspected a process", "Inspecting a process"),
  kill_process: tool("stop_circle", "var(--red)", "Stopped a process", "Stopping a process"),
  diagnose_system: tool("waveform_path_ecg", "var(--red)", "Checked the system", "Checking the system"),
  update_plan: PLAN, TodoWrite: PLAN,
  rollback_plan: tool("arrow_uturn_left", "var(--orange)", "Rolled back", "Rolling back"),
  spawn_agent: tool("person_2", "var(--purple)", "Delegated", "Delegating"), Task: tool("person_2", "var(--purple)", "Delegated", "Delegating"),
  use_skill: tool("wand_stars", "var(--purple)", "Used a skill", "Loading a skill"),
  list_skills: tool("wand_stars", "var(--purple)", "Listed skills", "Listing skills"),
  discover_tools: tool("wrench", "var(--gray)", "Looked for tools", "Looking for tools"),
  create_project: tool("folder_badge_plus", "var(--green)", "Created a project", "Creating a project"),
  register_model: MODEL("Added a model", "Adding a model"),
  configure_model: MODEL("Configured a model", "Configuring a model"),
  test_model: MODEL("Tested a model", "Testing a model"),
  list_models: MODEL("Listed models", "Listing models"),
  browser: tool("globe", "var(--blue)", "Browser", "Using the browser"),
  browser_action: tool("cursor_rays", "var(--blue)", "Interacted", "Interacting"),
  dev_server: tool("play_rectangle", "var(--green)", "Dev server", "Starting the server"),
};

// "navigate https://…", "click Submit button", "start npm run dev".
export function browserArgument(name, args) {
  if (!args) return "";
  if (Array.isArray(args.steps)) {  // several real steps in one call: "3 steps: type Pomona → click Add Pomona College"
    const each = args.steps.map(step => browserArgument(name, step)).filter(Boolean);
    return `${args.steps.length} step${args.steps.length === 1 ? "" : "s"}: ${each.join(" → ")}`;
  }
  const action = args.action || "";
  const target = args.url || args.element || args.text || args.text_value || args.key || args.command || args.name
    || args.ref || args.selector || args.preset || "";
  return [action.replace(/_/g, " "), target].filter(Boolean).join(" ");
}

// Paths of screenshots the browser tool saved, read from its results.
export function screenshotPaths(calls) {
  return (calls || []).filter(call => call.name === "browser" && typeof call.result === "string")
    .map(call => call.result.match(/^Screenshot saved to (\S+\.png)/)?.[1]).filter(Boolean);
}

function humanize(name) {
  const text = String(name || "Tool").replace(/[_-]+/g, " ").trim();
  return text.charAt(0).toUpperCase() + text.slice(1);
}

// Asrār's browser offered to Claude Code arrives as mcp__asrar__browser(_action).
const ownTool = name => String(name || "").replace(/^mcp__asrar__(browser(?:_action)?)$/, "$1");

export function toolInfo(name) {
  name = ownTool(name);
  if (TOOLS[name]) return TOOLS[name];
  if (/^mcp_/.test(name || "")) {
    const label = humanize(name.replace(/^mcp_/, ""));
    return tool("rectangle_3_offgrid", "var(--teal)", label, label);
  }
  const label = humanize(name);
  return tool("gear_alt", "var(--gray)", label, label);
}

const ARG_KEYS = ["path", "file_path", "file", "command", "cmd", "query", "pattern", "url", "skill", "name", "task", "description",
  "packages", "package", "model", "key", "pid", "message", "notebook_path"];

export function toolArgument(args, name) {
  if (!args || typeof args !== "object") return "";
  name = ownTool(name);
  if (["browser", "browser_action", "dev_server"].includes(name)) return browserArgument(name, args);
  for (const key of ARG_KEYS) {
    const value = args[key];
    if (value === undefined || value === null || value === "") continue;
    if (Array.isArray(value)) return value.join(" ");
    if (typeof value === "string" || typeof value === "number") return String(value).split("\n")[0];
  }
  if (typeof args.patch === "string") {
    const file = args.patch.match(/^(?:\+\+\+ b\/|\*\*\* (?:Update|Add|Delete) File: )(.+)$/m);
    if (file) return file[1].trim();
  }
  if (typeof args.code === "string") return args.code.split("\n").find(line => line.trim()) || "";
  if (Array.isArray(args.items)) return `${args.items.length} step${args.items.length === 1 ? "" : "s"}`;
  if (Array.isArray(args.todos)) return `${args.todos.length} item${args.todos.length === 1 ? "" : "s"}`;
  const first = Object.entries(args)[0];
  return first ? `${first[0]}=${JSON.stringify(first[1]).slice(0, 60)}` : "";
}

// A short result to show beside a finished step, when one can be read off.
export function toolSummary(name, result, success) {
  if (success === false) return "Failed";
  name = ownTool(name);
  if (typeof result !== "string" || !result) return "";
  if (name === "browser" || name === "browser_action") {
    const errors = result.match(/Console errors so far: (\d+)/);
    if (errors) return `${errors[1]} console error${errors[1] === "1" ? "" : "s"}`;
    if (/^HTTP [45]\d\d/.test(result)) return result.split("\n")[0];
  }
  if (name === "dev_server") {
    const url = result.match(/ready at (\S+)/);
    if (url) return url[1];
  }
  if (["run_tests", "run_command", "Bash", "Terminal"].includes(name)) {
    const tests = result.match(/(\d+) passed(?:[^\n]*?(\d+) failed)?/);
    if (tests) return tests[2] ? `${tests[1]} passed, ${tests[2]} failed` : `${tests[1]} passed`;
    const failed = result.match(/(\d+) failed/);
    if (failed) return `${failed[1]} failed`;
  }
  return "";
}
