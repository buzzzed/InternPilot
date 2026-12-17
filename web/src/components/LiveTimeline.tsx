import { useQuery } from "@tanstack/react-query";
import { api } from "../api/client";
import type { LogEvent } from "../api/events.gen";
import { useLiveOr } from "../lib/LiveProvider";
import { ago } from "../lib/format";

// What a person cares about: the agent's own steps, not model bookkeeping or worker housekeeping.
const SHOWN = new Set(["supervisor", "application", "discovery", "matching", "outreach", "mail", "dashboard", "recovery"]);
const LABEL: Record<string, string> = {
  supervisor: "Agent", application: "Applying", discovery: "Finding", matching: "Matching", outreach: "Recruiters",
  mail: "Email", dashboard: "You", recovery: "Recovery",
};
const NONE: LogEvent[] = [];
const STATUS = { live: "Live", connecting: "Connecting", reconnecting: "Reconnecting", stale: "Paused", offline: "Offline" } as const;

export function pick(rows: LogEvent[], n = 8): LogEvent[] {
  const out: LogEvent[] = [];
  const seen = new Set<string>();
  for (let i = rows.length - 1; i >= 0 && out.length < n; i--) {
    const e = rows[i]!;
    if (!SHOWN.has(e.agent) || e.level === "debug" || seen.has(e.message)) continue;
    seen.add(e.message);   // a repeated line ("Daily cap reached") shows once
    out.push(e);
  }
  return out;
}

/** The agent's latest steps as they happen: the live stream, seeded with recent history on first load. */
export function LiveTimeline() {
  const status = useLiveOr((s) => s.status, "offline");
  const live = useLiveOr((s) => s.logs, NONE);
  const seed = useQuery({ queryKey: ["events", 150], queryFn: () => api<LogEvent[]>("/api/events?limit=150"), staleTime: Infinity });
  const merged = [...(Array.isArray(seed.data) ? seed.data : []).filter((e) => !live.some((l) => l.id === e.id)), ...live].sort((a, b) => a.id - b.id);
  const rows = pick(merged);
  return (
    <section aria-label="Live activity" className="rounded-[14px] border border-line p-4">
      <div className="mb-2 flex items-center justify-between">
        <h2 className="text-[14px] font-semibold text-ink">Live activity</h2>
        <span className="flex items-center gap-1.5 text-[12px] text-ink-3">
          <span aria-hidden className={`inline-block h-1.5 w-1.5 rounded-full ${status === "live" ? "bg-good" : "bg-ink-3"}`} />
          {STATUS[status]}
        </span>
      </div>
      {rows.length ? (
        <ol className="space-y-1.5" aria-live="polite">
          {rows.map((e) => (
            <li key={e.id} className="flex gap-3 text-[12.5px]">
              <span className="w-20 shrink-0 text-ink-3">{LABEL[e.agent] ?? e.agent}</span>
              <span className={e.level === "error" ? "text-bad-ink" : e.level === "warn" ? "text-warn-ink" : "text-ink-2"}>{e.message}</span>
              <span className="num ml-auto shrink-0 text-ink-3">{ago(e.ts)}</span>
            </li>
          ))}
        </ol>
      ) : <p className="text-[12.5px] text-ink-3">Nothing yet. The agent's steps appear here as it works.</p>}
    </section>
  );
}
