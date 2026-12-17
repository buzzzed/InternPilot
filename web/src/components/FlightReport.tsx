import { useState } from "react";
import { Link } from "react-router-dom";
import { useQuery } from "@tanstack/react-query";
import { api } from "../api/client";
import { CompanyLogo } from "./CompanyLogo";

export interface FlightReportData {
  hours: number;
  discovered: number; qualified: number;
  top_matches: Array<{ id: string; company: string; title: string; score: number; location: string | null }>;
  submitted: number; prepared: number; failed: number; uncertain: number; needs_review: number;
  recruiters_found: number;
  responses: Partial<Record<"interview" | "assessment" | "recruiter_response" | "rejection" | "status_update", number>>;
  upcoming: Array<{ id: number; kind: string; company: string | null; subject: string | null; received_at: string }>;
  time_saved_minutes: number; time_saved_basis: string;
  next_actions: Array<{ label: string; to: string }>;
}

function hoursLabel(m: number) {
  if (m < 60) return `${m} min`;
  const h = m / 60;
  return `${h % 1 ? h.toFixed(1) : h} h`;
}

/** The Daily Flight Report: what InternPilot did in the last day or week, and what is left for you. */
export function FlightReport() {
  const [hours, setHours] = useState(24);
  const q = useQuery({ queryKey: ["flight-report", hours], queryFn: () => api<FlightReportData>(`/api/flight-report?hours=${hours}`) });
  // A partial or unexpected body (an older server) shows zeros instead of breaking the home page.
  const r = q.data && typeof q.data.discovered === "number"
    ? { ...q.data, responses: q.data.responses ?? {}, top_matches: q.data.top_matches ?? [], next_actions: q.data.next_actions ?? [] }
    : undefined;
  const responses = r ? Object.values(r.responses).reduce((a, b) => a + (b ?? 0), 0) : 0;
  const stats: Array<[string, number | string, string?]> = r ? [
    ["New internships", r.discovered],
    ["Good matches", r.qualified],
    ["Submitted", r.submitted],
    ["Filled for review", r.prepared],
    ["Need you", r.needs_review, r.needs_review ? "/attention" : undefined],
    ["Employer replies", responses],
    ["Recruiters found", r.recruiters_found, r.recruiters_found ? "/outreach" : undefined],
    ["Time saved", hoursLabel(r.time_saved_minutes)],
  ] : [];

  return (
    <section aria-labelledby="flight-report-title" className="mx-4 mb-6 surface px-4 py-4 md:mx-8">
      <div className="mb-3 flex flex-wrap items-center gap-3">
        <h2 id="flight-report-title" className="text-[15px] font-semibold text-ink">Flight report</h2>
        <div role="group" aria-label="Report period" className="ml-auto inline-flex rounded-[8px] bg-white/[0.05] p-0.5">
          {[[24, "Today"], [168, "This week"]].map(([h, label]) => (
            <button key={h} type="button" aria-pressed={hours === h} onClick={() => setHours(h as number)}
              className={`h-7 rounded-[6px] px-3 text-[12.5px] ${hours === h ? "bg-white/[0.12] text-ink" : "text-ink-3 hover:text-ink"}`}>
              {label}
            </button>
          ))}
        </div>
      </div>
      {q.error || (q.data && !r) ? <p role="status" className="text-[13px] text-ink-3">The flight report is unavailable right now.</p>
        : !r ? <div className="h-16" aria-busy="true" />
        : (
          <>
            <dl className="grid grid-cols-2 gap-x-4 gap-y-3 sm:grid-cols-4">
              {stats.map(([label, value, to]) => (
                <div key={label} className="min-w-0">
                  <dt className="truncate text-[11.5px] uppercase tracking-[0.06em] text-ink-3">{label}</dt>
                  <dd className="num text-[20px] font-semibold text-ink">
                    {to ? <Link className="hover:underline" to={to}>{value}</Link> : value}
                  </dd>
                </div>
              ))}
            </dl>
            <p className="mt-2 text-[11.5px] text-ink-3">Time saved assumes {r.time_saved_basis}.</p>
            {(r.top_matches.length > 0 || r.next_actions.length > 0) && (
              <div className="mt-4 grid grid-cols-1 gap-4 md:grid-cols-2">
                {r.top_matches.length > 0 && (
                  <div className="min-w-0">
                    <h3 className="mb-2 text-[12.5px] font-medium text-ink-2">Best new matches</h3>
                    <ul className="grid gap-1.5">
                      {r.top_matches.map((m) => (
                        <li key={m.id}>
                          <Link to={`/explore?company=${encodeURIComponent(m.company)}`} className="flex min-w-0 items-center gap-2 rounded-[8px] px-1.5 py-1 hover:bg-white/[0.05]">
                            <CompanyLogo company={m.company} size={22} />
                            <span className="truncate text-[13px] text-ink">{m.company} · {m.title}</span>
                            <span className="num ml-auto shrink-0 text-[12.5px] text-ink-3">{Math.round(m.score)}</span>
                          </Link>
                        </li>
                      ))}
                    </ul>
                  </div>
                )}
                {r.next_actions.length > 0 && (
                  <div className="min-w-0">
                    <h3 className="mb-2 text-[12.5px] font-medium text-ink-2">Next for you</h3>
                    <ul className="grid gap-1.5">
                      {r.next_actions.map((a) => (
                        <li key={a.label}><Link to={a.to} className="text-[13px] text-ink hover:underline">{a.label} →</Link></li>
                      ))}
                    </ul>
                  </div>
                )}
              </div>
            )}
          </>
        )}
    </section>
  );
}
