import { useEffect, useMemo, useState } from "react";
import { useBulk, useExplorer, type ExplorerParams } from "../api/queries";
import type { JobRow } from "../api/types";
import { DataTable, Pager, type Column } from "../components/DataTable";
import { JobDrawer } from "../components/JobDrawer";
import { Badge, Button, Card, ErrorState, Input, PageHeader, Select, StatusBadge } from "../components/ui";
import { date, humanize, num } from "../lib/format";

const LIMIT = 100;

export function useDebounced<T>(value: T, ms = 250): T {
  const [v, setV] = useState(value);
  useEffect(() => {
    const t = setTimeout(() => setV(value), ms);
    return () => clearTimeout(t);
  }, [value, ms]);
  return v;
}

export default function Explorer() {
  const [text, setText] = useState("");
  const q = useDebounced(text);
  const [status, setStatus] = useState("");
  const [ats, setAts] = useState("");
  const [minScore, setMinScore] = useState("");
  const [sort, setSort] = useState({ key: "score", desc: true });
  const [offset, setOffset] = useState(0);
  const [open, setOpen] = useState<string | null>(null);
  const [selected, setSelected] = useState<Set<string | number>>(new Set());
  const bulk = useBulk();

  const params: ExplorerParams = {
    q, status: status ? [status] : [], ats: ats ? [ats] : [], minScore: minScore ? Number(minScore) : null,
    sort: sort.key, desc: sort.desc, offset, limit: LIMIT,
  };
  useEffect(() => { setOffset(0); }, [q, status, ats, minScore, sort.key, sort.desc]);
  const res = useExplorer(params);
  const data = res.data;

  const columns = useMemo<Column<JobRow>[]>(() => [
    { key: "company", header: "Company", width: "minmax(120px,1.1fr)", sortable: true, render: (r) => <span className="font-medium">{r.company}</span> },
    { key: "title", header: "Position", width: "minmax(180px,2fr)", sortable: true, render: (r) => <span title={r.title}>{r.title}{r.priority && <span className="ml-1.5 text-[10px] text-accent-ink">PRIORITY</span>}</span> },
    { key: "location", header: "Location", width: "minmax(100px,1fr)", sortable: true, render: (r) => <span className="text-ink-2">{r.location || (r.remote ? "Remote" : "—")}</span> },
    { key: "score", header: "Score", width: "56px", sortable: true, align: "right", render: (r) => num(r.score) },
    { key: "matched", header: "Matching / missing", width: "minmax(160px,1.4fr)", render: (r) => (
      <span className="flex gap-1 overflow-hidden" title={`Matching: ${r.matched.join(", ") || "—"}\nMissing: ${r.missing.join(", ") || "—"}`}>
        {r.matched.slice(0, 3).map((s) => <Badge key={s} tone="good">{s}</Badge>)}
        {r.missing.slice(0, 2).map((s) => <Badge key={s} tone="warn">{s}</Badge>)}
        {r.rejections.length > 0 && <Badge tone="bad">{r.rejections[0]}</Badge>}
      </span>
    ) },
    { key: "posted_at", header: "Posted", width: "64px", sortable: true, render: (r) => <span className="num text-ink-2">{date(r.posted_at ?? r.discovered_at)}</span> },
    { key: "status", header: "Status", width: "130px", sortable: true, render: (r) => <StatusBadge status={r.status} /> },
    { key: "ats", header: "Platform", width: "84px", sortable: true, render: (r) => <span className="text-ink-2">{r.ats ?? "—"}</span> },
    { key: "url", header: "", width: "28px", render: (r) => (
      <a href={r.apply_url || r.url || "#"} target="_blank" rel="noreferrer" onClick={(e) => e.stopPropagation()} className="text-ink-3 hover:text-accent-ink" aria-label={`Open ${r.company} posting`}>↗</a>
    ) },
  ], []);

  const facet = (rec: Record<string, number> | undefined, label: string) => [
    { value: "", label },
    ...Object.entries(rec ?? {}).sort((a, b) => b[1] - a[1]).map(([k, n]) => ({ value: k, label: `${humanize(k)} (${n})` })),
  ];
  const selectedIds = [...selected].map(String);

  return (
    <>
      <PageHeader title="Internships" sub={data ? `${data.total.toLocaleString()} matching` : "Loading…"} />
      <Card pad={false}>
        <div className="flex flex-wrap items-center gap-2 border-b border-line p-2">
          <Input placeholder="Search company, title, location…" value={text} onChange={(e) => setText(e.target.value)} className="w-72" aria-label="Search" />
          <Select label="Status" value={status} onChange={setStatus} options={facet(data?.facets?.status, "All statuses")} />
          <Select label="Platform" value={ats} onChange={setAts} options={facet(data?.facets?.ats, "All platforms")} />
          <Input type="number" placeholder="Min score" value={minScore} onChange={(e) => setMinScore(e.target.value)} className="w-24" aria-label="Minimum score" min={0} max={100} />
          {res.isFetching && <span className="text-[11px] text-ink-3">Updating…</span>}
          {selected.size > 0 && (
            <span className="ml-auto flex items-center gap-2 text-[11px] text-ink-2">
              {selected.size} selected
              <Button size="sm" variant="primary" disabled={bulk.isPending} onClick={() => bulk.mutate({ ids: selectedIds, action: "approve" }, { onSuccess: () => setSelected(new Set()) })}>Approve</Button>
              <Button size="sm" disabled={bulk.isPending} onClick={() => bulk.mutate({ ids: selectedIds, action: "skip" }, { onSuccess: () => setSelected(new Set()) })}>Skip</Button>
            </span>
          )}
        </div>
        {res.error && <div className="p-2"><ErrorState error={res.error} /></div>}
        {bulk.data && <div className="px-3 py-1 text-[11px] text-ink-3">Changed {bulk.data.changed} (only queued jobs can be bulk-changed)</div>}
        <DataTable
          label="Internships"
          rows={data?.items ?? []}
          columns={columns}
          rowKey={(r) => r.id}
          onRowClick={(r) => setOpen(r.id)}
          sort={sort}
          onSort={(k) => setSort((s) => ({ key: k, desc: s.key === k ? !s.desc : k === "score" || k === "posted_at" }))}
          selected={selected}
          onToggle={(r) => setSelected((s) => { const n = new Set(s); if (n.has(r.id)) n.delete(r.id); else n.add(r.id); return n; })}
          height={Math.max(320, window.innerHeight - 230)}
        />
        {data && <Pager offset={offset} limit={LIMIT} total={data.total} onChange={setOffset} />}
      </Card>
      <JobDrawer jobId={open} onClose={() => setOpen(null)} />
    </>
  );
}
