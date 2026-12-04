import { useQueryClient } from "@tanstack/react-query";
import { useRef, useState } from "react";
import { api } from "../api/client";
import { useDeleteKb, useProfile, useSaveKb, useSaveProfile } from "../api/queries";
import type { Profile as ProfileT } from "../api/types";
import { Badge, Button, Card, Empty, ErrorState, Input, KV, Loading, PageHeader, Tabs } from "../components/ui";
import { ago, humanize, num } from "../lib/format";

type Section = "overview" | "skills" | "education" | "experience" | "projects" | "preferences" | "answers";

function Invalidated({ p }: { p: ProfileT | undefined }) {
  const inv = p?.invalidated;
  if (!inv) return null;
  return (
    <p className="text-[11px] text-good-ink">
      ✓ Saved. Cleared {inv.generated_answers_cleared ?? 0} generated answers and {inv.llm_cache_cleared ?? 0} cached evaluations; {inv.jobs_to_rescore ?? 0} jobs will be re-scored on the next cycle.
    </p>
  );
}

/** Structured sections are edited as JSON and validated by the server against the same model the agent loads. */
function JsonSection({ section, value }: { section: string; value: unknown }) {
  const [text, setText] = useState(() => JSON.stringify(value, null, 2));
  const [parseError, setParseError] = useState<string | null>(null);
  const save = useSaveProfile();
  const submit = () => {
    try {
      const v: unknown = JSON.parse(text);
      setParseError(null);
      save.mutate({ section, value: v });
    } catch (e) {
      setParseError(e instanceof Error ? e.message : "Invalid JSON");
    }
  };
  return (
    <div className="space-y-2">
      <textarea aria-label={`${section} JSON`} value={text} onChange={(e) => setText(e.target.value)} spellCheck={false}
        className="h-[420px] w-full rounded-md border border-line-strong bg-canvas p-2 font-mono text-[11px] leading-relaxed text-ink focus:border-accent focus:outline-none" />
      <div className="flex items-center gap-2">
        <Button variant="primary" onClick={submit} disabled={save.isPending}>Save {section}</Button>
        <Button variant="ghost" onClick={() => setText(JSON.stringify(value, null, 2))}>Revert</Button>
        <span className="text-[11px] text-ink-3">Only list what is true. Saving re-scores queued jobs and clears answers generated from the old facts.</span>
      </div>
      {(parseError || save.error) && <ErrorState error={parseError ?? save.error} />}
      <Invalidated p={save.data} />
    </div>
  );
}

function Skills({ skills, interests, summary }: { skills: Record<string, string[]>; interests: string[]; summary: string }) {
  const [rows, setRows] = useState(() => Object.entries(skills).map(([k, v]) => [k, v.join(", ")] as [string, string]));
  const [ints, setInts] = useState(interests.join(", "));
  const [sum, setSum] = useState(summary);
  const save = useSaveProfile();
  const split = (s: string) => s.split(",").map((x) => x.trim()).filter(Boolean);
  return (
    <div className="space-y-4">
      <div className="space-y-1.5">
        {rows.map(([k, v], i) => (
          <div key={i} className="grid grid-cols-[160px_1fr] items-center gap-2">
            <Input aria-label="Skill category" value={k} onChange={(e) => setRows((r) => r.map((x, j) => (j === i ? [e.target.value, x[1]] : x)))} />
            <Input aria-label={`${k} skills`} value={v} onChange={(e) => setRows((r) => r.map((x, j) => (j === i ? [x[0], e.target.value] : x)))} />
          </div>
        ))}
        <div className="flex gap-2">
          <Button size="sm" variant="ghost" onClick={() => setRows((r) => [...r, ["", ""]])}>Add category</Button>
          <Button variant="primary" disabled={save.isPending} onClick={() => save.mutate({ section: "skills", value: Object.fromEntries(rows.filter(([k]) => k.trim()).map(([k, v]) => [k.trim(), split(v)])) })}>Save skills</Button>
        </div>
      </div>
      <div className="space-y-1.5">
        <div className="text-[11px] text-ink-3">Interests (comma-separated)</div>
        <div className="flex gap-2">
          <Input aria-label="Interests" value={ints} onChange={(e) => setInts(e.target.value)} className="flex-1" />
          <Button disabled={save.isPending} onClick={() => save.mutate({ section: "interests", value: split(ints) })}>Save</Button>
        </div>
      </div>
      <div className="space-y-1.5">
        <div className="text-[11px] text-ink-3">Summary</div>
        <textarea aria-label="Summary" value={sum} onChange={(e) => setSum(e.target.value)} className="h-24 w-full rounded-md border border-line-strong bg-canvas p-2 text-[12px] focus:border-accent focus:outline-none" />
        <Button disabled={save.isPending} onClick={() => save.mutate({ section: "summary", value: sum })}>Save summary</Button>
      </div>
      {save.error && <ErrorState error={save.error} />}
      <Invalidated p={save.data} />
    </div>
  );
}

function Resume({ r }: { r: ProfileT["resume"] }) {
  const qc = useQueryClient();
  const input = useRef<HTMLInputElement>(null);
  const [err, setErr] = useState<unknown>(null);
  const [busy, setBusy] = useState(false);
  const upload = async (f: File) => {
    setBusy(true);
    setErr(null);
    try {
      const fd = new FormData();
      fd.append("file", f);
      await api("/api/profile/resume", { method: "POST", body: fd });
      await qc.invalidateQueries({ queryKey: ["profile"] });
    } catch (e) {
      setErr(e);
    } finally {
      setBusy(false);
    }
  };
  return (
    <Card title="Resume" actions={r.exists && <a className="text-[11px] text-accent-ink hover:underline" href="/api/profile/resume" target="_blank" rel="noreferrer">Open PDF ↗</a>}>
      {r.exists ? <div className="text-[12px]">{r.name} · <span className="num">{num(r.bytes / 1024)} KB</span> · updated {ago(r.modified)}</div> : <Empty>No resume on file</Empty>}
      <input ref={input} type="file" accept="application/pdf" hidden onChange={(e) => e.target.files?.[0] && void upload(e.target.files[0])} />
      <Button className="mt-2" size="sm" disabled={busy} onClick={() => input.current?.click()}>{busy ? "Uploading…" : "Replace resume (PDF)"}</Button>
      <p className="mt-1 text-[11px] text-ink-3">The previous file is kept in data/backups. The resume is never uploaded anywhere except the applications you approve.</p>
      {err !== null && <ErrorState error={err} />}
    </Card>
  );
}

function Answers({ p }: { p: ProfileT }) {
  const save = useSaveKb();
  const del = useDeleteKb();
  const [q, setQ] = useState("");
  const [a, setA] = useState("");
  return (
    <div className="space-y-3">
      <Card title={`Knowledge base (${p.kb.length})`} pad={false}>
        {p.kb.length ? (
          <ul className="divide-y divide-line/60 text-[12px]">
            {p.kb.map((k) => (
              <li key={k.qkey} className="grid grid-cols-[1fr_1fr_auto] items-start gap-3 px-3 py-1.5">
                <span className="text-ink-2">{k.question}</span>
                <span className="break-words">{k.answer}</span>
                <span className="flex items-center gap-2"><Badge>{k.source}</Badge><Button size="sm" variant="ghost" onClick={() => del.mutate(k.qkey)} aria-label={`Delete answer to ${k.question}`}>Delete</Button></span>
              </li>
            ))}
          </ul>
        ) : <Empty>No saved answers yet. Answers you give in the action center appear here.</Empty>}
        <div className="flex gap-2 border-t border-line p-2">
          <Input aria-label="New question" placeholder="Question" value={q} onChange={(e) => setQ(e.target.value)} className="flex-1" />
          <Input aria-label="New answer" placeholder="Answer" value={a} onChange={(e) => setA(e.target.value)} className="flex-1" />
          <Button variant="primary" disabled={!q.trim() || !a.trim() || save.isPending} onClick={() => save.mutate({ question: q, answer: a }, { onSuccess: () => { setQ(""); setA(""); } })}>Add</Button>
        </div>
        {(save.error || del.error) && <div className="p-2"><ErrorState error={save.error ?? del.error} /></div>}
      </Card>
      {p.profile.answers.length > 0 && (
        <Card title="Answers in profile.yaml (read-only)" pad={false}>
          <ul className="divide-y divide-line/60 text-[12px]">
            {p.profile.answers.map((x) => <li key={x.q} className="grid grid-cols-2 gap-3 px-3 py-1.5"><span className="text-ink-2">{x.q}</span><span>{x.a}</span></li>)}
          </ul>
        </Card>
      )}
    </div>
  );
}

export default function Profile() {
  const q = useProfile();
  const [tab, setTab] = useState<Section>("overview");
  if (q.isLoading) return <Loading rows={8} />;
  if (q.error) return <ErrorState error={q.error} />;
  const p = q.data!;
  const pr = p.profile;
  const wa = Object.entries(pr.work_authorization);
  return (
    <>
      <PageHeader title="Candidate profile" sub="The verified facts every answer and match is built from. Edits invalidate generated answers and match scores." />
      <Tabs value={tab} onChange={setTab} items={[
        { value: "overview", label: "Overview" }, { value: "skills", label: "Skills & summary" },
        { value: "education", label: "Education", count: pr.education.length }, { value: "experience", label: "Experience", count: pr.experience.length },
        { value: "projects", label: "Projects", count: pr.projects.length }, { value: "preferences", label: "Preferences" },
        { value: "answers", label: "Verified answers", count: p.kb.length + pr.answers.length },
      ]} />
      <div className="mt-3">
        {tab === "overview" && (
          <div className="grid gap-3 xl:grid-cols-2">
            <Card title="Identity (read-only)">
              <KV items={[
                ["Name", `${pr.personal.first_name} ${pr.personal.last_name}`],
                ["Email", pr.personal.email], ["Phone", pr.personal.phone], ["Location", pr.personal.current_location],
                ...Object.entries(pr.personal.links ?? {}).map(([k, v]) => [humanize(k), v] as [string, string]),
              ]} />
              <p className="mt-2 text-[11px] text-ink-3">Identity, work authorization and demographic answers are attestations. Change them only in data/profile.yaml.</p>
            </Card>
            <Card title="Work authorization (read-only)">
              {wa.length ? <KV items={wa.map(([k, v]) => [humanize(k), v === null ? "Not set (agent will ask)" : v ? "Yes" : "No"])} /> : <Empty>Not set</Empty>}
              <p className="mt-2 text-[11px] text-ink-3">{Object.keys(pr.eeo ?? {}).length} voluntary self-identification answers on file (not shown).</p>
            </Card>
            <Resume r={p.resume} />
            <Card title="Education">
              {pr.education.map((e) => (
                <div key={e.school} className="text-[12px]">
                  <div className="font-medium">{e.school}</div>
                  <div className="text-ink-2">{e.degree} {e.major}{e.grad_year ? ` · ${e.grad_year}` : ""}{e.gpa ? ` · GPA ${e.gpa}` : ""}</div>
                </div>
              ))}
            </Card>
          </div>
        )}
        {tab === "skills" && <Card><Skills skills={pr.skills} interests={pr.interests} summary={pr.summary} /></Card>}
        {tab === "education" && <Card><JsonSection section="education" value={pr.education} /></Card>}
        {tab === "experience" && <Card><JsonSection section="experience" value={pr.experience} /></Card>}
        {tab === "projects" && <Card><JsonSection section="projects" value={pr.projects} /></Card>}
        {tab === "preferences" && <Card><JsonSection section="preferences" value={pr.preferences} /></Card>}
        {tab === "answers" && <Answers p={p} />}
      </div>
    </>
  );
}
