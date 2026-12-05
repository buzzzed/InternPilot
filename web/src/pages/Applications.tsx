import { useMemo, useState, type ReactNode } from "react";
import { Link, useSearchParams } from "react-router-dom";
import { useApplication, useApplications, useExplorer } from "../api/queries";
import type { AppRow, ApplicationView, JobDetail } from "../api/types";
import * as Icon from "../components/icons";
import { EmptyState, Score, Segmented, Status } from "../components/kit";
import { cx, Drawer, ErrorState, Loading } from "../components/ui";
import { datetime, duration } from "../lib/format";

type Filter = "all" | "submitted" | "filled" | "active" | "attention" | "failed";
const FILTERS: Record<Filter, { label: string; statuses: string[] }> = {
  all: { label: "All", statuses: [] },
  submitted: { label: "Submitted", statuses: ["submitted"] },
  filled: { label: "Filled", statuses: ["dry_run_ok"] },
  active: { label: "In progress", statuses: ["running"] },
  attention: { label: "Needs you", statuses: ["needs_input", "needs_human", "needs_login", "uncertain"] },
  failed: { label: "Failed", statuses: ["failed", "expired"] },
};
const APP_STATUS: Record<string, string> = { running: "applying", uncertain: "submit_uncertain" };
const COLS = "minmax(140px,1.1fr) minmax(220px,2.4fr) 130px 92px 170px";

interface Line {
  key: string;
  appId: number | null;
  company: string;
  title: string;
  when: string | null;
  score: number | null;
  status: string;
  attempts: number;
}

function toLines(rows: AppRow[]): Line[] {
  const seen = new Map<string, Line>();
  for (const r of rows) {  // newest first: keep each job's latest attempt, count the rest
    const prev = seen.get(r.job_id);
    if (prev) { prev.attempts += 1; continue; }
    seen.set(r.job_id, { key: `a${r.id}`, appId: r.id, company: r.company ?? "?", title: r.title ?? "?", when: r.started_at,
      score: r.score, status: APP_STATUS[r.status] ?? r.status, attempts: 1 });
  }
  return [...seen.values()];
}

const SOURCE: Record<string, { label: string; ai?: boolean }> = {
  llm: { label: "Written by AI", ai: true }, kb: { label: "Saved answer" }, profile: { label: "Profile" }, rule: { label: "Rule" },
};

function Banner({ a }: { a: ApplicationView }) {
  const s = a.status;
  const box = (tone: string, icon: ReactNode, title: string, body: ReactNode) => (
    <div className={cx("flex gap-2.5 rounded-md border px-3 py-2.5", tone)}>
      <div className="mt-0.5">{icon}</div>
      <div className="min-w-0 text-[12.5px]"><div className="font-medium text-ink">{title}</div><div className="mt-0.5 text-ink-2">{body}</div></div>
    </div>
  );
  if (s === "submitted") return box("border-good/30 bg-good/[0.06] text-good-ink", <Icon.Check />, "Submitted",
    <>{a.confirmation ? <>Confirmation: <span className="text-ink">{a.confirmation}</span> · </> : null}{datetime(a.finished_at ?? a.started_at)}</>);
  if (s === "dry_run_ok") return box("border-accent/30 bg-accent/[0.06] text-accent-ink", <Icon.Doc />, "Filled, not submitted",
    "Every field below was entered on the real form. Submit was not clicked because dry run is on.");
  if (["needs_input", "needs_human", "needs_login"].includes(s)) return box("border-warn/30 bg-warn/[0.06] text-warn", <Icon.Alert />, "Waiting on you",
    <>This application paused for something only you can do. <Link to="/attention" className="text-ink underline underline-offset-2">Resolve it in Needs Attention</Link>.</>);
  if (s === "uncertain") return box("border-warn/30 bg-warn/[0.06] text-warn", <Icon.Help />, "Submission unconfirmed",
    "Submit was clicked but no confirmation appeared. It won't be resubmitted until you confirm what happened.");
  if (s === "running") return box("border-line-strong bg-raised text-ink-2", <Icon.Play />, "In progress", "The agent is filling this application now.");
  return box("border-bad/30 bg-bad/[0.06] text-bad-ink", <Icon.Alert />, s === "expired" ? "Posting closed" : "Failed", a.error ?? "No details recorded.");
}

function H({ children }: { children: ReactNode }) {
  return <h3 className="mb-2 mt-6 text-[11.5px] font-medium uppercase tracking-wide text-ink-3">{children}</h3>;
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
      <h2 className="text-[15px] font-semibold leading-snug tracking-[-0.01em]">{j.title}</h2>
      <div className="mb-4 mt-1 text-[12px] text-ink-3">{j.company} · {j.location || "Location not listed"}</div>
      <Banner a={a} />

      <dl className="mt-4 grid grid-cols-[120px_1fr] gap-x-3 gap-y-1.5 text-[12.5px]">
        <dt className="text-ink-3">Applied</dt><dd>{datetime(a.started_at)}{a.attempt > 1 ? <span className="text-ink-3"> · attempt {a.attempt}</span> : null}</dd>
        <dt className="text-ink-3">Match</dt><dd><Score v={j.score} /></dd>
        <dt className="text-ink-3">Application</dt>
        <dd className="min-w-0"><a href={j.apply_url || j.url} target="_blank" rel="noreferrer" className="inline-flex max-w-full items-center gap-1 truncate text-accent-ink hover:underline">{(j.apply_url || j.url).replace(/^https?:\/\//, "")}<Icon.ArrowUpRight size={11} /></a></dd>
        <dt className="text-ink-3">Resume</dt><dd>{resume ? resume[1] : <span className="text-ink-3">Not uploaded on this form</span>}</dd>
        <dt className="text-ink-3">Time taken</dt><dd>{duration(a.duration_s)}</dd>
        {a.screenshot_urls.length > 0 && <>
          <dt className="text-ink-3">Screenshots</dt>
          <dd className="flex flex-wrap gap-3">{a.screenshot_urls.map((u, i) => <a key={u} href={u} target="_blank" rel="noreferrer" className="text-accent-ink hover:underline">{i === a.screenshot_urls.length - 1 ? "Final form" : `Step ${i + 1}`}</a>)}</dd>
        </>}
      </dl>

      {open.length > 0 && <>
        <H>Unanswered questions</H>
        <ul className="space-y-1 text-[12.5px]">{open.map((q) => <li key={q.id} className="flex items-start gap-2 text-ink-2"><span className="mt-1.5 size-1 shrink-0 rounded-full bg-warn" />{q.question}</li>)}</ul>
      </>}

      {cover && <>
        <H>Cover letter</H>
        <p className="whitespace-pre-wrap rounded-md border border-line bg-canvas p-3 text-[12.5px] leading-relaxed text-ink-2">{cover[1]}</p>
      </>}

      <H>What InternPilot entered{entries.length ? ` · ${entries.length} fields` : ""}{ai.length ? ` · ${ai.length} written by AI` : ""}</H>
      {entries.length ? (
        <div className="divide-y divide-line overflow-hidden rounded-md border border-line">
          {entries.map(([k, v]) => {
            const s = SOURCE[src[k] ?? ""];
            return (
              <div key={k} className={cx("grid grid-cols-[minmax(0,0.9fr)_minmax(0,1.3fr)] gap-3 px-3 py-2 text-[12.5px]", s?.ai && "bg-accent/[0.04]")}>
                <div className="min-w-0 text-ink-3">{k}</div>
                <div className="min-w-0">
                  <div className="whitespace-pre-wrap break-words text-ink">{v}</div>
                  {s && <div className={cx("mt-0.5 inline-flex items-center gap-1 text-[11px]", s.ai ? "text-accent-ink" : "text-ink-3")}>{s.ai && <Icon.Sparkle size={11} />}{s.label}</div>}
                </div>
              </div>
            );
          })}
        </div>
      ) : <p className="text-[12.5px] text-ink-3">No fields were entered on this attempt.</p>}
      {entries.length > 0 && !hasSources && <p className="mt-2 text-[11.5px] text-ink-3">Where each answer came from is recorded for applications made from this version on.</p>}
      {a.error && a.status !== "failed" && <><H>Error</H><p className="text-[12.5px] text-bad-ink">{a.error}</p></>}
    </div>
  );
}

function ApplicationSheet({ id, onClose }: { id: number | null; onClose: () => void }) {
  const q = useApplication(id);
  return (
    <Drawer open={id !== null} onClose={onClose} width={620} title={q.data ? q.data.job.company : "Loading…"}>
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
  const apps = useApplications(FILTERS[filter].statuses, 0, 200);
  const showQueued = filter === "all" || filter === "active";
  const queued = useExplorer({ status: ["queued_auto", "applying"], sort: "score", desc: true, offset: 0, limit: 200 });

  const lines = useMemo(() => {
    const out = toLines(apps.data?.items ?? []);
    if (!showQueued) return out;
    const have = new Set((apps.data?.items ?? []).filter((r) => r.status === "running").map((r) => r.job_id));
    const q: Line[] = (queued.data?.items ?? []).filter((j) => !have.has(j.id)).map((j) => ({
      key: `j${j.id}`, appId: null, company: j.company, title: j.title, when: null, score: j.score, status: j.status, attempts: 0,
    }));
    return [...q, ...out];
  }, [apps.data, queued.data, showQueued]);

  return (
    <div className="flex h-full flex-col">
      <div className="flex h-12 shrink-0 items-center justify-between gap-3 border-b border-line px-4">
        <Segmented label="Filter applications" value={filter} onChange={setFilter}
          items={(Object.keys(FILTERS) as Filter[]).map((k) => ({ value: k, label: FILTERS[k].label }))} />
        <span className="text-[11.5px] text-ink-3">Filled means the form was completed but not submitted.</span>
      </div>
      <div role="table" aria-label="Applications" className="flex min-h-0 flex-1 flex-col">
        <div role="row" className="grid h-8 shrink-0 items-center border-b border-line px-4 text-[11.5px] text-ink-3" style={{ gridTemplateColumns: COLS }}>
          <div role="columnheader">Company</div><div role="columnheader">Position</div><div role="columnheader">Applied</div>
          <div role="columnheader">Match</div><div role="columnheader">Status</div>
        </div>
        {apps.isLoading ? <div className="p-4"><Loading rows={8} /></div> : apps.error ? <div className="p-4"><ErrorState error={apps.error} /></div> : lines.length === 0 ? (
          <EmptyState title="No applications yet">Pick internships in Explore and press Apply. They show up here as the agent works through them.</EmptyState>
        ) : (
          <div className="min-h-0 flex-1 overflow-y-auto">
            {lines.map((l) => (
              <div key={l.key} role="row" onClick={l.appId !== null ? () => setParams({ app: String(l.appId) }) : undefined}
                className={cx("grid h-9 items-center border-b border-line/70 px-4 text-[12.5px] transition-colors", l.appId !== null ? "cursor-default hover:bg-panel" : "text-ink-2")}
                style={{ gridTemplateColumns: COLS }}>
                <div role="cell" className="min-w-0 truncate pr-3 font-medium text-ink">{l.company}</div>
                <div role="cell" className="min-w-0 truncate pr-3" title={l.title}>{l.title}</div>
                <div role="cell" className="num text-ink-3">{l.when ? datetime(l.when) : "Queued"}</div>
                <div role="cell"><Score v={l.score} /></div>
                <div role="cell" className="flex min-w-0 items-center gap-2">
                  <Status s={l.status} />
                  {l.attempts > 1 && <span className="num text-[11px] text-ink-3">×{l.attempts}</span>}
                </div>
              </div>
            ))}
          </div>
        )}
      </div>
      <ApplicationSheet id={openId} onClose={() => setParams({})} />
    </div>
  );
}
