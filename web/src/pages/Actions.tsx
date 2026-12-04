import { useState } from "react";
import { useAnswer, useAttention } from "../api/queries";
import type { AttentionJob, QuestionGroup } from "../api/types";
import { JobActions, JobDrawer } from "../components/JobDrawer";
import { Badge, Button, Card, Empty, ErrorState, Input, Loading, PageHeader, StatusBadge, Tabs } from "../components/ui";
import { datetime, humanize, num } from "../lib/format";

type Section = "authentication" | "verification" | "questions" | "uncertain" | "failed" | "retries";

const HELP: Record<Section, string> = {
  authentication: "The portal needs you to sign in. Open a guided session: the agent opens the page in a visible browser and waits while you sign in yourself. It never enters passwords.",
  verification: "A CAPTCHA or other human check blocked the application. Open a guided session and complete it yourself; the agent does not bypass these.",
  questions: "Questions the agent could not answer from verified facts. Answers are saved to your knowledge base and reused; the application resumes when its last question is answered.",
  uncertain: "Submit was clicked but no confirmation was seen. Check your email or the portal, then say what happened. Until then the job is locked against resubmission.",
  failed: "Attempts that exhausted their retries or hit a hard error.",
  retries: "Transient failures waiting for their next attempt (backoff 15, 30, 60 minutes).",
};

function QuestionForm({ q }: { q: QuestionGroup["questions"][number] }) {
  const [v, setV] = useState("");
  const answer = useAnswer();
  const submit = () => v.trim() && answer.mutate({ id: q.id, answer: v.trim() });
  return (
    <div className="space-y-1.5 border-b border-line/60 py-2 last:border-0">
      <div className="flex items-start justify-between gap-3 text-[12px]">
        <span>{q.question}</span>
        <span className="flex shrink-0 gap-1">
          {q.sensitive && <Badge tone="serious" title="Personal attestation or sensitive disclosure">◆ Attestation</Badge>}
          <Badge>{humanize(q.reason)}</Badge>
        </span>
      </div>
      {q.sensitive && <p className="text-[11px] text-ink-3">Answer only with what is true for you. The agent will not guess or infer this.</p>}
      <div className="flex gap-2">
        {q.options.length ? (
          <select aria-label={q.question} value={v} onChange={(e) => setV(e.target.value)} className="h-7 min-w-0 flex-1 rounded-md border border-line-strong bg-canvas px-1.5 text-[12px]">
            <option value="">Choose…</option>
            {q.options.map((o) => <option key={o} value={o}>{o}</option>)}
          </select>
        ) : (
          <Input aria-label={q.question} value={v} onChange={(e) => setV(e.target.value)} onKeyDown={(e) => e.key === "Enter" && submit()} className="min-w-0 flex-1" placeholder="Your answer" />
        )}
        <Button variant="primary" disabled={!v.trim() || answer.isPending} onClick={submit}>Save</Button>
      </div>
      {answer.error && <ErrorState error={answer.error} />}
      {answer.data?.resumed.length ? <p className="text-[11px] text-good-ink">✓ Resumed {answer.data.resumed.length} application(s)</p> : null}
    </div>
  );
}

function JobList({ items, onOpen }: { items: AttentionJob[]; onOpen: (id: string) => void }) {
  if (!items.length) return <Empty>Nothing here</Empty>;
  return (
    <ul className="divide-y divide-line">
      {items.map((j) => (
        <li key={j.id} className="grid gap-2 px-3 py-2.5 md:grid-cols-[1fr_auto]">
          <div className="min-w-0 space-y-1">
            <button className="text-left text-[13px] font-medium hover:text-accent-ink" onClick={() => onOpen(j.id)}>{j.company} — {j.title}</button>
            <div className="flex flex-wrap items-center gap-2 text-[11px] text-ink-3">
              <StatusBadge status={j.status} />
              <span>score {num(j.score)}</span>
              <span>{j.ats}</span>
              {j.retry_count ? <span>{j.retry_count} retries</span> : null}
              {j.next_attempt_at && <span>next attempt {datetime(j.next_attempt_at)}</span>}
              {j.apply_url && <a href={j.apply_url} target="_blank" rel="noreferrer" className="text-accent-ink hover:underline">Posting ↗</a>}
            </div>
            {j.last_application?.error && <div className="text-[11px] text-bad-ink">{j.last_application.error}</div>}
            {j.last_application?.screenshot_urls.length ? (
              <div className="flex gap-2 text-[11px]">
                {j.last_application.screenshot_urls.map((u, i) => <a key={u} href={u} target="_blank" rel="noreferrer" className="text-accent-ink hover:underline">Screenshot {i + 1}</a>)}
              </div>
            ) : null}
          </div>
          <JobActions id={j.id} status={j.status} />
        </li>
      ))}
    </ul>
  );
}

export default function Actions() {
  const a = useAttention();
  const [tab, setTab] = useState<Section>("questions");
  const [open, setOpen] = useState<string | null>(null);
  if (a.isLoading) return <Loading rows={6} />;
  if (a.error) return <ErrorState error={a.error} />;
  const d = a.data!;
  const items: Array<{ value: Section; label: string; count: number }> = [
    { value: "questions", label: "Questions", count: d.counts.questions ?? 0 },
    { value: "authentication", label: "Sign-in required", count: d.counts.authentication ?? 0 },
    { value: "verification", label: "Human verification", count: d.counts.verification ?? 0 },
    { value: "uncertain", label: "Uncertain submissions", count: d.counts.uncertain ?? 0 },
    { value: "failed", label: "Failed", count: d.counts.failed ?? 0 },
    { value: "retries", label: "Scheduled retries", count: d.counts.retries ?? 0 },
  ];
  return (
    <>
      <PageHeader title="Action center" sub="Everything the agent is waiting on you for. Acting here resumes the work without restarting the agent." />
      <Tabs value={tab} onChange={setTab} items={items} />
      <p className="my-2 text-[12px] text-ink-3">{HELP[tab]}</p>
      <Card pad={tab === "questions"}>
        {tab === "questions" ? (
          d.questions.length ? d.questions.map((g) => (
            <div key={g.job_id} className="mb-3 last:mb-0">
              <button onClick={() => setOpen(g.job_id)} className="mb-1 flex items-center gap-2 text-[12px] font-medium hover:text-accent-ink">
                {g.company} — {g.title} <StatusBadge status={g.status} />
              </button>
              {g.questions.map((q) => <QuestionForm key={q.id} q={q} />)}
            </div>
          )) : <Empty>No open questions</Empty>
        ) : <JobList items={d[tab]} onOpen={setOpen} />}
      </Card>
      <JobDrawer jobId={open} onClose={() => setOpen(null)} />
    </>
  );
}
