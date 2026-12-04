import { useVirtualizer } from "@tanstack/react-virtual";
import { useEffect, useMemo, useRef, useState } from "react";
import { useEvents, useMonitor } from "../api/queries";
import type { AttentionJob, EventRow } from "../api/types";
import type { MetricsEvent, WorkersSnapshot } from "../api/events.gen";
import { Badge, Button, Card, cx, Empty, ErrorState, Input, Loading, PageHeader, Select, Stat } from "../components/ui";
import { datetime, duration, num, pct, time } from "../lib/format";
import { useLive } from "../lib/LiveProvider";
import { LOG_LIMIT } from "../lib/live";

type MonitorData = MetricsEvent & {
  recent_errors: EventRow[];
  retries: AttentionJob[];
  config: { workers: number; per_domain_concurrency: number; min_seconds_between: number };
  stream: Record<string, number | string>;
};

const LEVEL_TONE: Record<string, "bad" | "warn" | "neutral" | "info"> = { error: "bad", warn: "warn", info: "neutral", debug: "info" };

function Workers({ w, cfg }: { w: WorkersSnapshot | null; cfg: MonitorData["config"] }) {
  if (!w || !w.running) {
    return <Empty>No worker pool is running. Pool size is {cfg.workers}, {cfg.per_domain_concurrency} per domain.</Empty>;
  }
  const now = Date.now() / 1000;
  return (
    <table className="w-full text-[12px]">
      <thead><tr className="text-left text-[11px] text-ink-3"><th className="px-3 py-1 font-normal">Worker</th><th className="font-normal">Assignment</th><th className="font-normal">Host</th><th className="font-normal">Step</th><th className="px-3 text-right font-normal">Running</th></tr></thead>
      <tbody>
        {w.slots.map((s) => (
          <tr key={s.worker} className="border-t border-line/60">
            <td className="px-3 py-1.5"><span className={cx("mr-1.5 inline-block size-1.5 rounded-full", s.job_id ? "bg-good" : "bg-ink-3")} />#{s.worker}</td>
            <td className="truncate">{s.job_id ? `${s.company} — ${s.title}` : <span className="text-ink-3">idle</span>}</td>
            <td className="text-ink-2">{s.host ?? "—"}</td>
            <td className="text-ink-2">{s.state ?? "—"}</td>
            <td className="num px-3 text-right">{s.started_at ? duration(now - s.started_at) : "—"}</td>
          </tr>
        ))}
      </tbody>
    </table>
  );
}

function LogView() {
  const initial = useEvents(300);
  const live = useLive((s) => s.logs);
  const [level, setLevel] = useState("");
  const [filter, setFilter] = useState("");
  const [follow, setFollow] = useState(true);
  const parent = useRef<HTMLDivElement>(null);

  // History from the database, then everything the stream delivered since. Deduplicated by event id, bounded.
  const rows = useMemo(() => {
    const byId = new Map<number, { id: number; ts: string; level: string; agent: string; job_id: string | null; message: string }>();
    for (const e of [...(initial.data ?? [])].sort((a, b) => a.id - b.id)) byId.set(e.id, e);
    for (const e of live) byId.set(e.id, e);
    let out = [...byId.values()].sort((a, b) => a.id - b.id).slice(-LOG_LIMIT);
    if (level) out = out.filter((e) => e.level === level);
    if (filter) {
      const f = filter.toLowerCase();
      out = out.filter((e) => e.message.toLowerCase().includes(f) || e.agent.includes(f));
    }
    return out;
  }, [initial.data, live, level, filter]);

  const v = useVirtualizer({ count: rows.length, getScrollElement: () => parent.current, estimateSize: () => 22, overscan: 12 });
  useEffect(() => {
    if (follow && rows.length) v.scrollToIndex(rows.length - 1, { align: "end" });
  }, [rows.length, follow, v]);

  return (
    <Card title="Structured log" pad={false} actions={
      <>
        <Input placeholder="Filter" value={filter} onChange={(e) => setFilter(e.target.value)} className="h-6 w-40" aria-label="Filter log" />
        <Select label="Level" value={level} onChange={setLevel} options={[{ value: "", label: "All levels" }, { value: "error", label: "Errors" }, { value: "warn", label: "Warnings" }, { value: "info", label: "Info" }]} />
        <Button size="sm" variant={follow ? "primary" : "default"} onClick={() => setFollow((f) => !f)} aria-pressed={follow}>Follow</Button>
      </>
    }>
      {initial.error && <ErrorState error={initial.error} />}
      <div ref={parent} className="h-[360px] overflow-y-auto font-mono text-[11px]" onWheel={() => setFollow(false)} data-testid="log">
        <div style={{ height: v.getTotalSize(), position: "relative" }}>
          {v.getVirtualItems().map((vi) => {
            const e = rows[vi.index]!;
            return (
              <div key={e.id} className="absolute left-0 flex w-full items-center gap-2 px-3 hover:bg-hover" style={{ height: 22, transform: `translateY(${vi.start}px)` }}>
                <span className="num shrink-0 text-ink-3">{time(e.ts)}</span>
                <span className="w-12 shrink-0"><Badge tone={LEVEL_TONE[e.level] ?? "neutral"}>{e.level}</Badge></span>
                <span className="w-20 shrink-0 truncate text-ink-2">{e.agent}</span>
                <span className="truncate" title={e.message}>{e.message}</span>
              </div>
            );
          })}
        </div>
      </div>
      <div className="border-t border-line px-3 py-1 text-[11px] text-ink-3">{rows.length} lines shown · last {LOG_LIMIT} kept in the browser · sensitive values are redacted by the server</div>
    </Card>
  );
}

export default function Monitor() {
  const m = useMonitor();
  const metrics = useLive((s) => s.metrics);
  if (m.isLoading) return <Loading rows={8} />;
  if (m.error) return <ErrorState error={m.error} />;
  const d = m.data as unknown as MonitorData;
  const cur: MetricsEvent = metrics ?? d; // live metrics every 2 s, falling back to the initial snapshot
  const w = cur.workers;
  const r = cur.resources;
  return (
    <>
      <PageHeader title="Live monitor" sub={`Agent ${cur.agent_alive ? cur.mode : "not running"} · ${cur.activity}${cur.heartbeat_age_s !== null ? ` · heartbeat ${num(cur.heartbeat_age_s)} s ago` : ""}`} />
      <div className="grid grid-cols-2 gap-2 md:grid-cols-4 xl:grid-cols-8">
        <Stat label="Active workers" value={w?.running ? `${w.busy} / ${w.workers}` : "—"} sub={w?.running ? `${pct(w.utilization)} utilization` : "Pool idle"} />
        <Stat label="Queue depth" value={num(cur.queue_depth)} sub="Queued for auto-apply" />
        <Stat label="Completed (this run)" value={num(w?.completed ?? null)} sub={w?.crashed ? `${w.crashed} crashed` : "No crashes"} tone={w?.crashed ? "bad" : undefined} />
        <Stat label="Agent CPU" value={r.cpu_percent === null ? "—" : `${num(r.cpu_percent, 1)}%`} sub="Agent process, one core = 100%" />
        <Stat label="Agent memory" value={r.rss_mb === null ? "—" : `${num(r.rss_mb)} MB`} sub="Resident set" />
        <Stat label="Browsers" value={num(r.browser_processes)} sub={`${num(r.browser_rss_mb)} MB · ${num(r.browser_cpu_percent, 1)}% CPU`} />
        {r.same_process
          ? <Stat label="Dashboard" value="In agent" sub="Included in the agent figures" tone="muted" />
          : <Stat label="Dashboard" value={r.dashboard_rss_mb === null ? "—" : `${num(r.dashboard_rss_mb)} MB`} sub={`${num(r.dashboard_cpu_percent ?? null, 1)}% CPU`} />}
        <Stat label="Stream clients" value={num(cur.subscribers)} sub={`cursor ${String(d.stream.cursor ?? "—")}`} />
      </div>
      <div className="mt-3 grid gap-3 xl:grid-cols-[minmax(0,3fr)_minmax(0,2fr)]">
        <Card title="Workers" pad={false}><Workers w={w} cfg={d.config} /></Card>
        <Card title="Per-domain concurrency">
          {w && Object.keys(w.domains).length ? (
            <ul className="space-y-1 text-[12px]">
              {Object.entries(w.domains).map(([host, n]) => (
                <li key={host} className="flex items-center gap-2">
                  <span className="w-40 truncate text-ink-2">{host}</span>
                  <span className="h-1.5 flex-1 overflow-hidden rounded-sm bg-raised"><span className="block h-full bg-accent" style={{ width: `${(100 * n) / d.config.per_domain_concurrency}%` }} /></span>
                  <span className="num w-10 text-right">{n}/{d.config.per_domain_concurrency}</span>
                </li>
              ))}
            </ul>
          ) : <Empty>No domains in use. Limit {d.config.per_domain_concurrency} per domain, {d.config.min_seconds_between}s between starts.</Empty>}
        </Card>
      </div>
      <div className="mt-3"><LogView /></div>
      <div className="mt-3 grid gap-3 xl:grid-cols-2">
        <Card title="Recent errors and warnings" pad={false}>
          {d.recent_errors.length ? (
            <ul className="max-h-64 divide-y divide-line/60 overflow-y-auto text-[12px]">
              {d.recent_errors.map((e) => (
                <li key={e.id} className="px-3 py-1.5">
                  <div className="flex items-center gap-2 text-[11px] text-ink-3"><Badge tone={LEVEL_TONE[e.level] ?? "neutral"}>{e.level}</Badge>{e.agent}<span className="num">{datetime(e.ts)}</span></div>
                  <div className="mt-0.5 break-words">{e.message}</div>
                </li>
              ))}
            </ul>
          ) : <Empty>No recent errors</Empty>}
        </Card>
        <Card title="Scheduled retries" pad={false}>
          {d.retries.length ? (
            <ul className="divide-y divide-line/60 text-[12px]">
              {d.retries.map((j) => (
                <li key={j.id} className="flex items-center justify-between gap-2 px-3 py-1.5">
                  <span className="truncate">{j.company} — {j.title}</span>
                  <span className="num shrink-0 text-ink-2">try {(j.retry_count ?? 0) + 1} · {datetime(j.next_attempt_at)}</span>
                </li>
              ))}
            </ul>
          ) : <Empty>No retries scheduled</Empty>}
        </Card>
      </div>
    </>
  );
}
