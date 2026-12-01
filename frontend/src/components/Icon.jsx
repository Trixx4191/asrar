const ICONS = {
  workspace: <><path d="M4 5.5h16v11H9l-5 3v-14Z" /><path d="M8 9h8M8 12.5h5" /></>,
  connections: <><circle cx="7" cy="7" r="2.5" /><circle cx="17" cy="17" r="2.5" /><path d="m9 8.5 6 6M16.5 7h3M18 5.5v3" /></>,
  models: <><rect x="4" y="4" width="16" height="16" rx="3" /><path d="M9 9h6v6H9zM2 9h2m-2 6h2m16-6h2m-2 6h2M9 2v2m6-2v2m-6 16v2m6-2v2" /></>,
  skills: <><path d="m12 3 1.8 5.2L19 10l-5.2 1.8L12 17l-1.8-5.2L5 10l5.2-1.8L12 3Z" /><path d="m19 14 .9 2.1L22 17l-2.1.9L19 20l-.9-2.1L16 17l2.1-.9L19 14Z" /></>,
  activity: <><circle cx="12" cy="12" r="9" /><path d="M12 7v5l3.5 2" /></>,
  settings: <><path d="M4 7h10m4 0h2M4 17h2m4 0h10" /><circle cx="16" cy="7" r="2" /><circle cx="8" cy="17" r="2" /></>,
  chevron: <path d="m7 10 5 5 5-5" />,
  external: <><path d="M14 4h6v6M20 4l-9 9" /><path d="M18 13v6a1 1 0 0 1-1 1H5a1 1 0 0 1-1-1V7a1 1 0 0 1 1-1h6" /></>,
  minimize: <path d="M5 12h14" />,
  maximize: <><rect x="5" y="5" width="14" height="14" rx="1.5" /></>,
  close: <path d="m6 6 12 12M18 6 6 18" />,
  stop: <rect x="6" y="6" width="12" height="12" rx="2" />,
  sun: <><circle cx="12" cy="12" r="4" /><path d="M12 2v2m0 16v2M4.93 4.93l1.42 1.42m11.3 11.3 1.42 1.42M2 12h2m16 0h2M4.93 19.07l1.42-1.42m11.3-11.3 1.42-1.42" /></>,
  moon: <path d="M20.2 15.1A8.5 8.5 0 0 1 8.9 3.8 8.6 8.6 0 1 0 20.2 15.1Z" />,
  system: <><path d="M4 5h16v11H4zM9 20h6m-3-4v4" /><path d="M12 7v6m-3-3h6" /></>,
};

export default function Icon({ name, size = 18, className = "" }) {
  return (
    <svg
      aria-hidden="true"
      className={`ui-icon ${className}`.trim()}
      width={size}
      height={size}
      viewBox="0 0 24 24"
      fill="none"
      stroke="currentColor"
      strokeWidth="1.7"
      strokeLinecap="round"
      strokeLinejoin="round"
    >
      {ICONS[name]}
    </svg>
  );
}
