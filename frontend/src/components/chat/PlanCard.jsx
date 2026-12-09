import { useState } from "react";
import Icon from "../Icon";

const STATUS_ICONS = {
  completed: { name: "checkmark_circle_fill", label: "Done" },
  in_progress: { name: "smallcircle_fill_circle", label: "In progress" },
  pending: { name: "circle", label: "To do" },
};

// The agent's step-by-step plan (update_plan), pinned above the message box.
export default function PlanCard({ items }) {
  const [open, setOpen] = useState(true);
  if (!items?.length) return null;
  const done = items.filter(item => item.status === "completed").length;
  const current = items.find(item => item.status === "in_progress");
  const progress = done / items.length;
  return (
    <div className={`plan-card${open ? " open" : ""}`}>
      <button type="button" className="plan-head" aria-expanded={open} onClick={() => setOpen(value => !value)}>
        <svg className="ring" viewBox="0 0 20 20" aria-hidden="true">
          <circle cx="10" cy="10" r="8" className="ring-track" />
          <circle cx="10" cy="10" r="8" className="ring-fill" style={{ strokeDashoffset: `${50.27 * (1 - progress)}` }} />
        </svg>
        <span className="plan-title">Plan</span>
        <span className="plan-sub">{current ? current.content : done === items.length ? "All steps done" : `${done} of ${items.length} done`}</span>
        <span className="count">{done}/{items.length}</span>
        <Icon name="chevron_right" className="chev" />
      </button>
      <div className="disc-body" inert={open ? undefined : ""}>
        <div>
          <ol className="plan-items">
            {items.map((item, index) => {
              const status = STATUS_ICONS[item.status] || STATUS_ICONS.pending;
              return (
                <li key={index} className={item.status}>
                  <Icon name={status.name} label={status.label} />
                  <span>{item.content}</span>
                </li>
              );
            })}
          </ol>
        </div>
      </div>
    </div>
  );
}
