// How statuses read in the app. The backend keeps its 16 job statuses; people see a handful of plain words, and
// "filled" (a dry run that stopped at Submit) is never confused with "submitted".
import type { CancelResult, JobStatus } from "../api/types";

export type Tone = "neutral" | "accent" | "good" | "info" | "warn" | "bad" | "muted";

export interface StatusView {
  label: string;
  tone: Tone;
}

const VIEW: Record<string, StatusView> = {
  new: { label: "New", tone: "neutral" },
  queued_review: { label: "Not applied", tone: "neutral" },
  queued_auto: { label: "Queued", tone: "accent" },
  applying: { label: "Applying", tone: "accent" },
  retry_scheduled: { label: "Retrying", tone: "accent" },
  cancelling: { label: "Cancelling", tone: "neutral" },
  cancelled: { label: "Cancelled", tone: "muted" },
  running: { label: "Applying", tone: "accent" },
  dry_run_ok: { label: "Filled · not submitted", tone: "info" },
  submitted: { label: "Submitted", tone: "good" },
  needs_input: { label: "Paused", tone: "neutral" },
  needs_human: { label: "Needs you", tone: "warn" },
  needs_login: { label: "Sign-in needed", tone: "warn" },
  submit_uncertain: { label: "Unconfirmed", tone: "warn" },
  failed: { label: "Failed", tone: "bad" },
  skipped: { label: "Low match", tone: "muted" },
  rejected: { label: "Ineligible", tone: "muted" },
  expired: { label: "Closed", tone: "muted" },
  duplicate: { label: "Duplicate", tone: "muted" },
};

export const statusView = (s: string | null | undefined): StatusView =>
  (s && VIEW[s]) || { label: s ? s.replace(/_/g, " ") : "—", tone: "muted" };

// Explore's status filter: a few groups, not 16 states.
export const STATUS_GROUPS: Array<{ value: string; label: string; statuses: JobStatus[] }> = [
  { value: "eligible", label: "All eligible", statuses: ["queued_review", "queued_auto", "applying", "retry_scheduled", "dry_run_ok", "submitted", "needs_input", "needs_human", "needs_login", "submit_uncertain", "failed"] },
  { value: "open", label: "Not applied", statuses: ["queued_review"] },
  { value: "active", label: "Queued or applying", statuses: ["queued_auto", "applying", "retry_scheduled"] },
  { value: "filled", label: "Filled, not submitted", statuses: ["dry_run_ok"] },
  { value: "submitted", label: "Submitted", statuses: ["submitted"] },
  { value: "attention", label: "Needs you", statuses: ["needs_input", "needs_human", "needs_login", "submit_uncertain", "failed"] },
  { value: "low", label: "Low match or ineligible", statuses: ["skipped", "rejected"] },
  { value: "all", label: "Everything", statuses: [] },
];

// What a single Apply button can act on (mirrors APPLY_PICKED in the dashboard API; the server decides).
export const APPLYABLE = new Set<string>(["queued_review", "skipped", "rejected", "failed", "dry_run_ok", "new"]);

// Applied to and not submitted yet: Cancel takes these back (the server decides, against the Submit click itself).
export const CANCELLABLE = new Set<string>(["queued_auto", "applying", "retry_scheduled"]);

/** What Cancel did, in one line. Submit wins if it was clicked first, and then this says so. */
export function cancelNote(r: CancelResult, what = ""): { text: string; ok: boolean } {
  // One job: name it, so a press on the wrong row is noticed at once.
  const late = r.too_late.length, n = r.cancelled.length + r.stopping.length;
  const lateText = late === 1 ? "Submit was already clicked for one, so it can't be cancelled." : `Submit was already clicked for ${late}, so they can't be cancelled.`;
  if (!n) return { ok: false, text: late === 1 ? `Too late to cancel${what && ` ${what}`}: Submit was already clicked.` : late ? lateText : "Nothing to cancel: it had already finished." };
  const done = n === 1 ? (r.stopping.length ? `Cancelling ${what || "this application"}. It won't be submitted.` : `Cancelled ${what || "1 application"}. Nothing was submitted.`)
    : `Cancelled ${n} applications. ${late ? "None of these will be" : "None will be"} submitted.`;
  return { ok: !late, text: late ? `${done} ${lateText}` : done };
}

/** Applications waiting on the person (one per job): human checks, sign-ins and unconfirmed submissions, plus open
 * questions and failures for an account that asked to be asked. The server counts them; older servers did not, so sum as a fallback. */
export function attentionCount(c: Record<string, number> | undefined): number {
  if (!c) return 0;
  if (typeof c.items === "number") return c.items;
  return (c.authentication ?? 0) + (c.verification ?? 0) + (c.questions ?? 0) + (c.uncertain ?? 0) + (c.failed ?? 0);
}
