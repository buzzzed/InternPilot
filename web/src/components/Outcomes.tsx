import { useQuery } from "@tanstack/react-query";
import { api } from "../api/client";
import { num, pct } from "../lib/format";
import { Card, Empty, Stat } from "./ui";

interface Rates { applications: number; responses: number; interviews: number; response_rate: number | null; interview_rate: number | null; thin: boolean }
export interface OutcomesView {
  totals: Rates & { offers: number; rejections: number };
  by_resume: Array<Rates & { resume: string }>;
  by_score: Array<Rates & { band: string }>;
  by_platform: Array<Rates & { platform: string }>;
  outreach: { companies_messaged: number; replied: number; reply_rate: number | null; thin: boolean };
  latency_hours: { median: number | null; n: number };
  days_to_first_reply: { median: number | null; n: number };
  min_n: number;
}

function Rows<T extends Rates>({ rows, label }: { rows: T[]; label: keyof T }) {
  return (
    <table className="w-full text-[12px]">
      <thead><tr className="text-[11px] text-ink-3">
        {["", "Applied", "Replies", "Interviews"].map((h, i) => <th key={h || "k"} className={`px-3 py-1.5 font-normal ${i ? "text-right" : "text-left"}`}>{h}</th>)}
      </tr></thead>
      <tbody>
        {rows.map((r) => (
          <tr key={String(r[label])} className="border-t border-line/60">
            <td className="px-3 py-1.5">{String(r[label])}{r.thin && <span className="ml-1.5 text-ink-3">(too few to compare)</span>}</td>
            <td className="num px-3 py-1.5 text-right">{num(r.applications)}</td>
            <td className="num px-3 py-1.5 text-right">{pct(r.response_rate)}</td>
            <td className="num px-3 py-1.5 text-right">{pct(r.interview_rate)}</td>
          </tr>
        ))}
      </tbody>
    </table>
  );
}

/** What happened after applications went out: replies, interviews, and what made a difference. */
export function Outcomes({ compact = false }: { compact?: boolean }) {
  const q = useQuery({ queryKey: ["outcomes"], queryFn: () => api<OutcomesView>("/api/outcomes"), staleTime: 60_000 });
  const o = q.data;
  if (!o?.totals) return null;   // nothing yet, or an older server without /api/outcomes
  const t = o.totals;
  if (compact && t.applications === 0) return null;
  return (
    <section className={compact ? "shrink-0 space-y-2 px-4 pb-4 md:px-8" : "mt-3 space-y-3"} aria-label="After you apply">
      <div className="grid grid-cols-2 gap-2 md:grid-cols-5">
        <Stat label="Submitted" value={num(t.applications)} sub="Each job once" />
        <Stat label="Employer replies" value={pct(t.response_rate)} sub={`${num(t.responses)} jobs`} />
        <Stat label="Interviews and assessments" value={pct(t.interview_rate)} sub={`${num(t.interviews)} jobs · ${num(t.offers)} offers`} tone={t.interviews ? "good" : undefined} />
        <Stat label="Found to submitted" value={o.latency_hours.median == null ? "—" : `${o.latency_hours.median} h`} sub="Median" />
        <Stat label="Recruiter replies" value={pct(o.outreach.reply_rate)} sub={`${num(o.outreach.replied)} of ${num(o.outreach.companies_messaged)} companies messaged`} />
      </div>
      {compact ? null : t.applications === 0 ? <Empty>Outcomes appear once applications are submitted and employers write back.</Empty> : (
        <div className="grid gap-3 xl:grid-cols-3">
          <Card title="By résumé" pad={false}><Rows rows={o.by_resume} label="resume" /></Card>
          <Card title="By match score" pad={false}><Rows rows={o.by_score} label="band" /></Card>
          <Card title="By portal" pad={false}><Rows rows={o.by_platform} label="platform" /></Card>
        </div>
      )}
      {!compact && <p className="text-[12px] text-ink-3">Counted from employer emails matched to each job. Groups under {o.min_n} applications are marked too few to compare.</p>}
    </section>
  );
}
