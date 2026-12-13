import { useAutoSubmit, useSetAutoSubmit } from "../api/queries";
import { cx } from "./ui";

/** Why Auto Submit can't be switched on yet, as a next step rather than a server reason. */
export function unlockHint(reason: string): string {
  if (/no successful dry run/.test(reason)) return "unlocks after one application is filled in dry run";
  if (/daily application limit/.test(reason)) return "to turn it on, set a daily application limit (1–50) in Settings";
  if (/spending limit/.test(reason)) return "to turn it on, set a daily API budget in Settings";
  return `to turn it on: ${reason}`;
}

/** The Auto Submit switch (same switch as the Chrome side panel's). On: an Apply click authorizes that batch to be
 * filled, checked, submitted and verified, with no prompt per application. Off: Apply fills forms only (dry run),
 * and anything already queued is no longer submitted. */
export function AutoSubmitSwitch({ detailed = false }: { detailed?: boolean }) {
  const q = useAutoSubmit();
  const set = useSetAutoSubmit();
  const on = q.data?.auto_submit ?? false;
  const blocked = q.data?.blocked ?? [];
  const forced = q.data?.forced_dry_run ?? false;
  const err = set.error instanceof Error ? set.error.message : null;
  const sub = on
    ? "On · Apply submits each one where automation is allowed"
    : forced ? "Off · dry run was forced when the agent started"
      : blocked.length ? `Off · ${unlockHint(blocked[0]!)}` : "Off · Apply fills forms without submitting";
  return (
    <div className={cx("flex items-center gap-3 rounded-[16px] px-3.5 py-1.5 transition-[background-color,box-shadow] duration-300", on ? "bg-good/[0.12] shadow-[inset_0_0_0_1px_rgb(77_185_141/0.3)]" : "bg-white/[0.04] shadow-[inset_0_0_0_1px_rgb(214_226_250/0.07)]", detailed && "py-3")}>
      <div className="min-w-0 text-[12.5px] leading-tight">
        <div className="font-medium text-ink">Auto Submit</div>
        <div className={cx("text-ink-3", !detailed && "max-w-[300px] truncate", !detailed && !err && "hidden sm:block")} title={sub}>{err ?? sub}</div>
        {detailed && (
          <p className="mt-1.5 max-w-[520px] text-[12px] leading-relaxed text-ink-3">
            With Auto Submit on, pressing Apply (here, in Explore, or in the Chrome side panel) authorizes exactly those
            internships. Before each Submit the agent checks the employer and role, your resume, your profile fields,
            every required field and its written answers, then verifies the confirmation and saves it. CAPTCHAs,
            sign-ins, attestations it has no answer for, assessments and anything uncertain wait for you in Needs
            Attention while the rest continue. Turning it off withdraws anything not yet submitted.
          </p>
        )}
      </div>
      <button role="switch" aria-checked={on} aria-label="Auto Submit" disabled={q.isLoading || set.isPending || (forced && !on)}
        onClick={() => set.mutate(!on)}
        className={cx("relative ml-auto h-[22px] w-[38px] shrink-0 rounded-full transition-[background-color,box-shadow] duration-300 disabled:opacity-40",
          on ? "bg-[linear-gradient(90deg,#8fc7a8,#4db98d)] shadow-[0_0_14px_rgb(77_185_141/0.5)]" : "bg-white/[0.16]")}>
        <span className={cx("absolute left-[3px] top-[3px] size-4 rounded-full bg-white shadow-[0_1px_3px_rgb(0_0_0/0.4)] transition-transform duration-300 ease-[cubic-bezier(0.34,1.56,0.64,1)]", on && "translate-x-4")} />
      </button>
    </div>
  );
}
