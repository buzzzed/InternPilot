// The InternPilot mark: a folded dart heading up and to the right. A leading facet and a shorter trailing fold, split
// by a clean gap, so it reads in one colour at 16 px. The same geometry is in public/favicon.svg and docs/brand/.

export function Mark({ size = 18, className }: { size?: number; className?: string }) {
  return (
    <svg width={size} height={size} viewBox="0 0 32 32" aria-hidden className={className}>
      <path d="M28 4 4 15.6l11.2 3Z" fill="currentColor" />
      <path d="M28 4 17.2 20.4 14.6 28Z" fill="currentColor" opacity="0.62" />
    </svg>
  );
}

export function Wordmark() {
  return (
    <span className="flex items-center gap-2 text-ink" aria-label="InternPilot">
      <Mark size={17} />
      <span className="text-[14px] font-semibold tracking-[-0.03em]">
        Intern<span className="text-ink-2">Pilot</span>
      </span>
    </span>
  );
}
