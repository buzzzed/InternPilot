import { useQueryClient } from "@tanstack/react-query";
import { useVirtualizer } from "@tanstack/react-virtual";
import { useEffect, useMemo, useRef, useState, type CSSProperties } from "react";
import { Link } from "react-router-dom";
import { post } from "../api/client";
import { useApply, useApplyPreview, useCompanies, useDiscovery, useExplorer, useJob, type ApplyTarget, type ExplorerParams } from "../api/queries";
import { AutoSubmitSwitch } from "../components/AutoSubmit";
import type { ApplyResult, Discovery, JobRow, SearchScope } from "../api/types";
import * as Icon from "../components/icons";
import { CompanyLogo, useCompanyName } from "../components/CompanyLogo";
import { Dot, EmptyState, PageHeader, Popover, Score, Status, SuccessCheck } from "../components/kit";
import { ScoreBreakdown } from "../components/JobDrawer";
import { Button, cx, Drawer, ErrorState, Loading } from "../components/ui";
import { ago, date, datetime } from "../lib/format";
import { APPLYABLE, STATUS_GROUPS, statusView } from "../lib/status";

const LIMIT = 200;
const ROW = 64;

export function useDebounced<T>(value: T, ms = 220): T {
  const [v, setV] = useState(value);
  useEffect(() => {
    const t = setTimeout(() => setV(value), ms);
    return () => clearTimeout(t);
  }, [value, ms]);
  return v;
}

export function posted(iso: string | null | undefined, now = Date.now()): string {
  if (!iso) return "—";
  const t = Date.parse(iso);
  if (Number.isNaN(t)) return "—";
  const d = Math.floor((now - t) / 86_400_000);
  if (d <= 0) return "Today";
  if (d < 30) return `${d}d ago`;
  return date(iso);
}

function excludedNote(r: ApplyResult): string {
  const n = Object.values(r.excluded).reduce((a, b) => a + b, 0);
  if (!n) return "";
  const parts = Object.entries(r.excluded).map(([k, v]) => `${v} ${statusView(k).label.toLowerCase()}`);
  return ` · left out ${parts.join(", ")}`;
}

/** What a queue click did, in words: dry run or Auto Submit, what was left out, and whether anything will happen
 * yet (a paused or stopped agent holds the queue until it is resumed). */
export function queuedNote(r: ApplyResult): string {
  if (!r.count) return `Nothing to queue${excludedNote(r)}`;
  const waiting = !r.agent_alive ? " · start the agent to begin"
    : r.mode === "paused" || r.mode === "stopped" ? ` · the agent is ${r.mode}: resume it from the Agent menu to begin` : "";
  return `Queued ${r.count} application${r.count === 1 ? "" : "s"}${r.live ? " · Auto Submit on" : " · dry run"}${excludedNote(r)}${waiting}`;
}

type Missing = NonNullable<ApplyResult["profile_missing"]>;
const ESSENTIAL = new Set(["resume", "name", "email"]);

/** The first few missing profile items, as written (school names and "GPA" keep their capitals). */
export function missingList(m: Missing, n = 3): string {
  const shown = m.slice(0, n).map((i) => i.label);
  return m.length > n ? `${shown.join("; ")} and ${m.length - n} more` : shown.join("; ");
}

/** Explore is the first page a new account sees: until My Profile has what applications need, say so here, with
 * the way to fix it. Without a resume, name or email nothing can be applied to at all. */
export function ProfileNotice({ missing }: { missing: Missing | undefined }) {
  if (!missing?.length) return null;
  const blocking = missing.some((i) => ESSENTIAL.has(i.id));
  return (
    <div role="note" data-testid="profile-notice"
      className="mx-4 mb-3 flex shrink-0 flex-wrap items-center gap-x-3 gap-y-1.5 rounded-[14px] bg-warn/10 px-4 py-2.5 text-[12.5px] leading-relaxed shadow-[inset_0_0_0_1px_rgb(225_178_94/0.22)] md:mx-8">
      <Icon.Alert size={13} className="shrink-0 text-warn-ink" />
      <span className="min-w-0 flex-1 text-ink-2">
        <span className="text-warn-ink">{blocking ? "Finish My Profile before applying." : `My Profile is missing ${missing.length} thing${missing.length === 1 ? "" : "s"} applications ask for.`}</span>{" "}
        <span className={blocking ? "hidden sm:inline" : undefined}>{blocking
          ? "Without your resume, name and email no application can be filled, and matches stay rough until InternPilot knows your skills."
          : `Missing: ${missingList(missing)}. Fill ${missing.length === 1 ? "it" : "them"} in once so applications don't stop to ask.`}</span>
      </span>
      <Link to="/profile" className="shrink-0 font-medium text-ink underline-offset-2 hover:underline">{blocking ? "Set up My Profile" : "Open My Profile"}</Link>
    </div>
  );
}

const LOW = ["skipped", "rejected"];

/** Why the default list is empty, and what to do next: nothing found yet, still scoring, or everything found scored
 * below the match threshold (usually because the profile is still empty). */
export function EmptyList({ facets, profileMissing, onShowLow }: {
  facets: Record<string, number> | undefined; profileMissing: Missing | undefined; onShowLow: () => void;
}) {
  const low = LOW.reduce((n, k) => n + (facets?.[k] ?? 0), 0);
  const scoring = facets?.new ?? 0;
  const blocking = !!profileMissing?.some((i) => ESSENTIAL.has(i.id));
  const setUp = (label: string) => (
    <Link to="/profile" className="btn-primary inline-flex h-[34px] items-center rounded-[7px] px-4 text-[13.5px] font-medium">{label}</Link>
  );
  if (low > 0) {
    return (
      <EmptyState title="No strong matches yet">
        InternPilot found {low.toLocaleString()} internship{low === 1 ? "" : "s"}, but {low === 1 ? "it" : "every one"} scored below your match
        threshold or failed an eligibility rule.{blocking ? " Your profile is still mostly empty, so nothing can match well: upload your resume and the list is re-scored." : ""}
        <span className="mt-4 flex flex-wrap justify-center gap-2">
          {blocking && setUp("Set up My Profile")}
          <Button onClick={onShowLow}>Show {low === 1 ? "the low match" : `all ${low.toLocaleString()} low matches`}</Button>
        </span>
      </EmptyState>
    );
  }
  if (scoring > 0) {
    return (
      <EmptyState title="Scoring new internships">
        {scoring.toLocaleString()} posting{scoring === 1 ? " was" : "s were"} just found and {scoring === 1 ? "is" : "are"} being scored against your profile. They appear here in a minute.
      </EmptyState>
    );
  }
  return (
    <EmptyState title="No internships yet">
      InternPilot checks employers' job boards on its own schedule. Press Refresh internships to check every employer now.
      {blocking && <span className="mt-4 flex justify-center">{setUp("Set up My Profile meanwhile")}</span>}
    </EmptyState>
  );
}

export const ROLES: Array<[string, string]> = [
  ["", "All roles"], ["software", "Software"], ["hardware", "Hardware"], ["embedded", "Embedded & firmware"],
  ["ai_ml", "AI & ML"], ["robotics", "Robotics"], ["architecture", "Architecture & performance"],
  ["quant", "Quant & fintech"], ["systems", "Systems & test"], ["data", "Data"],
  ["electrical", "Electrical & power"], ["mechanical", "Mechanical"], ["aerospace", "Aerospace"], ["civil", "Civil & structural"],
  ["chemical", "Chemical & process"], ["biomedical", "Biomedical & medical devices"], ["industrial", "Industrial & supply chain"],
  ["manufacturing", "Manufacturing"], ["materials", "Materials"], ["environmental", "Environmental"], ["nuclear", "Nuclear"],
  ["business", "Business & analyst"],
];
const KINDS: Array<[string, string]> = [["", "Internships & co-ops"], ["internship", "Internships"], ["coop", "Co-ops"]];
export const LOCATIONS: Array<[string, string]> = [
  ["", "Any location"], ["remote", "Remote"], ["atlanta|georgia|, ga", "Atlanta / Georgia"],
  ["california|, ca|san francisco|bay area|san jose|santa clara|los angeles|san diego", "California"],
  ["new york|, ny|nyc", "New York"], ["texas|, tx|austin|dallas|houston", "Texas"],
  ["washington|seattle|redmond|, wa", "Washington"], ["massachusetts|boston|cambridge|, ma", "Massachusetts"],
  ["colorado|, co|denver|boulder", "Colorado"], ["north carolina|raleigh|durham|, nc", "North Carolina"],
];
export const industryLabel = (i: string) => i.replace(/_/g, " ").replace(/^./, (c) => c.toUpperCase());
const POSTED: Array<[number | null, string]> = [[null, "Any time"], [1, "24h"], [3, "3 days"], [7, "7 days"]];

export interface Filt {
  text: string; group: string; minScore: string; ats: string; role: string; location: string; season: string;
  postedDays: number | null; sortKey: string; kind: string; industry: string;
}

function Toolbar({ f, set, platforms, seasons, industries }: {
  f: Filt; set: (patch: Partial<Filt>) => void; platforms: string[]; seasons: string[]; industries: string[];
}) {
  const ref = useRef<HTMLInputElement>(null);
  useEffect(() => {
    const h = (e: KeyboardEvent) => {
      if ((e.key === "/" || (e.key === "k" && (e.metaKey || e.ctrlKey))) && document.activeElement?.tagName !== "INPUT") {
        e.preventDefault();
        ref.current?.focus();
      }
    };
    window.addEventListener("keydown", h);
    return () => window.removeEventListener("keydown", h);
  }, []);
  const sel = "h-8 shrink-0 rounded-[7px] border border-transparent bg-white/[0.05] pl-3.5 text-[13px] text-ink-2 shadow-[inset_0_0_0_1px_rgb(214_226_250/0.06)] outline-none transition-colors hover:bg-white/[0.08] hover:text-ink focus:border-champagne/50";
  return (
    <div className="flex min-w-0 flex-1 flex-col gap-2">
      <div className="flex min-w-0 items-center gap-2 overflow-x-auto pb-0.5">
        <label className="relative flex h-8 w-full max-w-80 shrink-0 items-center sm:w-80">
          <Icon.Search size={14} className="pointer-events-none absolute left-3.5 text-ink-3" />
          <input ref={ref} aria-label="Search" placeholder="Search company, role, location" value={f.text} onChange={(e) => set({ text: e.target.value })}
            className="h-full w-full rounded-[7px] border border-transparent bg-white/[0.05] pl-9 pr-7 text-[13px] text-ink shadow-[inset_0_0_0_1px_rgb(214_226_250/0.07)] outline-none transition-[background-color,border-color,box-shadow] duration-200 placeholder:text-ink-3 hover:bg-white/[0.08] focus:border-champagne/50 focus:bg-white/[0.08] focus:shadow-[0_0_0_4px_rgb(255_195_138/0.08)]" />
          {f.text
            ? <button aria-label="Clear search" onClick={() => set({ text: "" })} className="absolute right-2 text-ink-3 hover:text-ink"><Icon.X size={12} /></button>
            : <kbd className="pointer-events-none absolute right-2.5 font-mono text-[10.5px] text-ink-3">/</kbd>}
        </label>
        <select aria-label="Sort" value={f.sortKey} onChange={(e) => set({ sortKey: e.target.value })} className={sel}>
          <option value="score">Best match</option>
          <option value="posted_at">Newest</option>
        </select>
        <div role="group" aria-label="Posted within" className="flex h-8 shrink-0 items-center rounded-[9px] bg-white/[0.05] p-0.5 shadow-[inset_0_0_0_1px_rgb(214_226_250/0.06)]">
          {POSTED.map(([d, label]) => (
            <button key={label} onClick={() => set({ postedDays: d })} aria-pressed={f.postedDays === d}
              className={cx("h-7 rounded-[7px] px-3 text-[12.5px] transition-[background-color,color] duration-200", f.postedDays === d ? "bg-white/[0.12] text-ink shadow-[inset_0_1px_0_rgb(236_242_255/0.1)]" : "text-ink-3 hover:text-ink")}>
              {label}
            </button>
          ))}
        </div>
      </div>
      <div className="flex min-w-0 items-center gap-2 overflow-x-auto pb-0.5">
        <select aria-label="Status" value={f.group} onChange={(e) => set({ group: e.target.value })} className={sel}>
          {STATUS_GROUPS.map((g) => <option key={g.value} value={g.value}>{g.label}</option>)}
        </select>
        <select aria-label="Role" value={f.role} onChange={(e) => set({ role: e.target.value })} className={sel}>
          {ROLES.map(([v, l]) => <option key={v} value={v}>{l}</option>)}
        </select>
        <select aria-label="Type" value={f.kind} onChange={(e) => set({ kind: e.target.value })} className={sel}>
          {KINDS.map(([v, l]) => <option key={v} value={v}>{l}</option>)}
        </select>
        {industries.length > 0 && (
          <select aria-label="Industry" value={f.industry} onChange={(e) => set({ industry: e.target.value })} className={sel}>
            <option value="">All industries</option>
            {industries.map((i) => <option key={i} value={i}>{industryLabel(i)}</option>)}
          </select>
        )}
        <select aria-label="Location" value={f.location} onChange={(e) => set({ location: e.target.value })} className={sel}>
          {LOCATIONS.map(([v, l]) => <option key={v} value={v}>{l}</option>)}
        </select>
        <select aria-label="Season" value={f.season} onChange={(e) => set({ season: e.target.value })} className={sel}>
          <option value="">Any season</option>
          {seasons.map((s) => <option key={s} value={s}>{s}</option>)}
        </select>
        <select aria-label="Minimum match" value={f.minScore} onChange={(e) => set({ minScore: e.target.value })} className={sel}>
          <option value="">Any match</option>
          <option value="60">60+ match</option>
          <option value="70">70+ match</option>
          <option value="80">80+ match</option>
        </select>
        {platforms.length > 1 && (
          <select aria-label="Platform" value={f.ats} onChange={(e) => set({ ats: e.target.value })} className={sel}>
            <option value="">All platforms</option>
            {platforms.map((p) => <option key={p} value={p}>{p[0]!.toUpperCase() + p.slice(1)}</option>)}
          </select>
        )}
      </div>
    </div>
  );
}

const COLS = "28px minmax(260px,3fr) minmax(140px,1.2fr) 112px 84px 180px 84px";
// Phones and tablets: select, company and role, match. Location, posted, status and the row's Apply appear from lg (1024) up: their columns need about 950 px.
const GRID = "[grid-template-columns:28px_minmax(0,1fr)_72px] lg:[grid-template-columns:var(--cols)]";
const WIDE = "hidden lg:block";

function Header({ sort, onSort, allChecked, someChecked, onAll }: {
  sort: { key: string; desc: boolean }; onSort: (k: string) => void; allChecked: boolean; someChecked: boolean; onAll: () => void;
}) {
  const b = (key: string, label: string) => (
    <button onClick={() => onSort(key)}
      className={cx("label inline-flex items-center gap-1 transition-colors hover:text-ink", sort.key === key && "!text-ink-2")}>
      {label}{sort.key === key && <Icon.Sort desc={sort.desc} />}
    </button>
  );
  const h = (key: string, label: string, className?: string) => (
    <div role="columnheader" aria-sort={sort.key === key ? (sort.desc ? "descending" : "ascending") : undefined}
      className={cx("min-w-0", className)}>{b(key, label)}</div>
  );
  return (
    <div role="row" className={cx("sticky top-0 z-10 grid h-9 items-center border-b border-line px-4 md:px-8", GRID)} style={{ "--cols": COLS } as CSSProperties}>
      <div role="columnheader" className="flex items-center">
        <input type="checkbox" aria-label="Select all on this page" checked={allChecked}
          ref={(el) => { if (el) el.indeterminate = someChecked && !allChecked; }} onChange={onAll} />
      </div>
      <div role="columnheader" className="flex min-w-0 items-center gap-3 md:pl-[52px]">{b("company", "Company")}<span className="label">/</span>{b("title", "Role")}</div>
      {h("location", "Location", WIDE)}
      {h("score", "Match")}
      {h("posted_at", "Posted", WIDE)}
      {h("status", "Status", WIDE)}
      <div role="columnheader" className={WIDE} />
    </div>
  );
}

function Row({ r, checked, onCheck, onOpen, onApply, pending }: {
  r: JobRow; checked: boolean; onCheck: () => void; onOpen: () => void; onApply: () => void; pending: boolean;
}) {
  const canApply = APPLYABLE.has(r.status);
  const name = useCompanyName(r.company);
  return (
    <div role="row" onClick={onOpen}
      className={cx("group relative grid h-full cursor-default items-center border-b border-line px-4 text-[14px] transition-[background-color,box-shadow] duration-200 md:px-8", GRID,
        checked ? "bg-[linear-gradient(90deg,rgb(255_195_138/0.1),rgb(255_195_138/0.03)_60%,transparent)] shadow-[inset_2px_0_0_var(--color-accent)]"
          : "hover:bg-[linear-gradient(90deg,rgb(214_226_250/0.05),rgb(214_226_250/0.02)_70%,transparent)]")}
      style={{ "--cols": COLS } as CSSProperties}>
      <div role="cell" className="flex items-center" onClick={(e) => e.stopPropagation()}>
        <input type="checkbox" aria-label={`Select ${name} ${r.title}`} checked={checked} onChange={onCheck} />
      </div>
      <div role="cell" className="flex min-w-0 items-center gap-3 pr-2 md:pr-4">
        <CompanyLogo company={r.company} size={40} className="transition-transform duration-300 ease-[cubic-bezier(0.22,1,0.36,1)] group-hover:scale-[1.04]" />
        <div className="min-w-0">
          <div className="truncate font-medium tracking-[-0.01em] text-ink" title={r.title}>{r.title}</div>
          <div className="mt-0.5 flex min-w-0 items-center gap-1.5 text-[13px] text-ink-2">
            <span className="truncate">{name}</span>
            {r.priority && <span className="shrink-0 rounded-[7px] bg-champagne/10 px-2 text-[10.5px] font-medium leading-[17px] text-accent-ink shadow-[inset_0_0_0_1px_rgb(255_195_138/0.22)]">Top match</span>}
            {r.status !== "queued_review" && <Status s={r.status} className="shrink-0 !text-[12px] md:hidden" />}
          </div>
        </div>
      </div>
      <div role="cell" className={cx("min-w-0 truncate pr-3 text-ink-2", WIDE)}>{r.location || (r.remote ? "Remote" : "—")}</div>
      <div role="cell"><Score v={r.score} /></div>
      <div role="cell" className={cx("num text-ink-3", WIDE)}
        title={r.posted_at ? `Posted ${date(r.posted_at)} · found ${date(r.discovered_at)}` : `Posting date not given · found ${date(r.discovered_at)}`}>
        {posted(r.posted_at)}
      </div>
      <div role="cell" className={cx("min-w-0 truncate", WIDE)}><Status s={r.status} /></div>
      <div role="cell" className="hidden justify-end lg:flex" onClick={(e) => e.stopPropagation()}>
        {canApply && (
          <button onClick={onApply} disabled={pending}
            className="btn-copper h-7 translate-x-1 rounded-[7px] px-3.5 text-[12px] font-medium opacity-0 transition-[opacity,transform] duration-200 focus:translate-x-0 focus:opacity-100 group-hover:translate-x-0 group-hover:opacity-100 disabled:opacity-40">
            Apply
          </button>
        )}
      </div>
    </div>
  );
}

function SheetCompany({ company }: { company: string }) {
  return <div className="mt-0.5 text-[13px] text-ink-2">{useCompanyName(company)}</div>;
}

function sourceLabel(source: string): string {
  if (source.startsWith("community:")) return "Community list (MIT), employer link";
  const [ats] = source.split(":");
  return ats ? `${ats[0]!.toUpperCase()}${ats.slice(1)} (employer's job board)` : source;
}

function Fact({ k, v }: { k: string; v: string | null | undefined }) {
  return (
    <div className="min-w-0">
      <div className="text-[11.5px] text-ink-3">{k}</div>
      <div className={cx("truncate text-[13px]", v ? "text-ink" : "text-ink-3")} title={v ?? ""}>{v || "Not stated"}</div>
    </div>
  );
}

const ATTENTION = new Set(["needs_input", "needs_human", "needs_login", "submit_uncertain"]);

/** The first line of an error, short enough to read (tracebacks and installer banners stay in Diagnostics). */
export function shortError(e: string | null | undefined): string {
  if (!e) return "";
  const line = e.split(/\n|╔/)[0]!.replace(/^(transient|permanent):\s*/i, "").trim();
  return line.length > 160 ? `${line.slice(0, 157)}…` : line;
}

/** Under the status in the posting sheet: what happens next and where to act, so a status is never a dead end. */
export function NextStep({ status, error, retryAt }: { status: string; error?: string | null; retryAt?: string | null }) {
  const link = "font-medium text-ink underline-offset-2 hover:underline";
  let body: React.ReactNode = null;
  if (ATTENTION.has(status)) {
    body = <>This application is waiting for you. <Link to="/attention" className={link}>Resolve it in Needs Attention</Link></>;
  } else if (status === "dry_run_ok") {
    body = <>Every field was filled on the employer's form; Submit was not pressed (dry run). <Link to="/applications" className={link}>See what was entered</Link></>;
  } else if (status === "submitted") {
    body = <>Submitted. <Link to="/applications" className={link}>See the confirmation</Link></>;
  } else if (status === "retry_scheduled") {
    body = <>The last attempt didn't finish{error ? ` (${shortError(error)})` : ""}. The agent tries again{retryAt ? ` ${datetime(retryAt)}` : " shortly"}; nothing was submitted.</>;
  } else if (status === "failed") {
    body = <>The application couldn't be completed{error ? `: ${shortError(error)}` : ""}. Nothing was submitted. <Link to="/attention" className={link}>Retry or skip it in Needs Attention</Link></>;
  } else if (status === "queued_auto" || status === "applying") {
    body = <>In the queue. The agent fills it while running; the Agent menu at the top shows whether it is.</>;
  }
  if (!body) return null;
  return <p data-testid="next-step" className="mt-2 text-[12.5px] leading-relaxed text-ink-2">{body}</p>;
}

function JobSheet({ id, onClose, onApply, applying, onCompany }: {
  id: string | null; onClose: () => void; onApply: (id: string) => void; applying: boolean; onCompany: (c: string) => void;
}) {
  const q = useJob(id);
  const j = q.data?.job;
  return (
    <Drawer open={id !== null} onClose={onClose} width={580} title={j ? <SheetCompany company={j.company} /> : "Loading…"}>
      {q.isLoading && <Loading rows={8} />}
      {q.error && <ErrorState error={q.error} />}
      {q.data && j && (
        <div className="space-y-5">
          <div>
            <div className="flex items-start gap-3.5">
              <CompanyLogo company={j.company} size={48} />
              <div className="min-w-0">
                <h2 className="font-display text-[26px] leading-[1.1]">{j.title}</h2>
                <SheetCompany company={j.company} />
              </div>
            </div>
            <div className="mt-4 grid grid-cols-2 gap-x-4 gap-y-3 rounded-[14px] bg-white/[0.035] p-3.5 shadow-[inset_0_0_0_1px_rgb(214_226_250/0.05)] sm:grid-cols-3">
              <Fact k="Location" v={j.location} />
              <Fact k="Workplace" v={j.workplace ? j.workplace[0]!.toUpperCase() + j.workplace.slice(1) : null} />
              <Fact k="Season" v={j.season} />
              <Fact k="Pay" v={j.compensation} />
              <Fact k="Posted by employer" v={j.posted_at ? date(j.posted_at) : null} />
              <Fact k="Found by InternPilot" v={j.discovered_at ? date(j.discovered_at) : null} />
              <Fact k="Last confirmed open" v={j.closed_at ? `Closed ${date(j.closed_at)}` : j.last_seen_at ? ago(j.last_seen_at) : null} />
              <Fact k="Apply on" v={j.ats && j.ats !== "unknown" ? j.ats[0]!.toUpperCase() + j.ats.slice(1) : null} />
              <Fact k="Source" v={sourceLabel(j.source)} />
            </div>
            <div className="mt-3 flex flex-wrap items-center gap-2">
              <Status s={j.status} />
              <button onClick={() => onCompany(j.company)} className="text-[12.5px] text-ink-3 underline-offset-2 hover:text-ink hover:underline">
                More from this company
              </button>
            </div>
            <NextStep status={j.status} error={q.data.applications[0]?.error} retryAt={j.next_attempt_at} />
            <div className="mt-3 flex gap-2">
              {APPLYABLE.has(j.status) && <Button variant="primary" disabled={applying} onClick={() => onApply(j.id)}>Apply</Button>}
              <a href={j.apply_url || j.url} target="_blank" rel="noreferrer"
                className="inline-flex h-[34px] items-center gap-1 rounded-[7px] bg-white/[0.08] px-4 text-[13.5px] font-medium text-ink transition-colors hover:bg-white/[0.13]">
                Open posting <Icon.ArrowUpRight size={12} />
              </a>
            </div>
          </div>
          <section>
            <h3 className="label mb-2.5">Why it matches</h3>
            <ScoreBreakdown e={q.data.explain} score={j.score} />
          </section>
          <section>
            <h3 className="label mb-2.5">Description</h3>
            <p className="whitespace-pre-wrap text-[13px] leading-relaxed text-ink-2">
              {j.description || "This source doesn't provide a description. Open the posting to read it; the agent reads the page itself when applying."}
            </p>
          </section>
        </div>
      )}
    </Drawer>
  );
}

/** Discovery's state in one line: when it last finished, or how far the current pass is. */
function DiscoveryLine({ d }: { d: Discovery | undefined }) {
  if (!d) return null;
  const p = d.progress;
  if (p?.running) {
    const what = p.phase === "employer boards" && p.total ? `Checking employers ${p.done.toLocaleString()}/${p.total.toLocaleString()}`
      : p.phase === "community list" ? "Reading the community list" : "Looking for internships";
    return <span className="inline-flex items-center gap-1.5"><Dot tone="good" />{what}{p.new ? ` · ${p.new} new` : ""}</span>;
  }
  if (d.pending) return <span className="inline-flex items-center gap-1.5"><Dot tone="muted" />Refresh starting…</span>;
  const last = d.last_success;
  const stale = !last || Date.now() / 1000 - last > d.interval_minutes * 60 * 3;
  const failed = d.last_run && !d.last_run.ok;
  if (stale || failed) {
    return (
      <a href="/settings/sources" className="inline-flex items-center gap-1.5 text-warn-ink hover:underline">
        <Dot tone="warn" />{last ? `Last updated ${ago(last)}` : "Not updated yet"}{failed ? " · some sources failed" : ""} · details
      </a>
    );
  }
  return (
    <span className="inline-flex items-center gap-1.5" title={`${d.directory.employers.toLocaleString()} employers checked directly, every ${d.interval_minutes} min or less`}>
      <Dot tone="good" />Updated {ago(last)}{d.directory.employers ? ` · ${d.directory.employers.toLocaleString()} employers` : ""}
    </span>
  );
}

/** Refresh internships: every employer board is read now and new postings are scored. Never applies. */
export function RefreshButton({ onDone, d }: { onDone: (msg: string, ok?: boolean) => void; d: Discovery | undefined }) {
  const qc = useQueryClient();
  const [startedAt, setStartedAt] = useState<number | null>(null);
  const [busy, setBusy] = useState(false);
  const running = !!d?.progress?.running || !!d?.pending;

  useEffect(() => {
    if (startedAt === null || !d) return;
    if (!running && (d.last_run?.finished ?? 0) > startedAt) {
      setStartedAt(null);
      void qc.invalidateQueries({ queryKey: ["explorer"] });
      void qc.invalidateQueries({ queryKey: ["apply-preview"] });
      void qc.invalidateQueries({ queryKey: ["logos"] }); // employers found by this pass get their logos looked up
      const r = d.last_run;
      onDone(r ? `Internships refreshed: ${r.new} new, ${r.changed} updated, ${r.expired} closed` : "Internships refreshed");
    }
  }, [d, startedAt, running, qc, onDone]);

  const start = async () => {
    setBusy(true);
    try {
      await post("/api/discovery/run", {});
      setStartedAt(Date.now() / 1000);
      void qc.invalidateQueries({ queryKey: ["discovery"] });
    } catch (e) { onDone(e instanceof Error ? e.message : String(e), false); } finally { setBusy(false); }
  };

  return (
    <Button disabled={busy || running} onClick={start} title="Check every employer for new internships now and score them. Nothing is applied to.">
      <Icon.Retry size={13} className={cx((busy || running) && "animate-spin")} />
      {running ? "Refreshing…" : "Refresh internships"}
    </Button>
  );
}

const VISIT_KEY = "internpilot.lastVisit";
// What a search looks through: everything still open, whatever its match (closed and duplicate postings excluded).
const SEARCH_STATUSES = ["new", "queued_review", "queued_auto", "applying", "retry_scheduled", "dry_run_ok", "submitted", "needs_input",
  "needs_human", "needs_login", "submit_uncertain", "failed", "skipped", "rejected"];

export default function Explore() {
  const [f, setF] = useState<Filt>({ text: "", group: "eligible", minScore: "", ats: "", role: "", location: "", season: "",
                                      postedDays: null, sortKey: "score", kind: "", industry: "" });
  const set = (patch: Partial<Filt>) => setF((x) => ({ ...x, ...patch }));
  const q = useDebounced(f.text);
  const [sort, setSort] = useState({ key: "score", desc: true });
  // /?company=X opens Explore on one employer (the Companies page links here).
  const [company, setCompany] = useState(() => new URLSearchParams(window.location.search).get("company") ?? "");
  const [onlyNew, setOnlyNew] = useState(false);
  const [offset, setOffset] = useState(0);
  const [selected, setSelected] = useState<Set<string>>(new Set());
  const [open, setOpen] = useState<string | null>(null);
  const [notice, setNoticeState] = useState<{ text: string; ok: boolean } | null>(null);
  // Errors and "nothing happened" read as warnings, never with the success tick.
  const setNotice = (text: string | null, ok = true) => setNoticeState(text === null ? null : { text, ok });
  const apply = useApply();
  // "New since your last visit": the previous visit's time, kept for this whole visit; the next visit starts from now.
  const [lastVisit] = useState<string | null>(() => {
    const prev = localStorage.getItem(VISIT_KEY);
    localStorage.setItem(VISIT_KEY, new Date().toISOString());
    return prev;
  });
  const disc = useDiscovery(lastVisit);
  useEffect(() => { setSort({ key: f.sortKey, desc: true }); }, [f.sortKey]);

  // Looking for a company or a word: low-match postings are found too (only closed and duplicate ones are left out),
  // so "is X hiring?" never comes back empty because of your own match score.
  const searching = !!(q || company) && f.group === "eligible";
  const statuses = searching ? SEARCH_STATUSES : STATUS_GROUPS.find((g) => g.value === f.group)!.statuses;
  const companiesFacets = useCompanies({ limit: 1 });
  const industries = useMemo(() => Object.entries(companiesFacets.data?.facets?.industry ?? {}).sort((a, b) => b[1] - a[1]).map(([i]) => i),
    [companiesFacets.data]);
  const foundAfter = onlyNew ? lastVisit : null;
  const params: ExplorerParams = {
    q, status: statuses, ats: f.ats ? [f.ats] : [], minScore: f.minScore ? Number(f.minScore) : null, company: company || undefined,
    role: f.role || undefined, location: f.location || undefined, season: f.season || undefined, postedDays: f.postedDays,
    foundAfter, kind: f.kind || undefined, industry: f.industry || undefined, sort: sort.key, desc: sort.desc, offset, limit: LIMIT,
  };
  useEffect(() => { setOffset(0); }, [q, f.group, f.ats, f.minScore, f.role, f.location, f.season, f.postedDays, f.kind, f.industry, company, onlyNew, sort.key, sort.desc]);
  const res = useExplorer(params);
  const rows = useMemo(() => res.data?.items ?? [], [res.data]);
  const total = res.data?.total ?? 0;
  const platforms = useMemo(() => Object.keys(res.data?.facets?.ats ?? {}).filter((p) => p !== "unknown").sort(), [res.data?.facets?.ats]);
  const seasons = useMemo(() => Object.entries(res.data?.facets?.season ?? {}).sort((a, b) => b[1] - a[1]).map(([s]) => s).slice(0, 12),
    [res.data?.facets?.season]);
  const filtered = !!(q || f.minScore || f.ats || f.role || f.location || f.season || f.postedDays || f.kind || f.industry || company || onlyNew);

  const allTarget: ApplyTarget = {
    q: q || undefined, status: statuses.length ? statuses : undefined, ats: f.ats ? [f.ats] : undefined,
    min_score: f.minScore ? Number(f.minScore) : null, company: company || undefined, role: f.role || undefined,
    location: f.location || undefined, season: f.season || undefined, posted_days: f.postedDays, found_after: foundAfter,
    kind: f.kind || undefined, industry: f.industry || undefined,
  };
  const preview = useApplyPreview(allTarget);
  const allCount = preview.data?.count ?? 0;

  useEffect(() => {
    if (!notice) return;
    const t = setTimeout(() => setNotice(null), 6000);
    return () => clearTimeout(t);
  }, [notice]);

  const run = (t: ApplyTarget, after?: () => void) =>
    apply.mutate(t, {
      onSuccess: (r) => {
        setNotice(queuedNote(r), r.count > 0);
        after?.();
      },
      onError: (e) => setNotice(e instanceof Error ? e.message : String(e), false),
    });

  const pageIds = rows.map((r) => r.id);
  const allChecked = pageIds.length > 0 && pageIds.every((id) => selected.has(id));
  const toggle = (id: string) => setSelected((s) => { const n = new Set(s); if (n.has(id)) n.delete(id); else n.add(id); return n; });

  const scroller = useRef<HTMLDivElement>(null);
  const v = useVirtualizer({ count: rows.length, getScrollElement: () => scroller.current, estimateSize: () => ROW, overscan: 10 });
  const end = Math.min(offset + LIMIT, total);

  return (
    <div className="flex h-full flex-col">
      <PageHeader title="Explore" sub={
        <span className="flex flex-wrap items-center gap-x-3 gap-y-1">
          <span>{res.data ? `${total.toLocaleString()} internship${total === 1 ? "" : "s"}${filtered ? " match these filters" : " matched to your profile"}` : "Internships matched to your profile"}</span>
          <span className="text-[13px] text-ink-3"><DiscoveryLine d={disc.data} /></span>
        </span>}>
          <AutoSubmitSwitch />
          <AddByLink onDone={setNotice} />
          <RefreshButton onDone={setNotice} d={disc.data} />
          {selected.size > 0 && (
            <>
              <button className="px-1 text-[12.5px] text-ink-3 transition-colors hover:text-ink" onClick={() => setSelected(new Set())}>Clear</button>
              <button disabled={apply.isPending} onClick={() => run({ ids: [...selected] }, () => setSelected(new Set()))}
                className="btn-copper inline-flex h-[34px] animate-pop items-center gap-1.5 rounded-[7px] px-4 text-[13.5px] font-medium disabled:opacity-40">
                Apply selected <span key={selected.size} className="num animate-pop rounded-[7px] bg-white/[0.12] px-1.5 text-[11.5px] leading-[18px]">{selected.size}</span>
              </button>
            </>
          )}
          <Popover label="Apply all" trigger={() => (
            <span className={cx("btn-primary inline-flex h-[34px] items-center gap-1.5 rounded-[7px] px-4 text-[13.5px] font-medium",
              (!allCount || apply.isPending) && "pointer-events-none opacity-40")} data-testid="apply-all">
              Apply all <span className="num opacity-60">{preview.isLoading ? "…" : allCount}</span>
            </span>
          )}>
            {(close) => (
              <div className="w-80 p-3">
                <div role="heading" aria-level={2} className="font-display text-[22px] leading-tight">{preview.data?.live ? "Apply to and submit" : "Queue"} <span className="num text-gradient">{allCount}</span> internship{allCount === 1 ? "" : "s"}?</div>
                <p className="mt-1.5 text-[12.5px] leading-relaxed text-ink-2">
                  Every eligible internship you haven't applied to that matches the current filters.
                  {preview.data?.live
                    ? " Auto Submit is on: each one is checked, submitted and verified where automation is allowed; anything it can't finish goes to Needs Attention."
                    : " Dry run is on, so forms are filled and saved but nothing is submitted."}
                </p>
                {(preview.data?.profile_missing?.length ?? 0) > 0 && (
                  <div className="mt-2 rounded-[12px] bg-warn/10 px-3 py-2 text-[12px] leading-relaxed">
                    <span className="text-warn-ink">Your profile is missing: {missingList(preview.data!.profile_missing!)}.</span>{" "}
                    <Link to="/profile" onClick={close} className="text-ink underline-offset-2 hover:underline">Fill it in once</Link>
                    <span className="text-ink-3"> so applications don't stop to ask.</span>
                  </div>
                )}
                <div className="mt-3 flex justify-end gap-1.5">
                  <Button variant="ghost" onClick={close}>Cancel</Button>
                  <Button variant="primary" disabled={apply.isPending || !allCount} onClick={() => run(allTarget, close)}>{preview.data?.live ? "Submit" : "Queue"} {allCount}</Button>
                </div>
              </div>
            )}
          </Popover>
      </PageHeader>
      <div className="flex shrink-0 flex-col gap-2 px-4 pb-4 md:px-8">
        <Toolbar f={f} set={set} platforms={platforms} seasons={seasons} industries={industries} />
        {(company || (lastVisit && (disc.data?.new_since ?? 0) > 0) || onlyNew) && (
          <div className="flex flex-wrap items-center gap-2">
            {lastVisit && ((disc.data?.new_since ?? 0) > 0 || onlyNew) && (
              <button onClick={() => setOnlyNew((v) => !v)} aria-pressed={onlyNew}
                className={cx("inline-flex h-7 items-center gap-1.5 rounded-[7px] px-3 text-[12.5px] transition-colors",
                  onlyNew ? "bg-ink text-canvas" : "bg-good/10 text-ink shadow-[inset_0_0_0_1px_rgb(77_185_141/0.25)] hover:bg-good/15")}>
                <Dot tone="good" />{(disc.data?.new_since ?? 0).toLocaleString()} new since your last visit
                {onlyNew && <Icon.X size={11} />}
              </button>
            )}
            {company && (
              <button onClick={() => setCompany("")} className="inline-flex h-7 items-center gap-1.5 rounded-[7px] bg-white/[0.08] px-3 text-[12.5px] text-ink hover:bg-white/[0.12]">
                {company} <Icon.X size={11} />
              </button>
            )}
          </div>
        )}
      </div>

      {q && res.data?.search && <SearchScopeLine s={res.data.search} shown={total}
        onShowAll={() => { set({ group: "all", minScore: "", ats: "", role: "", location: "", season: "", postedDays: null, kind: "", industry: "" }); setCompany(""); setOnlyNew(false); }} />}
      {!filtered && <ProfileNotice missing={preview.data?.profile_missing} />}
      {notice && (
        <div role="status" className="glass mx-4 mb-3 flex min-h-10 shrink-0 animate-rise items-center gap-2.5 rounded-[7px] py-1.5 pl-2 pr-4 text-[13px] text-ink md:mx-8">
          {notice.ok ? <SuccessCheck key={notice.text} /> : <Icon.Alert size={14} className="ml-1 shrink-0 text-warn-ink" />} {notice.text}
          <button aria-label="Dismiss" className="ml-auto text-ink-3 hover:text-ink" onClick={() => setNotice(null)}><Icon.X size={12} /></button>
        </div>
      )}
      {res.error && <div className="px-4 pb-4 md:px-8"><ErrorState error={res.error} /></div>}

      <div role="table" aria-label="Internships" aria-rowcount={rows.length} className="flex min-h-0 flex-1 flex-col">
        <Header sort={sort} allChecked={allChecked} someChecked={pageIds.some((id) => selected.has(id))}
          onAll={() => setSelected((s) => { const n = new Set(s); if (allChecked) pageIds.forEach((id) => n.delete(id)); else pageIds.forEach((id) => n.add(id)); return n; })}
          onSort={(k) => setSort((s) => ({ key: k, desc: s.key === k ? !s.desc : k === "score" || k === "posted_at" }))} />
        {res.isLoading ? <div className="px-8 py-4"><Loading rows={10} /></div> : rows.length === 0 ? (
          <div className="min-h-0 flex-1 overflow-y-auto">{filtered || f.group !== "eligible" ? (
            <EmptyState title={filtered ? "No internships match these filters" : "Nothing in this view"}>
              {f.postedDays ? "Try a longer posting window or clear a filter."
                : filtered ? "Try a broader search or clear a filter." : "Pick another status, or All eligible, in the first filter."}
            </EmptyState>
          ) : <EmptyList facets={res.data?.facets?.status} profileMissing={preview.data?.profile_missing} onShowLow={() => set({ group: "low" })} />}</div>
        ) : (
          <div ref={scroller} className={cx("min-h-0 flex-1 overflow-y-auto transition-opacity", res.isFetching && !res.isLoading && "opacity-70")}>
            <div style={{ height: v.getTotalSize(), position: "relative" }}>
              {v.getVirtualItems().map((vi) => {
                const r = rows[vi.index]!;
                return (
                  <div key={r.id} style={{ position: "absolute", top: 0, left: 0, width: "100%", height: ROW, transform: `translateY(${vi.start}px)` }}>
                    <Row r={r} checked={selected.has(r.id)} onCheck={() => toggle(r.id)} onOpen={() => setOpen(r.id)}
                      onApply={() => run({ ids: [r.id] })} pending={apply.isPending} />
                  </div>
                );
              })}
            </div>
          </div>
        )}
      </div>

      <div className="flex h-10 shrink-0 items-center justify-between border-t border-line bg-canvas/40 px-4 text-[12px] text-ink-3 backdrop-blur-md md:px-8">
        <span className="num">{total ? `${(offset + 1).toLocaleString()}–${end.toLocaleString()} of ${total.toLocaleString()} internships` : "0 internships"}{selected.size ? ` · ${selected.size} selected` : ""}</span>
        {total > LIMIT && (
          <span className="flex gap-1">
            <button className="rounded-[6px] px-2 py-1 transition-colors hover:bg-white/[0.06] hover:text-ink disabled:opacity-30" disabled={offset === 0} onClick={() => setOffset(Math.max(0, offset - LIMIT))}>Previous</button>
            <button className="rounded-[6px] px-2 py-1 transition-colors hover:bg-white/[0.06] hover:text-ink disabled:opacity-30" disabled={end >= total} onClick={() => setOffset(offset + LIMIT)}>Next</button>
          </span>
        )}
      </div>
      <JobSheet id={open} onClose={() => setOpen(null)} onApply={(id) => run({ ids: [id] })} applying={apply.isPending}
        onCompany={(c) => { setCompany(c); setOpen(null); }} />
    </div>
  );
}

const HIDDEN_LABEL: Record<string, string> = {
  new: "still being scored", skipped: "low match", rejected: "ineligible", duplicate: "duplicates of listed postings",
  expired: "closed by the employer",
};

/** Under a search: what it matched that the filters hide, and whether the employer is read at all. This tells
 * "hidden by your filters" apart from "closed", "read but nothing matching" and "not discovered". */
export function SearchScopeLine({ s, shown, onShowAll }: { s: SearchScope; shown: number; onShowAll: () => void }) {
  const hidden = Object.entries(s.by_status).filter(([, n]) => n > 0)
    .map(([st, n]) => [st, n] as const).filter(([st]) => HIDDEN_LABEL[st]);
  const parts: string[] = [];
  if (s.hidden > 0) {
    const named = hidden.map(([st, n]) => `${n.toLocaleString()} ${HIDDEN_LABEL[st]}`);
    parts.push(`${s.hidden.toLocaleString()} more match${s.hidden === 1 ? "es" : ""} “${s.terms.join(" ")}” but ${s.hidden === 1 ? "is" : "are"} hidden by your filters${named.length ? ` (${named.join(", ")})` : ""}.`);
  }
  const emp = s.employers.slice(0, 2).map((e) => {
    if (!e.enabled) return `${e.name}: switched off in Sources${e.last_error ? ` (${e.last_error})` : ""}`;
    if (!e.last_success_at) return `${e.name}: not read yet${e.last_error ? ` · last try failed (${e.last_error})` : ""}`;
    const failing = (e.failures ?? 0) > 0 ? ` · last try failed (${e.last_error ?? "error"}), retrying` : "";
    return `${e.name}: read from its own careers site ${ago(e.last_success_at)}, ${e.internships ?? 0} internship${e.internships === 1 ? "" : "s"} listed${failing}`;
  });
  // Accounts reading the shared catalog have no boards of their own: the directory says how the employer is monitored.
  if (!emp.length) {
    for (const c of (s.companies ?? []).slice(0, 2)) {
      const when = c.last_verified_at ? `checked ${ago(c.last_verified_at)}` : "";
      emp.push({
        monitored: `${c.name}: monitored on its own careers site${when ? `, ${when}` : ""} · ${c.open} open`,
        verified_none: `${c.name}: ${when || "checked"}, no internships listed right now`,
        unavailable: `${c.name}: the last reads failed and are being retried; postings found earlier are kept`,
        pending: `${c.name}: being added, its first full read is queued`,
        unsupported: `${c.name}: not monitored automatically${c.limitations ? ` (${c.limitations})` : ""}. Check its careers site directly.`,
        supplemental: `${c.name}: known only from public internship lists, not verified with the employer`,
      }[c.status] ?? c.name);
    }
  }
  if (s.matched === 0) {
    const known = s.employers.length || (s.companies ?? []).length;
    parts.push(known ? "Nothing matching is listed right now." : `No employer matching “${s.terms.join(" ")}” has been discovered. Add it with Add company in Settings › Sources, or paste a posting link with Add.`);
  }
  if (!parts.length && !emp.length) return null;
  if (shown > 0 && s.hidden === 0) return null; // everything found is already on screen
  return (
    <div role="note" data-testid="search-scope" className="mx-4 mb-3 flex shrink-0 flex-wrap items-center gap-x-3 gap-y-1 rounded-[14px] bg-white/[0.04] px-4 py-2.5 text-[12.5px] leading-relaxed text-ink-2 shadow-[inset_0_0_0_1px_rgba(255,255,255,0.06)] md:mx-8">
      <span>{parts.join(" ")}</span>
      {emp.map((t) => <span key={t} className="text-ink-3">{t}</span>)}
      {s.hidden > 0 && <button onClick={onShowAll} className="font-medium text-ink underline-offset-2 hover:underline">Show everything matching</button>}
    </div>
  );
}

/** Add one posting from its employer link (Greenhouse, Lever, Ashby): how something found on Runway, LinkedIn or a
 * career fair gets in. Only the public board is read, never the site the link was found on. */
function AddByLink({ onDone }: { onDone: (s: string) => void }) {
  const qc = useQueryClient();
  const [url, setUrl] = useState("");
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState<string | null>(null);
  return (
    <Popover label="Add by link" trigger={() => (
      <span className="inline-flex h-[34px] items-center gap-1.5 rounded-[7px] px-3.5 text-[13.5px] text-ink-2 transition-colors hover:bg-white/[0.08] hover:text-ink">
        <Icon.Plus size={13} /> Add
      </span>
    )}>
      {(close) => (
        <form className="w-80 p-3" onSubmit={async (e) => {
          e.preventDefault();
          setBusy(true); setErr(null);
          try {
            const r = await post<{ added: boolean; job: { company: string; title: string } }>("/api/import", { url });
            onDone(r.added ? `Added ${r.job.title} at ${r.job.company}` : `${r.job.company} is already in Explore`);
            setUrl(""); close();
            void qc.invalidateQueries();
          } catch (x) { setErr(x instanceof Error ? x.message : String(x)); } finally { setBusy(false); }
        }}>
          <div className="font-display text-[22px] leading-tight">Add an internship by link</div>
          <p className="mt-1 text-[12.5px] leading-relaxed text-ink-2">Paste the employer's application link (Greenhouse, Lever or Ashby). It's scored like any other posting.</p>
          <input value={url} onChange={(e) => setUrl(e.target.value)} placeholder="https://job-boards.greenhouse.io/…" aria-label="Posting link" autoFocus
            className="mt-3 h-9 w-full rounded-[12px] border border-transparent bg-white/[0.06] px-3 text-[13px] text-ink outline-none placeholder:text-ink-3 focus:border-champagne/50" />
          {err && <div className="mt-2 text-[12px] text-bad-ink">{err}</div>}
          <div className="mt-3 flex justify-end gap-1.5">
            <Button variant="ghost" onClick={close}>Cancel</Button>
            <Button variant="primary" type="submit" disabled={busy || url.trim().length < 8}>{busy ? "Adding…" : "Add"}</Button>
          </div>
        </form>
      )}
    </Popover>
  );
}
