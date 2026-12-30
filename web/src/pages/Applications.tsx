import { useEffect, useRef, useMemo, useState, type CSSProperties, type ReactNode } from "react";
import { Link, useSearchParams } from "react-router-dom";
import { useApplication, useApplications, useCancelApply, useDraftDisplay, useExplorer, useJobAction, useOverview } from "../api/queries";
import type { AppRow, ApplicationView, JobDetail, StopReason } from "../api/types";
import * as Icon from "../components/icons";
import { CompanyLogo, useCompanyName } from "../components/CompanyLogo";
import { ApplicationReceipt } from "../components/ApplicationReceipt";
import { EmptyState, Notice, PageHeader, Score, Status } from "../components/kit";
import { SplitFlap } from "../components/SplitFlap";
import "../components/departures-table.css";
import { EmailRow, KindBadge } from "../components/EmailCard";
import { Outcomes } from "../components/Outcomes";
import { Button, cx, Drawer, ErrorState, Loading } from "../components/ui";
import { ago, datetime, duration } from "../lib/format";
import { CANCELLABLE, cancelNote } from "../lib/status";

// Grouped by where each application stands now (the job's status), showing each job's latest attempt.
type Filter = "all" | "queued" | "applying" | "attention" | "paused" | "submitted" | "uncertain" | "failed" | "filled";
const FILTERS: Record<Filter, { label: string; jobs: string[] }> = {
  all: { label: "All", jobs: [] },
  queued: { label: "Queued", jobs: ["queued_auto", "retry_scheduled"] },
  applying: { label: "Applying", jobs: ["applying"] },
  attention: { label: "Needs Attention", jobs: ["needs_human", "needs_login"] },
  paused: { label: "Paused on a question", jobs: ["needs_input"] },
  submitted: { label: "Submitted", jobs: ["submitted"] },
  uncertain: { label: "Submission Uncertain", jobs: ["submit_uncertain"] },
  failed: { label: "Failed", jobs: ["failed", "expired"] },
  filled: { label: "Filled (dry run)", jobs: ["dry_run_ok"] },
};
const APP_STATUS: Record<string, string> = { running: "applying", uncertain: "submit_uncertain" };
const COLS = "minmax(0,3fr) 184px 90px 300px minmax(135px,1.1fr)";
// The narrow version stacks role, company and status, leaving room for long titles.
const GRID = "grid-cols-1 sm:[grid-template-columns:minmax(0,1fr)_270px] xl:[grid-template-columns:var(--cols)]";
const WIDE = "hidden xl:flex";

interface Line {
  key: string;
  jobId: string;
  appId: number | null;
  company: string;
  title: string;
  when: string | null;
  score: number | null;
  status: string;
  attempts: number;
  cancelling?: boolean;
  email?: AppRow["email"];
}

function toLines(rows: AppRow[]): Line[] {
  const seen = new Map<string, Line>();
  for (const r of rows) {  // newest first: keep each job's latest attempt, count the rest
    const prev = seen.get(r.job_id);
    if (prev) { prev.attempts += 1; continue; }
    // Where the job stands now (a resumed job's newest attempt is still running), else the attempt's own result.
    seen.set(r.job_id, { key: `a${r.id}`, jobId: r.job_id, appId: r.id, company: r.company ?? "?", title: r.title ?? "?", when: r.started_at,
      score: r.score, attempts: 1, email: r.email, cancelling: r.cancelling,
      status: r.job_status === "submitted" && (r.status !== "submitted" || r.dry_run)
        ? "Marked submitted" : r.status === "cancelled" && !CANCELLABLE.has(r.job_status ?? "") ? "cancelled" : r.job_status ?? APP_STATUS[r.status] ?? r.status });
  }
  return [...seen.values()];
}

const SOURCE: Record<string, { label: string; ai?: boolean }> = {
  llm: { label: "Written by AI", ai: true }, kb: { label: "Saved answer" }, profile: { label: "Profile" }, rule: { label: "Rule" },
};

/** The server's plain account of where this application stands: what happened, what you need to do, what's next. */
function StopText({ stop, link }: { stop: StopReason; link?: boolean }) {
  return (
    <>
      {stop.why}
      {stop.need && <span className="mt-1 block text-ink">{stop.need}{link && (stop.kind === "questions"
        ? <> <Link to="/profile?section=answers" className="underline underline-offset-2">Answer in Profile</Link>.</>
        : <> <Link to="/attention" className="underline underline-offset-2">Open Needs Attention</Link>.</>)}</span>}
      {stop.next && <span className="mt-1 block text-ink-3">{stop.next}</span>}
    </>
  );
}

function Banner({ a, stop, cancelling }: { a: ApplicationView; stop?: StopReason; cancelling?: boolean }) {
  const s = a.status;
  const box = (tone: string, icon: ReactNode, title: string, body: ReactNode) => (
    <div className={cx("flex gap-3 rounded-[12px] px-4 py-3.5", tone)}>
      <div className="mt-0.5">{icon}</div>
      <div className="min-w-0 text-[13px]"><div className="font-medium text-ink">{title}</div><div className="mt-0.5 leading-relaxed text-ink-2">{body}</div></div>
    </div>
  );
  // The job can be resolved by the student while the portal verdict remains uncertain.
  if (s === "submitted" || stop?.kind === "submitted") return box("bg-white/[0.05] text-ink-2", <Icon.Doc />,
    "Marked submitted", "This record has no verified portal receipt. Check your inbox or the employer’s portal.");
  const has = stop && stop.why;
  if (s === "dry_run_ok") return box("bg-info/[0.12] text-info-ink", <Icon.Doc />, "Filled, not submitted",
    has ? <StopText stop={stop} /> : a.error ?? "Every field below was entered on the real form. Submit was not clicked: Auto Submit was off for this application.");
  if (["needs_input", "needs_human", "needs_login"].includes(s)) return box("bg-warn/[0.1] text-warn", <Icon.Alert />, has ? stop.title : "Waiting on you",
    has ? <StopText stop={stop} link /> : <>This application paused for something only you can do. <Link to="/attention" className="text-ink underline underline-offset-2">Resolve it in Needs Attention</Link>.</>);
  if (s === "uncertain") return box("bg-warn/[0.1] text-warn", <Icon.Help />, "Submission unconfirmed",
    has ? <StopText stop={stop} link /> : "Submit was clicked but no confirmation appeared. It won't be resubmitted until you confirm what happened.");
  if (s === "running") return box("bg-white/[0.05] text-ink-2", <Icon.Play />, cancelling ? "Cancelling" : "In progress",
    cancelling ? "Stopping now. This application won't be submitted." : "The agent is filling this application now. You can cancel until Submit is clicked.");
  if (s === "cancelled") return box("bg-white/[0.05] text-ink-2", <Icon.X />, "Cancelled", "You cancelled it before Submit. Nothing was sent. Press Apply in Explore if you change your mind.");
  if (has && stop.kind === "retrying") return box("bg-white/[0.05] text-ink-2", <Icon.Retry />, stop.title, <StopText stop={stop} />);
  return box("bg-bad/[0.1] text-bad-ink", <Icon.Alert />, has ? stop.title : s === "expired" ? "Posting closed" : "Failed",
    has ? <StopText stop={stop} /> : a.error ?? "No details recorded.");
}

const KIND: Record<string, string> = {
  confirmation_message: "Confirmation message on the page", reference_number: "Reference number", confirmation_page: "Confirmation page address",
};

/** A failed application's way forward, beside the reason it failed. */
function FailedActions({ id }: { id: string }) {
  const act = useJobAction();
  const go = (action: string) => act.mutate({ id, action });
  return (
    <div className="mt-3 flex flex-wrap items-center gap-2">
      <Button variant="accent" disabled={act.isPending} onClick={() => go("retry")}><Icon.Retry size={13} /> Retry</Button>
      <Button variant="ghost" disabled={act.isPending} onClick={() => go("skip")}>Skip</Button>
      {act.error ? <ErrorState error={act.error} /> : null}
    </div>
  );
}

/** What authorized a live submit, the checks run before it, and what confirmed it (Auto Submit's record). */
function Evidence({ a }: { a: ApplicationView }) {
  const e = a.evidence;
  if (!e || (!e.verification && !e.checks && !e.authorization)) return null;
  const v = e.verification;
  return (
    <>
      <H>Submission record</H>
      <dl className="grid grid-cols-[min(38%,120px)_minmax(0,1fr)] gap-x-3 gap-y-2 text-[13px]">
        {v && <>
          <dt className="text-ink-3">Verified by</dt>
          <dd>{v.kinds.length ? v.kinds.map((k) => KIND[k] ?? k).join(" · ") : <span className="text-warn">Nothing confirmed it: blocked from resubmitting until you say what happened</span>}</dd>
          {v.confirmation && <><dt className="text-ink-3">Reference</dt><dd className="num">{v.confirmation}</dd></>}
          {v.message && <><dt className="text-ink-3">Page said</dt><dd className="break-words text-ink-2">{v.message}</dd></>}
          {a.receipt_url && <><dt className="text-ink-3">Receipt</dt><dd><a href={a.receipt_url} target="_blank" rel="noreferrer" className="text-ink underline decoration-white/20 underline-offset-2 hover:decoration-white/60">Saved page text</a></dd></>}
        </>}
        {e.checks && <>
          <dt className="text-ink-3">Pre-submit checks</dt>
          <dd>{e.checks.passed ? "All passed: employer and role, resume, profile fields, required fields, answers, authorization, no duplicate"
            : <ul className="space-y-0.5">{e.checks.problems.map((p) => <li key={p.kind + p.message} className="text-warn">{p.message}</li>)}</ul>}</dd>
        </>}
        {e.authorization && <><dt className="text-ink-3">Authorized by</dt><dd className="text-ink-2">Apply from the {e.authorization.source} · batch <span className="num">{e.authorization.batch_id}</span> · {datetime(e.authorization.authorized_at)}</dd></>}
      </dl>
    </>
  );
}

function H({ children }: { children: ReactNode }) {
  return <h3 className="label mb-2.5 mt-7">{children}</h3>;
}

type Cancel = { run: (id: string, what: string) => void; pending: boolean };

function Detail({ d, cancel }: { d: JobDetail; cancel: Cancel }) {
  const a = d.application ?? d.applications[0];
  if (!a) return <EmptyState title="No attempt recorded" />;
  const j = d.job;
  const entries = Object.entries(a.answers ?? {}).map(([k, v]) => [k, typeof v === "string" ? v : JSON.stringify(v)] as const);
  const src = a.answer_sources ?? {};
  const hasSources = Object.keys(src).length > 0;
  const resume = entries.find(([k, v]) => /resume|\bcv\b/i.test(k) || (src[k] === "profile" && /\.pdf$/i.test(v)));
  const cover = entries.find(([k]) => /cover letter/i.test(k));
  const ai = entries.filter(([k]) => src[k] === "llm");
  const conf = a.evidence?.confidence;
  const flagged = new Map((conf?.answers ?? []).filter((c) => c.level === "medium" || c.level === "low").map((c) => [c.question, c]));
  const settled = conf?.mode === "enforce" && ["submitted", "uncertain"].includes(a.status);
  const nFlagged = entries.filter(([k]) => flagged.has(k)).length;
  const open = d.questions.filter((q) => q.status === "open");
  return (
    <div className="[overflow-wrap:anywhere]">
      <ApplicationReceipt application={a} job={j}>
        <div className="mb-5 flex items-start gap-3.5">
          <CompanyLogo company={j.company} size={48} />
          <div className="min-w-0">
            <h2 className="text-[18px] font-medium leading-snug tracking-[-0.025em]">{j.title}</h2>
            <div className="mt-0.5 text-[13px] text-ink-2"><CompanyName company={j.company} /> · {j.location || "Location not listed"}</div>
          </div>
        </div>
        <Banner a={a} stop={d.stop} cancelling={j.cancelling} />
        {j.status === "failed" && <FailedActions id={j.id} />}
      </ApplicationReceipt>
      {CANCELLABLE.has(j.status) && a.id === d.applications[0]?.id && (
        <Button className="mt-3" disabled={cancel.pending || j.cancelling} onClick={() => cancel.run(j.id, `${j.title} at ${j.company}`)}>
          {j.cancelling ? "Cancelling…" : "Cancel application"}
        </Button>
      )}

      <dl className="mt-5 grid grid-cols-[min(38%,120px)_minmax(0,1fr)] gap-x-3 gap-y-2 text-[13px]">
        <dt className="text-ink-3">Started</dt><dd>{datetime(a.started_at)}{a.attempt > 1 ? <span className="text-ink-3"> · attempt {a.attempt}</span> : null}</dd>
        <dt className="text-ink-3">Match</dt><dd><Score v={j.score} /></dd>
        <dt className="text-ink-3">Application</dt>
        <dd className="min-w-0"><a href={j.apply_url || j.url} target="_blank" rel="noreferrer" className="inline-flex max-w-full items-center gap-1 truncate text-ink underline decoration-white/20 underline-offset-2 hover:decoration-white/60">{(j.apply_url || j.url).replace(/^https?:\/\//, "")}<Icon.ArrowUpRight size={11} /></a></dd>
        <dt className="text-ink-3">Resume</dt><dd>{resume ? resume[1] : <span className="text-ink-3">Not uploaded on this form</span>}</dd>
        <dt className="text-ink-3">Time taken</dt><dd>{duration(a.duration_s)}</dd>
        {a.screenshot_urls.length > 0 && <>
          <dt className="text-ink-3">Screenshots</dt>
          <dd className="flex flex-wrap gap-3">{a.screenshot_urls.map((u, i) => <a key={u} href={u} target="_blank" rel="noreferrer" className="text-ink underline decoration-white/20 underline-offset-2 hover:decoration-white/60">{i === a.screenshot_urls.length - 1 ? "Final form" : `Step ${i + 1}`}</a>)}</dd>
        </>}
      </dl>

      <Evidence a={a} />

      {(d.emails?.length ?? 0) > 0 && <>
        <H>From your email · {d.emails!.length}</H>
        <div className="divide-y divide-white/[0.06] rounded-[12px] bg-white/[0.03] px-3.5">{d.emails!.map((e) => <EmailRow key={e.id} e={e} showJob={false} />)}</div>
      </>}

      {open.length > 0 && <>
        <H>Unanswered questions</H>
        <ul className="space-y-1 text-[12.5px]">{open.map((q) => <li key={q.id} className="flex items-start gap-2 text-ink-2"><span className="mt-1.5 size-1 shrink-0 rounded-full bg-warn" />{q.question}</li>)}</ul>
      </>}

      {cover && <>
        <H>Cover letter</H>
        <p className="whitespace-pre-wrap rounded-[12px] bg-white/[0.03] p-4 text-[13px] leading-relaxed text-ink-2">{cover[1]}</p>
      </>}

      <H>What InternPilot entered{entries.length ? ` · ${entries.length} fields` : ""}{ai.length ? ` · ${ai.length} written by AI` : ""}</H>
      {nFlagged > 0 && !settled && (
        <p className="mb-2 text-[12.5px] text-ink-2">
          {nFlagged === 1 ? "1 answer is" : `${nFlagged} answers are`} marked Check this. {conf!.mode === "enforce"
            ? "An automatic Submit pauses until you confirm."
            : conf!.mode === "auto" ? "Nothing is waiting on you: these are the answers InternPilot worked out itself, with why."
            : "This is a trial: nothing was held back or changed."}
        </p>
      )}
      {entries.length ? (
        <div className="divide-y divide-white/[0.06] overflow-hidden rounded-[12px] bg-white/[0.03]">
          {entries.map(([k, v]) => {
            const s = SOURCE[src[k] ?? ""];
            const c = settled ? undefined : flagged.get(k);
            return (
              <div key={k} className={cx("grid grid-cols-[minmax(0,0.9fr)_minmax(0,1.3fr)] gap-3 px-3.5 py-2.5 text-[13px]", s?.ai && "bg-white/[0.03]")}>
                <div className="min-w-0 text-ink-3">{k}</div>
                <div className="min-w-0">
                  <div className="whitespace-pre-wrap break-words text-ink">{v}</div>
                  {s && <div className={cx("mt-0.5 inline-flex items-center gap-1 text-[11px]", s.ai ? "text-ink-2" : "text-ink-3")}>{s.ai && <Icon.Sparkle size={11} />}{s.label}</div>}
                  {c && <div className="mt-1 text-[12px] text-ink-2"><span className="mr-1.5 inline-flex items-center gap-1 rounded-[7px] border border-warn/40 px-1.5 text-[10.5px] leading-[18px] text-warn-ink"><Icon.Alert size={10} />Check this</span>{c.reasons.join(". ")}.</div>}
                </div>
              </div>
            );
          })}
        </div>
      ) : <p className="text-[12.5px] text-ink-3">No fields were entered on this attempt.</p>}
      {entries.length > 0 && !hasSources && <p className="mt-2 text-[11.5px] text-ink-3">Where each answer came from is recorded for applications made from this version on.</p>}
      {a.error && !["dry_run_ok", "cancelled"].includes(a.status) && <><H>Technical detail</H><p className="text-[12.5px] text-ink-3">{a.error}</p></>}
    </div>
  );
}

function CompanyName({ company }: { company: string }) {
  return <>{useCompanyName(company)}</>;
}

function AppRowView({ l, index, queue, cancel }: { l: Line; index: number; queue?: string; cancel: Cancel }) {
  const name = useCompanyName(l.company);
  const row = useRef<HTMLDivElement>(null);
  useEffect(() => {
    const el = row.current!;
    const rect = el.getBoundingClientRect();
    if (rect.bottom <= 0 || rect.top >= innerHeight || window.matchMedia?.("(prefers-reduced-motion: reduce)").matches) return;
    el.classList.add("flapping");
    const timer = setTimeout(() => el.classList.remove("flapping"), 1000);
    return () => { clearTimeout(timer); el.classList.remove("flapping"); };
  }, [l.status]);
  return (
    <div role="row" ref={row} aria-rowindex={index+2}
      className={cx("relative grid min-h-16 items-center gap-x-2 gap-y-1 border-b border-line px-4 py-2 text-[14px] transition-colors duration-150 xl:gap-x-0 md:px-8", GRID, l.appId !== null ? "hover:bg-hover focus-within:bg-hover" : "")}
      style={{ "--cols": COLS, "--row": index % 12 } as CSSProperties}>
      <div role="cell" className="flex min-w-0 items-center gap-3 pr-4">
        <CompanyLogo company={l.company} size={40} className="bg-panel" />
        <div className="min-w-0">
          <div className="line-clamp-2 font-medium [overflow-wrap:anywhere]" title={l.title}>
            {l.appId === null ? l.title : (
              <Link to={{ search: `?app=${l.appId}` }} className="after:z-10 after:absolute after:inset-0 focus-visible:after:outline-2 focus-visible:after:-outline-offset-2 focus-visible:after:outline-amber-200">
                {l.title}<span className="sr-only"> at {name}</span>
              </Link>
            )}
          </div>
          <div className="mt-0.5 truncate text-[13px] text-ink-2"><SplitFlap text={name} /></div>
        </div>
      </div>
      <div role="cell" className={cx("num items-center text-ink-3", WIDE)}><SplitFlap text={l.when ? datetime(l.when) : "Queued"} /></div>
      <div role="cell" className={cx("items-center", WIDE)}><span className="match-flaps"><SplitFlap text={l.score == null ? "—" : String(Math.round(l.score))} /></span></div>
      <div role="cell" className="flex min-w-0 items-center gap-2 pl-[52px] sm:pl-0">
        <div>
          <Status s={l.cancelling ? "cancelling" : l.status} board />
          {queue && <div className="mt-1 text-xs text-ink-2">{queue}</div>}
        </div>
        {l.attempts > 1 && <span className="num text-[11px] text-ink-3">×{l.attempts}</span>}
        {CANCELLABLE.has(l.status) && !l.cancelling && (
          <Button variant="ghost" className="relative z-20 ml-auto xl:mr-4" disabled={cancel.pending}
            aria-label={`Cancel application: ${l.title} at ${name}`} onClick={() => cancel.run(l.jobId, `${l.title} at ${name}`)}>Cancel</Button>
        )}
      </div>
      <div role="cell" className={cx("min-w-0 items-center gap-2", WIDE)} title={l.email?.subject ?? undefined}>
        {l.email ? <><KindBadge kind={l.email.kind} /><span className="truncate text-[12px] text-ink-3">{ago(l.email.received_at)}</span></> : <span className="text-[12px] text-ink-3">–</span>}
      </div>
    </div>
  );
}

function ApplicationSheet({ id, onClose, cancel, note }: { id: number | null; onClose: () => void; cancel: Cancel; note: ReactNode }) {
  const q = useApplication(id);
  return (
    <Drawer open={id !== null} onClose={onClose} width={640} title={q.data ? <CompanyName company={q.data.job.company} /> : "Loading…"}>
      {q.isLoading && <Loading rows={10} />}
      {q.error && <ErrorState error={q.error} />}
      {id !== null && note}
      {q.data && <Detail d={q.data} cancel={cancel} />}
    </Drawer>
  );
}

export default function Applications() {
  const [params, setParams] = useSearchParams();
  const [filter, setFilter] = useState<Filter>(() => {
    const show = params.get("show");
    return show && show in FILTERS ? show as Filter : "all";
  });
  const openId = params.get("app") ? Number(params.get("app")) : null;
  const [cleared, setCleared] = useState(false);
  const drafts = useDraftDisplay();
  const cancelling = useCancelApply();
  const [noted, setNoted] = useState("");
  const cancel: Cancel = { run: (id, what) => { setNoted(what); cancelling.mutate({ ids: [id] }); }, pending: cancelling.isPending };
  const { data: cancelData, error: cancelError, reset: resetCancel } = cancelling;
  const cancelled = cancelError ? { text: cancelError instanceof Error ? cancelError.message : String(cancelError), ok: false }
    : cancelData && cancelNote(cancelData, noted);
  useEffect(() => {
    if (!cancelData) return;
    const t = setTimeout(resetCancel, 6000);
    return () => clearTimeout(t);
  }, [cancelData, resetCancel]);
  const cancelLine = cancelled && <Notice {...cancelled} onClose={resetCancel} />;
  const overview = useOverview().data;
  const apps = useApplications([], 0, 200, FILTERS[filter].jobs, cleared ? "cleared" : "active");
  const count = apps.data?.drafts ?? 0;
  const hidden = apps.data?.cleared ?? 0;
  const busy = apps.isFetching || drafts.isPending;
  const queueNote = !overview ? "" : !overview.agent_alive ? "Agent offline" :
    overview.mode !== "running" ? "Agent " + overview.mode :
    overview.activity === "scoring" ? "Scoring internships first" :
    overview.activity === "discovering" ? "Checking new listings first" : "Waiting for agent";
  const showQueued = !cleared && (filter === "all" || filter === "queued" || filter === "applying");
  const queuedStatuses = filter === "all" ? ["queued_auto", "retry_scheduled", "applying"] : FILTERS[filter].jobs;
  const queued = useExplorer({ status: queuedStatuses, sort: "score", desc: true, offset: 0, limit: 200 }, showQueued);

  const lines = useMemo(() => {
    const out = toLines(apps.data?.items ?? []);
    if (!showQueued) return out;
    const have = new Set(out.map((l) => l.jobId));
    const q: Line[] = (queued.data?.items ?? []).filter((j) => !have.has(j.id)).map((j) => ({
      key: `j${j.id}`, jobId: j.id, appId: null, company: j.company, title: j.title, when: null, score: j.score, status: j.status, attempts: 0,
      cancelling: j.cancelling,
    }));
    return [...q, ...out];
  }, [apps.data, queued.data, showQueued, filter]);

  const loading = (apps.isLoading || apps.isPlaceholderData) ||
    (showQueued && (queued.isLoading || queued.isPlaceholderData));
  const error = apps.error || (showQueued && queued.error);

  return (
    <div className="flex h-full flex-col">
      <PageHeader title={cleared ? "Cleared drafts" : "Applications"}
        sub={cleared ? "These forms were filled but never sent. Restoring them only changes this list."
          : "Select an application to review answers, attempts and employer confirmations."}>
        {(cleared || hidden > 0) && <Button onClick={() => { setCleared(!cleared); setFilter("all"); drafts.reset(); }}>
          {cleared ? "Back to applications" : `Cleared (${hidden})`}
        </Button>}
        {cleared && hidden > 0 && <Button disabled={busy} onClick={() => drafts.mutate(null, {onSuccess: () => setCleared(false)})}>
          Restore all
        </Button>}
        {!cleared && count > 0 && <Button disabled={busy} title="Hide filled dry runs only. Restore them from Cleared."
          onClick={() => drafts.mutate(apps.data!.snapshot)}>
          Clear drafts ({count})
        </Button>}
      </PageHeader>
      {!cleared && <Outcomes compact />}
      {drafts.error && <ErrorState error={drafts.error} />}
      {openId === null && cancelLine}
      {drafts.isSuccess && <div role="status" className="px-4 pb-3 text-sm md:px-8">
        {drafts.variables ? "Filled drafts cleared. Nothing was submitted or deleted." : "Drafts restored."}
        {!!drafts.variables && <button className="ml-3 underline" disabled={busy} onClick={() => drafts.mutate(null)}>Restore all</button>}
      </div>}
      {!cleared && (
      <div className="shrink-0 px-4 pb-4 md:px-8">
        <select aria-label="Filter applications" value={filter} onChange={(e) => setFilter(e.target.value as Filter)}
          className="h-11 w-full rounded-sm border border-line-strong bg-panel px-2 text-base xl:hidden">
          {(Object.keys(FILTERS) as Filter[]).map((k) => <option key={k} value={k}>{FILTERS[k].label}</option>)}
        </select>
        <div className="hidden flex-wrap gap-x-5 xl:flex" role="group" aria-label="Filter applications">
          {(Object.keys(FILTERS) as Filter[]).map((k) => (
            <button key={k} aria-pressed={filter === k} onClick={() => setFilter(k)}
              className={cx("min-h-10 border-b-2 text-sm", filter === k ? "border-accent font-medium text-ink" : "border-transparent text-ink-2 hover:text-ink")}>
              {FILTERS[k].label}
            </button>
          ))}
        </div>
      </div>)}
      <div role="table" aria-label="Applications" className={cx("flex min-h-0 flex-1 flex-col", !loading && !error && lines.length > 0 && "departures-table application-board")}>
        <div role="row" className={cx("hidden h-9 shrink-0 sm:grid items-center gap-x-2 border-b border-line px-4 xl:gap-x-0 md:px-8", GRID)} style={{ "--cols": COLS } as CSSProperties}>
          <div role="columnheader" className="label md:pl-[52px]">Company / Role</div><div role="columnheader" className={cx("label", WIDE)}>Started</div>
          <div role="columnheader" className={cx("label", WIDE)}>Match</div><div role="columnheader" className="label">Status</div>
          <div role="columnheader" className={cx("label", WIDE)}>Latest email</div>
        </div>
        {loading ? <div className="px-4 py-4 md:px-8"><Loading rows={8} /></div> : error ? <div className="px-4 py-4 md:px-8"><ErrorState error={error} /></div> : lines.length === 0 ? (
          cleared ? <EmptyState title="No cleared drafts">All drafts are visible in Applications.</EmptyState> : filter === "all" && hidden ? <EmptyState title="No active applications">Open Cleared to review your drafts.</EmptyState> : filter === "all" ? <EmptyState title="No applications yet">Pick internships in Explore and press Apply. They show up here as the agent works through them.</EmptyState>
            : <EmptyState title="No applications in this view"><button className="underline" onClick={() => setFilter("all")}>View all applications</button></EmptyState>
        ) : (
          <div role="rowgroup" className="min-h-0 flex-1 overflow-y-auto" tabIndex={0} aria-label="Applications list">
            {lines.map((l, index) => <AppRowView key={l.key} index={index} l={l} cancel={cancel}
              queue={l.status === "queued_auto" && overview && apps.data?.authorized
                ? queueNote + " · " + (overview.live_submissions && apps.data.authorized.includes(l.jobId)
                  ? "Submit authorized" : "Fill only") : undefined} />)}
          </div>
        )}
      </div>
      <ApplicationSheet id={openId} onClose={() => setParams({})} cancel={cancel} note={cancelLine} />
    </div>
  );
}
