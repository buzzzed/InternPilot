import { useRef, useLayoutEffect, type ButtonHTMLAttributes, type ReactNode } from "react";
import { humanize } from "../lib/format";
import { statusView } from "../lib/status";

export function cx(...c: Array<string | false | null | undefined>): string {
  return c.filter(Boolean).join(" ");
}

export function Card({ title, actions, children, className, pad = true }: {
  title?: ReactNode; actions?: ReactNode; children: ReactNode; className?: string; pad?: boolean;
}) {
  return (
    <section className={cx("rounded-[18px] border border-white/[0.07] bg-[linear-gradient(180deg,rgb(226_234_250/0.04),rgb(226_234_250/0.02))] shadow-[inset_0_1px_0_rgb(236_242_255/0.05)]", className)}>
      {(title || actions) && (
        <header className="flex h-11 items-center justify-between gap-3 border-b border-white/[0.06] px-4">
          <h2 className="text-[13px] font-medium text-ink">{title}</h2>
          <div className="flex items-center gap-2">{actions}</div>
        </header>
      )}
      <div className={pad ? "p-4" : undefined}>{children}</div>
    </section>
  );
}

export function Stat({ label, value, sub, tone, title }: {
  label: string; value: ReactNode; sub?: ReactNode; tone?: "good" | "warn" | "bad" | "muted"; title?: string;
}) {
  const color = tone === "good" ? "text-good-ink" : tone === "warn" ? "text-warn" : tone === "bad" ? "text-bad-ink" : tone === "muted" ? "text-ink-3" : "text-ink";
  return (
    <div role="group" aria-label={label} className="min-w-0 rounded-[16px] bg-white/[0.04] px-4 py-3 shadow-[inset_0_0_0_1px_rgb(214_226_250/0.05)]" title={title}>
      <div className="truncate text-[12px] text-ink-3">{label}</div>
      <div className={cx("num mt-1 truncate font-display text-[30px] leading-[1.1]", color)}>{value}</div>
      {sub !== undefined && <div className="num mt-0.5 truncate text-[11px] text-ink-3">{sub}</div>}
    </div>
  );
}

type Tone = "neutral" | "good" | "warn" | "bad" | "info" | "accent" | "serious";
const TONES: Record<Tone, string> = {
  neutral: "border-line-strong text-ink-2",
  good: "border-good/40 text-good-ink",
  warn: "border-warn/40 text-warn-ink",
  serious: "border-serious/40 text-serious",
  bad: "border-bad/50 text-bad-ink",
  info: "border-info/40 text-info-ink",
  accent: "border-accent/60 bg-accent/10 text-accent-ink",
};

export function Badge({ tone = "neutral", children, title }: { tone?: Tone; children: ReactNode; title?: string }) {
  return (
    <span title={title} className={cx("inline-flex h-5 items-center gap-1 whitespace-nowrap rounded-[5px] border px-1.5 text-[11px] leading-none", TONES[tone])}>
      {children}
    </span>
  );
}

const STATUS_TONE: Record<string, Tone> = {
  submitted: "good", VERIFIED: "good", dry_run_ok: "info", READY_TO_SUBMIT: "info",
  queued_auto: "accent", QUEUED: "accent", applying: "accent", IN_PROGRESS: "accent", FORM_ANALYSIS: "accent", FORM_COMPLETION: "accent",
  queued_review: "warn", needs_input: "warn", REVIEW_REQUIRED: "warn",
  needs_human: "serious", needs_login: "serious", AUTHENTICATION_REQUIRED: "serious", HUMAN_VERIFICATION_REQUIRED: "serious",
  submit_uncertain: "serious", SUBMITTED: "serious", uncertain: "serious", retry_scheduled: "warn", RETRY_SCHEDULED: "warn",
  failed: "bad", FAILED: "bad",
};
// Status is never color alone: every badge carries a glyph and a label.
const GLYPH: Record<Tone, string> = { good: "✓", info: "◌", accent: "●", warn: "!", serious: "◆", bad: "✕", neutral: "·" };

export function StatusBadge({ status }: { status: string | null | undefined }) {
  if (!status) return <span className="text-ink-3">—</span>;
  const tone = STATUS_TONE[status] ?? "neutral";
  // Job statuses read the same words as everywhere else in the app ("Filled · not submitted", never "Dry run ok");
  // lifecycle states (upper case) keep their technical names for Diagnostics.
  const label = status === status.toUpperCase() ? humanize(status) : statusView(status).label;
  return (
    <Badge tone={tone}>
      <span aria-hidden className="text-[9px]">{GLYPH[tone]}</span>
      {label}
    </Badge>
  );
}

export function Button({ variant = "default", size = "md", className, ...rest }: ButtonHTMLAttributes<HTMLButtonElement> & {
  variant?: "default" | "primary" | "accent" | "danger" | "ghost"; size?: "sm" | "md";
}) {
  const v = {
    default: "border-transparent bg-white/[0.08] text-ink shadow-[inset_0_1px_0_rgb(236_242_255/0.06)] hover:bg-white/[0.13]",
    primary: "btn-primary border-transparent",
    // For actions repeated down a list, where a row of gradient buttons would shout.
    accent: "btn-copper border-transparent",
    danger: "border-bad/50 bg-bad/10 text-bad-ink hover:bg-bad/20",
    ghost: "border-transparent text-ink-2 hover:bg-white/[0.08] hover:text-ink",
  }[variant];
  return (
    <button
      type="button"
      {...rest}
      className={cx(
        "inline-flex select-none items-center justify-center gap-1.5 whitespace-nowrap rounded-[8px] border font-medium transition-[background-color,border-color,color,transform,box-shadow] duration-200 active:scale-[0.975] disabled:pointer-events-none disabled:opacity-40",
        size === "sm" ? "h-7 px-3 text-[12.5px]" : "h-[34px] px-4 text-[13.5px]", v, className,
      )}
    />
  );
}

export function Empty({ children }: { children: ReactNode }) {
  return <div className="px-3 py-8 text-center text-[12px] text-ink-3">{children}</div>;
}

export function ErrorState({ error }: { error: unknown }) {
  const msg = error instanceof Error ? error.message : String(error);
  return <div role="alert" className="rounded-md border border-bad/40 bg-bad/10 px-3 py-2 text-[12px] text-bad-ink">{msg}</div>;
}

export function Takeoff() {
  return <svg className="takeoff" width="18" height="18" viewBox="0 0 24 24" fill="currentColor" aria-hidden="true">
    <path d="m2 11 3 1 5-1-4-9 3 1 7 7 4-.2q4 0 4 2.2t-4 2.2l-4-.2-7 7-3 1 4-9-5-1-3 2Z" />
  </svg>;
}

export function Loading({ rows = 3 }: { rows?: number }) {
  return (
    <div className="space-y-2" aria-busy="true" aria-label="Loading">
      <div className="runway" aria-hidden="true"><Takeoff /></div>
      {Array.from({ length: rows }, (_, i) => <div key={i} className="skeleton h-4 rounded-full" style={{ width: `${92 - ((i * 37) % 30)}%`, animationDelay: `${i * 80}ms` }} />)}
    </div>
  );
}

export function KV({ items }: { items: Array<[string, ReactNode]> }) {
  return (
    <dl className="grid grid-cols-[140px_1fr] gap-x-3 gap-y-1.5 text-[12px]">
      {items.map(([k, v]) => (
        <div key={k} className="contents">
          <dt className="text-ink-3">{k}</dt>
          <dd className="min-w-0 break-words text-ink">{v}</dd>
        </div>
      ))}
    </dl>
  );
}

export function Drawer({ open, onClose, title, children, width = 640 }: {
  open: boolean; onClose: () => void; title: ReactNode; children: ReactNode; width?: number;
}) {
  const panel = useRef<HTMLDialogElement>(null);
  useLayoutEffect(() => {
    if (!open) return;
    const el = panel.current!;
    if (el.showModal) el.showModal();
    else el.setAttribute("open", "");
    return () => el.close?.();
  }, [open]);
  if (!open) return null;
  return (
    <dialog ref={panel} onCancel={e=>{e.preventDefault();onClose()}} className="fixed inset-0 z-40 m-0 flex h-dvh max-h-none w-screen max-w-none justify-end bg-transparent p-0 text-ink backdrop:bg-transparent" role="dialog" aria-modal="true" aria-label={typeof title === "string" ? title : "Details"}>
      <button tabIndex={-1} aria-label="Close" className="absolute inset-0 animate-fade-in bg-black/45" onClick={onClose} />
      <aside style={{ width }} className="glass-strong relative m-0 flex h-full max-w-full animate-slide-in flex-col overflow-hidden md:m-2 md:h-[calc(100%-16px)] md:rounded-[5px]">
        <header className="relative flex h-14 shrink-0 items-center justify-between gap-3 border-b border-white/[0.06] px-6">
          <div className="min-w-0 truncate text-[14px] font-medium">{title}</div>
          <Button variant="ghost" size="sm" onClick={onClose} aria-label="Close panel"><kbd className="font-sans text-[11px] text-ink-3">esc</kbd></Button>
        </header>
        <div className="relative min-h-0 flex-1 overflow-y-auto p-6">{children}</div>
      </aside>
    </dialog>
  );
}

export function Tabs<T extends string>({ value, onChange, items }: {
  value: T; onChange: (v: T) => void; items: Array<{ value: T; label: string; count?: number }>;
}) {
  return (
    <div role="tablist" className="flex gap-1 border-b border-line">
      {items.map((it) => (
        <button
          key={it.value}
          role="tab"
          aria-selected={value === it.value}
          onClick={() => onChange(it.value)}
          className={cx(
            "-mb-px flex h-8 items-center gap-1.5 border-b-2 px-2.5 text-[12px]",
            value === it.value ? "border-accent text-ink" : "border-transparent text-ink-3 hover:text-ink-2",
          )}
        >
          {it.label}
          {it.count !== undefined && <span className="num rounded bg-raised px-1 text-[10px] text-ink-2">{it.count}</span>}
        </button>
      ))}
    </div>
  );
}

export function PageHeader({ title, sub, actions }: { title: string; sub?: ReactNode; actions?: ReactNode }) {
  return (
    <div className="mb-3 flex items-end justify-between gap-4">
      <div className="min-w-0">
        <h1 className="text-[14px] font-semibold tracking-[-0.01em]">{title}</h1>
        {sub && <p className="mt-0.5 text-[12px] text-ink-3">{sub}</p>}
      </div>
      {actions && <div className="flex shrink-0 items-center gap-2">{actions}</div>}
    </div>
  );
}

export function Input(props: React.InputHTMLAttributes<HTMLInputElement>) {
  return (
    <input
      {...props}
      className={cx(
        "h-8 rounded-[10px] border border-transparent bg-white/[0.06] px-2.5 text-[13px] text-ink transition-colors placeholder:text-ink-3 hover:bg-white/[0.08] focus:border-champagne/50 focus:outline-none",
        props.className,
      )}
    />
  );
}

export function Select({ value, onChange, options, label }: {
  value: string; onChange: (v: string) => void; options: Array<{ value: string; label: string }>; label: string;
}) {
  return (
    <select
      aria-label={label}
      value={value}
      onChange={(e) => onChange(e.target.value)}
      className="h-8 rounded-[10px] border border-transparent bg-white/[0.06] px-2.5 text-[13px] text-ink transition-colors hover:bg-white/[0.08] focus:border-champagne/50 focus:outline-none"
    >
      {options.map((o) => <option key={o.value} value={o.value}>{o.label}</option>)}
    </select>
  );
}
