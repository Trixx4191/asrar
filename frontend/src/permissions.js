// Permission modes for API models run by Asrār's own engine (backend/core/permissions.py).
// ChatGPT, Claude, Kimi and Muse connections keep their own app's approval rules.
export const PERMISSION_MODES = [
  {
    value: "read-only",
    label: "Read only",
    description: "Reads and searches only. File changes are refused; commands run in a read-only sandbox.",
  },
  {
    value: "ask",
    label: "Ask first",
    description: "Every file change and command waits for your approval.",
  },
  {
    value: "workspace-write",
    label: "Workspace",
    description: "Edits inside the workspace without asking; commands run sandboxed to it. Anything outside asks first.",
  },
  {
    value: "full-access",
    label: "Full access",
    description: "No approvals. The agent can change anything your user account can.",
  },
];

export function permissionMode(value) {
  return PERMISSION_MODES.find(mode => mode.value === value) || PERMISSION_MODES[PERMISSION_MODES.length - 1];
}

export const PERMISSION_ICONS = {
  "read-only": { icon: "eye", color: "var(--blue)" },
  ask: { icon: "hand_raised", color: "var(--orange)" },
  "workspace-write": { icon: "folder", color: "var(--green)" },
  "full-access": { icon: "exclamationmark_shield", color: "var(--red)" },
};
