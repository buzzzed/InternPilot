// Keep the split wing legible at toolbar sizes. The editable vectors live in docs/brand.
export function Mark({
  size = 18,
  className,
  mono = false,
}: {
  size?: number;
  className?: string;
  mono?: boolean;
}) {
  return (
    <svg width={size} height={size} viewBox="0 0 32 32" aria-hidden className={className}>
      <path
        d="M30 2Q27 1 23 5L17 11 5 9 1 13 13 16 8 22 3 22 1 24 7 26 9 31 11 29 11 24 27 9Q31 5 30 2Z"
        fill={mono ? "currentColor" : "#ff6936"}
      />
      <path d="M21 17 24 14 26 26 22 30 19 19Z" fill={mono ? "currentColor" : "#fff4df"} />
    </svg>
  );
}

export function Wordmark({ size = 22 }: { size?: number }) {
  return (
    <span className="flex items-center gap-2 text-[#fff4df]" aria-label="InternPilot">
      <Mark size={size + 2} />
      <span
        className="ip-wordmark font-display leading-none"
        style={{ fontSize: size, fontWeight: 680, fontStretch: "108%", letterSpacing: "-0.035em" }}
      >
        InternPilot
      </span>
    </span>
  );
}
