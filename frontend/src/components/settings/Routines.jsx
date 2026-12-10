import { useCallback, useEffect, useState } from "react";
import Icon from "../Icon";
import { Button, IconButton, Spinner, StatusPill, Switch, Segmented, Tile } from "../ui/Controls";
import { Cell, FieldCell, Group, TextAreaCell } from "../ui/List";
import { MenuSelect } from "../ui/Menu";
import { useConfirm } from "../ui/Sheet";
import { useToast } from "../ui/Toast";
import { DetailHead, SettingsPage, SubStack, useSubPages } from "./Page";
import { api, API } from "../../api";
import { RUNTIMES, runtimeLabel } from "../../catalog";

const PERMISSIONS = [
  { value: "read-only", label: "Read only", sub: "Looks, never changes anything" },
  { value: "workspace-write", label: "Workspace write", sub: "Edits its folder; other steps wait for you" },
  { value: "ask", label: "Ask", sub: "Every change waits for you" },
  { value: "full-access", label: "Full access", sub: "Runs everything without asking" },
];
const KINDS = [
  { value: "manual", label: "On demand" },
  { value: "interval", label: "Repeat" },
  { value: "daily", label: "Daily" },
  { value: "once", label: "Once" },
];
const DAY_SETS = { all: [0, 1, 2, 3, 4, 5, 6], weekdays: [0, 1, 2, 3, 4], weekends: [5, 6] };
const DAY_NAMES = ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"];
const UNITS = [{ value: 1, label: "minutes" }, { value: 60, label: "hours" }, { value: 1440, label: "days" }];

const STATUS = {
  running: { label: "Running", color: "var(--blue)" },
  needs_you: { label: "Needs you", color: "var(--orange)" },
  done: { label: "Done", color: "var(--green)" },
  incomplete: { label: "Incomplete", color: "var(--yellow)" },
  failed: { label: "Failed", color: "var(--red)" },
  timed_out: { label: "Timed out", color: "var(--red)" },
  stopped: { label: "Stopped", color: "var(--gray)" },
};

const when = iso => iso ? new Date(iso).toLocaleString([], { month: "short", day: "numeric", hour: "2-digit", minute: "2-digit" }) : "";
const sameDays = (a, b) => a.length === b.length && a.every((day, index) => day === b[index]);
const modelKey = runtime => (runtime === "api" ? "force_model" : `${runtime}_model`);

function routineState(routine) {
  if (routine.active) return STATUS[routine.active.status] || STATUS.running;
  if (!routine.enabled) return { label: "Paused", color: "var(--gray)" };
  return null;
}

function blankForm(preferences) {
  const runtime = preferences?.runtime || "api";
  return {
    name: "", prompt: "", workspace: preferences?.workspace || "", runtime, model: null,
    permission_mode: "workspace-write", kind: "daily", every: 1, unit: 60, time: "08:00", days: DAY_SETS.all,
    at: "", max_minutes: 30, catch_up: true, enabled: true,
  };
}

function formFrom(routine) {
  const trigger = routine.trigger || { kind: "manual" };
  const minutes = trigger.minutes || 60;
  const unit = minutes % 1440 === 0 ? 1440 : minutes % 60 === 0 ? 60 : 1;
  return {
    name: routine.name, prompt: routine.prompt, workspace: routine.workspace, runtime: routine.runtime,
    model: routine.models?.[modelKey(routine.runtime)] || null, permission_mode: routine.permission_mode,
    kind: trigger.kind, every: minutes / unit, unit, time: trigger.time || "08:00", days: trigger.days || DAY_SETS.all,
    at: trigger.at ? trigger.at.slice(0, 16) : "", max_minutes: routine.max_minutes, catch_up: routine.catch_up, enabled: routine.enabled,
  };
}

function bodyFrom(form) {
  const trigger = form.kind === "interval" ? { kind: "interval", minutes: Math.round(Number(form.every) * form.unit) }
    : form.kind === "daily" ? { kind: "daily", time: form.time, days: form.days }
      : form.kind === "once" ? { kind: "once", at: form.at }
        : { kind: "manual" };
  return {
    name: form.name, prompt: form.prompt, workspace: form.workspace, runtime: form.runtime,
    models: { [modelKey(form.runtime)]: form.model || null }, permission_mode: form.permission_mode, trigger,
    max_minutes: Number(form.max_minutes) || 30, catch_up: form.catch_up, enabled: form.enabled,
  };
}

function RoutineEditor({ routine, preferences, models, catalogs, onBack, onSaved }) {
  const [form, setForm] = useState(() => (routine ? formFrom(routine) : blankForm(preferences)));
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState("");
  const change = (key, value) => setForm(old => ({ ...old, [key]: value }));

  const modelOptions = form.runtime === "api"
    ? [{ value: null, label: "Auto-select" }, ...models.filter(model => model.enabled !== false).map(model => ({ value: model.key, label: model.display_name }))]
    : [{ value: null, label: "Account default" }, ...(catalogs?.[form.runtime] || []).map(model => ({ value: model.model || model.id, label: model.displayName || model.model }))];
  if (form.model && !modelOptions.some(option => option.value === form.model)) modelOptions.push({ value: form.model, label: `${form.model} (unavailable)` });
  const daySet = Object.entries(DAY_SETS).find(([, days]) => sameDays(days, form.days))?.[0] || "custom";
  const dayOptions = [
    { value: "all", label: "Every day" }, { value: "weekdays", label: "Weekdays" }, { value: "weekends", label: "Weekends" },
    ...(daySet === "custom" ? [{ value: "custom", label: form.days.map(day => DAY_NAMES[day]).join(", ") }] : []),
  ];

  async function submit(event) {
    event.preventDefault();
    setSaving(true); setError("");
    try {
      const saved = await api(routine ? `/routines/${routine.id}` : "/routines", { method: routine ? "PATCH" : "POST", body: bodyFrom(form) });
      onSaved(saved, !routine);
    } catch (e) { setError(e.message); }
    finally { setSaving(false); }
  }

  return (
    <SettingsPage title={routine ? "Edit routine" : "New routine"} back={{ label: routine ? routine.name : "Routines", onClick: onBack }}>
      <form onSubmit={submit}>
        <Group footer="Write it as complete instructions: the run starts fresh, without this chat or any other.">
          <FieldCell label="Name" value={form.name} onChange={value => change("name", value)} placeholder="Morning repo summary" required maxLength={80} autoFocus={!routine} />
          <TextAreaCell label="Instructions" value={form.prompt} onChange={value => change("prompt", value)} rows={6} maxLength={20000}
            placeholder="Check each project in this folder for new commits since yesterday and summarize them. Flag anything that broke the tests." />
        </Group>

        <Group header="When">
          <Cell title="Runs">
            <Segmented label="When it runs" value={form.kind} options={KINDS} onChange={value => change("kind", value)} />
          </Cell>
          {form.kind === "interval" && (
            <FieldCell label="Every" type="number" inputMode="numeric" value={form.every} onChange={value => change("every", value)} required>
              <MenuSelect label="Unit" value={form.unit} options={UNITS} onChange={value => change("unit", value)} />
            </FieldCell>
          )}
          {form.kind === "daily" && <>
            <FieldCell label="Time" type="time" value={form.time} onChange={value => change("time", value)} required />
            <Cell title="Days">
              <MenuSelect label="Days" value={daySet} options={dayOptions}
                onChange={value => { if (DAY_SETS[value]) change("days", DAY_SETS[value]); }} />
            </Cell>
          </>}
          {form.kind === "once" && <FieldCell label="At" type="datetime-local" value={form.at} onChange={value => change("at", value)} required />}
          {form.kind !== "manual" && form.kind !== "once" && (
            <Cell title="Catch up missed runs" sub="If Asrār was off at the scheduled time, run once when it starts.">
              <Switch label="Catch up missed runs" checked={form.catch_up} onChange={value => change("catch_up", value)} />
            </Cell>
          )}
        </Group>

        <Group header="How" footer="Steps the permission level doesn't cover wait for your approval in the run's chat. The time limit keeps counting while it waits.">
          <FieldCell label="Folder" value={form.workspace} onChange={value => change("workspace", value)} mono required />
          <Cell title="Connection">
            <MenuSelect label="Connection" value={form.runtime} options={RUNTIMES.map(item => ({ value: item.id, label: item.label }))}
              onChange={value => setForm(old => ({ ...old, runtime: value, model: null }))} />
          </Cell>
          <Cell title="Model">
            <MenuSelect label="Model" value={form.model} options={modelOptions} onChange={value => change("model", value)} />
          </Cell>
          <Cell title="Permissions">
            <MenuSelect label="Permissions" value={form.permission_mode} options={PERMISSIONS} onChange={value => change("permission_mode", value)} />
          </Cell>
          <FieldCell label="Time limit (minutes)" type="number" inputMode="numeric" value={form.max_minutes}
            onChange={value => change("max_minutes", value)} required />
        </Group>

        {error && <div className="banner error" role="alert"><Icon name="exclamationmark_circle_fill" /><span className="banner-text">{error}</span></div>}
        <div className="form-actions">
          <Button type="submit" size="lg" busy={saving} disabled={saving}>{saving ? "Saving…" : routine ? "Save" : "Create routine"}</Button>
        </div>
      </form>
    </SettingsPage>
  );
}

function RoutineDetail({ routine, onBack, onEdit, onChanged, onRemoved, onOpenChat }) {
  const toast = useToast();
  const confirm = useConfirm();
  const [runs, setRuns] = useState(null);
  const [busy, setBusy] = useState("");
  const [copied, setCopied] = useState(false);
  const loadRuns = useCallback(async () => {
    try { setRuns((await api(`/routines/${routine.id}/runs`)).runs || []); }
    catch { setRuns(old => old || []); }
  }, [routine.id]);
  useEffect(() => { loadRuns(); }, [loadRuns, routine.active?.status, routine.last_run_at]);

  async function act(name, path, method = "POST") {
    setBusy(name);
    try { await api(`/routines/${routine.id}${path}`, { method }); await onChanged(); await loadRuns(); }
    catch (e) { toast({ text: e.message, tone: "error" }); }
    finally { setBusy(""); }
  }
  async function toggle(enabled) {
    try { await api(`/routines/${routine.id}`, { method: "PATCH", body: { enabled } }); onChanged(); }
    catch (e) { toast({ text: e.message, tone: "error" }); }
  }
  async function remove() {
    const ok = await confirm({
      title: `Delete “${routine.name}”?`, message: "The routine and its run history are removed. The chats from past runs are kept.",
      confirmLabel: "Delete routine", destructive: true, icon: "trash",
    });
    if (!ok) return;
    try { await api(`/routines/${routine.id}`, { method: "DELETE" }); onRemoved(); toast({ text: "Routine deleted", icon: "trash" }); }
    catch (e) { toast({ text: e.message, tone: "error" }); }
  }
  const hookUrl = `${API}${routine.webhook_path}`;
  async function copyHook() {
    try { await navigator.clipboard.writeText(hookUrl); setCopied(true); setTimeout(() => setCopied(false), 1800); }
    catch { toast({ text: "Couldn't copy the address", tone: "error" }); }
  }
  async function rotate() {
    const ok = await confirm({
      title: "Make a new trigger address?", message: "The current address stops working. Update any program that uses it.",
      confirmLabel: "Make new address", icon: "arrow_2_circlepath",
    });
    if (ok) act("rotate", "/rotate-token");
  }
  const state = routineState(routine);
  const active = routine.active;

  return (
    <SettingsPage title={routine.name} back={{ label: "Routines", onClick: onBack }}
      actions={<IconButton icon="pencil" label="Edit routine" onClick={onEdit} />}>
      <DetailHead icon="alarm_fill" color="var(--orange)" title={routine.name}
        sub={[routine.schedule, routine.enabled && routine.next_run_at ? `next ${when(routine.next_run_at)}` : null].filter(Boolean).join(" · ")}>
        {state && <StatusPill color={state.color}>{state.label}</StatusPill>}
      </DetailHead>
      <Group>
        {active ? <>
          <Cell icon="bubble_left_fill" color="var(--blue)" title={active.status === "needs_you" ? "Open the run to answer" : "Open the running chat"} chevron
            onClick={() => onOpenChat(active.conversation_id)} />
          <Cell icon="stop_fill" color="var(--red)" title="Stop this run" onClick={() => act("stop", "/stop")} disabled={!!busy} />
        </> : (
          <Cell icon="play_fill" color="var(--green)" title="Run now" onClick={() => act("run", "/run")} disabled={!!busy}>
            {busy === "run" && <Spinner />}
          </Cell>
        )}
        <Cell title="On" sub={routine.enabled ? "Runs on its schedule and web trigger" : "Paused: only Run now starts it"}>
          <Switch label="Routine on" checked={routine.enabled} onChange={toggle} />
        </Cell>
      </Group>
      <Group header="Details">
        <Cell title="Folder" value={routine.workspace} mono />
        <Cell title="Connection" value={runtimeLabel(routine.runtime)} />
        <Cell title="Model" value={routine.models?.[modelKey(routine.runtime)] || (routine.runtime === "api" ? "Auto-select" : "Account default")} />
        <Cell title="Permissions" value={PERMISSIONS.find(item => item.value === routine.permission_mode)?.label} />
        <Cell title="Time limit" value={`${routine.max_minutes} min`} />
      </Group>
      <Group header="Recent runs" action={<IconButton icon="arrow_clockwise" label="Refresh runs" size="sm" onClick={loadRuns} />}>
        {runs === null && <Cell title="Loading…" />}
        {runs?.length === 0 && <Cell title="No runs yet." />}
        {runs?.map(run => {
          const status = STATUS[run.status] || { label: run.status, color: "var(--gray)" };
          return (
            <Cell key={run.id} chevron={!!run.conversation_id} onClick={run.conversation_id ? () => onOpenChat(run.conversation_id) : undefined}
              title={<>{when(run.started_at)} <span className="muted">· {run.trigger_kind === "webhook" ? "web trigger" : run.trigger_kind === "catch_up" ? "catch-up" : run.trigger_kind}</span></>}
              sub={<span className="clamp-2">{run.error || run.summary || ""}</span>}>
              <StatusPill color={status.color}>{status.label}</StatusPill>
            </Cell>
          );
        })}
      </Group>
      <Group header="Web trigger" footer={<>Another program on this computer (n8n, a script, a cron job) can start this routine with a POST to this address. Send <code>{"{\"input\": \"…\"}"}</code> to pass text to the run. Keep the address private.</>}>
        <Cell title={<span className="mono clamp-2">{hookUrl}</span>}>
          <Button variant="gray" size="sm" icon={copied ? "checkmark" : "doc_on_doc"} onClick={copyHook}>{copied ? "Copied" : "Copy"}</Button>
        </Cell>
        <Cell title="Make a new address" tint onClick={rotate} />
      </Group>
      <Group>
        <Cell title="Delete routine" destructive center onClick={remove} />
      </Group>
    </SettingsPage>
  );
}

// Desktop app only: keep running in the tray and start at login, so routines
// still run with the window closed.
function BackgroundSettings() {
  const toast = useToast();
  const [settings, setSettings] = useState(null);
  useEffect(() => { window.asrar?.desktopSettings?.().then(setSettings).catch(() => {}); }, []);
  if (!window.asrar?.desktopSettings || !settings) {
    return (
      <Group header="In the background" footer="Routines run while Asrār's backend is running. In the desktop app you can keep it running in the tray.">
        <Cell title="Runs while Asrār is open" />
      </Group>
    );
  }
  async function change(changes) {
    try { setSettings(await window.asrar.setDesktopSettings(changes)); }
    catch (e) { toast({ text: e.message, tone: "error" }); }
  }
  return (
    <Group header="In the background" footer={settings.trayAvailable
      ? "With the window closed, Asrār stays in the tray and routines keep running. Quit it from the tray icon."
      : "Your desktop has no tray area, so closing the window quits Asrār and routines stop."}>
      <Cell title="Keep running when closed">
        <Switch label="Keep running when closed" checked={settings.keepRunning && settings.trayAvailable}
          disabled={!settings.trayAvailable} onChange={value => change({ keepRunning: value })} />
      </Cell>
      <Cell title="Start Asrār when I log in" sub="Starts in the tray, without opening a window.">
        <Switch label="Start Asrār when I log in" checked={settings.startAtLogin} onChange={value => change({ startAtLogin: value })} />
      </Cell>
    </Group>
  );
}

export default function Routines({ preferences, models = [], catalogs, onOpenChat }) {
  const toast = useToast();
  const nav = useSubPages();
  const [routines, setRoutines] = useState(null);
  const load = useCallback(async () => {
    try { setRoutines((await api("/routines")).routines || []); }
    catch (e) { toast({ text: e.message, tone: "error" }); setRoutines(old => old || []); }
  }, [toast]);
  useEffect(() => { load(); const timer = setInterval(load, 5000); return () => clearInterval(timer); }, [load]);

  const page = nav.current;
  const find = id => routines?.find(item => item.id === id);
  if (page?.id === "detail" && routines && !find(page.routineId)) queueMicrotask(nav.pop);

  return (
    <SubStack nav={nav}>
      {page?.id === "edit" || page?.id === "add" ? (
        <RoutineEditor routine={page.id === "edit" ? find(page.routineId) : null} preferences={preferences} models={models} catalogs={catalogs}
          onBack={nav.pop} onSaved={async (saved, created) => {
            await load();
            toast({ text: created ? `Created “${saved.name}”` : "Saved", tone: "success" });
            if (created) nav.replace({ id: "detail", key: `routine:${saved.id}`, routineId: saved.id });
            else nav.pop();
          }} />
      ) : page?.id === "detail" && find(page.routineId) ? (
        <RoutineDetail routine={find(page.routineId)} onBack={nav.pop} onChanged={load} onRemoved={async () => { await load(); nav.pop(); }}
          onEdit={() => nav.push({ id: "edit", key: `edit:${page.routineId}`, routineId: page.routineId })}
          onOpenChat={id => onOpenChat?.(id)} />
      ) : (
        <SettingsPage title="Routines" actions={<IconButton icon="plus" label="New routine" onClick={() => nav.push({ id: "add", key: "add" }, "add")} />}>
          <p className="form-note top">
            Tasks Asrār runs by itself: on a schedule, once at a set time, or when another program calls them.
            Each run gets its own chat. You can also ask in any chat, for example “every weekday at 9, summarize my inbox folder”.
          </p>
          {routines === null && <Group><Cell title="Loading…" tile={<Tile color="var(--gray)"><Spinner label="Loading" /></Tile>} /></Group>}
          {routines?.length === 0 && (
            <Group>
              <Cell icon="plus" color="var(--orange)" title="New routine" sub="Nothing scheduled yet." onClick={() => nav.push({ id: "add", key: "add" }, "add")} chevron />
            </Group>
          )}
          {routines?.length > 0 && (
            <Group>
              {routines.map(routine => {
                const state = routineState(routine);
                return (
                  <Cell key={routine.id} data-nav-key={`routine:${routine.id}`} icon="alarm_fill" color={routine.enabled ? "var(--orange)" : "var(--gray)"}
                    title={routine.name} chevron
                    sub={[routine.schedule, routine.enabled && routine.next_run_at && !routine.active ? `next ${when(routine.next_run_at)}` : null].filter(Boolean).join(" · ")}
                    onClick={() => nav.push({ id: "detail", key: `routine:${routine.id}`, routineId: routine.id }, `routine:${routine.id}`)}>
                    {state && <StatusPill color={state.color}>{state.label}</StatusPill>}
                  </Cell>
                );
              })}
            </Group>
          )}
          <BackgroundSettings />
        </SettingsPage>
      )}
    </SubStack>
  );
}
