import { Link } from "react-router-dom";
import { useAttention, useOverview } from "../api/queries";
import { OutcomesChart } from "../components/charts";
import { Card, Empty, ErrorState, Loading, PageHeader, Stat, StatusBadge } from "../components/ui";
import { ago, duration, humanize, num, usd } from "../lib/format";
import { useLive } from "../lib/LiveProvider";

export default function Overview() {
  const q = useOverview();
  const att = useAttention();
  const transitions = useLive((s) => s.transitions);
  if (q.isLoading) return <Loading rows={8} />;
  if (q.error) return <ErrorState error={q.error} />;
  const o = q.data!;
  const c = att.data?.counts ?? {};
  const waiting = [
    ["Sign-ins", c.authentication], ["Verification", c.verification], ["Questions", c.questions],
    ["Uncertain submissions", c.uncertain], ["Failed", c.failed],
  ].filter(([, n]) => n) as Array<[string, number]>;
  return (
    <>
      <PageHeader title="Overview" sub={`Agent ${o.agent_alive ? o.mode : "not running"} · ${humanize(o.activity)}`} />
      <div className="grid grid-cols-2 gap-2 md:grid-cols-4 xl:grid-cols-7">
        <Stat label="Discovered" value={num(o.discovered)} sub={`${num(o.eligible)} eligible`} />
        <Stat label="Verified submissions" value={num(o.verified)} tone={o.verified ? "good" : undefined} sub={`${num(o.dry_run_ready)} dry runs OK`} />
        <Stat label="In progress" value={num(o.in_progress)} sub={`${num(o.review_queue)} in review queue`} />
        <Stat label="Awaiting verification" value={num(o.awaiting_verification)} tone={o.awaiting_verification ? "warn" : undefined} sub="Submit clicked, unconfirmed" />
        <Stat label="Failed" value={num(o.failed)} tone={o.failed ? "bad" : undefined} sub={`${num(o.retry_scheduled)} retries scheduled`} />
        <Stat label="Avg match score" value={o.avg_match_score === null ? "—" : num(o.avg_match_score, 1)} sub="Eligible jobs" />
        <Stat label="Uptime" value={o.uptime_s === null ? "—" : duration(o.uptime_s)} tone={o.agent_alive ? undefined : "muted"} sub={o.agent_alive ? "Heartbeat current" : "No heartbeat"} />
        <Stat label="Applications / hour" value={num(o.applications_per_hour, 2)} sub={`${num(o.applications_last_24h)} in last 24 h`} />
        <Stat label="Avg application time" value={duration(o.avg_application_s)} sub={`${num(o.application_samples)} samples`} />
        <Stat label="API spend (total)" value={usd(o.total_usd)} sub={`${num(o.total_tokens)} tokens`} />
        <Stat label="Spend today" value={usd(o.today_usd)} sub={`of ${usd(o.budget_usd)} daily limit`} tone={o.today_usd > o.budget_usd * 0.8 ? "warn" : undefined} />
        <Stat label="Cost per verified" value={usd(o.usd_per_verified)} sub={o.verified ? "API spend ÷ verified" : "No verified submissions"} />
      </div>
      <div className="mt-3 grid gap-3 xl:grid-cols-[minmax(0,2fr)_minmax(0,1fr)]">
        <Card title="Daily application activity · 30 days">
          {o.daily.length ? <OutcomesChart data={o.daily} height={220} /> : <Empty>No application attempts in the last 30 days</Empty>}
        </Card>
        <div className="space-y-3">
          <Card title="Waiting on you" actions={<Link to="/actions" className="text-[11px] text-accent-ink hover:underline">Action center →</Link>}>
            {waiting.length ? (
              <ul className="space-y-1 text-[12px]">
                {waiting.map(([k, n]) => (
                  <li key={k} className="flex justify-between"><span className="text-ink-2">{k}</span><span className="num">{n}</span></li>
                ))}
              </ul>
            ) : <Empty>Nothing needs you</Empty>}
          </Card>
          <Card title="Recent transitions" pad={false}>
            {transitions.length ? (
              <ul className="max-h-[188px] divide-y divide-line/60 overflow-y-auto text-[12px]">
                {transitions.slice(-30).reverse().map((t) => (
                  <li key={t.id} className="flex items-center gap-2 px-3 py-1.5">
                    <span className="num w-14 shrink-0 text-[11px] text-ink-3">{ago(t.ts)}</span>
                    <StatusBadge status={t.to_state} />
                    <span className="truncate text-ink-3" title={t.reason ?? ""}>{t.reason}</span>
                  </li>
                ))}
              </ul>
            ) : <Empty>Transitions appear here as they happen</Empty>}
          </Card>
        </div>
      </div>
    </>
  );
}
