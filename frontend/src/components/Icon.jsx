// Symbols come from Framework7 Icons (MIT), an iOS-style set bundled locally.
// The font draws a glyph from its name through a ligature. Older call sites
// used a few names of their own; they map onto the closest symbol here.
const ALIASES = {
  workspace: "bubble_left_bubble_right",
  connections: "link",
  models: "cube",
  skills: "wand_stars",
  activity: "chart_bar",
  settings: "gear_alt",
  chevron: "chevron_down",
  external: "arrow_up_right_square",
  minimize: "minus",
  maximize: "square",
  close: "xmark",
  stop: "stop_fill",
  sun: "sun_max",
  moon: "moon",
  system: "circle_lefthalf_fill",
};

export default function Icon({ name, size, className = "", style, label }) {
  const glyph = ALIASES[name] || name;
  return (
    <i
      className={`f7-icons icon ${className}`.trim()}
      aria-hidden={label ? undefined : "true"}
      role={label ? "img" : undefined}
      aria-label={label}
      style={size ? { fontSize: size, ...style } : style}
    >
      {glyph}
    </i>
  );
}
