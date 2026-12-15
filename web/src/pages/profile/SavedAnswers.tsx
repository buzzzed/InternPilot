import { useQuery, useQueryClient } from "@tanstack/react-query";
import { useMemo, useState } from "react";
import { api, ApiError, del, post, put } from "../../api/client";
import { useAttention } from "../../api/queries";
import { QuestionField } from "./QuestionField";
import type { OpenQuestion, SavedAnswer } from "../../api/types";
import { Button, cx } from "../../components/ui";
import { ago } from "../../lib/format";
import { Area, inputCls, Text } from "./fields";

type Filter = "all" | "general" | "company" | "sensitive" | "off";

function Editor({ initial, onSaved, onCancel }: {
  initial?: SavedAnswer; onSaved: (rows: SavedAnswer[]) => void; onCancel: () => void;
}) {
  const [q, setQ] = useState(initial?.question ?? "");
  const [a, setA] = useState(initial?.answer ?? "");
  const [company, setCompany] = useState(initial?.company ?? "");
  const [err, setErr] = useState<string | null>(null);
  const save = async () => {
    try {
      const res = await put<{ answers: SavedAnswer[] }>("/api/answers", {
        key: initial?.key, question: q, answer: a, company, enabled: initial?.enabled ?? true,
        sensitive: initial ? initial.sensitive : null, category: initial?.category ?? null,
      });
      onSaved(res.answers);
    } catch (e) { setErr(e instanceof ApiError ? e.message : String(e)); }
  };
  return (
    <div className="space-y-3 rounded-[12px] border border-line bg-white/[0.02] p-4">
      <Text label="Question" value={q} onChange={setQ} placeholder="The question, as an application asks it" />
      <Area label="Answer" value={a} onChange={setA} rows={3} placeholder="Your answer" />
      <div className="flex flex-wrap items-center gap-3">
        <input aria-label="Only for this company" value={company} onChange={(e) => setCompany(e.target.value)}
          placeholder="Only for one company? Name it (leave empty to reuse anywhere)" className={cx(inputCls, "max-w-md")} />
        <Button variant="primary" disabled={!q.trim() || !a.trim()} onClick={() => void save()}>Save</Button>
        <Button variant="ghost" onClick={onCancel}>Cancel</Button>
        {err && <span className="text-[12.5px] text-bad-ink">{err}</span>}
      </div>
    </div>
  );
}

/** The questionnaire supplies scope and grouping. The shared Attention query adds editable evidence. */
function OpenQuestions({ items }: { items: OpenQuestion[] }) {
  const attention = useAttention();
  const suggestions = new Map(attention.data?.questions.flatMap(group => group.questions.map(
    q => [q.id, q.suggestion] as const)));
  return (
    <div className="mb-6 rounded-[12px] border border-line">
      <div className="border-b border-line px-4 py-3">
        <h3 className="text-base font-semibold text-ink">Questions from your applications ({items.length})</h3>
        <p className="mt-1 text-sm text-ink-2">Save an answer once for matching questions. Each application resumes after its last answer.</p>
      </div>
      <div className="divide-y divide-line">
        {items.map(q => (
          <div key={q.id} className="px-3 pt-4 sm:px-4">
            <div className="text-[13px] font-medium text-ink">{q.companies.join(", ")}</div>
            <div className="text-xs text-ink-2">{q.applications} application{q.applications === 1 ? "" : "s"}
              {q.scope.startsWith("company:") ? " · Only for this employer" : ""}
            </div>
            <QuestionField q={{ ...q, suggestion: suggestions.get(q.id) }} />
          </div>
        ))}
      </div>
    </div>
  );
}

export function SavedAnswers({ open }: { open: OpenQuestion[] }) {
  const qc = useQueryClient();
  const res = useQuery({ queryKey: ["answers"], queryFn: () => api<SavedAnswer[]>("/api/answers") });
  const [q, setQ] = useState("");
  const [filter, setFilter] = useState<Filter>("all");
  const [editing, setEditing] = useState<string | "new" | null>(null);
  const rows = res.data ?? [];
  const shown = useMemo(() => rows.filter((r) => {
    if (filter === "general" && (r.scope !== "general" || !r.enabled)) return false;
    if (filter === "company" && !r.scope.startsWith("company:")) return false;
    if (filter === "sensitive" && !r.sensitive) return false;
    if (filter === "off" && r.enabled) return false;
    const t = q.trim().toLowerCase();
    return !t || r.question.toLowerCase().includes(t) || r.answer.toLowerCase().includes(t) || r.company.includes(t);
  }), [rows, q, filter]);
  const setRows = (r: SavedAnswer[]) => { qc.setQueryData(["answers"], r); setEditing(null); void qc.invalidateQueries({ queryKey: ["profile"] }); };
  const toggle = async (r: SavedAnswer) => setRows((await post<{ answers: SavedAnswer[] }>(`/api/answers/enabled?key=${encodeURIComponent(r.key)}`, { enabled: !r.enabled })).answers);
  const remove = async (r: SavedAnswer) => setRows((await del<{ answers: SavedAnswer[] }>(`/api/answers?key=${encodeURIComponent(r.key)}`)).answers);
  const count = (f: Filter) => rows.filter((r) => (f === "general" ? r.scope === "general" && r.enabled : f === "company" ? r.scope.startsWith("company:") : f === "sensitive" ? r.sensitive : f === "off" ? !r.enabled : true)).length;

  return (
    <div>
      {open.length > 0 && <OpenQuestions items={open} />}
      <p className="mb-4 max-w-2xl text-[12.5px] leading-relaxed text-ink-3">
        Answers you've given on applications. The agent reuses them when a question means the same thing, however it's worded.
        Company-specific answers are only used for that company. Sensitive answers (work authorization, self-identification)
        are matched locally and never shown to an AI model.
      </p>
      <div className="mb-3 flex flex-wrap items-center gap-2">
        <input aria-label="Search saved answers" value={q} onChange={(e) => setQ(e.target.value)} placeholder="Search" className={cx(inputCls, "max-w-60")} />
        {(["all", "general", "company", "sensitive", "off"] as Filter[]).map((f) => (
          <button key={f} onClick={() => setFilter(f)} aria-pressed={filter === f}
            className={cx("h-8 rounded-[8px] px-2.5 text-[12.5px] transition-colors", filter === f ? "bg-white/[0.12] text-ink" : "text-ink-3 hover:text-ink")}>
            {{ all: "All", general: "Reusable", company: "One company", sensitive: "Sensitive", off: "Turned off" }[f]} <span className="num text-ink-3">{count(f)}</span>
          </button>
        ))}
        <span className="flex-1" />
        <Button size="sm" onClick={() => setEditing("new")}>Add an answer</Button>
      </div>
      {editing === "new" && <div className="mb-3"><Editor onSaved={setRows} onCancel={() => setEditing(null)} /></div>}
      {res.isLoading ? <div className="text-[13px] text-ink-3">Loading…</div> : shown.length === 0 ? (
        <div className="rounded-[12px] border border-line px-4 py-6 text-[13px] text-ink-3">{rows.length ? "No saved answers match." : "No saved answers yet. They appear here as you answer questions on applications."}</div>
      ) : (
        <div className="divide-y divide-line rounded-[12px] border border-line">
          {shown.map((r) => editing === r.key ? (
            <div key={r.key} className="p-3"><Editor initial={r} onSaved={setRows} onCancel={() => setEditing(null)} /></div>
          ) : (
            <div key={r.key} className={cx("group flex gap-3 px-4 py-3", !r.enabled && "opacity-55")}>
              <div className="min-w-0 flex-1">
                <div className="text-[13px] text-ink">{r.question}</div>
                <div className="mt-0.5 whitespace-pre-wrap text-[13px] text-ink-2">{r.answer}</div>
                <div className="mt-1 flex flex-wrap gap-x-2.5 text-[11.5px] text-ink-3">
                  <span>{r.category.replace(/_/g, " ")}</span>
                  <span>{r.company ? `only ${r.company}` : "any employer"}</span>
                  {r.sensitive && <span className="text-warn-ink">sensitive</span>}
                  {!r.enabled && <span>turned off</span>}
                  {r.verified_at && <span>verified {ago(r.verified_at)}</span>}
                  {r.expires_at && <span>expires {ago(r.expires_at)}</span>}
                </div>
              </div>
              <div className="flex shrink-0 items-start gap-1 text-[12px]">
                <button className="rounded-[6px] px-2 py-1 text-ink-3 hover:bg-white/[0.06] hover:text-ink" onClick={() => setEditing(r.key)}>Edit</button>
                <button className="rounded-[6px] px-2 py-1 text-ink-3 hover:bg-white/[0.06] hover:text-ink" onClick={() => void toggle(r)}>{r.enabled ? "Turn off" : "Turn on"}</button>
                <button className="rounded-[6px] px-2 py-1 text-ink-3 hover:bg-white/[0.06] hover:text-bad-ink" onClick={() => void remove(r)}>Delete</button>
              </div>
            </div>
          ))}
        </div>
      )}
    </div>
  );
}
