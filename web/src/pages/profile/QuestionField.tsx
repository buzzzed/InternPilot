import { useState } from "react";
import { useAnswer } from "../../api/queries";
import type { QuestionGroup } from "../../api/types";
import { Button, cx, ErrorState, Takeoff } from "../../components/ui";

type Q = QuestionGroup["questions"][number];

const REASON: Record<string, { tag: string; help: string }> = {
  attestation: { tag: "Attestation", help: "A personal declaration. Answer only if it is true for you. InternPilot never guesses these." },
  sensitive: { tag: "Personal", help: "A sensitive disclosure. Answer only with what is true for you. InternPilot never infers it." },
  unknown: { tag: "Missing info", help: "Not in your profile yet. Your answer is saved and reused for similar questions." },
  no_matching_option: { tag: "No matching option", help: "None of your saved answers fit the choices this form offers." },
  fill_error: { tag: "Couldn't fill", help: "This field couldn't be filled automatically. Give the exact answer to use." },
  check: { tag: "Check this", help: "InternPilot has an answer but isn't sure of it. Confirm or change it before the application is sent." },
  upload: { tag: "File needed", help: "This form asks for a file InternPilot doesn't have." },
  personal_story: { tag: "Your story", help: "It asks about a personal experience that isn't in your profile, so only you can tell it." },
  ai_restricted: { tag: "Your own writing", help: "This employer asks applicants not to use AI for written answers." },
  writing_unavailable: { tag: "Writer offline", help: "AI writing was unavailable. InternPilot writes this from your verified facts when it's back; nothing is needed from you." },
};

export function QuestionField({ q, count = 1 }: { q: Q; count?: number }) {
  const check = q.reason === "check" && Boolean(q.proposed);
  const [editing, setEditing] = useState(false);
  const [v, setV] = useState("");
  const answer = useAnswer();
  const r = q.suggestion ? { tag: "Profile match", help: q.suggestion.includes("https://")
    ? "Check that both repositories are public before saving." : "Review these project details from your profile." }
    : REASON[q.reason] ?? REASON.unknown!;
  const change = () => { setV(q.options.length && !q.options.includes(q.proposed!) ? "" : q.proposed!); setEditing(true); };
  const submit = () => !answer.isPending && v.trim() && answer.mutate({ id: q.id, answer: v.trim() });
  const field = "h-11 min-w-0 flex-1 rounded-md border border-line-strong bg-panel px-2.5 text-[13px] text-ink outline-none transition-colors placeholder:text-ink-3 hover:bg-white/[0.08] focus:border-champagne/50";
  return (
    <div className="py-3 first:pt-2 last:pb-0">
      <div className="flex flex-wrap items-start justify-between gap-2">
        {check && !editing ? <p id={`q${q.id}-label`} className="text-[13px] text-ink">{q.question}</p>
          : <label htmlFor={`q${q.id}`} className="text-[13px] text-ink">{q.question}</label>}
        <span className={cx("shrink-0 rounded-[7px] border px-2 text-[10.5px] leading-[18px]",
          q.sensitive ? "border-warn/40 text-warn-ink" : "border-line-strong text-ink-3")}>{r.tag}</span>
      </div>
      <p className="mb-2 mt-0.5 text-[12px] text-ink-3">{r.help}</p>
      {count > 1 && <p className="mb-2 text-xs text-ink-2">One answer covers all {count} roles listed here.</p>}
      {q.suggestion && !v && <button type="button" className="mb-2 text-left text-sm text-ink underline underline-offset-4"
        onClick={() => setV(q.suggestion!)}>Use project details</button>}
      {check && !editing ? (
        <div role="group" aria-labelledby={`q${q.id}-label`}>
          <p className="whitespace-pre-line break-words rounded-md border border-line px-2.5 py-2 text-[13px] text-ink">{q.proposed}</p>
          {q.why && q.why.length > 0 && <p className="mt-1.5 text-[12px] text-ink-2">Why it was flagged: {q.why.join(". ")}.</p>}
          <div className="mt-2 flex flex-wrap gap-2">
            <Button variant="accent" disabled={answer.isPending} onClick={() => answer.mutate({ id: q.id, answer: q.proposed! })}>{answer.isPending ? <><Takeoff /> Saving…</> : "Confirm answer"}</Button>
            <Button disabled={answer.isPending} onClick={change}>Change it</Button>
          </div>
        </div>
      ) : <div className="flex items-start gap-2">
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
      </div>}
      {answer.error && <div className="mt-1.5"><ErrorState error={answer.error} /></div>}
    </div>
  );
}
