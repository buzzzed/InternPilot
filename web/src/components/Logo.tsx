// The InternPilot mark: a folded dart heading up and to the right. A leading facet and a shorter trailing fold, split
// by a clean gap, so it reads in one colour at 16 px. The colour version lights the leading facet champagne into
// copper and puts the fold in sage shadow, which gives it depth; the monochrome version uses currentColor. The same
// geometry is in public/favicon.svg and docs/brand/.
import { useId } from "react";

export function Mark({ size = 18, className, mono = false }: { size?: number; className?: string; mono?: boolean }) {
  const id = useId().replace(/:/g, "");
  if (mono) {
    return (
      <svg width={size} height={size} viewBox="0 0 32 32" aria-hidden className={className}>
        <path d="M28 4 4 15.6l11.2 3Z" fill="currentColor" />
        <path d="M28 4 17.2 20.4 14.6 28Z" fill="currentColor" opacity="0.62" />
      </svg>
    );
  }
  return (
    <svg width={size} height={size} viewBox="0 0 32 32" aria-hidden className={className}>
      <defs>
        <linearGradient id={`${id}-a`} x1="28" y1="4" x2="6" y2="17" gradientUnits="userSpaceOnUse">
          <stop offset="0" stopColor="#f7e4c4" />
          <stop offset="0.55" stopColor="#e9b789" />
          <stop offset="1" stopColor="#cf7f52" />
        </linearGradient>
        <linearGradient id={`${id}-b`} x1="28" y1="4" x2="15" y2="28" gradientUnits="userSpaceOnUse">
          <stop offset="0" stopColor="#c9d6bd" />
          <stop offset="1" stopColor="#5f9a92" />
        </linearGradient>
      </defs>
      <path d="M28 4 4 15.6l11.2 3Z" fill={`url(#${id}-a)`} />
      <path d="M28 4 17.2 20.4 14.6 28Z" fill={`url(#${id}-b)`} />
    </svg>
  );
}

export function Wordmark() {
  return (
    <span className="flex items-center gap-2 text-ink" aria-label="InternPilot">
      <Mark size={22} />
      <span className="font-display text-[22px] leading-none tracking-[-0.01em]">InternPilot</span>
    </span>
  );
}
