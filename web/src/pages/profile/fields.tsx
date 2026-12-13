import { useQueryClient } from "@tanstack/react-query";
import { useEffect, useRef, useState, type ReactNode } from "react";
import { ApiError, put } from "../../api/client";
import type { Profile } from "../../api/types";
import * as Icon from "../../components/icons";
import { cx } from "../../components/ui";

export type SaveState = "idle" | "saving" | "saved" | "error";

/** A section's draft, saved automatically shortly after the last change. The server validates against the same
 * model the agent loads; its answer refreshes the rest of the page without touching the draft being typed. */
export function useAutosave<T>(section: string, initial: T, delay = 700, url?: string) {
  const qc = useQueryClient();
  const [draft, setDraft] = useState<T>(initial);
  const [state, setState] = useState<SaveState>("idle");
  const [error, setError] = useState<string | null>(null);
  const latest = useRef(draft);
  const timer = useRef<number | undefined>(undefined);
  const pending = useRef(false);

  const save = async () => {
    pending.current = false;
    setState("saving");
    try {
      const body = url ? latest.current : { value: latest.current };
      const res = await put<Profile>(url ?? `/api/profile/${section}`, body);
      qc.setQueryData(["profile"], res);
      for (const k of ["explorer", "attention", "answers"]) void qc.invalidateQueries({ queryKey: [k] });
      setState("saved");
      setError(null);
    } catch (e) {
      setState("error");
      setError(e instanceof ApiError ? e.message : String(e));
    }
  };
  const update = (next: T | ((d: T) => T)) => {
    const v = typeof next === "function" ? (next as (d: T) => T)(latest.current) : next;
    latest.current = v;
    setDraft(v);
    pending.current = true;
    window.clearTimeout(timer.current);
    timer.current = window.setTimeout(() => void save(), delay);
  };
  // Leaving the page (or closing the section) mid-edit still saves.
  useEffect(() => () => {
    window.clearTimeout(timer.current);
    if (pending.current) void save();
  }, []); // eslint-disable-line react-hooks/exhaustive-deps
  return { draft, update, state, error };
}

export function SaveBadge({ state, error }: { state: SaveState; error: string | null }) {
  if (state === "idle") return null;
  return (
    <span role="status" className={cx("inline-flex items-center gap-1.5 text-[12px]", state === "error" ? "text-bad-ink" : state === "saved" ? "text-good-ink" : "text-ink-3")} title={error ?? ""}>
      {state === "saving" && <span aria-hidden className="size-1.5 animate-pulse rounded-full bg-accent" />}
      {state === "saved" && <Icon.Check size={12} className="animate-pop" />}
      {state === "saving" ? "Saving…" : state === "saved" ? "Saved" : `Not saved: ${error}`}
    </span>
  );
}

/** A collapsible section: one line when closed, its form when open. */
export function Section({ id, title, summary, open, onToggle, badge, children }: {
  id: string; title: string; summary?: ReactNode; open: boolean; onToggle: () => void; badge?: ReactNode; children: ReactNode;
}) {
  return (
    <section id={`section-${id}`} className="scroll-mt-20 border-b border-line last:border-b-0">
      <button onClick={onToggle} aria-expanded={open} aria-controls={`panel-${id}`}
        className="group flex w-full items-center gap-3 px-5 py-4 text-left transition-colors duration-200 hover:bg-white/[0.025]">
        <Icon.ChevronRight size={14} className={cx("shrink-0 transition-transform duration-300 ease-[cubic-bezier(0.22,1,0.36,1)]", open ? "rotate-90 text-accent-ink" : "text-ink-3 group-hover:text-ink-2")} />
        <span className="font-display text-[21px] leading-none text-ink">{title}</span>
        <span className="min-w-0 flex-1 truncate text-[12.5px] text-ink-3">{summary}</span>
        {badge}
      </button>
      {open && <div id={`panel-${id}`} className="animate-rise px-5 pb-6 pl-12">{children}</div>}
    </section>
  );
}

export function Field({ label, hint, children, wide }: { label: string; hint?: ReactNode; children: ReactNode; wide?: boolean }) {
  return (
    <label className={cx("flex min-w-0 flex-col gap-1.5", wide && "sm:col-span-2")}>
      <span className="text-[12px] text-ink-2">{label}</span>
      {children}
      {hint && <span className="text-[11.5px] leading-snug text-ink-3">{hint}</span>}
    </label>
  );
}

export const inputCls = "h-9 w-full min-w-0 rounded-[11px] border border-transparent bg-white/[0.05] px-3 text-[13px] text-ink shadow-[inset_0_0_0_1px_rgb(214_226_250/0.05)] outline-none transition-[background-color,border-color,box-shadow] duration-200 placeholder:text-ink-3 hover:bg-white/[0.07] focus:border-champagne/50 focus:bg-white/[0.07] focus:shadow-[0_0_0_4px_rgb(255_195_138/0.07)]";

export function Text({ value, onChange, placeholder, type = "text", label }: {
  value: string | null | undefined; onChange: (v: string) => void; placeholder?: string; type?: string; label?: string;
}) {
  return <input aria-label={label} type={type} value={value ?? ""} placeholder={placeholder} onChange={(e) => onChange(e.target.value)} className={inputCls} />;
}

export function Area({ value, onChange, placeholder, rows = 4, label }: {
  value: string; onChange: (v: string) => void; placeholder?: string; rows?: number; label?: string;
}) {
  return (
    <textarea aria-label={label} value={value} rows={rows} placeholder={placeholder} onChange={(e) => onChange(e.target.value)}
      className="w-full min-w-0 resize-y rounded-[9px] border border-transparent bg-white/[0.05] px-3 py-2 text-[13px] leading-relaxed text-ink outline-none transition-colors placeholder:text-ink-3 hover:bg-white/[0.07] focus:border-champagne/50" />
  );
}

export function Pick({ value, onChange, options, label }: {
  value: string; onChange: (v: string) => void; options: Array<[string, string]>; label?: string;
}) {
  return (
    <select aria-label={label} value={value} onChange={(e) => onChange(e.target.value)} className={inputCls}>
      {options.map(([v, l]) => <option key={v} value={v}>{l}</option>)}
    </select>
  );
}

/** Yes / No / Not set. "Not set" means the agent never assumes an answer. */
export function YesNo({ value, onChange, label, labels = ["Yes", "No"] }: {
  value: boolean | null | undefined; onChange: (v: boolean | null) => void; label: string; labels?: [string, string];
}) {
  const opts: Array<[boolean | null, string]> = [[true, labels[0]], [false, labels[1]], [null, "Not set"]];
  return (
    <div role="radiogroup" aria-label={label} className="inline-flex h-9 items-center gap-0.5 rounded-[9px] bg-white/[0.05] p-[3px]">
      {opts.map(([v, l]) => (
        <button key={l} type="button" role="radio" aria-checked={value === v || (v === null && value == null)} onClick={() => onChange(v)}
          className={cx("h-full rounded-[7px] px-3 text-[12.5px] transition-colors",
            (value === v || (v === null && value == null)) ? "bg-white/[0.13] text-ink" : "text-ink-3 hover:text-ink")}>
          {l}
        </button>
      ))}
    </div>
  );
}

/** A comma-separated list. The text is kept as typed; the list is what gets saved. */
export function ListText({ value, onChange, placeholder, label }: {
  value: string[]; onChange: (v: string[]) => void; placeholder?: string; label?: string;
}) {
  const [text, setText] = useState(() => value.join(", "));
  return (
    <input aria-label={label} value={text} placeholder={placeholder} className={inputCls}
      onChange={(e) => { setText(e.target.value); onChange(e.target.value.split(",").map((x) => x.trim()).filter(Boolean)); }} />
  );
}

/** One item per line (resume bullets, coursework, writing samples). */
export function Lines({ value, onChange, placeholder, rows = 4, label }: {
  value: string[]; onChange: (v: string[]) => void; placeholder?: string; rows?: number; label?: string;
}) {
  const [text, setText] = useState(() => value.join("\n"));
  return (
    <textarea aria-label={label} value={text} rows={rows} placeholder={placeholder}
      onChange={(e) => { setText(e.target.value); onChange(e.target.value.split("\n").map((x) => x.trim()).filter(Boolean)); }}
      className="w-full min-w-0 resize-y rounded-[9px] border border-transparent bg-white/[0.05] px-3 py-2 text-[13px] leading-relaxed text-ink outline-none transition-colors placeholder:text-ink-3 hover:bg-white/[0.07] focus:border-champagne/50" />
  );
}

export function Grid({ children }: { children: ReactNode }) {
  return <div className="grid grid-cols-1 gap-x-4 gap-y-4 sm:grid-cols-2">{children}</div>;
}

export function Card({ children, onRemove, removeLabel = "Remove" }: { children: ReactNode; onRemove?: () => void; removeLabel?: string }) {
  return (
    <div className="relative rounded-[12px] border border-line bg-white/[0.015] p-4">
      {onRemove && (
        <button type="button" onClick={onRemove} aria-label={removeLabel} title={removeLabel}
          className="absolute right-3 top-3 rounded-[6px] p-1 text-ink-3 transition-colors hover:bg-white/[0.06] hover:text-bad-ink">
          <Icon.X size={13} />
        </button>
      )}
      {children}
    </div>
  );
}

export function AddButton({ onClick, children }: { onClick: () => void; children: ReactNode }) {
  return (
    <button type="button" onClick={onClick}
      className="inline-flex h-8 items-center gap-1.5 rounded-[8px] px-2.5 text-[12.5px] text-ink-2 transition-colors hover:bg-white/[0.06] hover:text-ink">
      <Icon.Plus size={13} /> {children}
    </button>
  );
}

export function Note({ children }: { children: ReactNode }) {
  return <p className="mb-4 max-w-2xl text-[12.5px] leading-relaxed text-ink-3">{children}</p>;
}
