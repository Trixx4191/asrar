import { forwardRef, useRef } from "react";
import Icon from "../Icon";

const SPINNER_LINES = Array.from({ length: 8 }, (_, i) => (
  <line key={i} x1="8" y1="1.7" x2="8" y2="4.7" transform={`rotate(${i * 45} 8 8)`} opacity={(0.22 + (0.78 * i) / 7).toFixed(2)} />
));

export function Spinner({ className = "", label = "Working" }) {
  return (
    <svg className={`spinner ${className}`.trim()} viewBox="0 0 16 16" role="img" aria-label={label}>
      <g stroke="currentColor" strokeWidth="1.7" strokeLinecap="round">{SPINNER_LINES}</g>
    </svg>
  );
}

export const Button = forwardRef(function Button(
  { variant = "tint", size, icon, busy = false, className = "", type = "button", children, ...props }, ref,
) {
  const classes = ["btn", variant, size, className].filter(Boolean).join(" ");
  return (
    <button ref={ref} type={type} className={classes} aria-busy={busy || undefined} {...props}>
      {busy ? <Spinner label="" /> : icon && <Icon name={icon} />}
      {children}
    </button>
  );
});

export const IconButton = forwardRef(function IconButton(
  { icon, label, size, active = false, className = "", title, type = "button", ...props }, ref,
) {
  const classes = ["icon-btn", size === "sm" && "sm", active && "active", className].filter(Boolean).join(" ");
  return (
    <button ref={ref} type={type} className={classes} aria-label={label} title={title ?? label} {...props}>
      <Icon name={icon} />
    </button>
  );
});

export function Switch({ checked, onChange, label, disabled = false, id }) {
  return (
    <button type="button" role="switch" id={id} className="switch" aria-checked={!!checked} aria-label={label}
      disabled={disabled} onClick={() => onChange(!checked)} />
  );
}

// A segmented control: a radio group with a sliding thumb.
export function Segmented({ value, onChange, options, label, className = "", disabled = false }) {
  const ref = useRef(null);
  const index = Math.max(0, options.findIndex(option => option.value === value));
  function onKeyDown(event) {
    const step = event.key === "ArrowRight" || event.key === "ArrowDown" ? 1 : event.key === "ArrowLeft" || event.key === "ArrowUp" ? -1 : 0;
    if (!step) return;
    event.preventDefault();
    const next = (index + step + options.length) % options.length;
    onChange(options[next].value);
    ref.current?.querySelectorAll("button")[next]?.focus();
  }
  return (
    <div ref={ref} className={`segmented ${className}`.trim()} role="radiogroup" aria-label={label}
      style={{ "--n": options.length, "--i": index }} onKeyDown={onKeyDown}>
      <span className="thumb" aria-hidden="true" />
      {options.map(option => (
        <button key={option.value} type="button" role="radio" aria-checked={option.value === value}
          tabIndex={option.value === value ? 0 : -1} disabled={disabled} onClick={() => onChange(option.value)}>
          {option.icon && <Icon name={option.icon} />}{option.label}
        </button>
      ))}
    </div>
  );
}

// A symbol or a letter in a fixed box, so rows line up; there is no frame behind
// it. Symbols are neutral gray; only a warning or error symbol in orange or red
// keeps its colour.
const SIGNAL_COLOR = /--(red|orange)\b/;
const SIGNAL_ICON = /^(exclamationmark|xmark)/;
export function Tile({ icon, color = "var(--gray)", className = "", children }) {
  const signal = SIGNAL_ICON.test(icon || "") && SIGNAL_COLOR.test(String(color || "")) ? color : null;
  return (
    <span className={`tile ${signal ? "signal " : ""}${className}`.trim()} style={signal ? { "--signal": signal } : undefined} aria-hidden="true">
      {icon ? <Icon name={icon} /> : <span className="monogram">{children}</span>}
    </span>
  );
}

export function StatusPill({ color = "var(--gray)", children }) {
  return <span className="pill-status" style={{ "--c": color }}>{children}</span>;
}

export function Meter({ value, label }) {
  const percent = Math.max(0, Math.min(100, value || 0));
  return (
    <div className="meter" role="meter" aria-valuemin={0} aria-valuemax={100} aria-valuenow={Math.round(percent)} aria-label={label}>
      <span style={{ width: `${percent}%` }} data-level={percent > 85 ? "high" : percent > 60 ? "mid" : "low"} />
    </div>
  );
}
