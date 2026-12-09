import { useCallback, useEffect, useState } from "react";
import { IconButton, Spinner, Tile } from "../ui/Controls";
import { Cell, Group } from "../ui/List";
import { useConfirm } from "../ui/Sheet";
import { useToast } from "../ui/Toast";
import { SettingsPage } from "./Page";
import { api } from "../../api";

const TASK_ICONS = {
  code: { icon: "chevron_left_slash_chevron_right", color: "var(--blue)" },
  coding: { icon: "chevron_left_slash_chevron_right", color: "var(--blue)" },
  debug: { icon: "ant_fill", color: "var(--red)" },
  research: { icon: "globe", color: "var(--teal)" },
  web: { icon: "globe", color: "var(--teal)" },
  reasoning: { icon: "lightbulb_fill", color: "var(--yellow)" },
  math: { icon: "function", color: "var(--indigo)" },
  writing: { icon: "pencil", color: "var(--orange)" },
  chat: { icon: "bubble_left_fill", color: "var(--green)" },
  general: { icon: "bubble_left_fill", color: "var(--green)" },
};

function dayLabel(date) {
  const today = new Date(); today.setHours(0, 0, 0, 0);
  const day = new Date(date); day.setHours(0, 0, 0, 0);
  const days = Math.round((today - day) / 86400000);
  if (days === 0) return "Today";
  if (days === 1) return "Yesterday";
  return day.toLocaleDateString([], { weekday: days < 7 ? "long" : undefined, month: "long", day: "numeric", year: day.getFullYear() === today.getFullYear() ? undefined : "numeric" });
}

export default function Activity() {
  const toast = useToast();
  const confirm = useConfirm();
  const [tasks, setTasks] = useState(null);
  const [error, setError] = useState("");
  const load = useCallback(async () => {
    setError("");
    try { setTasks((await api("/tasks")).tasks || []); }
    catch (e) { setError(e.message); setTasks(old => old || []); }
  }, []);
  useEffect(() => { load(); }, [load]);

  async function clear() {
    const ok = await confirm({
      title: "Clear activity?", message: "The task log is deleted. Chats and their messages are kept.",
      confirmLabel: "Clear activity", destructive: true, icon: "trash",
    });
    if (!ok) return;
    try { await api("/tasks", { method: "DELETE" }); toast({ text: "Activity cleared", icon: "trash" }); }
    catch (e) { toast({ text: e.message, tone: "error" }); }
    load();
  }

  const sorted = [...(tasks || [])].map((task, index) => ({ ...task, index }))
    .sort((a, b) => (b.ts && a.ts ? new Date(b.ts) - new Date(a.ts) : b.index - a.index));
  const groups = [];
  for (const task of sorted) {
    const label = task.ts ? dayLabel(task.ts) : "Earlier";
    if (!groups.length || groups[groups.length - 1].label !== label) groups.push({ label, items: [] });
    groups[groups.length - 1].items.push(task);
  }

  return (
    <SettingsPage title="Activity" actions={<>
      <IconButton icon="arrow_clockwise" label="Refresh" onClick={load} />
      <IconButton icon="trash" label="Clear activity" disabled={!tasks?.length} onClick={clear} />
    </>}>
      <p className="form-note top">A short log of recent tasks: the model Asrār chose and the tools it used.</p>
      {tasks === null && <Group><Cell title="Loading…" tile={<Tile color="var(--gray)"><Spinner label="Loading" /></Tile>} /></Group>}
      {tasks !== null && !tasks.length && <Group><Cell title={error || "No activity yet."} sub={error ? null : "Tasks appear here as you chat."} /></Group>}
      {groups.map(group => (
        <Group key={group.label} header={group.label}>
          {group.items.map(task => {
            const kind = TASK_ICONS[(task.task_type || "").toLowerCase()] || { icon: "bolt_fill", color: "var(--pink)" };
            const time = task.ts ? new Date(task.ts).toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" }) : "";
            return (
              <Cell key={task.index} icon={kind.icon} color={kind.color} className="task-cell" value={time}
                title={<span className="clamp-2">{task.task}</span>}
                sub={[task.task_type, task.model, task.tools?.length ? task.tools.join(", ") : null].filter(Boolean).join(" · ")} />
            );
          })}
        </Group>
      ))}
    </SettingsPage>
  );
}
