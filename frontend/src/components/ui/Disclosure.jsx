import { useId, useState } from "react";
import Icon from "../Icon";

// A collapsible section. The body animates its height with the grid
// 0fr → 1fr technique, so no measuring is needed.
export default function Disclosure({ head, open: controlled, defaultOpen = false, onToggle, className = "", label, children }) {
  const [inner, setInner] = useState(defaultOpen);
  const open = controlled ?? inner;
  const id = useId();
  function toggle() {
    const next = !open;
    setInner(next);
    onToggle?.(next);
  }
  return (
    <div className={`disclosure ${className}${open ? " open" : ""}`}>
      <button type="button" className="disc-head" aria-expanded={open} aria-controls={id} aria-label={label} onClick={toggle}>
        {head}
        <Icon name="chevron_right" className="chev" />
      </button>
      <div className="disc-body" id={id} inert={open ? undefined : ""}>
        <div>{children}</div>
      </div>
    </div>
  );
}
