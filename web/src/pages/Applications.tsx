import { useMemo, useState, type CSSProperties, type ReactNode } from "react";
import { Link, useSearchParams } from "react-router-dom";
import { useApplication, useApplications, useExplorer } from "../api/queries";
import type { AppRow, ApplicationView, JobDetail, StopReason } from "../api/types";
import * as Icon from "../components/icons";
import { CompanyLogo, useCompanyName } from "../components/CompanyLogo";
import { EmptyState, PageHeader, Score, Segmented, Status } from "../components/kit";
import { EmailRow, KindBadge } from "../components/EmailCard";
import { cx, Drawer, ErrorState, Loading } from "../components/ui";
import { ago, datetime, duration } from "../lib/format";

// Grouped by where each application stands now (the job's status), showing each job's latest attempt.
type Filter = "all" | "queued" | "applying" | "attention" | "submitted" | "uncertain" | "failed" | "filled";
const FILTERS: Record<Filter, { label: string; jobs: string[] }> = {
  all: { label: "All", jobs: [] },
  queued: { label: "Queued", jobs: ["queued_auto", "retry_scheduled"] },
  applying: { label: "Applying", jobs: ["applying"] },
  attention: { label: "Needs Attention", jobs: ["needs_input", "needs_human", "needs_login"] },
  submitted: { label: "Submitted", jobs: ["submitted"] },
  uncertain: { label: "Submission Uncertain", jobs: ["submit_uncertain"] },
  failed: { label: "Failed", jobs: ["failed", "expired"] },
  filled: { label: "Filled (dry run)", jobs: ["dry_run_ok"] },
};
const NOT_STARTED = new Set(["queued", "applying"]); // jobs here may have no attempt yet: listed from the queue
const APP_STATUS: Record<string, string> = { running: "applying", uncertain: "submit_uncertain" };
const COLS = "minmax(260px,3fr) 140px 96px 190px minmax(150px,1.2fr)";
// Phones: company and role, status. Applied, match and the latest email appear from md up.
const GRID = "[grid-template-columns:minmax(0,1fr)_auto] lg:[grid-template-columns:var(--cols)]";
const WIDE = "hidden lg:flex";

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
  email?: AppRow["email"];
}

function toLines(rows: AppRow[]): Line[] {
  const seen = new Map<string, Line>();
  for (const r of rows) {  // newest first: keep each job's latest attempt, count the rest
    const prev = seen.get(r.job_id);
    if (prev) { prev.attempts += 1; continue; }
    // Where the job stands now (a resumed job's newest attempt is still running), else the attempt's own result.
    seen.set(r.job_id, { key: `a${r.id}`, jobId: r.job_id, appId: r.id, company: r.company ?? "?", title: r.title ?? "?", when: r.started_at,
      score: r.score, status: r.job_status ?? APP_STATUS[r.status] ?? r.status, attempts: 1, email: r.email });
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
      {stop.need && <span className="mt-1 block text-ink">{stop.need}{link && <> <Link to="/attention" className="underline underline-offset-2">Open Needs Attention</Link>.</>}</span>}
      {stop.next && <span className="mt-1 block text-ink-3">{stop.next}</span>}
    </>
  );
}

function Banner({ a, stop }: { a: ApplicationView; stop?: StopReason }) {
  const s = a.status;
  const box = (tone: string, icon: ReactNode, title: string, body: ReactNode) => (
    <div className={cx("flex gap-3 rounded-[12px] px-4 py-3.5", tone)}>
      <div className="mt-0.5">{icon}</div>
      <div className="min-w-0 text-[13px]"><div className="font-medium text-ink">{title}</div><div className="mt-0.5 leading-relaxed text-ink-2">{body}</div></div>
    </div>
  );
  if (s === "submitted") return box("bg-good/[0.1] text-good-ink", <Icon.Check />, "Submitted",
    <>{a.confirmation ? <>Confirmation: <span className="text-ink">{a.confirmation}</span> · </> : null}{datetime(a.finished_at ?? a.started_at)}</>);
  const has = stop && stop.why;
  if (s === "dry_run_ok") return box("bg-info/[0.12] text-info-ink", <Icon.Doc />, "Filled, not submitted",
    has ? <StopText stop={stop} /> : a.error ?? "Every field below was entered on the real form. Submit was not clicked: Auto Submit was off for this application.");
  if (["needs_input", "needs_human", "needs_login"].includes(s)) return box("bg-warn/[0.1] text-warn", <Icon.Alert />, has ? stop.title : "Waiting on you",
    has ? <StopText stop={stop} link /> : <>This application paused for something only you can do. <Link to="/attention" className="text-ink underline underline-offset-2">Resolve it in Needs Attention</Link>.</>);
  if (s === "uncertain") return box("bg-warn/[0.1] text-warn", <Icon.Help />, "Submission unconfirmed",
    has ? <StopText stop={stop} link /> : "Submit was clicked but no confirmation appeared. It won't be resubmitted until you confirm what happened.");
  if (s === "running") return box("bg-white/[0.05] text-ink-2", <Icon.Play />, "In progress", "The agent is filling this application now.");
  if (has && stop.kind === "retrying") return box("bg-white/[0.05] text-ink-2", <Icon.Retry />, stop.title, <StopText stop={stop} />);
  return box("bg-bad/[0.1] text-bad-ink", <Icon.Alert />, has ? stop.title : s === "expired" ? "Posting closed" : "Failed",
    has ? <StopText stop={stop} link={Boolean(stop.need)} /> : a.error ?? "No details recorded.");
}

const KIND: Record<string, string> = {
  confirmation_message: "Confirmation message on the page", reference_number: "Reference number", confirmation_page: "Confirmation page address",
};

/** What authorized a live submit, the checks run before it, and what confirmed it (Auto Submit's record). */
function Evidence({ a }: { a: ApplicationView }) {
  const e = a.evidence;
  if (!e || (!e.verification && !e.checks && !e.authorization)) return null;
  const v = e.verification;
  return (
    <>
      <H>Submission record</H>
      <dl className="grid grid-cols-[120px_1fr] gap-x-3 gap-y-2 text-[13px]">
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

function Detail({ d }: { d: JobDetail }) {
  const a = d.application ?? d.applications[0];
  if (!a) return <EmptyState title="No attempt recorded" />;
  const j = d.job;
  const entries = Object.entries(a.answers ?? {}).map(([k, v]) => [k, typeof v === "string" ? v : JSON.stringify(v)] as const);
  const src = a.answer_sources ?? {};
  const hasSources = Object.keys(src).length > 0;
  const resume = entries.find(([k, v]) => /resume|\bcv\b/i.test(k) || (src[k] === "profile" && /\.pdf$/i.test(v)));
  const cover = entries.find(([k]) => /cover letter/i.test(k));
  const ai = entries.filter(([k]) => src[k] === "llm");
  const open = d.questions.filter((q) => q.status === "open");
  return (
    <div>
      <div className="mb-5 flex items-start gap-3.5">
        <CompanyLogo company={j.company} size={48} />
        <div className="min-w-0">
          <h2 className="text-[18px] font-medium leading-snug tracking-[-0.025em]">{j.title}</h2>
          <div className="mt-0.5 text-[13px] text-ink-2"><CompanyName company={j.company} /> · {j.location || "Location not listed"}</div>
        </div>
      </div>
      <Banner a={a} stop={d.stop} />

      <dl className="mt-5 grid grid-cols-[120px_1fr] gap-x-3 gap-y-2 text-[13px]">
        <dt className="text-ink-3">Applied</dt><dd>{datetime(a.started_at)}{a.attempt > 1 ? <span className="text-ink-3"> · attempt {a.attempt}</span> : null}</dd>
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
      {entries.length ? (
        <div className="divide-y divide-white/[0.06] overflow-hidden rounded-[12px] bg-white/[0.03]">
          {entries.map(([k, v]) => {
            const s = SOURCE[src[k] ?? ""];
            return (
              <div key={k} className={cx("grid grid-cols-[minmax(0,0.9fr)_minmax(0,1.3fr)] gap-3 px-3.5 py-2.5 text-[13px]", s?.ai && "bg-white/[0.03]")}>
                <div className="min-w-0 text-ink-3">{k}</div>
                <div className="min-w-0">
                  <div className="whitespace-pre-wrap break-words text-ink">{v}</div>
                  {s && <div className={cx("mt-0.5 inline-flex items-center gap-1 text-[11px]", s.ai ? "text-ink-2" : "text-ink-3")}>{s.ai && <Icon.Sparkle size={11} />}{s.label}</div>}
                </div>
              </div>
            );
          })}
        </div>
      ) : <p className="text-[12.5px] text-ink-3">No fields were entered on this attempt.</p>}
      {entries.length > 0 && !hasSources && <p className="mt-2 text-[11.5px] text-ink-3">Where each answer came from is recorded for applications made from this version on.</p>}
      {a.error && !["dry_run_ok"].includes(a.status) && <><H>Technical detail</H><p className="text-[12.5px] text-ink-3">{a.error}</p></>}
    </div>
  );
}

function CompanyName({ company }: { company: string }) {
  return <>{useCompanyName(company)}</>;
}

function AppRowView({ l, onOpen }: { l: Line; onOpen?: () => void }) {
  const name = useCompanyName(l.company);
  return (
    <div role="row" onClick={onOpen}
      className={cx("grid h-16 items-center gap-x-2 border-b border-line/50 px-4 text-[14px] transition-colors duration-150 lg:gap-x-0 md:px-8", GRID, onOpen ? "cursor-default hover:bg-white/[0.04]" : "")}
      style={{ "--cols": COLS } as CSSProperties}>
      <div role="cell" className="flex min-w-0 items-center gap-3 pr-4">
        <CompanyLogo company={l.company} size={40} />
        <div className="min-w-0">
          <div className={cx("truncate font-medium tracking-[-0.01em]", onOpen ? "text-ink" : "text-ink-2")} title={l.title}>{l.title}</div>
          <div className="mt-0.5 truncate text-[13px] text-ink-2">{name}</div>
        </div>
      </div>
      <div role="cell" className={cx("num items-center text-ink-3", WIDE)}>{l.when ? datetime(l.when) : "Queued"}</div>
      <div role="cell" className={cx("items-center", WIDE)}><Score v={l.score} /></div>
      <div role="cell" className="flex min-w-0 items-center gap-2">
        <Status s={l.status} />
        {l.attempts > 1 && <span className="num text-[11px] text-ink-3">×{l.attempts}</span>}
      </div>
      <div role="cell" className={cx("min-w-0 items-center gap-2", WIDE)} title={l.email?.subject ?? undefined}>
        {l.email ? <><KindBadge kind={l.email.kind} /><span className="truncate text-[12px] text-ink-3">{ago(l.email.received_at)}</span></> : <span className="text-[12px] text-ink-3">–</span>}
      </div>
    </div>
  );
}

function ApplicationSheet({ id, onClose }: { id: number | null; onClose: () => void }) {
  const q = useApplication(id);
  return (
    <Drawer open={id !== null} onClose={onClose} width={640} title={q.data ? <CompanyName company={q.data.job.company} /> : "Loading…"}>
      {q.isLoading && <Loading rows={10} />}
      {q.error && <ErrorState error={q.error} />}
      {q.data && <Detail d={q.data} />}
    </Drawer>
  );
}

export default function Applications() {
  const [filter, setFilter] = useState<Filter>("all");
  const [params, setParams] = useSearchParams();
  const openId = params.get("app") ? Number(params.get("app")) : null;
  const apps = useApplications([], 0, 200, FILTERS[filter].jobs);
  const showQueued = filter === "all" || NOT_STARTED.has(filter);
  const queuedStatuses = filter === "all" ? ["queued_auto", "retry_scheduled", "applying"] : FILTERS[filter].jobs;
  const queued = useExplorer({ status: queuedStatuses, sort: "score", desc: true, offset: 0, limit: 200 });

  const lines = useMemo(() => {
    const out = NOT_STARTED.has(filter) ? [] : toLines(apps.data?.items ?? []);
    if (!showQueued) return out;
    const have = new Set(out.map((l) => l.jobId));
    const q: Line[] = (queued.data?.items ?? []).filter((j) => !have.has(j.id)).map((j) => ({
      key: `j${j.id}`, jobId: j.id, appId: null, company: j.company, title: j.title, when: null, score: j.score, status: j.status, attempts: 0,
    }));
    return [...q, ...out];
  }, [apps.data, queued.data, showQueued, filter]);

  return (
    <div className="flex h-full flex-col">
      <PageHeader title="Applications" sub="Completed forms, the answers InternPilot entered, resumes and confirmations." />
      <div className="flex shrink-0 flex-wrap items-center justify-between gap-3 overflow-x-auto px-4 pb-4 md:px-8">
        <Segmented label="Filter applications" value={filter} onChange={setFilter}
          items={(Object.keys(FILTERS) as Filter[]).map((k) => ({ value: k, label: FILTERS[k].label }))} />
        <span className="hidden text-[12px] text-ink-3 md:inline">Filled means the form was completed but not submitted (dry run).</span>
      </div>
      <div role="table" aria-label="Applications" className="flex min-h-0 flex-1 flex-col">
        <div role="row" className={cx("grid h-9 shrink-0 items-center gap-x-2 border-b border-line px-4 lg:gap-x-0 md:px-8", GRID)} style={{ "--cols": COLS } as CSSProperties}>
          <div role="columnheader" className="label md:pl-[52px]">Company / Role</div><div role="columnheader" className={cx("label", WIDE)}>Applied</div>
          <div role="columnheader" className={cx("label", WIDE)}>Match</div><div role="columnheader" className="label">Status</div>
          <div role="columnheader" className={cx("label", WIDE)}>Latest email</div>
        </div>
        {apps.isLoading ? <div className="px-4 py-4 md:px-8"><Loading rows={8} /></div> : apps.error ? <div className="px-4 py-4 md:px-8"><ErrorState error={apps.error} /></div> : lines.length === 0 ? (
          <EmptyState title="No applications yet">Pick internships in Explore and press Apply. They show up here as the agent works through them.</EmptyState>
        ) : (
          <div role="rowgroup" className="min-h-0 flex-1 overflow-y-auto" tabIndex={0} aria-label="Applications list">
            {lines.map((l) => <AppRowView key={l.key} l={l} onOpen={l.appId !== null ? () => setParams({ app: String(l.appId) }) : undefined} />)}
          </div>
        )}
      </div>
      <ApplicationSheet id={openId} onClose={() => setParams({})} />
    </div>
  );
}
