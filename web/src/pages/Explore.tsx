import { useQuery, useQueryClient } from "@tanstack/react-query";
import { useVirtualizer } from "@tanstack/react-virtual";
import { useEffect, useMemo, useRef, useState, type CSSProperties } from "react";
import { api, post } from "../api/client";
import { useApply, useApplyPreview, useControl, useExplorer, useJob, type ApplyTarget, type ExplorerParams } from "../api/queries";
import { AutoSubmitSwitch } from "../components/AutoSubmit";
import type { ApplyResult, JobRow, Overview } from "../api/types";
import * as Icon from "../components/icons";
import { CompanyLogo, useCompanyName } from "../components/CompanyLogo";
import { EmptyState, PageHeader, Popover, Score, Status } from "../components/kit";
import { ScoreBreakdown } from "../components/JobDrawer";
import { Button, cx, Drawer, ErrorState, Loading } from "../components/ui";
import { date } from "../lib/format";
import { APPLYABLE, STATUS_GROUPS, statusView } from "../lib/status";

const LIMIT = 200;
const ROW = 64;

export function useDebounced<T>(value: T, ms = 220): T {
  const [v, setV] = useState(value);
  useEffect(() => {
    const t = setTimeout(() => setV(value), ms);
    return () => clearTimeout(t);
  }, [value, ms]);
  return v;
}

export function posted(iso: string | null | undefined, now = Date.now()): string {
  if (!iso) return "—";
  const t = Date.parse(iso);
  if (Number.isNaN(t)) return "—";
  const d = Math.floor((now - t) / 86_400_000);
  if (d <= 0) return "Today";
  if (d < 30) return `${d}d ago`;
  return date(iso);
}

function excludedNote(r: ApplyResult): string {
  const n = Object.values(r.excluded).reduce((a, b) => a + b, 0);
  if (!n) return "";
  const parts = Object.entries(r.excluded).map(([k, v]) => `${v} ${statusView(k).label.toLowerCase()}`);
  return ` · left out ${parts.join(", ")}`;
}

function Toolbar({ text, setText, group, setGroup, minScore, setMinScore, ats, setAts, platforms }: {
  text: string; setText: (v: string) => void; group: string; setGroup: (v: string) => void; minScore: string;
  setMinScore: (v: string) => void; ats: string; setAts: (v: string) => void; platforms: string[];
}) {
  const ref = useRef<HTMLInputElement>(null);
  useEffect(() => {
    const h = (e: KeyboardEvent) => {
      if ((e.key === "/" || (e.key === "k" && (e.metaKey || e.ctrlKey))) && document.activeElement?.tagName !== "INPUT") {
        e.preventDefault();
        ref.current?.focus();
      }
    };
    window.addEventListener("keydown", h);
    return () => window.removeEventListener("keydown", h);
  }, []);
  const sel = "h-8 rounded-[8px] border border-transparent bg-white/[0.06] px-2.5 text-[13px] text-ink-2 outline-none transition-colors hover:bg-white/[0.08] hover:text-ink focus:border-white/25";
  return (
    <div className="flex min-w-0 flex-1 items-center gap-2">
      <label className="relative flex h-8 w-80 items-center">
        <Icon.Search size={14} className="pointer-events-none absolute left-2.5 text-ink-3" />
        <input ref={ref} aria-label="Search" placeholder="Search company, role, location" value={text} onChange={(e) => setText(e.target.value)}
          className="h-full w-full rounded-[8px] border border-transparent bg-white/[0.06] pl-8 pr-7 text-[13px] text-ink outline-none transition-colors placeholder:text-ink-3 hover:bg-white/[0.08] focus:border-white/25 focus:bg-white/[0.08]" />
        {text
          ? <button aria-label="Clear search" onClick={() => setText("")} className="absolute right-2 text-ink-3 hover:text-ink"><Icon.X size={12} /></button>
          : <kbd className="pointer-events-none absolute right-2.5 font-mono text-[10.5px] text-ink-3">/</kbd>}
      </label>
      <select aria-label="Status" value={group} onChange={(e) => setGroup(e.target.value)} className={sel}>
        {STATUS_GROUPS.map((g) => <option key={g.value} value={g.value}>{g.label}</option>)}
      </select>
      <select aria-label="Minimum match" value={minScore} onChange={(e) => setMinScore(e.target.value)} className={sel}>
        <option value="">Any match</option>
        <option value="60">60+ match</option>
        <option value="70">70+ match</option>
        <option value="80">80+ match</option>
      </select>
      {platforms.length > 1 && (
        <select aria-label="Platform" value={ats} onChange={(e) => setAts(e.target.value)} className={sel}>
          <option value="">All platforms</option>
          {platforms.map((p) => <option key={p} value={p}>{p[0]!.toUpperCase() + p.slice(1)}</option>)}
        </select>
      )}
    </div>
  );
}

const COLS = "28px minmax(260px,3fr) minmax(140px,1.2fr) 112px 84px 180px 84px";
// Phones: select, company and role, match. Location, posted, status and the row's Apply appear from md up.
const GRID = "[grid-template-columns:28px_minmax(0,1fr)_72px] md:[grid-template-columns:var(--cols)]";
const WIDE = "hidden md:block";

function Header({ sort, onSort, allChecked, someChecked, onAll }: {
  sort: { key: string; desc: boolean }; onSort: (k: string) => void; allChecked: boolean; someChecked: boolean; onAll: () => void;
}) {
  const b = (key: string, label: string) => (
    <button onClick={() => onSort(key)} aria-sort={sort.key === key ? (sort.desc ? "descending" : "ascending") : undefined}
      className={cx("label inline-flex items-center gap-1 transition-colors hover:text-ink", sort.key === key && "!text-ink-2")}>
      {label}{sort.key === key && <Icon.Sort desc={sort.desc} />}
    </button>
  );
  const h = (key: string, label: string, className?: string) => <div role="columnheader" className={cx("min-w-0", className)}>{b(key, label)}</div>;
  return (
    <div role="row" className={cx("sticky top-0 z-10 grid h-9 items-center border-b border-line bg-canvas px-4 md:px-8", GRID)} style={{ "--cols": COLS } as CSSProperties}>
      <div role="columnheader" className="flex items-center">
        <input type="checkbox" aria-label="Select all on this page" checked={allChecked}
          ref={(el) => { if (el) el.indeterminate = someChecked && !allChecked; }} onChange={onAll} />
      </div>
      <div role="columnheader" className="flex min-w-0 items-center gap-3 md:pl-[52px]">{b("company", "Company")}<span className="label">/</span>{b("title", "Role")}</div>
      {h("location", "Location", WIDE)}
      {h("score", "Match")}
      {h("posted_at", "Posted", WIDE)}
      {h("status", "Status", WIDE)}
      <div role="columnheader" className={WIDE} />
    </div>
  );
}

function Row({ r, checked, onCheck, onOpen, onApply, pending }: {
  r: JobRow; checked: boolean; onCheck: () => void; onOpen: () => void; onApply: () => void; pending: boolean;
}) {
  const canApply = APPLYABLE.has(r.status);
  const name = useCompanyName(r.company);
  return (
    <div role="row" onClick={onOpen}
      className={cx("group grid h-full cursor-default items-center border-b border-line px-4 text-[14px] transition-colors duration-150 md:px-8", GRID,
        checked ? "bg-white/[0.06]" : "hover:bg-white/[0.04]")}
      style={{ "--cols": COLS } as CSSProperties}>
      <div role="cell" className="flex items-center" onClick={(e) => e.stopPropagation()}>
        <input type="checkbox" aria-label={`Select ${name} ${r.title}`} checked={checked} onChange={onCheck} />
      </div>
      <div role="cell" className="flex min-w-0 items-center gap-3 pr-2 md:pr-4">
        <CompanyLogo company={r.company} size={40} />
        <div className="min-w-0">
          <div className="truncate font-medium tracking-[-0.01em] text-ink" title={r.title}>{r.title}</div>
          <div className="mt-0.5 flex min-w-0 items-center gap-1.5 text-[13px] text-ink-2">
            <span className="truncate">{name}</span>
            {r.priority && <span className="shrink-0 rounded-full bg-white/[0.1] px-1.5 text-[10.5px] font-medium leading-[17px] text-ink">Top match</span>}
          </div>
        </div>
      </div>
      <div role="cell" className={cx("min-w-0 truncate pr-3 text-ink-2", WIDE)}>{r.location || (r.remote ? "Remote" : "—")}</div>
      <div role="cell"><Score v={r.score} /></div>
      <div role="cell" className={cx("num text-ink-3", WIDE)} title={r.posted_at ?? r.discovered_at ?? ""}>{posted(r.posted_at ?? r.discovered_at)}</div>
      <div role="cell" className={cx("min-w-0 truncate", WIDE)}><Status s={r.status} /></div>
      <div role="cell" className="hidden justify-end md:flex" onClick={(e) => e.stopPropagation()}>
        {canApply && (
          <button onClick={onApply} disabled={pending}
            className="h-7 rounded-[8px] bg-white/[0.08] px-3 text-[12px] font-medium text-ink opacity-0 transition-[opacity,background-color] duration-150 hover:bg-white/[0.14] focus:opacity-100 group-hover:opacity-100 disabled:opacity-40">
            Apply
          </button>
        )}
      </div>
    </div>
  );
}

function SheetCompany({ company }: { company: string }) {
  return <div className="mt-0.5 text-[13px] text-ink-2">{useCompanyName(company)}</div>;
}

function JobSheet({ id, onClose, onApply, applying }: { id: string | null; onClose: () => void; onApply: (id: string) => void; applying: boolean }) {
  const q = useJob(id);
  const j = q.data?.job;
  return (
    <Drawer open={id !== null} onClose={onClose} width={580} title={j ? <SheetCompany company={j.company} /> : "Loading…"}>
      {q.isLoading && <Loading rows={8} />}
      {q.error && <ErrorState error={q.error} />}
      {q.data && j && (
        <div className="space-y-5">
          <div>
            <div className="flex items-start gap-3.5">
              <CompanyLogo company={j.company} size={48} />
              <div className="min-w-0">
                <h2 className="text-[18px] font-medium leading-snug tracking-[-0.025em]">{j.title}</h2>
                <SheetCompany company={j.company} />
              </div>
            </div>
            <div className="mt-3 flex flex-wrap items-center gap-x-3 gap-y-1 text-[12.5px] text-ink-3">
              <span>{j.location || "Location not listed"}</span>
              <span>Posted {posted(j.posted_at ?? j.discovered_at)}</span>
              <span className="capitalize">{j.ats}</span>
              <Status s={j.status} />
            </div>
            <div className="mt-3 flex gap-2">
              {APPLYABLE.has(j.status) && <Button variant="primary" disabled={applying} onClick={() => onApply(j.id)}>Apply</Button>}
              <a href={j.apply_url || j.url} target="_blank" rel="noreferrer"
                className="inline-flex h-8 items-center gap-1 rounded-[8px] bg-white/[0.08] px-3 text-[13px] font-medium text-ink transition-colors hover:bg-white/[0.13]">
                Open posting <Icon.ArrowUpRight size={12} />
              </a>
            </div>
          </div>
          <section>
            <h3 className="label mb-2.5">Why it matches</h3>
            <ScoreBreakdown e={q.data.explain} score={j.score} />
          </section>
          <section>
            <h3 className="label mb-2.5">Description</h3>
            <p className="whitespace-pre-wrap text-[13px] leading-relaxed text-ink-2">{j.description || "No description stored."}</p>
          </section>
        </div>
      )}
    </Drawer>
  );
}

/** Looks for new postings and scores them. Never applies: only what you queue gets applied to. */
export function RefreshButton({ onDone }: { onDone: (msg: string) => void }) {
  const qc = useQueryClient();
  const control = useControl();
  const [since, setSince] = useState<number | null>(null); // last_discovery when the button was pressed
  const ov = useQuery({ queryKey: ["overview"], queryFn: () => api<Overview>("/api/overview"), refetchInterval: since !== null ? 1500 : false });
  const d = ov.data;
  const working = since !== null || control.isPending;

  useEffect(() => {
    if (since === null || !d) return;
    if ((d.last_discovery ?? 0) > since) {
      setSince(null);
      void qc.invalidateQueries({ queryKey: ["explorer"] });
      void qc.invalidateQueries({ queryKey: ["apply-preview"] });
      onDone("Internships refreshed");
    } else if (d.mode === "stopped") {
      setSince(null);
      onDone("Refresh needs the agent: it was stopped. Resume it from the Agent menu.");
    }
  }, [d, since, qc, onDone]);

  const start = () => {
    if (d && !d.agent_alive) { onDone("The agent isn't running, so it can't look for internships right now."); return; }
    if (d?.mode === "stopped") { onDone("The agent is stopped. Resume it from the Agent menu to refresh."); return; }
    const base = d?.last_discovery ?? 0;
    control.mutate("discover", { onSuccess: () => setSince(base), onError: (e) => onDone(e instanceof Error ? e.message : String(e)) });
  };

  return (
    <Button disabled={working} onClick={start} title="Look for new internships and score them. Nothing is applied to.">
      <Icon.Retry size={13} className={cx(working && "animate-spin")} />
      {working ? (d?.activity === "scoring" ? "Scoring…" : "Refreshing…") : "Refresh internships"}
    </Button>
  );
}

export default function Explore() {
  const [text, setText] = useState("");
  const q = useDebounced(text);
  const [group, setGroup] = useState("eligible");
  const [minScore, setMinScore] = useState("");
  const [ats, setAts] = useState("");
  const [sort, setSort] = useState({ key: "score", desc: true });
  const [offset, setOffset] = useState(0);
  const [selected, setSelected] = useState<Set<string>>(new Set());
  const [open, setOpen] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);
  const apply = useApply();

  const statuses = STATUS_GROUPS.find((g) => g.value === group)!.statuses;
  const params: ExplorerParams = {
    q, status: statuses, ats: ats ? [ats] : [], minScore: minScore ? Number(minScore) : null, sort: sort.key, desc: sort.desc,
    offset, limit: LIMIT,
  };
  useEffect(() => { setOffset(0); }, [q, group, ats, minScore, sort.key, sort.desc]);
  const res = useExplorer(params);
  const rows = useMemo(() => res.data?.items ?? [], [res.data]);
  const total = res.data?.total ?? 0;
  const platforms = useMemo(() => Object.keys(res.data?.facets?.ats ?? {}).filter((p) => p !== "unknown").sort(), [res.data?.facets?.ats]);

  const allTarget: ApplyTarget = { q: q || undefined, status: statuses.length ? statuses : undefined, ats: ats ? [ats] : undefined, min_score: minScore ? Number(minScore) : null };
  const preview = useApplyPreview(allTarget);
  const allCount = preview.data?.count ?? 0;

  useEffect(() => {
    if (!notice) return;
    const t = setTimeout(() => setNotice(null), 6000);
    return () => clearTimeout(t);
  }, [notice]);

  const run = (t: ApplyTarget, after?: () => void) =>
    apply.mutate(t, {
      onSuccess: (r) => {
        setNotice(r.count
          ? `Queued ${r.count} application${r.count === 1 ? "" : "s"}${r.live ? " · Auto Submit on" : " · dry run"}${excludedNote(r)}${r.agent_alive ? "" : " · start the agent to begin"}`
          : `Nothing to queue${excludedNote(r)}`);
        after?.();
      },
      onError: (e) => setNotice(e instanceof Error ? e.message : String(e)),
    });

  const pageIds = rows.map((r) => r.id);
  const allChecked = pageIds.length > 0 && pageIds.every((id) => selected.has(id));
  const toggle = (id: string) => setSelected((s) => { const n = new Set(s); if (n.has(id)) n.delete(id); else n.add(id); return n; });

  const scroller = useRef<HTMLDivElement>(null);
  const v = useVirtualizer({ count: rows.length, getScrollElement: () => scroller.current, estimateSize: () => ROW, overscan: 10 });
  const end = Math.min(offset + LIMIT, total);

  return (
    <div className="flex h-full flex-col">
      <PageHeader title="Explore" sub={res.data ? `${total.toLocaleString()} internship${total === 1 ? "" : "s"} matched to your profile` : "Internships matched to your profile"}>
          <AutoSubmitSwitch />
          <AddByLink onDone={setNotice} />
          <RefreshButton onDone={setNotice} />
          {selected.size > 0 && (
            <>
              <button className="px-1 text-[12.5px] text-ink-3 transition-colors hover:text-ink" onClick={() => setSelected(new Set())}>Clear</button>
              <Button disabled={apply.isPending} onClick={() => run({ ids: [...selected] }, () => setSelected(new Set()))}>
                Apply selected <span className="num text-ink-3">{selected.size}</span>
              </Button>
            </>
          )}
          <Popover label="Apply all" trigger={() => (
            <span className={cx("inline-flex h-8 items-center gap-1.5 rounded-[8px] bg-ink px-3 text-[13px] font-medium text-canvas transition-colors duration-150 hover:bg-white",
              (!allCount || apply.isPending) && "pointer-events-none opacity-40")} data-testid="apply-all">
              Apply all <span className="num opacity-60">{preview.isLoading ? "…" : allCount}</span>
            </span>
          )}>
            {(close) => (
              <div className="w-80 p-3">
                <div className="text-[14px] font-medium tracking-[-0.01em]">{preview.data?.live ? "Apply to and submit" : "Queue"} {allCount} internship{allCount === 1 ? "" : "s"}?</div>
                <p className="mt-1.5 text-[12.5px] leading-relaxed text-ink-2">
                  Every eligible internship you haven't applied to that matches the current filters.
                  {preview.data?.live
                    ? " Auto Submit is on: each one is checked, submitted and verified where automation is allowed; anything it can't finish goes to Needs Attention."
                    : " Dry run is on, so forms are filled and saved but nothing is submitted."}
                </p>
                <div className="mt-3 flex justify-end gap-1.5">
                  <Button variant="ghost" onClick={close}>Cancel</Button>
                  <Button variant="primary" disabled={apply.isPending || !allCount} onClick={() => run(allTarget, close)}>{preview.data?.live ? "Submit" : "Queue"} {allCount}</Button>
                </div>
              </div>
            )}
          </Popover>
      </PageHeader>
      <div className="flex shrink-0 items-center px-4 pb-4 md:px-8">
        <Toolbar text={text} setText={setText} group={group} setGroup={setGroup} minScore={minScore} setMinScore={setMinScore}
          ats={ats} setAts={setAts} platforms={platforms} />
      </div>

      {notice && (
        <div role="status" className="mx-8 mb-3 flex h-9 shrink-0 animate-rise items-center gap-2 rounded-[8px] bg-white/[0.05] px-3 text-[12.5px] text-ink">
          <Icon.Check size={13} className="text-good-ink" /> {notice}
          <button aria-label="Dismiss" className="ml-auto text-ink-3 hover:text-ink" onClick={() => setNotice(null)}><Icon.X size={12} /></button>
        </div>
      )}
      {res.error && <div className="px-4 pb-4 md:px-8"><ErrorState error={res.error} /></div>}

      <div role="table" aria-label="Internships" aria-rowcount={rows.length} className="flex min-h-0 flex-1 flex-col">
        <Header sort={sort} allChecked={allChecked} someChecked={pageIds.some((id) => selected.has(id))}
          onAll={() => setSelected((s) => { const n = new Set(s); if (allChecked) pageIds.forEach((id) => n.delete(id)); else pageIds.forEach((id) => n.add(id)); return n; })}
          onSort={(k) => setSort((s) => ({ key: k, desc: s.key === k ? !s.desc : k === "score" || k === "posted_at" }))} />
        {res.isLoading ? <div className="px-8 py-4"><Loading rows={10} /></div> : rows.length === 0 ? (
          <EmptyState title={q || minScore || ats ? "No internships match these filters" : "No internships yet"}>
            {q || minScore || ats ? "Try a broader search or a lower minimum match." : "Press Refresh internships to look for new postings."}
          </EmptyState>
        ) : (
          <div ref={scroller} className={cx("min-h-0 flex-1 overflow-y-auto transition-opacity", res.isFetching && !res.isLoading && "opacity-70")}>
            <div style={{ height: v.getTotalSize(), position: "relative" }}>
              {v.getVirtualItems().map((vi) => {
                const r = rows[vi.index]!;
                return (
                  <div key={r.id} style={{ position: "absolute", top: 0, left: 0, width: "100%", height: ROW, transform: `translateY(${vi.start}px)` }}>
                    <Row r={r} checked={selected.has(r.id)} onCheck={() => toggle(r.id)} onOpen={() => setOpen(r.id)}
                      onApply={() => run({ ids: [r.id] })} pending={apply.isPending} />
                  </div>
                );
              })}
            </div>
          </div>
        )}
      </div>

      <div className="flex h-10 shrink-0 items-center justify-between border-t border-line px-4 text-[12px] text-ink-3 md:px-8">
        <span className="num">{total ? `${(offset + 1).toLocaleString()}–${end.toLocaleString()} of ${total.toLocaleString()} internships` : "0 internships"}{selected.size ? ` · ${selected.size} selected` : ""}</span>
        {total > LIMIT && (
          <span className="flex gap-1">
            <button className="rounded-[6px] px-2 py-1 transition-colors hover:bg-white/[0.06] hover:text-ink disabled:opacity-30" disabled={offset === 0} onClick={() => setOffset(Math.max(0, offset - LIMIT))}>Previous</button>
            <button className="rounded-[6px] px-2 py-1 transition-colors hover:bg-white/[0.06] hover:text-ink disabled:opacity-30" disabled={end >= total} onClick={() => setOffset(offset + LIMIT)}>Next</button>
          </span>
        )}
      </div>
      <JobSheet id={open} onClose={() => setOpen(null)} onApply={(id) => run({ ids: [id] })} applying={apply.isPending} />
    </div>
  );
}

/** Add one posting from its employer link (Greenhouse, Lever, Ashby): how something found on Runway, LinkedIn or a
 * career fair gets in. Only the public board is read, never the site the link was found on. */
function AddByLink({ onDone }: { onDone: (s: string) => void }) {
  const qc = useQueryClient();
  const [url, setUrl] = useState("");
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState<string | null>(null);
  return (
    <Popover label="Add by link" trigger={() => (
      <span className="inline-flex h-8 items-center gap-1.5 rounded-[8px] px-3 text-[13px] text-ink-2 transition-colors hover:bg-white/[0.08] hover:text-ink">
        <Icon.Plus size={13} /> Add
      </span>
    )}>
      {(close) => (
        <form className="w-80 p-3" onSubmit={async (e) => {
          e.preventDefault();
          setBusy(true); setErr(null);
          try {
            const r = await post<{ added: boolean; job: { company: string; title: string } }>("/api/import", { url });
            onDone(r.added ? `Added ${r.job.title} at ${r.job.company}` : `${r.job.company} is already in Explore`);
            setUrl(""); close();
            void qc.invalidateQueries();
          } catch (x) { setErr(x instanceof Error ? x.message : String(x)); } finally { setBusy(false); }
        }}>
          <div className="text-[14px] font-medium tracking-[-0.01em]">Add an internship by link</div>
          <p className="mt-1 text-[12.5px] leading-relaxed text-ink-2">Paste the employer's application link (Greenhouse, Lever or Ashby). It's scored like any other posting.</p>
          <input value={url} onChange={(e) => setUrl(e.target.value)} placeholder="https://job-boards.greenhouse.io/…" aria-label="Posting link" autoFocus
            className="mt-3 h-9 w-full rounded-[10px] border border-transparent bg-white/[0.06] px-3 text-[13px] text-ink outline-none placeholder:text-ink-3 focus:border-white/25" />
          {err && <div className="mt-2 text-[12px] text-bad-ink">{err}</div>}
          <div className="mt-3 flex justify-end gap-1.5">
            <Button variant="ghost" onClick={close}>Cancel</Button>
            <Button variant="primary" type="submit" disabled={busy || url.trim().length < 8}>{busy ? "Adding…" : "Add"}</Button>
          </div>
        </form>
      )}
    </Popover>
  );
}
