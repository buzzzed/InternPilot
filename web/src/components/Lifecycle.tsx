import type { LifecycleState, PipelineData } from "../api/types";
import { humanize } from "../lib/format";
import { cx } from "./ui";

// The 17 lifecycle states, laid out left to right in the order a job moves through them.
export const STAGES: Array<{ name: string; states: LifecycleState[] }> = [
  { name: "Intake", states: ["DISCOVERED", "NORMALIZED", "FILTERED", "SCORED", "SKIPPED"] },
  { name: "Queue", states: ["QUEUED", "REVIEW_REQUIRED", "RETRY_SCHEDULED"] },
  { name: "Application", states: ["IN_PROGRESS", "FORM_ANALYSIS", "FORM_COMPLETION", "READY_TO_SUBMIT"] },
  { name: "Blocked on you", states: ["AUTHENTICATION_REQUIRED", "HUMAN_VERIFICATION_REQUIRED"] },
  { name: "Outcome", states: ["SUBMITTED", "VERIFIED", "FAILED"] },
];

const TONE: Partial<Record<LifecycleState, string>> = {
  VERIFIED: "border-l-good", FAILED: "border-l-bad", SUBMITTED: "border-l-serious",
  AUTHENTICATION_REQUIRED: "border-l-serious", HUMAN_VERIFICATION_REQUIRED: "border-l-serious",
  REVIEW_REQUIRED: "border-l-warn", RETRY_SCHEDULED: "border-l-warn",
};

export function LifecycleMap({ data, selected, onSelect }: {
  data: PipelineData; selected: LifecycleState | null; onSelect: (s: LifecycleState | null) => void;
}) {
  const counts = new Map(data.states.map((s) => [s.state, s]));
  const total = data.states.reduce((a, s) => a + s.count, 0);
  return (
    <div className="grid grid-cols-5 gap-2" role="list" aria-label="Lifecycle states">
      {STAGES.map((st) => (
        <div key={st.name} className="min-w-0 space-y-1.5">
          <div className="text-[11px] text-ink-3">{st.name}</div>
          {st.states.map((s) => {
            const n = counts.get(s)?.count ?? 0;
            const cp = counts.get(s)?.checkpoint;
            return (
              <button
                key={s}
                role="listitem"
                onClick={() => onSelect(selected === s ? null : s)}
                aria-pressed={selected === s}
                title={cp ? "Checkpoint inside an application attempt" : undefined}
                className={cx(
                  "flex min-h-8 w-full items-center justify-between gap-2 rounded-md border border-l-2 bg-raised px-2 py-1 text-left text-[12px] leading-tight",
                  TONE[s] ?? "border-l-line-strong",
                  selected === s ? "border-accent" : "border-line hover:border-line-strong",
                  n === 0 && "opacity-50",
                )}
              >
                <span className="min-w-0 break-words">{humanize(s)}{cp && <span className="ml-1 text-[10px] text-ink-3">step</span>}</span>
                <span className="num text-ink-2">{n.toLocaleString()}</span>
              </button>
            );
          })}
        </div>
      ))}
      <div className="col-span-5 text-[11px] text-ink-3">{total.toLocaleString()} jobs. Select a state to see where its jobs came from and went next.</div>
    </div>
  );
}
