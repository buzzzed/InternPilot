import { SplitFlap } from "./SplitFlap";
// Primitives specific to the redesigned app: status dots, popovers, segmented controls, empty states.
import { useEffect, useRef, useState, type ReactNode } from "react";
import { statusView, type Tone } from "../lib/status";
import * as Icon from "./icons";
import { cx } from "./ui";

const DOT: Record<Tone, string> = {
  neutral: "bg-ink-3", accent: "bg-accent", good: "bg-good", info: "bg-info", warn: "bg-warn", bad: "bg-bad",
  muted: "bg-white/[0.22]",
};
const TEXT: Record<Tone, string> = {
  neutral: "text-ink-2", accent: "text-accent-ink", good: "text-good-ink", info: "text-info-ink", warn: "text-warn-ink",
  bad: "text-bad-ink", muted: "text-ink-3",
};
/** The glyph for a status family, so states differ by shape as well as colour (WCAG 1.4.1): a ring while it is
 *  waiting or moving, a hollow waypoint diamond when a form is filled but not sent, a check only for a confirmed
 *  submission, a question mark when Submit was clicked without confirmation, a cross for a failure. */
type Glyph = "ring" | "diamond" | "check" | "question" | "alert" | "cross" | "dot";
const GLYPH: Record<string, Glyph> = {
  queued_auto: "ring", applying: "ring", cancelling: "ring", running: "ring", retry_scheduled: "ring",
  dry_run_ok: "diamond", submitted: "check", submit_uncertain: "question",
  needs_input: "alert", needs_human: "alert", needs_login: "alert", failed: "cross",
};

function StatusGlyph({ g, tone, live, celebrate }: { g: Glyph; tone: Tone; live: boolean; celebrate: boolean }) {
  if (g === "dot") return <span className="flex size-3 items-center justify-center"><span className={cx("size-1.5 rounded-full", DOT[tone])} /></span>;
  const common = { width: 12, height: 12, viewBox: "0 0 12 12", fill: "none", stroke: "currentColor", strokeWidth: 1.6,
    strokeLinecap: "round" as const, strokeLinejoin: "round" as const, "aria-hidden": true, className: "shrink-0" };
  switch (g) {
    case "ring":
      return <svg {...common} className={cx("shrink-0", live && "status-spin")}><circle cx="6" cy="6" r="4.2" strokeDasharray={live ? "17 9" : undefined} /></svg>;
    case "diamond":
      return <svg {...common}><path d="M6 1.8 10.2 6 6 10.2 1.8 6Z" /></svg>;
    case "check":
      return <svg {...common} className={cx("shrink-0", celebrate && "status-check")}><circle cx="6" cy="6" r="5.2" fill="currentColor" stroke="none" opacity="0.18" /><path d="m3.6 6.2 1.6 1.6 3.2-3.4" /></svg>;
    case "question":
      return <svg {...common}><circle cx="6" cy="6" r="4.8" /><path d="M4.8 4.7a1.3 1.3 0 1 1 1.8 1.2c-.4.2-.6.5-.6.9M6 8.6v.01" /></svg>;
    case "alert":
      return <svg {...common}><path d="M6 1.8 10.2 6 6 10.2 1.8 6Z" fill="currentColor" fillOpacity="0.2" /><path d="M6 4.3v2.1M6 7.9v.01" /></svg>;
    case "cross":
      return <svg {...common}><path d="m3.8 3.8 4.4 4.4M8.2 3.8 3.8 8.2" /></svg>;
  }
}

/** Status as a glyph plus words, never colour alone. The check draws itself only when this badge saw the status
 *  change to a confirmed submission, never on page load and never for "filled" or "unconfirmed". */
export function Status({ s, className, board }: { board?: boolean; s: string | null | undefined; className?: string }) {
  const v = statusView(s);
  const prev = useRef(s);
  const [celebrate, setCelebrate] = useState(false);
  useEffect(() => {
    if (s === "submitted" && prev.current !== undefined && prev.current !== null && prev.current !== "submitted") setCelebrate(true);
    prev.current = s;
  }, [s]);
  const live = s === "applying" || s === "running";
  return (
    <span data-signal={s ? GLYPH[s] : undefined} className={cx("inline-flex items-center gap-1.5 whitespace-nowrap text-[13px]", TEXT[v.tone], className)}>
      <StatusGlyph g={(s && GLYPH[s]) || "dot"} tone={v.tone} live={live} celebrate={celebrate} />
      <span key={s ?? ""} className="status-in">{board ? <SplitFlap text={v.label} /> : v.label}</span>
    </span>
  );
}

export function Dot({ tone }: { tone: Tone }) {
  return <span className={cx("inline-block size-1.5 rounded-full", DOT[tone])} />;
}

/** Match quality as a band: strong matches glow sage into emerald, good ones champagne, the rest stay quiet. */
export function matchBand(v: number): "strong" | "good" | "fair" {
  return v >= 85 ? "strong" : v >= 70 ? "good" : "fair";
}
const BAND = {
  strong: { text: "text-good-ink", bar: "bg-[linear-gradient(90deg,#8fc7a8,#4db98d)] shadow-[0_0_10px_rgb(77_185_141/0.45)]" },
  good: { text: "text-accent-ink", bar: "bg-[linear-gradient(90deg,#ff7a3d,#ffc38a)]" },
  fair: { text: "text-ink-2", bar: "bg-ink-3" },
};

/** A match score: the number plus a meter coloured by band (the number carries the meaning; colour only helps). */
export function Score({ v }: { v: number | null | undefined }) {
  if (v === null || v === undefined) return <span className="text-ink-3">—</span>;
  // Most scores sit between 50 and 100, so the meter spans 40–100 to keep differences visible.
  const fill = Math.max(4, Math.min(100, ((v - 40) / 60) * 100));
  const b = BAND[matchBand(v)];
  return (
    <span className="inline-flex items-center gap-2" title={`Match ${Math.round(v)} / 100`}>
      <span className={cx("num w-6 text-right text-[14px] font-medium", b.text)}>{Math.round(v)}</span>
      <span className="h-[3px] w-12 overflow-hidden rounded-full bg-white/[0.08]">
        <span className={cx("block h-full rounded-full", b.bar)} style={{ width: `${fill}%` }} />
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
    const onKey = (e: KeyboardEvent) => { if (e.key === "Escape") {setOpen(false);ref.current?.querySelector("button")?.focus()} };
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
          className={cx("glass-strong pop-menu absolute top-[calc(100%+8px)] z-50 min-w-56 animate-pop rounded-[12px] p-1",
            align === "right" ? "right-0 origin-top-right" : "left-0 origin-top-left")}>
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
      className={cx("flex h-8 w-full items-center gap-2 rounded-[10px] px-2.5 text-left text-[13px] transition-colors disabled:opacity-40",
        danger ? "text-bad-ink hover:bg-bad/10" : "text-ink hover:bg-white/[0.08]")}>
      {children}
    </button>
  );
}

export function Segmented<T extends string>({ value, onChange, items, label }: {
  value: T; onChange: (v: T) => void; items: Array<{ value: T; label: string; count?: number }>; label: string;
}) {
  return (
    <div role="tablist" aria-label={label} className="inline-flex h-[34px] max-w-full items-center gap-0.5 overflow-x-auto rounded-[9px] bg-white/[0.05] p-[3px] shadow-[inset_0_0_0_1px_rgb(214_226_250/0.06)] [scrollbar-width:none]">
      {items.map((it) => (
        <button key={it.value} role="tab" aria-selected={value === it.value} onClick={() => onChange(it.value)}
          className={cx("flex h-full shrink-0 items-center gap-1.5 whitespace-nowrap rounded-[7px] px-3.5 text-[13px] transition-[background-color,color,box-shadow] duration-200",
            value === it.value ? "bg-white/[0.11] text-ink shadow-[inset_0_1px_0_rgb(236_242_255/0.1)]" : "text-ink-2 hover:text-ink")}>
          {it.label}
          {it.count !== undefined && it.count > 0 && <span className="num text-[11px] text-ink-3">{it.count}</span>}
        </button>
      ))}
    </div>
  );
}

/** Empty states sit under a soft pool of light so an empty page still feels deliberate. */
export function EmptyState({ title, children, icon }: { title: string; children?: ReactNode; icon?: ReactNode }) {
  return (
    <div className="relative flex animate-rise flex-col items-center justify-center px-6 py-20 text-center">
      <div aria-hidden className="pointer-events-none absolute left-1/2 top-10 size-56 -translate-x-1/2 rounded-full bg-[radial-gradient(circle,rgb(255_106_43/0.16),rgb(127_176_224/0.06)_45%,transparent_70%)] blur-2xl" />
      {icon && <div className="glass relative mb-5 flex size-12 items-center justify-center rounded-[16px] text-accent-ink">{icon}</div>}
      <div className="relative font-display text-[28px] leading-tight text-ink">{title}</div>
      {children && <div className="relative mt-2 max-w-sm text-[14px] leading-relaxed text-ink-2">{children}</div>}
    </div>
  );
}

export function Kbd({ children }: { children: ReactNode }) {
  return <kbd className="rounded-[3px] border border-line-strong px-1 font-sans text-[10.5px] text-ink-3">{children}</kbd>;
}

/** A page heading: an editorial serif title over a quiet line of context. */
export function PageHeader({ title, sub, children }: { title: string; sub?: ReactNode; children?: ReactNode }) {
  return (
    <div className="workspace-title flex flex-wrap items-end justify-between gap-x-6 gap-y-3 px-4 pb-5 pt-5 md:px-8 md:pb-6 md:pt-8">
      <div className="min-w-0">
        <h1 className="font-display text-[38px] leading-[1] tracking-[-0.015em] text-ink md:text-[50px]">{title}</h1>
        {sub && <p className="mt-2.5 text-[14px] tracking-[-0.01em] text-ink-2 md:text-[15px]">{sub}</p>}
      </div>
      {children && <div className="flex flex-wrap items-center gap-2 md:shrink-0">{children}</div>}
    </div>
  );
}

/** A tick that draws itself inside a ring of light: the moment something you asked for is done. */
/** What the last action did. It floats, so it never moves the rows (and their Apply and Cancel) under the pointer. */
export function Notice({ text, ok, onClose }: { text: string; ok: boolean; onClose: () => void }) {
  return (
    <div role="status" className="glass fixed inset-x-0 bottom-24 z-40 mx-auto flex min-h-10 w-fit max-w-[min(94vw,44rem)] animate-rise items-center gap-2.5 rounded-[7px] py-1.5 pl-2 pr-3 text-[13px] text-ink !shadow-lg lg:bottom-14">
      {ok ? <SuccessCheck key={text} /> : <Icon.Alert size={14} className="ml-1 shrink-0 text-warn-ink" />}
      <span className="min-w-0 [overflow-wrap:anywhere]">{text}</span>
      <button aria-label="Dismiss" className="ml-2 shrink-0 p-1 text-ink-3 hover:text-ink" onClick={onClose}><Icon.X size={12} /></button>
    </div>
  );
}

export function SuccessCheck({ size = 18 }: { size?: number }) {
  return (
    <svg width={size} height={size} viewBox="0 0 20 20" aria-hidden className="success-check shrink-0 overflow-visible">
      <circle className="halo" cx="10" cy="10" r="9" fill="rgb(77 185 141 / 0.35)" />
      <circle cx="10" cy="10" r="9" fill="rgb(77 185 141 / 0.16)" stroke="rgb(139 215 180 / 0.55)" strokeWidth="1" />
      <path d="M6 10.4 8.7 13 14 7.4" fill="none" stroke="#8bd7b4" strokeWidth="1.8" strokeLinecap="round" strokeLinejoin="round" />
    </svg>
  );
}
