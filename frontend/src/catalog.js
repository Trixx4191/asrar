// Shared labels for runtimes, reasoning effort and model status.

export const RUNTIMES = [
  { id: "codex", label: "ChatGPT", account: "ChatGPT" },
  { id: "claude", label: "Claude", account: "Claude" },
  { id: "muse", label: "Muse", account: "Meta" },
  { id: "kimi", label: "Kimi", account: "Kimi" },
  { id: "api", label: "API models", account: "API" },
];
export const runtimeLabel = id => RUNTIMES.find(item => item.id === id)?.label || "ChatGPT";

// Per-model reasoning effort for API models; each provider receives it in its own format.
export const EFFORTS = [
  { value: "", label: "Default" },
  { value: "off", label: "Off" },
  { value: "low", label: "Low" },
  { value: "medium", label: "Medium" },
  { value: "high", label: "High" },
  { value: "xhigh", label: "Extra high" },
  { value: "max", label: "Max" },
];
const EFFORT_NAMES = { minimal: "Minimal", none: "None", ...Object.fromEntries(EFFORTS.filter(item => item.value).map(item => [item.value, item.label])) };
export const effortLabel = value => (value ? EFFORT_NAMES[value] || value.charAt(0).toUpperCase() + value.slice(1) : "Default");

export function modelStatus(model) {
  if (model.enabled === false) return { label: "Off", color: "var(--gray)" };
  if (model.configured === false) return { label: "Needs key", color: "var(--orange)" };
  const status = model.validation?.status;
  if (model.validation?.ready) return { label: "Ready", color: "var(--green)" };
  if (status === "stale") return { label: "Test again", color: "var(--orange)" };
  if (status && status !== "untested") return { label: status === "missing_credentials" ? "Needs key" : "Failed", color: "var(--red)" };
  return { label: "Untested", color: "var(--gray)" };
}

const PROVIDER_COLORS = ["var(--orange)", "var(--blue)", "var(--teal)", "var(--purple)", "var(--indigo)", "var(--pink)", "var(--green)", "var(--brown)"];
export function providerColor(provider = "") {
  if (/anthropic|claude/i.test(provider)) return "var(--brown)";
  let hash = 0;
  for (const char of provider) hash = (hash * 31 + char.charCodeAt(0)) >>> 0;
  return PROVIDER_COLORS[hash % PROVIDER_COLORS.length];
}

export const contextLabel = tokens => (tokens ? `${tokens >= 1e6 ? `${(tokens / 1e6).toFixed(tokens % 1e6 ? 1 : 0)}M` : `${Math.round(tokens / 1000)}k`} context` : "");
