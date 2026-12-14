import { useMemo, useState } from "react";
import { useNavigate } from "react-router-dom";
import { useCompanies } from "../api/queries";
import type { CompanyRow } from "../api/types";
import { CompanyLogo } from "../components/CompanyLogo";
import * as Icon from "../components/icons";
import { EmptyState, PageHeader } from "../components/kit";
import { Badge, cx } from "../components/ui";
import { industryLabel, ROLES, useDebounced } from "./Explore";

// How an employer is monitored. "Unsupported" is never shown as zero openings: we can't see them.
const STATUS: Record<CompanyRow["status"], { label: string; tone: "good" | "neutral" | "warn" | "info"; hint: string }> = {
  monitored: { label: "Monitored", tone: "good", hint: "Read directly from the employer's own job board" },
  verified_none: { label: "No internships now", tone: "neutral", hint: "Read successfully; it lists no internships right now" },
  unavailable: { label: "Temporarily unavailable", tone: "warn", hint: "The last reads failed; postings found earlier are kept" },
  pending: { label: "Being added", tone: "neutral", hint: "Supported; its first full read is queued" },
  unsupported: { label: "Not monitored", tone: "neutral", hint: "Its careers site can't be read automatically. Open it directly." },
  supplemental: { label: "Third-party only", tone: "info", hint: "Known from public internship lists, not verified with the employer" },
};
const DISCIPLINES = ROLES.filter(([v]) => ["", "software", "electrical", "mechanical", "aerospace", "civil", "chemical", "biomedical", "industrial",
  "manufacturing", "materials", "environmental", "nuclear"].includes(v));

function ago(iso: string | null): string {
  if (!iso) return "";
  const m = Math.max(0, (Date.now() - new Date(iso).getTime()) / 60000);
  return m < 60 ? `${Math.round(m)} min ago` : m < 48 * 60 ? `${Math.round(m / 60)} h ago` : `${Math.round(m / 1440)} days ago`;
}

export default function Companies() {
  const [text, setText] = useState("");
  const [industry, setIndustry] = useState("");
  const [status, setStatus] = useState("");
  const [discipline, setDiscipline] = useState("");
  const q = useDebounced(text);
  const res = useCompanies({ q, industry, status, discipline: discipline || undefined, limit: 500 });
  const nav = useNavigate();
  const items = res.data?.items ?? [];
  const facets = res.data?.facets;
  const industries = useMemo(() => Object.entries(facets?.industry ?? {}).sort((a, b) => b[1] - a[1]), [facets]);
  const sel = "h-8 shrink-0 rounded-[7px] border border-transparent bg-white/[0.05] pl-3.5 text-[13px] text-ink-2 shadow-[inset_0_0_0_1px_rgb(214_226_250/0.06)] outline-none hover:bg-white/[0.08] focus:border-champagne/50";
  return (
    <div className="flex h-full min-h-0 flex-col">
      <PageHeader title="Companies" sub={res.data ? `${res.data.total} employers · ${facets?.status.monitored ?? 0} monitored directly` : "Employers InternPilot watches"} />
      <div className="flex min-w-0 items-center gap-2 overflow-x-auto px-4 pb-3 md:px-8">
        <label className="relative flex h-8 w-64 shrink-0 items-center">
          <Icon.Search size={14} className="pointer-events-none absolute left-3.5 text-ink-3" />
          <input aria-label="Search companies" placeholder="Search companies" value={text} onChange={(e) => setText(e.target.value)}
            className="h-full w-full rounded-[7px] border border-transparent bg-white/[0.05] pl-9 pr-3 text-[13px] text-ink shadow-[inset_0_0_0_1px_rgb(214_226_250/0.07)] outline-none placeholder:text-ink-3 focus:border-champagne/50" />
        </label>
        <select aria-label="Industry" value={industry} onChange={(e) => setIndustry(e.target.value)} className={sel}>
          <option value="">All industries</option>
          {industries.map(([i, n]) => <option key={i} value={i}>{industryLabel(i)} ({n})</option>)}
        </select>
        <select aria-label="Field" value={discipline} onChange={(e) => setDiscipline(e.target.value)} className={sel}>
          {DISCIPLINES.map(([v, l]) => <option key={v} value={v}>{v ? l : "All fields"}</option>)}
        </select>
        <select aria-label="Monitoring" value={status} onChange={(e) => setStatus(e.target.value)} className={sel}>
          <option value="">Any status</option>
          {Object.entries(STATUS).map(([k, v]) => <option key={k} value={k}>{v.label} ({facets?.status[k] ?? 0})</option>)}
        </select>
      </div>
      <div className="min-h-0 flex-1 overflow-y-auto px-4 pb-24 md:px-8">
        {res.isSuccess && !items.length && <EmptyState title="No companies match">Try another name or clear the filters.</EmptyState>}
        <ul className="grid grid-cols-1 gap-2 sm:grid-cols-2 xl:grid-cols-3">
          {items.map((c) => {
            const st = STATUS[c.status];
            const canOpen = c.open > 0;
            return (
              <li key={c.name}>
                <div className={cx("glass flex h-full items-start gap-3 rounded-[18px] p-3.5", canOpen && "cursor-pointer hover:bg-white/[0.06]")}
                  role={canOpen ? "link" : undefined} tabIndex={canOpen ? 0 : undefined}
                  onClick={() => canOpen && nav(`/explore?company=${encodeURIComponent(c.name)}`)}
                  onKeyDown={(e) => { if (canOpen && e.key === "Enter") nav(`/explore?company=${encodeURIComponent(c.name)}`); }}>
                  <CompanyLogo company={c.name} size={36} />
                  <div className="min-w-0 flex-1">
                    <div className="flex items-baseline justify-between gap-2">
                      <span className="truncate text-[14px] text-ink">{c.name}</span>
                      {c.status === "unsupported"
                        ? <span className="shrink-0 text-[12px] text-ink-3">—</span>
                        : <span className="num shrink-0 text-[13px] text-ink">{c.open} open</span>}
                    </div>
                    <div className="mt-0.5 truncate text-[12px] text-ink-3">{[c.industry && industryLabel(c.industry), c.platform !== "unknown" && c.platform].filter(Boolean).join(" · ")}</div>
                    <div className="mt-2 flex flex-wrap items-center gap-1.5">
                      <Badge tone={st.tone} title={c.limitations || st.hint}>{st.label}</Badge>
                      {c.last_verified_at && <span className="text-[11px] text-ink-3">checked {ago(c.last_verified_at)}</span>}
                      {(c.university_url || c.careers_url) && (
                        <a href={c.university_url || c.careers_url} target="_blank" rel="noopener noreferrer" onClick={(e) => e.stopPropagation()}
                          className="text-[11px] text-champagne hover:underline">Careers site</a>
                      )}
                    </div>
                  </div>
                </div>
              </li>
            );
          })}
        </ul>
      </div>
    </div>
  );
}
