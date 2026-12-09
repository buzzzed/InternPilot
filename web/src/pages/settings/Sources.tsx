import { useQuery, useQueryClient } from "@tanstack/react-query";
import { useState } from "react";
import { api, post } from "../../api/client";
import { useDiscovery } from "../../api/queries";
import type { Employer, Page } from "../../api/types";
import { useDebounced } from "../Explore";
import { Dot } from "../../components/kit";
import { Button, cx, ErrorState, Loading } from "../../components/ui";
import { ago } from "../../lib/format";

// Where internships come from: every employer is read directly from its own public job board. Failing sources show
// here, so stale data is never presented as current.

const ATS_NAME: Record<string, string> = { greenhouse: "Greenhouse", lever: "Lever", ashby: "Ashby", smartrecruiters: "SmartRecruiters" };

function Stat({ k, v, tone }: { k: string; v: string | number; tone?: "warn" }) {
  return (
    <div>
      <div className={cx("num text-[22px] font-medium tracking-[-0.03em]", tone === "warn" ? "text-warn-ink" : "text-ink")}>{v}</div>
      <div className="text-[12px] text-ink-3">{k}</div>
    </div>
  );
}

function AddCompany() {
  const qc = useQueryClient();
  const [query, setQuery] = useState("");
  const [busy, setBusy] = useState(false);
  const [msg, setMsg] = useState<{ ok: boolean; text: string } | null>(null);
  return (
    <form className="px-5 py-4" onSubmit={async (e) => {
      e.preventDefault();
      setBusy(true); setMsg(null);
      try {
        const r = await post<{ added: boolean; name: string; ats: string; internships: number; new: number }>("/api/employers", { query });
        setMsg({ ok: true, text: `${r.added ? "Now watching" : "Already watching"} ${r.name} on ${ATS_NAME[r.ats] ?? r.ats}: ${r.internships} open internship${r.internships === 1 ? "" : "s"}${r.new ? `, ${r.new} new in Explore` : ""}.` });
        setQuery("");
        void qc.invalidateQueries({ queryKey: ["employers"] });
        void qc.invalidateQueries({ queryKey: ["discovery"] });
        void qc.invalidateQueries({ queryKey: ["explorer"] });
      } catch (x) { setMsg({ ok: false, text: x instanceof Error ? x.message : String(x) }); } finally { setBusy(false); }
    }}>
      <div className="text-[14px] text-ink">Add a company</div>
      <p className="mt-1 text-[12.5px] leading-relaxed text-ink-2">
        Type its name, or paste a link to any of its job postings. InternPilot finds its public job board, checks that it answers, and
        watches it from then on.
      </p>
      <div className="mt-3 flex gap-2">
        <input value={query} onChange={(e) => setQuery(e.target.value)} placeholder="Company name or job link" aria-label="Company name or job link"
          className="h-9 min-w-0 flex-1 rounded-[10px] border border-transparent bg-white/[0.06] px-3 text-[13px] text-ink outline-none placeholder:text-ink-3 focus:border-white/25" />
        <Button variant="primary" type="submit" disabled={busy || query.trim().length < 2}>{busy ? "Looking…" : "Add"}</Button>
      </div>
      {msg && <div className={cx("mt-2 text-[12.5px]", msg.ok ? "text-good-ink" : "text-bad-ink")}>{msg.text}</div>}
    </form>
  );
}

function EmployerRow({ e }: { e: Employer }) {
  const qc = useQueryClient();
  const [busy, setBusy] = useState(false);
  const failing = (e.failures ?? 0) > 0;
  const tone = !e.enabled ? "muted" : failing ? "warn" : e.last_success_at ? "good" : "muted";
  return (
    <div className="flex items-center gap-3 px-5 py-2.5 text-[13px]">
      <Dot tone={tone} />
      <div className="min-w-0 flex-1">
        <div className="truncate text-ink">{e.name}</div>
        <div className="truncate text-[12px] text-ink-3">
          {ATS_NAME[e.ats] ?? e.ats} · {e.token}
          {e.origin === "user" ? " · added by you" : e.origin === "config" ? " · from your settings" : ""}
          {!e.enabled ? ` · off${e.last_error ? `: ${e.last_error}` : ""}` : failing ? ` · failing (${e.failures}×): ${e.last_error ?? ""}` : ""}
        </div>
      </div>
      <div className="hidden w-28 text-right text-[12px] text-ink-3 sm:block">{e.internships ?? 0} internship{e.internships === 1 ? "" : "s"}</div>
      <div className="hidden w-24 text-right text-[12px] text-ink-3 sm:block" title={e.last_success_at ?? ""}>{e.last_success_at ? ago(e.last_success_at) : "not read yet"}</div>
      <button disabled={busy} onClick={async () => {
        setBusy(true);
        try { await post(`/api/employers/${e.id}`, { enabled: !e.enabled }); void qc.invalidateQueries({ queryKey: ["employers"] }); }
        finally { setBusy(false); }
      }} className="h-7 shrink-0 rounded-[8px] bg-white/[0.06] px-2.5 text-[12px] text-ink-2 transition-colors hover:bg-white/[0.1] hover:text-ink">
        {e.enabled ? "Turn off" : "Turn on"}
      </button>
    </div>
  );
}

export default function Sources() {
  const d = useDiscovery();
  const [text, setText] = useState("");
  const q = useDebounced(text);
  const [problems, setProblems] = useState(false);
  const list = useQuery({
    queryKey: ["employers", q, problems],
    queryFn: () => api<Page<Employer>>(`/api/employers?limit=200&problems=${problems}&q=${encodeURIComponent(q)}`),
  });
  if (d.isLoading) return <Loading rows={6} />;
  if (d.error) return <ErrorState error={d.error} />;
  const s = d.data!;
  const run = s.last_run;
  const c = s.community;
  return (
    <div className="space-y-8">
      <div>
        <h2 className="text-[20px] font-medium tracking-[-0.03em]">Internship sources</h2>
        <p className="mt-1.5 max-w-2xl text-[13.5px] leading-relaxed text-ink-2">
          InternPilot reads each employer's own public job board (Greenhouse, Lever, Ashby, SmartRecruiters) every {s.interval_minutes} minutes for
          employers with open internships, and less often for quiet ones. It runs on the server, so it keeps going when your computer is off.
          No Runway account or subscription is needed.
        </p>
      </div>

      <section className="rounded-[14px] border border-line bg-white/[0.02] p-5">
        <div className="grid grid-cols-2 gap-5 sm:grid-cols-4">
          <Stat k="employers watched" v={s.directory.employers.toLocaleString()} />
          <Stat k="with open internships" v={s.directory.with_internships.toLocaleString()} />
          <Stat k="last successful update" v={s.last_success ? ago(s.last_success) : "never"} tone={!s.last_success ? "warn" : undefined} />
          <Stat k="sources failing now" v={s.directory.failing} tone={s.directory.failing ? "warn" : undefined} />
        </div>
        <div className="mt-4 border-t border-line pt-3 text-[12.5px] leading-relaxed text-ink-2">
          {s.progress?.running
            ? <>Running now: {s.progress.phase}{s.progress.total ? ` (${s.progress.done}/${s.progress.total})` : ""}, {s.progress.new} new so far.</>
            : run ? <>Last pass {ago(run.finished)}: {run.boards} employer boards read in {Math.round(run.seconds)}s · {run.fetched.toLocaleString()} internship postings checked · {run.new} new · {run.changed} updated · {run.expired} closed · {run.board_errors + run.errors} source error{run.board_errors + run.errors === 1 ? "" : "s"}.</>
              : "No pass has run yet."}
          {s.mode === "paused" && " Applying is paused; finding internships continues."}
        </div>
      </section>

      <section className="divide-y divide-line rounded-[14px] border border-line bg-white/[0.02]">
        <div className="px-5 py-4">
          <div className="flex items-center gap-2 text-[14px] text-ink">Community internship list
            <span className="flex items-center gap-1.5 text-[12px] text-ink-3"><Dot tone={!c.enabled ? "muted" : c.error ? "warn" : "good"} />
              {!c.enabled ? "off" : c.error ? "failing" : c.last_read ? `read ${ago(c.last_read)}` : "not read yet"}</span>
          </div>
          <p className="mt-1 text-[12.5px] leading-relaxed text-ink-2">
            The MIT-licensed list at github.com/vanshb03/Summer2027-Internships. It's used to discover more employers: when a listing links to a
            job board with a public API, that employer is added above and read directly. Listings on systems without one (Workday, iCIMS,
            company sites) are kept with the employer's own link.
            {c.stats && ` ${c.stats.listings.toLocaleString()} open listings, ${c.stats.boards.toLocaleString()} employer boards, ${c.stats.postings.toLocaleString()} direct-link postings.`}
            {c.error && <span className="text-warn-ink"> Last error: {c.error}</span>}
          </p>
        </div>
        <AddCompany />
      </section>

      <section className="rounded-[14px] border border-line bg-white/[0.02]">
        <div className="flex flex-wrap items-center gap-2 border-b border-line px-5 py-3">
          <div className="mr-auto text-[14px] text-ink">Employers</div>
          <input value={text} onChange={(e) => setText(e.target.value)} placeholder="Search employers" aria-label="Search employers"
            className="h-8 w-56 rounded-[8px] border border-transparent bg-white/[0.06] px-2.5 text-[13px] text-ink outline-none placeholder:text-ink-3 focus:border-white/25" />
          <button onClick={() => setProblems((v) => !v)} aria-pressed={problems}
            className={cx("h-8 rounded-[8px] px-2.5 text-[12.5px] transition-colors", problems ? "bg-white/[0.12] text-ink" : "bg-white/[0.06] text-ink-2 hover:text-ink")}>
            Problems only
          </button>
        </div>
        {list.isLoading ? <div className="p-5"><Loading rows={6} /></div> : list.error ? <div className="p-5"><ErrorState error={list.error} /></div> : (
          <div className="max-h-[560px] divide-y divide-line overflow-y-auto">
            {list.data!.items.length === 0
              ? <div className="px-5 py-6 text-[13px] text-ink-3">{problems ? "No failing sources." : "No employers match."}</div>
              : list.data!.items.map((e) => <EmployerRow key={e.id} e={e} />)}
          </div>
        )}
        {list.data && list.data.total > list.data.items.length && (
          <div className="border-t border-line px-5 py-2.5 text-[12px] text-ink-3">Showing {list.data.items.length} of {list.data.total.toLocaleString()}. Search to find others.</div>
        )}
      </section>
    </div>
  );
}
