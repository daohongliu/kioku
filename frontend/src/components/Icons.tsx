/* A small set of 16px line icons. */
import { SVGProps } from "react";

const base = (props: SVGProps<SVGSVGElement>) => ({
  width: 16,
  height: 16,
  viewBox: "0 0 16 16",
  fill: "none",
  stroke: "currentColor",
  strokeWidth: 1.5,
  strokeLinecap: "round" as const,
  strokeLinejoin: "round" as const,
  "aria-hidden": true,
  ...props,
});

export const Search = (p: SVGProps<SVGSVGElement>) => (
  <svg {...base(p)}>
    <circle cx="7" cy="7" r="4.5" />
    <path d="M10.5 10.5 14 14" />
  </svg>
);
export const Chevron = (p: SVGProps<SVGSVGElement>) => (
  <svg {...base(p)}>
    <path d="M6 4l4 4-4 4" />
  </svg>
);
export const More = (p: SVGProps<SVGSVGElement>) => (
  <svg {...base(p)}>
    <circle cx="3.5" cy="8" r="0.9" fill="currentColor" />
    <circle cx="8" cy="8" r="0.9" fill="currentColor" />
    <circle cx="12.5" cy="8" r="0.9" fill="currentColor" />
  </svg>
);
export const Gear = (p: SVGProps<SVGSVGElement>) => (
  <svg {...base(p)}>
    <path d="M6.9 3.23 7.08 1.46h1.84l.18 1.77A4.9 4.9 0 0 1 10.6 3.84l1.37-1.11 1.3 1.3-1.11 1.37a4.9 4.9 0 0 1 .61 1.5l1.77.18v1.84l-1.77.18a4.9 4.9 0 0 1-.61 1.5l1.11 1.37-1.3 1.3-1.37-1.11a4.9 4.9 0 0 1-1.5.61l-.18 1.77H7.08l-.18-1.77a4.9 4.9 0 0 1-1.5-.61l-1.37 1.11-1.3-1.3 1.11-1.37a4.9 4.9 0 0 1-.61-1.5l-1.77-.18V7.08l1.77-.18a4.9 4.9 0 0 1 .61-1.5L2.73 4.03l1.3-1.3L5.4 3.84a4.9 4.9 0 0 1 1.5-.61z" />
    <circle cx="8" cy="8" r="2" />
  </svg>
);
export const Sun = (p: SVGProps<SVGSVGElement>) => (
  <svg {...base(p)}>
    <circle cx="8" cy="8" r="3" />
    <path d="M8 1.5v1.5M8 13v1.5M14.5 8H13M3 8H1.5M12.6 3.4l-1 1M4.4 11.6l-1 1M12.6 12.6l-1-1M4.4 4.4l-1-1" />
  </svg>
);
export const Moon = (p: SVGProps<SVGSVGElement>) => (
  <svg {...base(p)}>
    <path d="M13.5 9.5A5.5 5.5 0 0 1 6.5 2.5a5.5 5.5 0 1 0 7 7z" />
  </svg>
);
export const Auto = (p: SVGProps<SVGSVGElement>) => (
  <svg {...base(p)}>
    <circle cx="8" cy="8" r="5.5" />
    <path d="M8 2.5v11a5.5 5.5 0 0 0 0-11z" fill="currentColor" stroke="none" />
  </svg>
);
export const Close = (p: SVGProps<SVGSVGElement>) => (
  <svg {...base(p)}>
    <path d="M4 4l8 8M12 4l-8 8" />
  </svg>
);
export const Maximize = (p: SVGProps<SVGSVGElement>) => (
  <svg {...base(p)}>
    <path d="M9.5 2.5h4v4M13.5 2.5 9 7M6.5 13.5h-4v-4M2.5 13.5 7 9" />
  </svg>
);
export const Restore = (p: SVGProps<SVGSVGElement>) => (
  <svg {...base(p)}>
    <path d="M13.5 6.5h-4v-4M9.5 6.5 14 2M2.5 9.5h4v4M6.5 9.5 2 14" />
  </svg>
);
export const Sidebar = (p: SVGProps<SVGSVGElement>) => (
  <svg {...base(p)}>
    <rect x="2" y="3" width="12" height="10" rx="1.5" />
    <path d="M10 3v10" />
  </svg>
);

export const Info = (p: SVGProps<SVGSVGElement>) => (
  <svg {...base(p)}>
    <circle cx="8" cy="8" r="6" />
    <path d="M8 7.2V11M8 5h.01" />
  </svg>
);
export const Edit = (p: SVGProps<SVGSVGElement>) => (
  <svg {...base(p)}>
    <path d="M10.5 2.5l3 3L6 13H3v-3z" />
  </svg>
);
export const Plus = (p: SVGProps<SVGSVGElement>) => (
  <svg {...base(p)}>
    <path d="M8 3v10M3 8h10" />
  </svg>
);
export const Undo = (p: SVGProps<SVGSVGElement>) => (
  <svg {...base(p)}>
    <path d="M5 4 2 7l3 3" />
    <path d="M2 7h7.5a4 4 0 0 1 0 8H7" />
  </svg>
);
export const ArrowDown = (p: SVGProps<SVGSVGElement>) => (
  <svg {...base(p)}>
    <path d="M8 3v10M4 9l4 4 4-4" />
  </svg>
);
export const ArrowUp = (p: SVGProps<SVGSVGElement>) => (
  <svg {...base(p)}>
    <path d="M8 13V3M4 7l4-4 4 4" />
  </svg>
);

export const SyncArrows = (p: SVGProps<SVGSVGElement>) => (
  <svg {...base(p)}>
    <path d="M2.5 8a5.5 5.5 0 0 1 10.5-3" />
    <path d="M13 2v3h-3" />
    <path d="M13.5 8a5.5 5.5 0 0 1-10.5 3" />
    <path d="M3 14v-3h3" />
  </svg>
);
export const CloudOff = (p: SVGProps<SVGSVGElement>) => (
  <svg {...base(p)}>
    <path d="M4.5 12.5h7.25a2.75 2.75 0 0 0 .3-5.48A4.25 4.25 0 0 0 3.8 7.6 2.5 2.5 0 0 0 4.5 12.5z" />
    <path d="M2.5 2.5l11 11" />
  </svg>
);
export const Folder = (p: SVGProps<SVGSVGElement>) => (
  <svg {...base(p)}>
    <path d="M2 4.5A1.5 1.5 0 0 1 3.5 3h2.6l1.5 1.5h4.9A1.5 1.5 0 0 1 14 6v5.5a1.5 1.5 0 0 1-1.5 1.5h-9A1.5 1.5 0 0 1 2 11.5z" />
  </svg>
);

/** The app mark: two offset cards. */
export const Mark = () => (
  <svg className="brand-mark" viewBox="0 0 22 22" aria-hidden>
    <rect x="2" y="5" width="13" height="10" rx="2" fill="var(--sunken)" stroke="var(--text-3)" strokeWidth="1.3" />
    <rect x="7" y="8" width="13" height="10" rx="2" fill="var(--accent)" />
  </svg>
);
