// Pure decisions: what the badge shows and which notifications are new. No chrome.* calls, so it is unit-tested.

export type Kind = "verification" | "authentication" | "questions" | "uncertain" | "failed" | "email";

export interface AttentionItem {
  job_id: string;
  kind: Kind;
  email_id?: number; // kind "email": an employer email that asks something of you (from read-only Outlook)
  company: string;
  title: string;
  detail: string;
}

export interface Batch {
  total: number;
  done: number;
  active: number;
  submitted: number;
  filled: number;
  needs_you: number;
  failed: number;
  cancelled?: number;
  started: string | number | null; // ISO time the batch was queued
}

export interface Summary {
  agent_alive: boolean;
  mode: "running" | "paused" | "stopped" | string;
  activity: string;
  live: boolean;
  dry_run: boolean;
  auto_submit?: boolean; // the Auto Submit switch (same as live)
  blocked?: string[]; // why it cannot be turned on now
  forced_dry_run?: boolean;
  available: number;
  attention: { count: number; items: AttentionItem[] };
  batch: Batch;
  last_discovery: number | null;
  dashboard: string;
}

/** What the extension remembers between polls (chrome.storage.local), so a restart never re-notifies. */
export interface Memory {
  seen: string[] | null; // attention keys already notified; null = never polled yet
  batchNotified: string | number | null; // `started` of the last batch whose completion was announced
}

export interface Note {
  id: string; // also encodes where a click goes
  title: string;
  message: string;
  path: string; // dashboard path to open on click
  priority: 0 | 1 | 2;
}

export const HEADLINE: Record<Kind, string> = {
  verification: "Human verification needed",
  authentication: "Sign-in required",
  questions: "Questions need your answers",
  uncertain: "Submission needs confirming",
  failed: "Application failed",
  email: "Email from an employer",
};

export const key = (i: AttentionItem): string => (i.kind === "email" ? `email:${i.email_id}` : `${i.kind}:${i.job_id}`);

// Badge colours from the flight-deck palette (decision 048); text colour is set explicitly so it stays AA on each.
export function badge(s: Summary | null): { text: string; color: string; ink: string; title: string } {
  const off = { text: "off", color: "#343c4e", ink: "#eef2f8" };
  if (!s) return { ...off, title: "InternPilot: not connected" };
  if (!s.agent_alive) return { ...off, title: "InternPilot: agent not running" };
  const n = s.attention.count;
  if (n > 0) return { text: n > 99 ? "99+" : String(n), color: "#e2645c", ink: "#1a0c04", title: `InternPilot: ${n} need${n === 1 ? "s" : ""} you` };
  return { text: "", color: "#7fb0e0", ink: "#0b0e16", title: `InternPilot: ${s.mode}` };
}

/** Notifications for items that appeared since the last poll, and for a batch that just finished. */
export function diff(s: Summary, mem: Memory): { notes: Note[]; mem: Memory } {
  const keys = s.attention.items.map(key);
  const notes: Note[] = [];
  if (mem.seen !== null) {
    const seen = new Set(mem.seen);
    for (const i of s.attention.items) {
      if (seen.has(key(i))) continue;
      notes.push({
        id: `ip|${key(i)}`,
        title: HEADLINE[i.kind],
        message: `${[i.company, i.title].filter(Boolean).join(" · ")}${i.detail ? `\n${i.detail}` : ""}`,
        path: i.kind === "email" ? "/attention" : `/attention?job=${encodeURIComponent(i.job_id)}`,
        priority: i.kind === "failed" || i.kind === "uncertain" ? 1 : 2,
      });
    }
  }
  let batchNotified = mem.batchNotified;
  const b = s.batch;
  if (b.started && b.total > 0 && b.active === 0 && b.done === b.total && b.started !== batchNotified) {
    if (mem.seen !== null) {
      const parts = [
        b.submitted && `${b.submitted} submitted`,
        b.filled && `${b.filled} filled (not submitted)`,
        b.needs_you && `${b.needs_you} need you`,
        b.failed && `${b.failed} failed`,
        b.cancelled && `${b.cancelled} cancelled`,
      ].filter(Boolean);
      notes.push({
        id: `ip|batch:${b.started}`,
        title: "Batch complete",
        message: `${b.total} application${b.total === 1 ? "" : "s"}: ${parts.join(", ") || "done"}`,
        path: "/applications",
        priority: 0,
      });
    }
    batchNotified = b.started;
  }
  // Remember only what is still open: an item that is resolved and comes back later is news again.
  return { notes, mem: { seen: keys, batchNotified } };
}

/** The dashboard path a notification id points to (ids survive a service-worker restart; closures do not). */
export function pathFor(id: string): string {
  const [, rest = ""] = id.split("|");
  if (rest.startsWith("batch:")) return "/applications";
  if (rest.startsWith("email:")) return "/attention";
  const job = rest.split(":").slice(1).join(":");
  return job ? `/attention?job=${encodeURIComponent(job)}` : "/attention";
}

export function progressText(s: Summary): string {
  const b = s.batch;
  if (b.total > 0 && b.active > 0) return `Applying · ${b.done} of ${b.total} done`;
  if (s.activity === "discovering") return "Looking for internships…";
  if (s.activity === "scoring") return "Scoring new internships…";
  if (s.activity === "applying") return "Applying…";
  if (b.total > 0) return `Last batch: ${b.done} of ${b.total} done`;
  return "Idle";
}

export function statusText(s: Summary | null): { label: string; tone: "good" | "warn" | "off" } {
  if (!s) return { label: "Not connected", tone: "off" };
  if (!s.agent_alive) return { label: "Agent not running", tone: "off" };
  if (s.mode === "stopped") return { label: "Stopped", tone: "warn" };
  if (s.mode === "paused") return { label: "Paused", tone: "warn" };
  return { label: s.live ? "Running · Auto Submit" : "Running · dry run", tone: "good" };
}

/** The Auto Submit switch's caption. */
export function autoSubmitText(s: Summary | null): { on: boolean; sub: string; disabled: boolean } {
  if (!s) return { on: false, sub: "Not connected", disabled: true };
  if (s.live) return { on: true, sub: "On · Apply submits each one where automation is allowed", disabled: false };
  const why = s.blocked ?? [];
  if (s.forced_dry_run) return { on: false, sub: "Off · dry run was forced when the agent started", disabled: true };
  if (why.length) return { on: false, sub: `Off · first: ${why[0]}`, disabled: false };
  return { on: false, sub: "Off · Apply fills forms without submitting (dry run)", disabled: false };
}

// ------------------------------------------------------------------ side panel

export interface PanelJob {
  id: string;
  company: string;
  title: string;
  location: string | null;
  score: number | null;
  status: string;
  ats: string | null;
  posted_at: string | null;
  priority: boolean | null;
  cancelling?: boolean; // cancelled while being filled: it stops before Submit
}

export interface CompanyInfo { key: string; name: string; logo: string | null; tile: "none" | "light" | "dark" | null }

export type Posting = { ats: "greenhouse" | "lever" | "ashby"; supported: true } | { ats: "workday"; supported: false };

/** Is this tab an employer posting the backend can add from its public board? Mirrors parse_posting on the server
 * (internpilot/dashboard/imports.py), which has the final say. */
export function postingFromUrl(raw: string | undefined): Posting | null {
  if (!raw) return null;
  let u: URL;
  try { u = new URL(raw); } catch { return null; }
  if (u.protocol !== "https:" && u.protocol !== "http:") return null;
  const host = u.hostname.toLowerCase();
  const parts = u.pathname.split("/").filter(Boolean);
  if (host.endsWith("greenhouse.io")) {
    if (parts.length >= 3 && parts[1] === "jobs" && /^\d+$/.test(parts[2]!)) return { ats: "greenhouse", supported: true };
    if (u.searchParams.get("for") && (u.searchParams.get("token") || u.searchParams.get("gh_jid"))) return { ats: "greenhouse", supported: true };
    return null;
  }
  if (/^jobs(\.eu)?\.lever\.co$/.test(host) && parts.length >= 2) return { ats: "lever", supported: true };
  if (host === "jobs.ashbyhq.com" && parts.length >= 2) return { ats: "ashby", supported: true };
  if (/myworkday(jobs|site)\.com$/.test(host)) return { ats: "workday", supported: false };
  return null;
}

export const ATS_NAME: Record<string, string> = { greenhouse: "Greenhouse", lever: "Lever", ashby: "Ashby", workday: "Workday" };

export function initials(name: string): string {
  const words = name.replace(/[,(].*$/, "").split(/[\s\-_.]+/).filter((w) => /[a-z0-9]/i.test(w));
  if (!words.length) return "?";
  if (words.length === 1) return words[0]!.slice(0, 2).replace(/^./, (c) => c.toUpperCase());
  return (words[0]![0]! + words[1]![0]!).toUpperCase();
}

const STATUS: Record<string, { label: string; tone: "neutral" | "accent" | "good" | "info" | "warn" | "bad" | "muted" }> = {
  queued_review: { label: "Not applied", tone: "neutral" },
  queued_auto: { label: "Queued", tone: "accent" },
  applying: { label: "Applying", tone: "accent" },
  retry_scheduled: { label: "Retrying", tone: "accent" },
  cancelling: { label: "Cancelling", tone: "neutral" },
  dry_run_ok: { label: "Filled · not submitted", tone: "info" },
  submitted: { label: "Submitted", tone: "good" },
  needs_input: { label: "Needs you", tone: "warn" },
  needs_human: { label: "Needs you", tone: "warn" },
  needs_login: { label: "Sign-in needed", tone: "warn" },
  submit_uncertain: { label: "Unconfirmed", tone: "warn" },
  failed: { label: "Failed", tone: "bad" },
};

/** Same words as the dashboard (web/src/lib/status.ts): "filled" never reads as "submitted". */
export const statusLabel = (s: string) => STATUS[s] ?? { label: s.replace(/_/g, " "), tone: "muted" as const };

/** What Apply Selected can act on (mirrors APPLY_PICKED on the server, which decides). */
export const PICKABLE = new Set(["queued_review", "skipped", "rejected", "failed", "dry_run_ok", "new"]);

/** What Cancel can take back (mirrors the dashboard; the server decides). */
export const CANCELLABLE = new Set(["queued_auto", "applying", "retry_scheduled"]);

export interface CancelResult { cancelled: string[]; stopping: string[]; too_late: string[]; not_active: string[] }

export function cancelText(r: CancelResult): { text: string; error: boolean } {
  if (r.cancelled.length) return { text: "Application cancelled. Nothing was submitted.", error: false };
  if (r.stopping.length) return { text: "Cancelling. This application won't be submitted.", error: false };
  if (r.too_late.length) return { text: "Too late to cancel: Submit was already clicked.", error: true };
  return { text: "Nothing to cancel: it had already finished.", error: true };
}

export function queuedText(r: { count: number; already_queued?: number; excluded: Record<string, number>; agent_alive: boolean; live: boolean }): string {
  const left = Object.values(r.excluded).reduce((a, b) => a + b, 0);
  const count = r.count - (r.already_queued ?? 0); // ones queued earlier are not news
  if (!count) return r.count ? "Already queued" : left ? `Nothing to queue: ${left} already applied to or waiting on you` : "Nothing to queue";
  const s = `Queued ${count} application${count === 1 ? "" : "s"}`;
  const how = r.live ? " · Auto Submit on" : " · dry run: forms are filled, never submitted";
  return s + how + (r.agent_alive ? "" : " · start the agent to begin");
}

// ------------------------------------------------------------------ Needs you (side panel)

/** An application paused on something only the person can do. Everything else was filled; the batch moved on. */
export interface NeedsItem {
  job_id: string;
  company: string;
  title: string;
  kind: "verification" | "sign_in";
  challenge: string | null; // e.g. "reCAPTCHA image challenge", "emailed security code"
  stage: "after_submit" | "on_form" | "expected" | null;
  filled: number;
  detail: string;
  code: string | null; // the emailed code, when read-only Outlook found it
}

export interface NeedsState {
  items: NeedsItem[];
  session: string | null; // job id whose verification window is open now
  agent_alive: boolean;
  live: boolean;
  last: { job_id: string; company: string; title: string; status: string; at: number } | null;
}

/** One line on what is waiting and why, in plain words. */
export function needsText(i: NeedsItem): string {
  if (i.kind === "sign_in") return "Sign in once in the window; InternPilot continues by itself";
  const filled = i.filled ? `${i.filled} fields filled` : "Filled";
  if (i.challenge === "emailed security code") return `${filled} · type the emailed code and it submits`;
  if (i.stage === "expected") return `${filled} · this site asks for a CAPTCHA at Submit`;
  if (i.challenge) return `${filled} · ${i.challenge}${i.stage === "after_submit" ? " at Submit" : ""}`;
  return `${filled} · ${i.detail || "human verification"}`;
}

/** The button for one item: what it says and whether it can be pressed now. */
export function verifyButton(i: NeedsItem, s: NeedsState): { label: string; disabled: boolean; open: boolean } {
  if (s.session === i.job_id) return { label: "Open in window", disabled: true, open: true };
  const label = i.kind === "sign_in" ? "Sign in" : "Verify";
  return { label, disabled: !s.agent_alive || (!!s.session && s.session !== i.job_id), open: false };
}

/** What to say once a verification window closes. */
export function sessionDoneText(last: NonNullable<NeedsState["last"]>): { text: string; error: boolean } {
  const who = `${last.company}, ${last.title}`;
  if (last.status === "submitted") return { text: `Submitted and confirmed: ${who}`, error: false };
  if (last.status === "submit_uncertain") return { text: `Sent, but no confirmation appeared for ${who}. Check your email, then mark it in Needs Attention.`, error: true };
  if (last.status === "dry_run_ok") return { text: `Filled (dry run, not submitted): ${who}`, error: false };
  if (last.status === "needs_input") return { text: `${who} has a question for you in Needs Attention`, error: true };
  return { text: `${who} still needs you: the window closed before it was submitted`, error: true };
}
