import { useEffect, useState, type ReactNode } from "react";
import { useNavigate, useSearchParams } from "react-router-dom";
import { ApiError } from "../api/client";
import { useDismissEmail } from "../api/mail";
import { useAnswer, useAttention, useJobAction, useRecovery, useRunRecovery } from "../api/queries";
import type { AttentionJob, MailEmail, QuestionGroup, StopReason } from "../api/types";
import * as Icon from "../components/icons";
import { CompanyLogo, useCompanyName } from "../components/CompanyLogo";
import { CodeChip, EmailRow } from "../components/EmailCard";
import { EmptyState, PageHeader } from "../components/kit";
import { Button, cx, ErrorState, Loading, Takeoff } from "../components/ui";
import { attentionCount } from "../lib/status";

import "../components/departures-table.css";
import "./attention.css";

type Q = QuestionGroup["questions"][number];

const REASON: Record<string, { tag: string; help: string }> = {
  attestation: { tag: "Attestation", help: "A personal declaration. Answer only if it is true for you; InternPilot never guesses these." },
  sensitive: { tag: "Personal", help: "A sensitive disclosure. Answer only with what is true for you; InternPilot never infers it." },
  unknown: { tag: "Missing info", help: "Not in your profile yet. Your answer is saved and reused for similar questions." },
  no_matching_option: { tag: "No matching option", help: "None of your saved answers fit the choices this form offers." },
  fill_error: { tag: "Couldn't fill", help: "This field couldn't be filled automatically. Give the exact answer to use." },
  upload: { tag: "File needed", help: "This form asks for a file InternPilot doesn't have." },
};

function Section({ title, count, children }: { title: string; count: number; children: ReactNode }) {
  if (!count) return null;
  return (
    <section className="attention-board departures-table">
      <h2 className="flex items-center gap-3">{title}<span className="num font-sans text-[12px] text-ink-3">{count}</span></h2>
      <div className="divide-y divide-line">{children}</div>
    </section>
  );
}

/** What stopped it, what the student needs to do, and what happens next (from the server's stop reason). */
function Why({ stop, extra }: { stop: StopReason; extra?: ReactNode }) {
  return (
    <span className="block space-y-0.5">
      <span className="block text-[#ffb5b7]">{stop.why}</span>
      {(stop.need || extra) && <span className="block font-medium text-ink">{stop.need}{extra}</span>}
      {stop.next && <span className="block text-[12.5px] text-ink-3">{stop.next}</span>}
    </span>
  );
}

/** Logo, role and company, with the kind of problem as a small glyph on the logo's corner. */
function Who({ company, title, icon }: { company: string; title: string; icon: ReactNode }) {
  const name = useCompanyName(company);
  return (
    <div className="flex min-w-0 items-center gap-3">
      <span className="relative shrink-0">
        <CompanyLogo company={company} size={40} />
        <span className="absolute -bottom-1 -right-1 flex size-[18px] items-center justify-center rounded-full bg-[#ffafb2] text-[#37232a] [&_svg]:size-[11px]">{icon}</span>
      </span>
      <div className="min-w-0">
        <div className="break-words text-[15px] font-medium tracking-[-0.01em] text-ink">{title}</div>
        <div className="break-words font-mono text-[12px] uppercase text-ink-2">{name}</div>
      </div>
    </div>
  );
}

function Item({ id, icon, company, title, help, children, error }: {
  id: string; icon: ReactNode; company: string; title: string; help: ReactNode; children: ReactNode; error?: unknown;
}) {
  return (
    <div data-job={id} className="attention-row">
      <Who company={company} title={title} icon={icon} />
      <div className="min-w-0 text-sm leading-relaxed text-ink-2">
        {help}
        {error ? <div className="mt-2"><ErrorState error={error instanceof ApiError ? error.message : error} /></div> : null}
      </div>
      <div className="flex flex-wrap items-center gap-2 xl:justify-end">{children}</div>
    </div>
  );
}

function JobItem({ j, kind }: { j: AttentionJob; kind: "authentication" | "verification" | "uncertain" | "failed" }) {
  const act = useJobAction();
  const [opened, setOpened] = useState(false);
  const navigate = useNavigate();
  // Open browser: the agent opens the application in its browser, shown on the next page (on any device).
  const go = (action: string) => act.mutate({ id: j.id, action }, {
    onSuccess: () => { if (action === "human") { setOpened(true); navigate(`/verify/${encodeURIComponent(j.id)}`); } },
  });
  const portal = j.ats && j.ats !== "unknown" ? j.ats[0]!.toUpperCase() + j.ats.slice(1) : "The portal";
  const err = j.last_application?.error;
  const shots = j.last_application?.screenshot_urls ?? [];
  const browser = (
    <Button variant={opened ? "default" : "accent"} disabled={act.isPending} onClick={() => go("human")}>
      <Icon.Window size={13} /> {opened ? "Opening…" : "Open browser"}
    </Button>
  );
  const code = j.code_email?.code ? <span className="ml-1 inline-block align-middle"><CodeChip code={j.code_email.code} /></span> : null;
  const fallback: Record<typeof kind, ReactNode> = {
    authentication: <>{portal} needs you to sign in. Open the browser, sign in yourself, and the application continues from where it stopped. InternPilot never types passwords.</>,
    verification: j.code_email?.code
      ? <>The portal emailed a verification code. Open the browser and type it in yourself: <span className="ml-1 inline-block align-middle"><CodeChip code={j.code_email.code} /></span></>
      : <>A CAPTCHA or human check stopped this form. Complete it in the browser window and the agent finishes the rest. It never bypasses these checks.</>,
    uncertain: <>Submit was clicked, but no confirmation appeared. Check your email or the portal, then say what happened. Until you do, this role is locked against resubmission.</>,
    failed: <>{err ? <span className="text-ink">{err}. </span> : null}Retry it, or open the browser to finish it yourself.</>,
  };
  const help = j.stop?.why ? <Why stop={j.stop} extra={kind === "verification" ? code : null} /> : fallback[kind];
  const icon = { authentication: <Icon.Key />, verification: <Icon.Shield />, uncertain: <Icon.Help />, failed: <Icon.Alert /> }[kind];
  return (
    <Item id={j.id} icon={icon} company={j.company} title={j.title} error={act.error}
      help={<>{help}{opened && kind !== "uncertain" && <span className="mt-1 block text-[12.5px] text-ink">Opening the application in the agent's browser…</span>}
        {shots.length > 0 && <span className="mt-1 flex gap-3 text-[12px]">{shots.map((u, i) => <a key={u} href={u} target="_blank" rel="noreferrer" className="text-ink-3 underline-offset-2 hover:text-ink hover:underline">Screenshot {i + 1}</a>)}</span>}</>}>
      {kind === "uncertain" ? (
        <>
          <Button variant="accent" disabled={act.isPending} onClick={() => go("mark_submitted")}>It was submitted</Button>
          <Button disabled={act.isPending} onClick={() => go("not_submitted")}>Not submitted</Button>
        </>
      ) : kind === "failed" ? (
        <>
          <Button variant="accent" disabled={act.isPending} onClick={() => go("retry")}><Icon.Retry size={13} /> Retry</Button>
          <Button disabled={act.isPending} onClick={() => go("human")}><Icon.Window size={13} /> Open browser</Button>
          <Button variant="ghost" disabled={act.isPending} onClick={() => go("skip")}>Skip</Button>
        </>
      ) : (
        <>
          {browser}
          <Button variant="ghost" disabled={act.isPending} onClick={() => go("skip")}>Skip</Button>
        </>
      )}
    </Item>
  );
}

function QuestionField({ q, count }: { q: Q; count: number }) {
  const [v, setV] = useState("");
  const answer = useAnswer();
  const r = q.suggestion ? { tag: "Profile match", help: q.suggestion.includes("https://")
    ? "Check that both repositories are public before saving." : "Review these project details from your profile." }
    : /in your own words/i.test(q.question) ? { tag: "Personal response", help: "This employer asks for your own words." }
    : REASON[q.reason] ?? REASON.unknown!;
  const submit = () => !answer.isPending && v.trim() && answer.mutate({ id: q.id, answer: v.trim() });
  const field = "h-11 min-w-0 flex-1 rounded-md border border-transparent bg-white/[0.06] px-2.5 text-[13px] text-ink outline-none transition-colors placeholder:text-ink-3 hover:bg-white/[0.08] focus:border-champagne/50";
  return (
    <div className="py-3 first:pt-2 last:pb-0">
      <div className="flex flex-wrap items-start justify-between gap-2">
        <label htmlFor={`q${q.id}`} className="text-[13px] text-ink">{q.question}</label>
        <span className={cx("shrink-0 rounded-[7px] border px-2 text-[10.5px] leading-[18px]",
          q.sensitive ? "border-warn/40 text-warn-ink" : "border-line-strong text-ink-3")}>{r.tag}</span>
      </div>
      <p className="mb-2 mt-0.5 text-[12px] text-ink-3">{r.help}</p>
      {count > 1 && <p className="mb-2 text-xs text-ink-2">One answer covers all {count} roles listed here.</p>}
      {q.suggestion && !v && <button type="button" className="mb-2 text-left text-sm text-ink underline underline-offset-4"
        onClick={() => setV(q.suggestion!)}>Use project details</button>}
      <div className="flex items-start gap-2">
        {q.options.length ? (
          <select id={`q${q.id}`} aria-label={q.question} value={v} onChange={(e) => setV(e.target.value)} className={field}>
            <option value="">Choose…</option>
            {q.options.map((o) => <option key={o} value={o}>{o}</option>)}
          </select>
        ) : q.field_type === "textarea" ? (
          <textarea id={`q${q.id}`} aria-label={q.question} value={v} onChange={(e) => setV(e.target.value)}
            placeholder="Your answer" rows={4} className={cx(field, "min-h-28 resize-y py-2")} />
        ) : (
          <input id={`q${q.id}`} aria-label={q.question} value={v} onChange={(e) => setV(e.target.value)} onKeyDown={(e) => e.key === "Enter" && !e.nativeEvent.isComposing && submit()}
            placeholder="Your answer" className={field} />
        )}
        <Button variant="accent" disabled={!v.trim() || answer.isPending} onClick={submit}>{answer.isPending ? <><Takeoff /> Saving…</> : "Save"}</Button>
      </div>
      {answer.error && <div className="mt-1.5"><ErrorState error={answer.error} /></div>}
    </div>
  );
}

// Collapse identical sets only within the same employer. Keep each role visible and linkable.
function groupedQuestions(groups: QuestionGroup[]) {
  const sets = new Map<string, QuestionGroup[]>();
  for (const group of groups) {
    const key = JSON.stringify([group.company || group.job_id, group.questions.map(q =>
      [q.question, q.field_type, q.options, q.reason, q.suggestion])]);
    const list = sets.get(key) ?? [];
    list.push(group);
    sets.set(key, list);
  }
  return Array.from(sets.values());
}

function QuestionItem({ group }: { group: QuestionGroup[] }) {
  const g = group[0]!;
  return (
    <div data-job={g.job_id} className="attention-row">
      <div>{group.map(role => <div key={role.job_id} data-job={role.job_id} className="mb-2">
        <Who company={role.company} title={role.title} icon={<Icon.Message />} />
      </div>)}</div>
      <div className="min-w-0 xl:col-span-2">
        <div className="text-sm text-ink-2">
          {g.stop?.why ? <Why stop={g.stop} /> : <>{g.questions.length === 1 ? "One question" : `${g.questions.length} questions`} only you can answer. The application resumes by itself once the last one is saved.</>}
        </div>
        <div className="mt-1 divide-y divide-line">{g.questions.map((q) => <QuestionField key={q.id} q={q} count={group.length} />)}</div>
      </div>
    </div>
  );
}

function EmailItem({ e }: { e: MailEmail }) {
  const dismiss = useDismissEmail();
  const help = e.code
    ? "A verification code arrived by email. Type it into the application yourself; InternPilot never enters codes for you."
    : ({ interview: "An interview invitation. Reply from your own mailbox.",
        assessment: "An assessment to complete. Open it from your own mailbox.",
        recruiter_response: "A recruiter wrote to you. Reply from your own mailbox; InternPilot never sends email.",
        needs_attention: "The employer is asking you to do something (a form, a document, an offer). Open it in Outlook.",
      } as Record<string, string>)[e.kind] ?? "Open it in Outlook.";
  return (
    <div data-job={e.job_id ?? undefined} className="px-4 py-3">
      <div className="flex items-start justify-between gap-4">
        <div className="min-w-0 flex-1">
          <EmailRow e={e} className="py-0" />
          <div className="mt-1 text-[12px] text-ink-3">{help}</div>
        </div>
        <Button variant="ghost" disabled={dismiss.isPending} onClick={() => dismiss.mutate(e.id)}>Dismiss</Button>
      </div>
    </div>
  );
}

/** A notification links to /attention?job=<id>: bring that item into view and mark it. */
function useFocusJob(ready: boolean) {
  const [params] = useSearchParams();
  const job = params.get("job");
  useEffect(() => {
    if (!ready || !job) return;
    const el = document.querySelector<HTMLElement>(`[data-job="${CSS.escape(job)}"]`);
    if (!el) return;
    el.scrollIntoView?.({ block: "center" });
    el.classList.add("bg-white/[0.06]");
    const t = setTimeout(() => el.classList.remove("bg-white/[0.06]"), 2500);
    return () => clearTimeout(t);
  }, [ready, job]);
}

/** Older stopped applications InternPilot can safely pick back up itself: re-checks run as dry runs only (any
 * earlier authorization is withdrawn), and anything that may have been submitted is never touched. */
function RecoveryCard() {
  const r = useRecovery();
  const run = useRunRecovery();
  const steps = (r.data?.steps ?? []).filter((s) => s.action !== "person");
  if (!steps.length) return null;
  const rechecks = steps.filter((s) => s.action === "recheck_dry_run").length;
  const tidy = steps.length - rechecks;
  const parts = [rechecks ? `${rechecks} older application${rechecks === 1 ? "" : "s"} can be re-checked as a dry run` : "",
    tidy ? `${tidy} out-of-date question${tidy === 1 ? "" : "s"} can be closed or answered from your profile` : ""].filter(Boolean);
  return (
    <section className="mb-8">
      <h2 className="desk-heading mb-3 flex items-baseline gap-2 px-1 font-sans font-semibold text-[19px] leading-none text-ink">Pick up where it stopped<span className="num font-sans text-[12px] text-ink-3">{steps.length}</span></h2>
      <div className="surface px-4 py-4">
        <div className="text-[15px] leading-relaxed text-ink-2">
          <span className="block text-ink">{parts.join("; ")}.</span>
          <span className="block">Nothing is submitted. A re-check fills the form as a dry run and stops before Submit; you press Apply again to send it. Anything that might already have been submitted stays with you.</span>
        </div>
        <ul className="mt-3 space-y-1.5 text-[12.5px] text-ink-3">
          {steps.slice(0, 8).map((s) => <li key={`${s.job_id}-${s.action}`}><span className="text-ink-2">{s.title}</span> · {s.why}</li>)}
          {steps.length > 8 && <li>and {steps.length - 8} more</li>}
        </ul>
        <div className="mt-3 flex items-center gap-3">
          <Button variant="accent" disabled={run.isPending} onClick={() => run.mutate()}>{run.isPending ? "Working" : "Pick these up"}</Button>
          {run.isSuccess && <span className="text-[12.5px] text-ink-3">Done. Re-checks are running in the background.</span>}
        </div>
        {run.error ? <div className="mt-2"><ErrorState error={run.error instanceof ApiError ? run.error.message : run.error} /></div> : null}
      </div>
    </section>
  );
}

export default function Attention() {
  const a = useAttention();
  useFocusJob(Boolean(a.data));
  if (a.isLoading) return <div className="mx-auto max-w-3xl p-8"><Loading rows={6} /></div>;
  if (a.error) return <div className="mx-auto max-w-3xl p-8"><ErrorState error={a.error} /></div>;
  const d = a.data!;
  const total = attentionCount(d.counts);
  const retrying = d.retries ?? [];
  if (!total && !d.emails?.length) {
    return <><div className="mx-auto max-w-3xl px-4 pt-8 md:px-8"><RecoveryCard /></div><EmptyState title="You're all caught up." icon={<Icon.Check size={20} />}>Nothing needs you right now. Applications keep running in the background.{retrying.length ? ` ${retrying.length} ${retrying.length === 1 ? "is" : "are"} retrying automatically after a temporary portal problem.` : ""}</EmptyState></>;
  }
  return (
    <div className="pb-10">
      <PageHeader title="Needs Attention" sub={`${total} item${total === 1 ? "" : "s"} waiting for you.`} />
      <div className="mx-4 md:mx-8"><RecoveryCard /></div>
      <div className="space-y-4">
      <Section title="Unconfirmed submissions" count={d.uncertain.length}>{d.uncertain.map((j) => <JobItem key={j.id} j={j} kind="uncertain" />)}</Section>
      <Section title="From your email" count={d.emails?.length ?? 0}>{(d.emails ?? []).map((e) => <EmailItem key={e.id} e={e} />)}</Section>
      <Section title="Sign in to continue" count={d.authentication.length}>{d.authentication.map((j) => <JobItem key={j.id} j={j} kind="authentication" />)}</Section>
      <Section title="Complete verification" count={d.verification.length}>{d.verification.map((j) => <JobItem key={j.id} j={j} kind="verification" />)}</Section>
      <Section title="Answer to continue" count={d.questions.length}>{groupedQuestions(d.questions).map(group => <QuestionItem key={group[0]!.job_id} group={group} />)}</Section>

      <Section title="Application failed" count={d.failed.length}>{d.failed.map((j) => <JobItem key={j.id} j={j} kind="failed" />)}</Section>
      <Section title="Retrying automatically" count={retrying.length}>{retrying.map((j) => (
        <div key={j.id} data-job={j.id} className="px-4 py-3">
          <Who company={j.company} title={j.title} icon={<Icon.Retry />} />
          <div className="mt-1.5 pl-[52px] text-[12.5px] text-ink-3">{j.stop ? `${j.stop.why} ${j.stop.next}` : "Retrying automatically."}</div>
        </div>
      ))}</Section>
      </div>
    </div>
  );
}
