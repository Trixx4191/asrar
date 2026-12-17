// Appearance is a per-device choice, kept in localStorage. Older saves used
// colour themes, glass sliders and a message font size; normalizeAppearance
// carries over what still has a meaning (mode, colour, dimming, text size).
import lilyWallpaper from "./assets/wallpapers/4tyfpm.jpeg";
import floralWallpaper from "./assets/wallpapers/4bfb4.jpeg";
import portraitWallpaper from "./assets/wallpapers/424.jpeg";

export const ACCENTS = [
  { id: "rose", name: "Rose", swatch: "#d93a72" },
  { id: "blue", name: "Blue", swatch: "#0a7cff" },
  { id: "indigo", name: "Indigo", swatch: "#5e5ce6" },
  { id: "teal", name: "Teal", swatch: "#1a9db3" },
  { id: "green", name: "Green", swatch: "#2fb350" },
  { id: "orange", name: "Orange", swatch: "#f08a00" },
  { id: "graphite", name: "Graphite", swatch: "#8e8e93" },
];

export const BUILTIN_WALLPAPERS = [
  { id: "lilies", name: "Midnight lilies", image: lilyWallpaper },
  { id: "floral", name: "Ivory bloom", image: floralWallpaper },
  { id: "portrait", name: "Lace portrait", image: portraitWallpaper },
];

export const TEXT_SIZES = { min: 13, max: 18 };

export const DEFAULT_APPEARANCE = {
  version: 2,
  mode: null,          // null follows the backend preference (dark by default)
  accent: "rose",
  background: "plain", // "plain" or "wallpaper"
  dim: 30,             // wallpaper dimming, percent
  textSize: 15,
  motion: "auto",      // "auto" follows the system; "reduce" always reduces
};

const OLD_THEMES = { rose: "rose", ocean: "blue", sage: "green", violet: "indigo", amber: "orange", graphite: "graphite" };
const finite = value => typeof value === "number" && Number.isFinite(value);
const clamp = (value, min, max) => Math.max(min, Math.min(max, value));

export function normalizeAppearance(saved) {
  const result = { ...DEFAULT_APPEARANCE };
  if (!saved || typeof saved !== "object") return result;
  if (["light", "dark", "carbon", "system"].includes(saved.mode)) result.mode = saved.mode;
  const accent = saved.accent ?? OLD_THEMES[saved.chatTheme];
  if (ACCENTS.some(item => item.id === accent)) result.accent = accent;
  if (["plain", "wallpaper"].includes(saved.background)) result.background = saved.background;
  if (finite(saved.dim)) result.dim = clamp(Math.round(saved.dim), 0, 80);
  const size = finite(saved.textSize) ? saved.textSize : finite(saved.fontSize) ? saved.fontSize + 1 : null;
  if (size !== null) result.textSize = clamp(Math.round(size), TEXT_SIZES.min, TEXT_SIZES.max);
  if (["auto", "reduce"].includes(saved.motion)) result.motion = saved.motion;
  return result;
}

export function loadAppearance() {
  try { return normalizeAppearance(JSON.parse(localStorage.getItem("asrar_appearance") || "{}")); }
  catch { return { ...DEFAULT_APPEARANCE }; }
}

export function resolveTheme(mode) {
  if (mode === "light" || mode === "dark") return mode;
  if (mode === "carbon") return "dark";
  if (mode === "system") return matchMedia("(prefers-color-scheme: light)").matches ? "light" : "dark";
  return "dark";
}
