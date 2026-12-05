// Pure decisions: what the badge shows and which notifications are new. No chrome.* calls, so it is unit-tested.

export type Kind = "verification" | "authentication" | "questions" | "uncertain" | "failed";

export interface AttentionItem {
  job_id: string;
  kind: Kind;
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
  started: string | number | null; // ISO time the batch was queued
}

export interface Summary {
  agent_alive: boolean;
  mode: "running" | "paused" | "stopped" | string;
  activity: string;
  live: boolean;
  dry_run: boolean;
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
};

export const key = (i: AttentionItem): string => `${i.kind}:${i.job_id}`;

export function badge(s: Summary | null): { text: string; color: string; title: string } {
  if (!s) return { text: "off", color: "#6a6a73", title: "InternPilot: not connected" };
  if (!s.agent_alive) return { text: "off", color: "#6a6a73", title: "InternPilot: agent not running" };
  const n = s.attention.count;
  if (n > 0) return { text: n > 99 ? "99+" : String(n), color: "#e5484d", title: `InternPilot: ${n} need${n === 1 ? "s" : ""} you` };
  return { text: "", color: "#4c8dff", title: `InternPilot: ${s.mode}` };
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
        message: `${i.company} · ${i.title}${i.detail ? `\n${i.detail}` : ""}`,
        path: `/attention?job=${encodeURIComponent(i.job_id)}`,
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
  return { label: s.live ? "Running · live" : "Running · dry run", tone: "good" };
}
