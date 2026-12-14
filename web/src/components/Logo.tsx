// Three parallel cuts share the same rise. The one-colour source lives in docs/brand.
export const direction = "M13 1H31V19L25 25V11L5 31H1V27L21 7H7Z M1 16L8 9H16L1 24Z M8 31L23 16V24L16 31Z";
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
      <path d={direction} fill={mono ? "currentColor" : "#04654c"} />
    </svg>
  );
}
export function Wordmark({ size = 22 }: { size?: number }) {
  return (
    <span className="inline-flex items-center gap-2 text-ink" aria-label="InternPilot">
      <Mark size={size + 2} />
      <span
        className="ip-wordmark leading-none"
        style={{ fontSize: size, fontWeight: 700, letterSpacing: "-.05em" }}
      >
        InternPilot
      </span>
    </span>
  );
}
