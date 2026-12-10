// A small, consistent stroke icon set (16 px grid, 1.5 px strokes, round joins). Decorative: aria-hidden.
import type { SVGProps } from "react";

type P = SVGProps<SVGSVGElement> & { size?: number };

function I({ size = 14, children, ...rest }: P) {
  return (
    <svg width={size} height={size} viewBox="0 0 16 16" fill="none" stroke="currentColor" strokeWidth={1.5}
      strokeLinecap="round" strokeLinejoin="round" aria-hidden {...rest}>
      {children}
    </svg>
  );
}

export const Search = (p: P) => <I {...p}><circle cx="7" cy="7" r="4.5" /><path d="m10.5 10.5 3 3" /></I>;
export const Gear = (p: P) => (
  <I {...p}>
    <circle cx="8" cy="8" r="2" />
    <path d="M8 1.75v1.5M8 12.75v1.5M14.25 8h-1.5M3.25 8h-1.5M12.42 3.58l-1.06 1.06M4.64 11.36l-1.06 1.06M12.42 12.42l-1.06-1.06M4.64 4.64 3.58 3.58" />
  </I>
);
export const Check = (p: P) => <I {...p}><path d="m3.5 8.5 3 3 6-7" /></I>;
export const X = (p: P) => <I {...p}><path d="m4 4 8 8M12 4l-8 8" /></I>;
export const ArrowUpRight = (p: P) => <I {...p}><path d="M5 11 11 5M6 5h5v5" /></I>;
export const ChevronDown = (p: P) => <I {...p}><path d="m4.5 6.5 3.5 3.5 3.5-3.5" /></I>;
export const ChevronRight = (p: P) => <I {...p}><path d="M6.5 4l4 4-4 4" /></I>;
export const ChevronLeft = (p: P) => <I {...p}><path d="M9.5 4 5.5 8l4 4" /></I>;
export const Pause = (p: P) => <I {...p}><path d="M6 4v8M10 4v8" /></I>;
export const Play = (p: P) => <I {...p}><path d="M5.5 3.75v8.5L12 8 5.5 3.75Z" /></I>;
export const Stop = (p: P) => <I {...p}><rect x="4" y="4" width="8" height="8" rx="1" /></I>;
export const Alert = (p: P) => <I {...p}><path d="M8 2.5 14 13H2L8 2.5Z" /><path d="M8 6.5v3M8 11.25v.01" /></I>;
export const Key = (p: P) => <I {...p}><circle cx="5.5" cy="10.5" r="2.75" /><path d="m7.5 8.5 5-5M11 5l1.5 1.5" /></I>;
export const Shield = (p: P) => <I {...p}><path d="M8 1.75 13 3.5v4c0 3-2.2 5.3-5 6.75C5.2 12.8 3 10.5 3 7.5v-4l5-1.75Z" /></I>;
export const Message = (p: P) => <I {...p}><path d="M2.75 3.5h10.5v7.25H8l-3 2.5v-2.5H2.75V3.5Z" /></I>;
export const Help = (p: P) => <I {...p}><circle cx="8" cy="8" r="6" /><path d="M6.4 6.3a1.7 1.7 0 0 1 3.2.6c0 1.2-1.6 1.4-1.6 2.4M8 11.25v.01" /></I>;
export const Retry = (p: P) => <I {...p}><path d="M2.75 8a5.25 5.25 0 1 0 1.6-3.77" /><path d="M2.75 2.75v2.5h2.5" /></I>;
export const Window = (p: P) => <I {...p}><rect x="2" y="3" width="12" height="10" rx="1.5" /><path d="M2 6h12" /></I>;
export const Doc = (p: P) => <I {...p}><path d="M4 1.75h5L12 4.75v9.5H4V1.75Z" /><path d="M9 1.75v3h3" /></I>;
export const Sparkle = (p: P) => <I {...p}><path d="M8 2.5 9.2 6.8 13.5 8l-4.3 1.2L8 13.5l-1.2-4.3L2.5 8l4.3-1.2L8 2.5Z" /></I>;
export const Sort = ({ desc, ...p }: P & { desc?: boolean }) => (
  <I {...p} size={p.size ?? 10}>{desc ? <path d="m4 6 4 4 4-4" /> : <path d="m4 10 4-4 4 4" />}</I>
);
export const Plus = (p: P) => <I {...p}><path d="M8 3v10M3 8h10" /></I>;
export const Copy = (p: P) => <I {...p}><rect x="5.25" y="5.25" width="8" height="8" rx="1.5" /><path d="M10.75 5.25v-1.5a1 1 0 0 0-1-1h-6a1 1 0 0 0-1 1v6a1 1 0 0 0 1 1h1.5" /></I>;
