// Primitives specific to the redesigned app: status dots, popovers, segmented controls, empty states.
import { useEffect, useRef, useState, type ReactNode } from "react";
import { statusView, type Tone } from "../lib/status";
import { cx } from "./ui";

const DOT: Record<Tone, string> = {
  neutral: "bg-ink-3", accent: "bg-accent", good: "bg-good", info: "bg-[#7aa2f7]", warn: "bg-warn", bad: "bg-bad",
  muted: "bg-[#3a3a3a]",
};
const TEXT: Record<Tone, string> = {
  neutral: "text-ink-2", accent: "text-ink", good: "text-good-ink", info: "text-[#a3bdf5]", warn: "text-warn",
  bad: "text-bad-ink", muted: "text-ink-3",
};

/** Status as a dot plus words, never colour alone. Active states pulse gently. */
export function Status({ s, className }: { s: string | null | undefined; className?: string }) {
  const v = statusView(s);
  const pulse = s === "applying" || s === "running";
  return (
    <span className={cx("inline-flex items-center gap-1.5 whitespace-nowrap text-[12px]", TEXT[v.tone], className)}>
      <span className="relative flex size-1.5">
        {pulse && <span className={cx("absolute inline-flex size-full animate-ping rounded-full opacity-60", DOT[v.tone])} />}
        <span className={cx("relative inline-flex size-1.5 rounded-full", DOT[v.tone])} />
      </span>
      {v.label}
    </span>
  );
}

export function Dot({ tone }: { tone: Tone }) {
  return <span className={cx("inline-block size-1.5 rounded-full", DOT[tone])} />;
}

/** A match score: the number plus a hairline meter. */
export function Score({ v }: { v: number | null | undefined }) {
  if (v === null || v === undefined) return <span className="text-ink-3">—</span>;
  // Most scores sit between 50 and 100, so the meter spans 40–100 to keep differences visible.
  const fill = Math.max(4, Math.min(100, ((v - 40) / 60) * 100));
  const tone = v >= 80 ? "bg-ink" : v >= 60 ? "bg-ink-2" : "bg-ink-3";
  return (
    <span className="inline-flex items-center gap-2" title={`Match ${Math.round(v)} / 100`}>
      <span className={cx("num w-6 text-right text-[13px] font-medium", v >= 80 ? "text-ink" : "text-ink-2")}>{Math.round(v)}</span>
      <span className="h-[3px] w-12 overflow-hidden rounded-full bg-white/[0.08]">
        <span className={cx("block h-full rounded-full", tone)} style={{ width: `${fill}%` }} />
      </span>
    </span>
  );
}

/** Click-to-open popover anchored under its trigger; closes on outside click and Escape. */
export function Popover({ trigger, children, align = "right", label }: {
  trigger: (open: boolean) => ReactNode; children: (close: () => void) => ReactNode; align?: "left" | "right"; label: string;
}) {
  const [open, setOpen] = useState(false);
  const ref = useRef<HTMLDivElement>(null);
  useEffect(() => {
    if (!open) return;
    const onDown = (e: MouseEvent) => { if (!ref.current?.contains(e.target as Node)) setOpen(false); };
    const onKey = (e: KeyboardEvent) => { if (e.key === "Escape") setOpen(false); };
    document.addEventListener("mousedown", onDown);
    document.addEventListener("keydown", onKey);
    return () => { document.removeEventListener("mousedown", onDown); document.removeEventListener("keydown", onKey); };
  }, [open]);
  return (
    <div ref={ref} className="relative">
      <button type="button" aria-haspopup="dialog" aria-expanded={open} aria-label={label} onClick={() => setOpen((o) => !o)}
        className="block">
        {trigger(open)}
      </button>
      {open && (
        <div role="dialog" aria-label={label}
          className={cx("absolute top-[calc(100%+6px)] z-50 min-w-56 animate-pop rounded-[10px] border border-line-strong bg-[#151515] p-1 shadow-[0_12px_40px_rgba(0,0,0,0.6)]",
            align === "right" ? "right-0" : "left-0")}>
          {children(() => setOpen(false))}
        </div>
      )}
    </div>
  );
}

export function MenuItem({ children, onClick, danger, disabled }: {
  children: ReactNode; onClick: () => void; danger?: boolean; disabled?: boolean;
}) {
  return (
    <button type="button" onClick={onClick} disabled={disabled}
      className={cx("flex h-7 w-full items-center gap-2 rounded-[6px] px-2 text-left text-[12.5px] transition-colors disabled:opacity-40",
        danger ? "text-bad-ink hover:bg-bad/10" : "text-ink hover:bg-hover")}>
      {children}
    </button>
  );
}

export function Segmented<T extends string>({ value, onChange, items, label }: {
  value: T; onChange: (v: T) => void; items: Array<{ value: T; label: string; count?: number }>; label: string;
}) {
  return (
    <div role="tablist" aria-label={label} className="inline-flex h-8 items-center gap-0.5 rounded-[8px] bg-white/[0.05] p-0.5">
      {items.map((it) => (
        <button key={it.value} role="tab" aria-selected={value === it.value} onClick={() => onChange(it.value)}
          className={cx("flex h-full items-center gap-1.5 rounded-[6px] px-2.5 text-[12.5px] transition-colors duration-150",
            value === it.value ? "bg-white/[0.1] text-ink" : "text-ink-3 hover:text-ink-2")}>
          {it.label}
          {it.count !== undefined && it.count > 0 && <span className="num text-[11px] text-ink-3">{it.count}</span>}
        </button>
      ))}
    </div>
  );
}

export function EmptyState({ title, children, icon }: { title: string; children?: ReactNode; icon?: ReactNode }) {
  return (
    <div className="flex flex-col items-center justify-center px-6 py-20 text-center">
      {icon && <div className="mb-4 flex size-10 items-center justify-center rounded-[10px] bg-white/[0.06] text-ink-2">{icon}</div>}
      <div className="text-[15px] font-medium tracking-[-0.02em] text-ink">{title}</div>
      {children && <div className="mt-1.5 max-w-sm text-[13px] leading-relaxed text-ink-2">{children}</div>}
    </div>
  );
}

export function Kbd({ children }: { children: ReactNode }) {
  return <kbd className="rounded-[3px] border border-line-strong px-1 font-sans text-[10.5px] text-ink-3">{children}</kbd>;
}

/** A page heading in the Framer-like register: large, tight, quiet. */
export function PageHeader({ title, sub, children }: { title: string; sub?: ReactNode; children?: ReactNode }) {
  return (
    <div className="flex flex-wrap items-end justify-between gap-x-6 gap-y-3 px-8 pb-5 pt-8">
      <div className="min-w-0">
        <h1 className="text-[28px] font-medium leading-[1.1] tracking-[-0.04em] text-ink">{title}</h1>
        {sub && <p className="mt-1.5 text-[13.5px] text-ink-2">{sub}</p>}
      </div>
      {children && <div className="flex shrink-0 items-center gap-2">{children}</div>}
    </div>
  );
}
