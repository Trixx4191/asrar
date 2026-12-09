import { forwardRef } from "react";
import Icon from "../Icon";
import { Tile } from "./Controls";

// Inset grouped lists, as in iOS Settings.
export function Group({ header, footer, action, className = "", children }) {
  return (
    <section className={`group-wrap ${className}`.trim()}>
      {(header || action) && <div className="group-h"><span>{header}</span>{action}</div>}
      <div className="group">{children}</div>
      {footer && <div className="group-f">{footer}</div>}
    </section>
  );
}

export const Cell = forwardRef(function Cell({
  icon, color, tile, title, sub, value, mono = false, chevron = false, onClick, check = false, checked = false,
  destructive = false, tint = false, center = false, className = "", disabled, role, children, ...rest
}, ref) {
  const interactive = typeof onClick === "function";
  const Tag = interactive ? "button" : "div";
  const leading = tile ?? (icon ? <Tile icon={icon} color={color} /> : null);
  const classes = ["cell", leading && "has-tile", destructive && "danger-text", tint && "tint-text", center && "center", className]
    .filter(Boolean).join(" ");
  return (
    <Tag ref={ref} type={interactive ? "button" : undefined} className={classes} onClick={onClick}
      disabled={interactive ? disabled : undefined} role={role ?? (check ? "radio" : undefined)}
      aria-checked={check ? !!checked : undefined} {...rest}>
      {leading}
      {(title || sub) && <div className="txt">{title}{sub && <small>{sub}</small>}</div>}
      {value !== undefined && value !== null && value !== "" && <span className={`val${mono ? " mono" : ""}`}>{value}</span>}
      {children}
      {chevron && <Icon name="chevron_right" className="chev" />}
      {check && <Icon name="checkmark" className="check" />}
    </Tag>
  );
});

// A label on the left and a text field filling the rest of the row.
export function FieldCell({ label, value, onChange, onCommit, onEnter, placeholder, mono = false, type = "text", disabled = false,
  maxLength, required, pattern, autoFocus, inputMode, children }) {
  return (
    <label className="cell field-cell">
      <span className="field-label">{label}</span>
      <input className={`field-input${mono ? " mono" : ""}`} type={type} value={value ?? ""} placeholder={placeholder}
        disabled={disabled} maxLength={maxLength} required={required} pattern={pattern} autoFocus={autoFocus}
        inputMode={inputMode} autoComplete="off" spellCheck={false}
        onChange={event => onChange(event.target.value)}
        onBlur={() => onCommit?.()}
        onKeyDown={event => {
          if (event.key === "Enter" && !event.nativeEvent.isComposing) {
            if (onEnter) { event.preventDefault(); onEnter(); }
            else if (onCommit) { event.preventDefault(); event.currentTarget.blur(); }
          }
        }} />
      {children}
    </label>
  );
}

export function TextAreaCell({ label, value, onChange, onCommit, placeholder, rows = 4, mono = false, maxLength, disabled = false }) {
  return (
    <div className="cell textarea-cell">
      <textarea aria-label={label} className={mono ? "mono" : undefined} rows={rows} value={value ?? ""} placeholder={placeholder}
        maxLength={maxLength} disabled={disabled} spellCheck={!mono}
        onChange={event => onChange(event.target.value)} onBlur={() => onCommit?.()} />
    </div>
  );
}
