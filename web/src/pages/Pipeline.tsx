import { useMemo, useState } from "react";
import { useApplications, usePipeline } from "../api/queries";
import type { AppRow, LifecycleState } from "../api/types";
import { DataTable, Pager, type Column } from "../components/DataTable";
import { JobDrawer } from "../components/JobDrawer";
import { LifecycleMap } from "../components/Lifecycle";
import { Badge, Card, Empty, ErrorState, Loading, PageHeader, Select, StatusBadge } from "../components/ui";
import { ago, datetime, duration, humanize, num } from "../lib/format";
import { useLive } from "../lib/LiveProvider";

const APP_STATUSES = ["running", "submitted", "dry_run_ok", "needs_input", "needs_human", "needs_login", "uncertain", "failed", "expired"];

export default function Pipeline() {
  const p = usePipeline();
  const [state, setState] = useState<LifecycleState | null>(null);
  const [status, setStatus] = useState("");
  const [offset, setOffset] = useState(0);
  const [openApp, setOpenApp] = useState<number | null>(null);
  const apps = useApplications(status ? [status] : [], offset, 100);
  const live = useLive((s) => s.transitions);

  const edges = useMemo(() => {
    const e = p.data?.edges ?? [];
    const f = state ? e.filter((x) => x.from_state === state || x.to_state === state) : e;
    return f.slice().sort((a, b) => b.n - a.n).slice(0, 40);
  }, [p.data, state]);

  const columns = useMemo<Column<AppRow>[]>(() => [
    { key: "id", header: "#", width: "52px", render: (r) => <span className="num text-ink-3">{r.id}</span> },
    { key: "company", header: "Company", width: "minmax(110px,1fr)", render: (r) => <span className="font-medium">{r.company ?? "—"}</span> },
    { key: "title", header: "Position", width: "minmax(160px,2fr)", render: (r) => r.title ?? "—" },
    { key: "status", header: "Result", width: "120px", render: (r) => <StatusBadge status={r.status} /> },
    { key: "step", header: "Step", width: "120px", render: (r) => <span className="text-ink-2">{r.checkpoint ? humanize(r.checkpoint) : r.finished_at ? "Done" : "—"}</span> },
    { key: "attempt", header: "Try", width: "40px", align: "right", render: (r) => r.attempt },
    { key: "dur", header: "Duration", width: "72px", align: "right", render: (r) => duration(r.duration_s) },
    { key: "mode", header: "Mode", width: "60px", render: (r) => r.dry_run ? <Badge tone="info">Dry</Badge> : <Badge tone="bad">Live</Badge> },
    { key: "started", header: "Started", width: "96px", render: (r) => <span className="num text-ink-2">{datetime(r.started_at)}</span> },
    { key: "error", header: "Failure", width: "minmax(120px,1.4fr)", render: (r) => <span className="text-bad-ink" title={r.error ?? ""}>{r.error ?? ""}</span> },
  ], []);

  if (p.isLoading) return <Loading rows={8} />;
  if (p.error) return <ErrorState error={p.error} />;
  return (
    <>
      <PageHeader title="Application pipeline" sub="17-state lifecycle. Counts come from the database; transitions are validated and recorded." />
      <div className="grid gap-3 xl:grid-cols-[minmax(0,3fr)_minmax(0,2fr)]">
        <Card title="Lifecycle"><LifecycleMap data={p.data!} selected={state} onSelect={setState} /></Card>
        <Card title={state ? `Transitions through ${humanize(state)}` : "Most common transitions"} pad={false}>
          {edges.length ? (
            <table className="w-full text-[12px]">
              <tbody>
                {edges.map((e) => (
                  <tr key={`${e.from_state}-${e.to_state}`} className="border-b border-line/60 last:border-0">
                    <td className="px-3 py-1 text-ink-2">{humanize(e.from_state)}</td>
                    <td className="text-ink-3">→</td>
                    <td className="px-3 py-1">{humanize(e.to_state)}</td>
                    <td className="num px-3 py-1 text-right">{num(e.n)}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          ) : <Empty>No recorded transitions</Empty>}
        </Card>
      </div>
      <Card className="mt-3" title="Live transitions" pad={false}>
        {live.length ? (
          <ul className="max-h-40 divide-y divide-line/60 overflow-y-auto text-[12px]">
            {live.slice(-50).reverse().map((t) => (
              <li key={t.id} className="flex items-center gap-2 px-3 py-1">
                <span className="num w-16 shrink-0 text-[11px] text-ink-3">{ago(t.ts)}</span>
                <span className="text-ink-3">{t.from_state ? humanize(t.from_state) : "—"} →</span>
                <StatusBadge status={t.to_state} />
                {t.actor && <Badge>{t.actor}</Badge>}
                <span className="truncate text-ink-3">{t.reason}</span>
              </li>
            ))}
          </ul>
        ) : <Empty>Waiting for transitions. Earlier history is in each application's timeline.</Empty>}
      </Card>
      <Card className="mt-3" pad={false} title="Applications" actions={
        <Select label="Result" value={status} onChange={(v) => { setStatus(v); setOffset(0); }}
          options={[{ value: "", label: "All results" }, ...APP_STATUSES.map((s) => ({ value: s, label: humanize(s) }))]} />
      }>
        {apps.error && <ErrorState error={apps.error} />}
        <DataTable label="Applications" rows={apps.data?.items ?? []} columns={columns} rowKey={(r) => r.id} onRowClick={(r) => setOpenApp(r.id)} height={480}
          empty={<Empty>No application attempts yet</Empty>} />
        {apps.data && <Pager offset={offset} limit={100} total={apps.data.total} onChange={setOffset} />}
      </Card>
      <JobDrawer appId={openApp} onClose={() => setOpenApp(null)} />
    </>
  );
}
