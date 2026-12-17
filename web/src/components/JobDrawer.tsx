import { useState, type ReactNode } from "react";
import { ApiError } from "../api/client";
import { useApplication, useJob, useJobAction } from "../api/queries";
import type { ApplicationView, Explain, JobDetail, JobStatus, Transition } from "../api/types";
import { datetime, duration, humanize, num, usd } from "../lib/format";
import { EmailRow } from "./EmailCard";
import { ResumeFit } from "./ResumeFit";
import { Badge, Button, Card, cx, Drawer, Empty, ErrorState, KV, Loading, StatusBadge, Tabs } from "./ui";

// Offered actions per status. The server re-validates every one against the lifecycle rules and answers 409 if not.
const ACTIONS: Partial<Record<JobStatus, Array<{ action: string; label: string; variant?: "primary" | "danger" }>>> = {
  queued_review: [{ action: "approve", label: "Approve", variant: "primary" }, { action: "skip", label: "Skip" }],
  queued_auto: [{ action: "skip", label: "Skip" }, { action: "human", label: "Open guided session" }],
  skipped: [{ action: "approve", label: "Approve", variant: "primary" }],
  rejected: [{ action: "approve", label: "Override and approve" }],
  failed: [{ action: "retry", label: "Retry", variant: "primary" }, { action: "human", label: "Open guided session" }, { action: "skip", label: "Skip" }],
  needs_human: [{ action: "human", label: "Open guided session", variant: "primary" }, { action: "retry", label: "Retry" }, { action: "skip", label: "Skip" }],
  needs_login: [{ action: "human", label: "Open guided session", variant: "primary" }, { action: "retry", label: "Retry" }],
  needs_input: [{ action: "skip", label: "Skip" }],
  retry_scheduled: [{ action: "retry", label: "Retry now" }, { action: "skip", label: "Skip" }],
  dry_run_ok: [{ action: "human", label: "Open guided session" }],
  submit_uncertain: [
    { action: "mark_submitted", label: "It was submitted", variant: "primary" },
    { action: "not_submitted", label: "It was not submitted" },
  ],
};

export function JobActions({ id, status }: { id: string; status: JobStatus }) {
  const act = useJobAction();
  const items = ACTIONS[status] ?? [];
  if (!items.length) return null;
  return (
    <div className="space-y-2">
      <div className="flex flex-wrap gap-2">
        {items.map((a) => (
          <Button key={a.action} variant={a.variant ?? "default"} disabled={act.isPending} onClick={() => act.mutate({ id, action: a.action })}>
            {a.label}
          </Button>
        ))}
      </div>
      {act.error && <ErrorState error={act.error instanceof ApiError ? act.error.message : act.error} />}
      {status === "submit_uncertain" && (
        <p className="text-[11px] text-ink-3">Submit was clicked but no confirmation was seen. The agent will not retry this job until you say what happened.</p>
      )}
    </div>
  );
}

export function ScoreBreakdown({ e, score }: { e: Explain; score: number | null }) {
  return (
    <div className="space-y-3">
      <div className="flex items-baseline gap-2">
        <span className="num text-[24px] font-semibold">{num(score)}</span>
        <span className="text-ink-3">/ 100 fit</span>
        {e.priority && <Badge tone="accent">Priority</Badge>}
        {e.eligibility === "uncertain" && <Badge tone="warn">Eligibility unclear</Badge>}
        {e.confidence != null && e.confidence < 0.7 && <Badge tone="neutral">Low confidence</Badge>}
      </div>
      <p className="text-[11px] text-ink-3">How well the posting fits your profile and preferences. It is not a chance of getting an interview.</p>
      {e.components.length > 0 && (
        <div className="space-y-1.5">
          {e.components.map((c) => (
            <div key={c.name} className="grid grid-cols-[130px_1fr_56px] items-center gap-2 text-[11px]">
              <span className="capitalize text-ink-2">{c.name}</span>
              <span className="h-1 overflow-hidden rounded-full bg-line">
                <span className="block h-full rounded-full bg-[linear-gradient(90deg,#ffc38a,#8fc7a8)] opacity-85" style={{ width: `${c.max ? (100 * c.points) / c.max : 0}%` }} />
              </span>
              <span className="num text-right text-ink-2">{num(c.points, c.points % 1 ? 1 : 0)} / {c.max}</span>
            </div>
          ))}
        </div>
      )}
      <KV items={[
        ["Matching", e.matched.length ? <Chips items={e.matched} tone="good" /> : <span className="text-ink-3">—</span>],
        ["Missing", e.missing.length ? <Chips items={e.missing} tone="warn" /> : <span className="text-ink-3">—</span>],
        ...(e.related?.length ? [["Transferable", <Chips key="r" items={e.related} tone="neutral" />] as [string, ReactNode]] : []),
        ...(e.preferred_have?.length ? [["Preferred you have", <Chips key="p" items={e.preferred_have} tone="good" />] as [string, ReactNode]] : []),
        ["Closest experience", e.closest_experience ?? "—"],
        ["Interest", e.interest ?? "—"],
        ["Location", e.location ?? "—"],
        ...(e.rejections.length ? [["Not eligible because", e.rejections.join("; ")] as [string, string]] : []),
        ...(e.uncertain?.length ? [["Check eligibility", e.uncertain.join("; ")] as [string, string]] : []),
        ...(e.conflicts?.length ? [["Outside your preferences", e.conflicts.join("; ")] as [string, string]] : []),
      ]} />
      {e.notes.length > 0 && <ul className="list-disc space-y-0.5 pl-4 text-[11px] text-ink-3">{e.notes.map((n) => <li key={n}>{n}</li>)}</ul>}
    </div>
  );
}

export function Chips({ items, tone }: { items: string[]; tone: "good" | "warn" | "neutral" }) {
  return <span className="flex flex-wrap gap-1">{items.map((s) => <Badge key={s} tone={tone}>{s}</Badge>)}</span>;
}

export function Timeline({ items }: { items: Transition[] }) {
  if (!items.length) return <Empty>No recorded transitions</Empty>;
  return (
    <ol className="space-y-0">
      {items.slice().reverse().map((t) => (
        <li key={t.id} className="grid grid-cols-[110px_1fr] gap-3 border-b border-line/60 py-1.5 text-[12px] last:border-0">
          <span className="num text-[11px] text-ink-3">{datetime(t.ts)}</span>
          <span className="min-w-0">
            <span className="flex flex-wrap items-center gap-1.5">
              {t.from_state && <><span className="text-ink-3">{humanize(t.from_state)}</span><span className="text-ink-3">→</span></>}
              <span className={cx(t.kind === "checkpoint" ? "text-ink-2" : "text-ink")}>{humanize(t.to_state)}</span>
              {t.actor && <Badge>{t.actor}</Badge>}
            </span>
            {t.reason && <span className="block truncate text-[11px] text-ink-3" title={t.reason}>{t.reason}</span>}
          </span>
        </li>
      ))}
    </ol>
  );
}

export function ApplicationPanel({ a, d }: { a: ApplicationView; d: JobDetail }) {
  const open = d.questions.filter((q) => q.status === "open");
  const answers = Object.entries(a.answers ?? {});
  return (
    <div className="space-y-3">
      <KV items={[
        ["Status", <StatusBadge key="s" status={a.status} />],
        ["Attempt", `${a.attempt}${d.job.retry_count ? ` · ${d.job.retry_count} retries` : ""}`],
        ["Current step", a.checkpoint ? humanize(a.checkpoint) : a.finished_at ? "Finished" : "Starting"],
        ["Started", datetime(a.started_at)],
        ["Duration", duration(a.duration_s)],
        ["Fields completed", num(a.fields_completed)],
        ["Unresolved questions", open.length ? `${open.length}` : "None"],
        ["Mode", a.dry_run ? "Dry run (never submitted)" : "Live"],
        ["Platform", a.ats],
        ...(a.error ? [["Failure", <span key="e" className="text-bad-ink">{a.error}</span>] as [string, React.ReactNode]] : []),
        ["Submission evidence", a.confirmation || a.receipt_url || a.screenshot_urls.length ? (
          <span key="ev" className="flex flex-wrap gap-2">
            {a.confirmation && <span className="text-good-ink">{a.confirmation}</span>}
            {a.receipt_url && <a className="text-accent-ink hover:underline" href={a.receipt_url} target="_blank" rel="noreferrer">Receipt</a>}
            {a.screenshot_urls.map((u, i) => <a key={u} className="text-accent-ink hover:underline" href={u} target="_blank" rel="noreferrer">Screenshot {i + 1}</a>)}
          </span>
        ) : <span className="text-ink-3">None recorded</span>],
        ["API usage", `${usd(d.usage.usd)} · ${num(d.usage.calls)} calls · ${num(d.usage.input_tokens + d.usage.output_tokens)} tokens`],
      ]} />
      <Card title={`Generated responses (${answers.length})`} pad={false}>
        {answers.length ? (
          <dl className="divide-y divide-line/60 text-[12px]">
            {answers.map(([q, v]) => (
              <div key={q} className="grid grid-cols-[1fr_1.2fr] gap-3 px-3 py-1.5">
                <dt className="text-ink-2">{q}</dt>
                <dd className="whitespace-pre-wrap break-words">{typeof v === "string" ? v : JSON.stringify(v)}</dd>
              </div>
            ))}
          </dl>
        ) : <Empty>No fields recorded for this attempt</Empty>}
      </Card>
    </div>
  );
}

function Body({ d }: { d: JobDetail }) {
  const [tab, setTab] = useState<"score" | "resume" | "timeline" | "apps" | "questions" | "emails" | "description">(d.application ? "apps" : "score");
  const emails = d.emails ?? [];
  const j = d.job;
  const apps = d.application ? [d.application] : d.applications;
  return (
    <div className="space-y-4">
      <div className="space-y-2">
        <div className="flex flex-wrap items-center gap-2">
          <StatusBadge status={j.status} />
          {j.lifecycle && <Badge>{humanize(j.lifecycle)}</Badge>}
          <Badge>{j.ats}</Badge>
          {j.next_attempt_at && <Badge tone="warn">Retry {datetime(j.next_attempt_at)}</Badge>}
        </div>
        <div className="text-[12px] text-ink-2">
          {j.location || "Location not listed"} · posted {j.posted_at ? datetime(j.posted_at) : "—"} ·{" "}
          <a href={j.apply_url || j.url} target="_blank" rel="noreferrer" className="text-accent-ink hover:underline">Posting ↗</a>
        </div>
        <JobActions id={j.id} status={j.status} />
      </div>
      <Tabs value={tab} onChange={setTab} items={[
        { value: "score", label: "Score" },
        { value: "resume", label: "Résumé" },
        { value: "apps", label: "Applications", count: d.applications.length },
        { value: "timeline", label: "Transitions", count: d.transitions.length },
        { value: "questions", label: "Questions", count: d.questions.length },
        ...(emails.length ? [{ value: "emails" as const, label: "Emails", count: emails.length }] : []),
        { value: "description", label: "Description" },
      ]} />
      {tab === "score" && <ScoreBreakdown e={d.explain} score={j.score} />}
      {tab === "resume" && <ResumeFit jobId={j.id} />}
      {tab === "timeline" && <Timeline items={d.application_transitions ?? d.transitions} />}
      {tab === "apps" && (apps.length ? apps.map((a) => <ApplicationPanel key={a.id} a={a} d={d} />) : <Empty>No application attempts yet</Empty>)}
      {tab === "questions" && (d.questions.length ? (
        <ul className="space-y-2">
          {d.questions.map((q) => (
            <li key={q.id} className="rounded-md border border-line p-2 text-[12px]">
              <div className="flex items-center justify-between gap-2"><span>{q.question}</span>{q.status === "open" ? <Badge tone="warn"><span aria-hidden className="text-[9px]">!</span>Open</Badge> : <Badge tone="good"><span aria-hidden className="text-[9px]">✓</span>Answered</Badge>}</div>
              <div className="mt-1 text-[11px] text-ink-3">{humanize(q.reason)}{q.answer ? ` · answered: ${q.answer}` : ""}</div>
            </li>
          ))}
        </ul>
      ) : <Empty>No questions raised</Empty>)}
      {tab === "emails" && <div className="divide-y divide-line">{emails.map((e) => <EmailRow key={e.id} e={e} showJob={false} />)}</div>}
      {tab === "description" && <pre className="whitespace-pre-wrap font-sans text-[12px] leading-relaxed text-ink-2">{j.description || "No description stored"}</pre>}
    </div>
  );
}

export function JobDrawer({ jobId, appId, onClose }: { jobId?: string | null; appId?: number | null; onClose: () => void }) {
  const job = useJob(appId == null ? jobId ?? null : null);
  const app = useApplication(appId ?? null);
  const q = appId != null ? app : job;
  const open = jobId != null || appId != null;
  const title = q.data ? `${q.data.job.company} — ${q.data.job.title}` : "Loading…";
  return (
    <Drawer open={open} onClose={onClose} title={title}>
      {q.isLoading && <Loading rows={8} />}
      {q.error && <ErrorState error={q.error} />}
      {q.data && <Body key={`${jobId}-${appId}`} d={q.data} />}
    </Drawer>
  );
}
