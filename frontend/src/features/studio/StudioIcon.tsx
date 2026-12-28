const ICON_PATHS = {
  wave: "M3 10v4m4-8v12m5-15v18m5-15v12m4-8v4",
  phone: "M22 16.9v3a2 2 0 0 1-2.2 2 19.8 19.8 0 0 1-8.6-3.1 19.5 19.5 0 0 1-6-6 19.8 19.8 0 0 1-3.1-8.6A2 2 0 0 1 4.1 2h3a2 2 0 0 1 2 1.7l.5 2.9a2 2 0 0 1-.4 2.1L7.9 10a16 16 0 0 0 6 6l1.3-1.3a2 2 0 0 1 2.1-.4l2.9.5a2 2 0 0 1 1.8 2.1z",
  phoneOff: "m4 15 2 4a2 2 0 0 0 2 1h2v-5h4v5h2a2 2 0 0 0 2-1l2-4a13 13 0 0 0-16 0Zm-1-12 18 18",
  mic: "M9 5a3 3 0 0 1 6 0v6a3 3 0 0 1-6 0zM5 10v1a7 7 0 0 0 14 0v-1m-7 8v4m-3 0h6",
  volume: "M3 9v6h4l5 4V5L7 9H3Zm12 0a4 4 0 0 1 0 6m3-9a8 8 0 0 1 0 12",
  browser: "M3 5h18v14H3zM3 9h18m-14-2h.01m3 0h.01",
  network: "M4 7h16m-4-4 4 4-4 4m4 6H4m4-4-4 4 4 4",
  branch: "M6 6v12m0-6h6a5 5 0 0 0 5-5V6M4 4h4v4H4zm0 12h4v4H4zm11-14h4v4h-4z",
  clock: "M22 12a10 10 0 1 1-20 0 10 10 0 0 1 20 0Zm-10-6v6l4 2",
  shield: "M12 22s7-3 7-10V5l-7-3-7 3v7c0 7 7 10 7 10Zm-3-10 2 2 4-4",
  database: "M4 6c0-2 4-3 8-3s8 1 8 3-4 3-8 3-8-1-8-3Zm0 0v12c0 2 4 3 8 3s8-1 8-3V6M4 12c0 2 4 3 8 3s8-1 8-3",
  message: "M21 12a8 8 0 0 1-8 8H4l1.7-4.3A8 8 0 1 1 21 12Z",
  chevron: "m6 9 6 6 6-6",
  arrowRight: "M4 12h16m-7-7 7 7-7 7",
  external: "M13 5h6v6m0-6-9 9m6-1v6H5V8h6",
  file: "M6 3h8l4 4v14H6zm8 0v5h4M9 12h6m-6 4h6",
  download: "M12 3v12m-4-4 4 4 4-4M4 16v4h16v-4",
  sliders: "M4 6h5m4 0h7M4 12h9m4 0h3M4 18h3m4 0h9M9 4v4m8 2v4m-6 2v4",
  stop: "M6 6h12v12H6z",
  refresh: "M20 10a8 8 0 0 0-14-4L3 9m0-5v5h5m-4 5a8 8 0 0 0 14 4l3-3m0 5v-5h-5",
} as const;

export type StudioIconName = keyof typeof ICON_PATHS;

export function StudioIcon({ name, size = 18 }: { name: StudioIconName; size?: number }) {
  return (
    <svg
      aria-hidden="true"
      width={size}
      height={size}
      viewBox="0 0 24 24"
      fill="none"
      stroke="currentColor"
      strokeWidth="1.65"
      strokeLinecap="round"
      strokeLinejoin="round"
    >
      <path d={ICON_PATHS[name]} />
    </svg>
  );
}
