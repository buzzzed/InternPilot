import { Bar, BarChart, CartesianGrid, Legend, ResponsiveContainer, Tooltip, XAxis, YAxis } from "recharts";
import { useAnalytics } from "../api/queries";
import { axis, ChartTooltip, legendFormatter, OutcomesChart, RankBars, SERIES } from "../components/charts";
import { Outcomes } from "../components/Outcomes";
import { Card, Empty, ErrorState, Loading, PageHeader, Stat } from "../components/ui";
import { duration, humanize, num, pct, usd } from "../lib/format";

function Table<T extends Record<string, unknown>>({ rows, cols }: { rows: T[]; cols: Array<{ h: string; r: (row: T) => React.ReactNode; right?: boolean }> }) {
  return (
    <table className="w-full text-[12px]">
      <thead><tr className="text-[11px] text-ink-3">{cols.map((c) => <th key={c.h} className={`px-3 py-1.5 font-normal ${c.right ? "text-right" : "text-left"}`}>{c.h}</th>)}</tr></thead>
      <tbody>
        {rows.map((row, i) => (
          <tr key={i} className="border-t border-line/60">
            {cols.map((c) => <td key={c.h} className={`px-3 py-1.5 ${c.right ? "num text-right" : ""}`}>{c.r(row)}</td>)}
          </tr>
        ))}
      </tbody>
    </table>
  );
}

export default function Analytics() {
  const q = useAnalytics();
  if (q.isLoading) return <Loading rows={10} />;
  if (q.error) return <ErrorState error={q.error} />;
  const a = q.data!;
  const attempts = a.outcomes.reduce((s, o) => s + o.count, 0);
  const ok = a.outcomes.filter((o) => o.status === "submitted" || o.status === "dry_run_ok").reduce((s, o) => s + o.count, 0);
  const failed = a.outcomes.filter((o) => o.status === "failed" || o.status === "expired").reduce((s, o) => s + o.count, 0);
  const spendTotal = a.spend_over_time.reduce((s, r) => s + r.usd, 0);
  const spend = a.spend_over_time.map((r) => ({ ...r, day: r.day.slice(5) }));
  const hasScores = a.score_distribution.some((b) => b.eligible || b.ineligible);
  return (
    <>
      <PageHeader title="Analytics" sub="Computed from the database. Charts with no data say so; nothing is estimated or filled in." />
      <div className="grid grid-cols-2 gap-2 md:grid-cols-5">
        <Stat label="Application attempts" value={num(attempts)} />
        <Stat label="Success rate" value={attempts ? pct(ok / attempts) : "—"} sub="Submitted or dry run OK" tone={attempts ? "good" : undefined} />
        <Stat label="Failure rate" value={attempts ? pct(failed / attempts) : "—"} sub="Failed or expired" tone={failed ? "bad" : undefined} />
        <Stat label="API spend" value={usd(spendTotal)} sub={`${num(a.spend_over_time.reduce((s, r) => s + r.calls, 0))} calls`} />
        <Stat label="Cache hit rate" value={pct(a.cache.hit_rate, 1)} sub="LLM responses served from cache" />
      </div>
      <Outcomes />

      <div className="mt-3 grid gap-3 xl:grid-cols-2">
        <Card title="Applications over time · 60 days">
          {a.applications_over_time.length ? <OutcomesChart data={a.applications_over_time} height={230} /> : <Empty>No application attempts yet</Empty>}
        </Card>
        <Card title="Match score distribution">
          {hasScores ? (
            <ResponsiveContainer width="100%" height={230}>
              <BarChart data={a.score_distribution} margin={{ top: 4, right: 4, bottom: 0, left: -18 }} barCategoryGap={2}>
                <CartesianGrid vertical={false} />
                <XAxis dataKey="bin" {...axis} interval={1} />
                <YAxis allowDecimals={false} {...axis} axisLine={false} />
                <Tooltip cursor={{ fill: "#fff7ec0a" }} content={<ChartTooltip />} labelFormatter={(l) => `Score ${l}–${Number(l) + 4}`} />
                <Legend iconType="square" iconSize={8} formatter={legendFormatter} />
                <Bar dataKey="eligible" name="Eligible" stackId="s" fill={SERIES[0]} stroke="#181512" strokeWidth={1} />
                <Bar dataKey="ineligible" name="Filtered out" stackId="s" fill={SERIES[6]} stroke="#181512" strokeWidth={1} radius={[3, 3, 0, 0]} />
              </BarChart>
            </ResponsiveContainer>
          ) : <Empty>No scored jobs yet</Empty>}
        </Card>
        <Card title="Applications by role">
          {a.by_role.length ? <RankBars data={a.by_role} nameKey="role" valueKey="count" /> : <Empty>No applications yet</Empty>}
        </Card>
        <Card title="Applications by company · top 15">
          {a.by_company.length ? <RankBars data={a.by_company} nameKey="company" valueKey="count" /> : <Empty>No applications yet</Empty>}
        </Card>
        <Card title="Completion time">
          {a.completion_times.some((b) => b.count) ? <RankBars data={a.completion_times} nameKey="bin" valueKey="count" height={200} /> : <Empty>No finished attempts yet</Empty>}
        </Card>
        <Card title="Outcomes" pad={false}>
          {a.outcomes.length ? <Table rows={a.outcomes} cols={[
            { h: "Result", r: (o) => humanize(o.status) },
            { h: "Attempts", r: (o) => num(o.count), right: true },
            { h: "Share", r: (o) => pct(o.count / attempts, 1), right: true },
          ]} /> : <Empty>No application attempts yet</Empty>}
        </Card>
        <Card title="API spend per day">
          {spend.length ? (
            <ResponsiveContainer width="100%" height={200}>
              <BarChart data={spend} margin={{ top: 4, right: 4, bottom: 0, left: -6 }}>
                <CartesianGrid vertical={false} />
                <XAxis dataKey="day" {...axis} />
                <YAxis {...axis} axisLine={false} tickFormatter={(v: number) => `$${v.toFixed(2)}`} />
                <Tooltip cursor={{ fill: "#fff7ec0a" }} content={<ChartTooltip format={(v) => usd(v)} />} />
                <Bar dataKey="usd" name="Spend" fill={SERIES[0]} radius={[3, 3, 0, 0]} maxBarSize={22} />
              </BarChart>
            </ResponsiveContainer>
          ) : <Empty>No API calls recorded</Empty>}
        </Card>
        <Card title="Tokens per day">
          {spend.length ? (
            <ResponsiveContainer width="100%" height={200}>
              <BarChart data={spend} margin={{ top: 4, right: 4, bottom: 0, left: 0 }}>
                <CartesianGrid vertical={false} />
                <XAxis dataKey="day" {...axis} />
                <YAxis {...axis} axisLine={false} tickFormatter={(v: number) => (v >= 1000 ? `${Math.round(v / 1000)}k` : String(v))} />
                <Tooltip cursor={{ fill: "#fff7ec0a" }} content={<ChartTooltip format={(v) => num(v)} />} />
                <Legend iconType="square" iconSize={8} formatter={legendFormatter} />
                <Bar dataKey="input" name="Input" stackId="t" fill={SERIES[0]} stroke="#181512" strokeWidth={1} />
                <Bar dataKey="output" name="Output" stackId="t" fill={SERIES[1]} stroke="#181512" strokeWidth={1} radius={[3, 3, 0, 0]} />
              </BarChart>
            </ResponsiveContainer>
          ) : <Empty>No API calls recorded</Empty>}
        </Card>
        <Card title="Tokens by model" pad={false}>
          {a.tokens_by_model.length ? <Table rows={a.tokens_by_model} cols={[
            { h: "Model", r: (m) => m.model },
            { h: "Calls", r: (m) => num(m.calls), right: true },
            { h: "Input", r: (m) => num(m.input_tokens), right: true },
            { h: "Output", r: (m) => num(m.output_tokens), right: true },
            { h: "Spend", r: (m) => usd(m.usd), right: true },
          ]} /> : <Empty>No API calls recorded</Empty>}
        </Card>
        <Card title="Cache by purpose" pad={false}>
          {a.cache.by_purpose.length ? <Table rows={a.cache.by_purpose} cols={[
            { h: "Purpose", r: (p) => humanize(p.purpose) },
            { h: "Calls", r: (p) => num(p.calls), right: true },
            { h: "Cache hits", r: (p) => num(p.cache_hits), right: true },
            { h: "Hit rate", r: (p) => (p.calls ? pct(p.cache_hits / p.calls) : "—"), right: true },
            { h: "Spend", r: (p) => usd(p.usd), right: true },
          ]} /> : <Empty>No API calls recorded</Empty>}
        </Card>
        <Card title="By platform" pad={false}>
          {a.by_platform.length ? <Table rows={a.by_platform} cols={[
            { h: "Platform", r: (p) => p.platform },
            { h: "Attempts", r: (p) => num(p.attempts), right: true },
            { h: "OK", r: (p) => num(p.ok), right: true },
            { h: "Needs you", r: (p) => num(p.needs_you), right: true },
            { h: "Failed", r: (p) => num(p.failed), right: true },
            { h: "Success", r: (p) => pct(p.success_rate), right: true },
            { h: "Avg time", r: (p) => duration(p.avg_s), right: true },
          ]} /> : <Empty>No application attempts yet</Empty>}
        </Card>
        <Card title="Sequential vs concurrent (measured benchmark)" pad={false}>
          {a.concurrency_benchmarks.length ? (
            <>
              <Table rows={a.concurrency_benchmarks} cols={[
                { h: "Run", r: (b) => b.run },
                { h: "Jobs", r: (b) => num(b.jobs), right: true },
                { h: "Wall time", r: (b) => duration(b.wall_s), right: true },
                { h: "Apps / hour", r: (b) => num(b.apps_per_hour), right: true },
                { h: "Peak RSS", r: (b) => `${num(b.peak_rss_mb)} MB`, right: true },
              ]} />
              <p className="border-t border-line px-3 py-1.5 text-[11px] text-ink-3">From docs/benchmarks: simulated portals with 300 ms latency, not live job sites.</p>
            </>
          ) : <Empty>No benchmark results in docs/benchmarks</Empty>}
        </Card>
      </div>
    </>
  );
}
