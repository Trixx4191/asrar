// The Settings sidebar, in display order. Keywords feed the settings search.
export const SETTINGS_SECTIONS = [
  [
    { id: "general", label: "General", icon: "gear_alt_fill", color: "var(--gray)", keywords: "your name user me workspace folder assistant name instructions activity enter return send" },
    { id: "appearance", label: "Appearance", icon: "paintbrush_fill", color: "var(--blue)", keywords: "theme dark light automatic accent colour color wallpaper background text size motion" },
  ],
  [
    { id: "permissions", label: "Permissions and safety", icon: "lock_shield_fill", color: "var(--green)", keywords: "approval ask read only workspace full access sandbox network checkpoint snapshot" },
    { id: "voice", label: "Voice", icon: "waveform", color: "var(--pink)", keywords: "voice talk speak speech microphone mic listen whisper piper interrupt barge" },
    { id: "telegram", label: "Telegram", icon: "paperplane_fill", color: "var(--blue)", keywords: "telegram bot phone mobile remote message chat pair botfather" },
    { id: "models", label: "Models", icon: "cube_fill", color: "var(--indigo)", keywords: "api provider key thinking effort test add" },
    { id: "accounts", label: "Accounts", icon: "person_crop_circle_fill", color: "var(--orange)", keywords: "chatgpt codex claude kimi muse meta sign in login usage subscription" },
    { id: "mcp", label: "MCP servers", icon: "rectangle_3_offgrid_fill", color: "var(--teal)", keywords: "tools model context protocol oauth stdio remote" },
    { id: "plugins", label: "Plugins", icon: "square_stack_3d_up_fill", color: "var(--indigo)", keywords: "claude code plugin marketplace install commands agents hooks extensions" },
    { id: "routines", label: "Routines", icon: "alarm_fill", color: "var(--orange)", keywords: "schedule scheduled recurring cron timer automation webhook trigger background later every daily" },
    { id: "skills", label: "Skills", icon: "wand_stars", color: "var(--purple)", keywords: "playbooks workflows instructions" },
    { id: "activity", label: "Activity", icon: "chart_bar_fill", color: "var(--pink)", keywords: "history tasks log runs" },
  ],
  [
    { id: "about", label: "About Asrār", icon: "info_circle_fill", color: "var(--gray)", keywords: "version licenses backend" },
  ],
];

