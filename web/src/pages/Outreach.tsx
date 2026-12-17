import { useEffect, useMemo, useRef, useState, type ReactNode } from "react";
import { ApiError } from "../api/client";
import {
  nameFromProfile, useAddRecruiter, useDeletePreset, useDismissRecruiter, useDraft, useDraftMany, useEditMessage,
  useMessageStatus, useOpenMessage, useOutreach, useOutreachCompanies, useOutreachHistory, useOutreachSettings,
  useSavePreset, useSourceKey, useStartOutreach,
  type Channel, type CompanyGroup, type Confidence, type OutreachView, type Preset, type Recruiter, type RunResult,
  type SearchLink,
} from "../api/outreach";
import { CompanyLogo, useCompanyName } from "../components/CompanyLogo";
import * as Icon from "../components/icons";
import { EmptyState, PageHeader, Popover, Segmented } from "../components/kit";
import { Button, cx, Drawer, ErrorState, Loading } from "../components/ui";
import { date } from "../lib/format";
import Referrals from "./outreach/Referrals";

const CHANNEL_LABEL: Record<Channel, string> = {
  linkedin_note: "Connection note", linkedin_message: "LinkedIn message", email: "Email",
};
const SOURCE_LABEL: Record<string, string> = { hunter: "via Hunter", brave: "via public search", manual: "added by you" };
const CONFIDENCE: Record<Confidence, { label: string; help: string; cls: string }> = {
  verified: { label: "Verified", help: "Their LinkedIn headline shows the company, and a second source confirms them.", cls: "bg-good/15 text-good-ink" },
  likely: { label: "Likely", help: "One check passed: the LinkedIn headline shows the company, or another source confirms them.", cls: "bg-white/[0.08] text-ink-2" },
  unconfirmed: { label: "Unconfirmed", help: "Found in search results, but nothing confirms they still recruit there. Check before you write.", cls: "bg-warn/15 text-warn" },
};
const FOCUS_LABEL: Record<string, string> = {
  university: "University and campus recruiting", technical: "Technical recruiting", hardware: "Hardware recruiting",
  software: "Software recruiting", general: "Recruits across the company", unclear: "Focus not clear",
};
const ago = (iso: string) => {
  const d = Math.floor((Date.now() - new Date(iso).getTime()) / 86400000);
  return d <= 0 ? "today" : d === 1 ? "yesterday" : `${d} days ago`;
};

const errText = (e: unknown) => (e instanceof ApiError ? e.message : e instanceof Error ? e.message : String(e));

function Tag({ children }: { children: ReactNode }) {
  return <span className="inline-flex h-5 items-center rounded-[6px] bg-white/[0.08] px-1.5 text-[11px] text-ink-2">{children}</span>;
}

function Avatar({ name }: { name: string }) {
  const ini = name.split(/\s+/).filter(Boolean).slice(0, 2).map((w) => w[0]!.toUpperCase()).join("");
  return <span aria-hidden className="flex size-9 shrink-0 items-center justify-center rounded-full bg-white/[0.07] text-[12.5px] font-medium text-ink-2">{ini}</span>;
}

function LinkedInSearches({ links }: { links: SearchLink[] }) {
  if (!links.length) return null;
  return (
    <Popover label="Find recruiters on LinkedIn" align="right" trigger={(open) => (
      <span className={cx("flex h-7 items-center gap-1 rounded-[8px] px-2.5 text-[12.5px] transition-colors", open ? "bg-white/[0.1] text-ink" : "text-ink-2 hover:bg-white/[0.08] hover:text-ink")}>
        Search LinkedIn <Icon.ChevronDown size={11} />
      </span>
    )}>
      {(close) => (
        <div className="w-64">
          <div className="px-2 pb-1.5 pt-1 text-[11.5px] leading-snug text-ink-3">Opens in your browser, signed in as you. Paste a profile you pick into Add recruiter.</div>
          {links.map((l) => (
            <a key={l.url} href={l.url} target="_blank" rel="noopener noreferrer" onClick={close}
              className="flex h-8 items-center justify-between rounded-[8px] px-2.5 text-[13px] text-ink hover:bg-white/[0.08]">
              {l.label}<Icon.ArrowUpRight size={12} className="text-ink-3" />
            </a>
          ))}
        </div>
      )}
    </Popover>
  );
}

// ------------------------------------------------------------------ one recruiter and their message

function MessageBox({ r, presets }: { r: Recruiter; presets: Preset[] }) {
  const m = r.message!;
  const edit = useEditMessage();
  const draft = useDraft();
  const open = useOpenMessage();
  const status = useMessageStatus();
  const dismiss = useDismissRecruiter();
  const [text, setText] = useState(m.body);
  const [copied, setCopied] = useState(false);
  const [err, setErr] = useState<string | null>(null);
  useEffect(() => setText(m.body), [m.body]);
  const over = text.trim().length > m.max_chars;
  const dirty = text.trim() !== m.body.trim();
  const opened = !!m.opened_at;

  const save = () => { if (dirty && !over && text.trim()) edit.mutate({ id: m.id, body: text.trim(), subject: m.subject }, { onError: (e) => setErr(errText(e)) }); };

  /** Copy now (while this tab has focus), open a tab now (so no popup blocker), then point it where the API says. */
  const copyAndOpen = async () => {
    setErr(null);
    const body = text.trim();
    const copy = navigator.clipboard?.writeText(body).then(() => setCopied(true)).catch(() => setCopied(false));
    const tab = m.channel === "email" ? null : window.open("about:blank", "_blank");
    try {
      if (dirty && !over) await edit.mutateAsync({ id: m.id, body, subject: m.subject });
      const res = await open.mutateAsync(m.id);
      await copy;
      if (tab) { tab.opener = null; tab.location.href = res.url; } else window.location.href = res.url;
    } catch (e) {
      tab?.close();
      setErr(errText(e));
    }
  };

  if (m.status === "skipped") {
    return (
      <div className="mt-2 flex items-center gap-2 text-[12.5px] text-ink-3">
        Skipped. <button className="text-ink-2 underline-offset-2 hover:text-ink hover:underline" onClick={() => status.mutate({ id: m.id, status: "draft" })}>Restore</button>
      </div>
    );
  }
  return (
    <div className="mt-3">
      <div className="rounded-[12px] bg-white/[0.04] focus-within:bg-white/[0.06]">
        {m.subject && <div className="border-b border-white/[0.06] px-3 py-2 text-[13px] text-ink-2">Subject: <span className="text-ink">{m.subject}</span></div>}
        <textarea aria-label={`Message to ${r.name}`} value={text} onChange={(e) => setText(e.target.value)} onBlur={save}
          rows={Math.min(8, Math.max(3, Math.ceil(text.length / 78) + text.split("\n").length - 1))}
          className="block w-full resize-none bg-transparent px-3 py-2.5 text-[13.5px] leading-relaxed text-ink outline-none placeholder:text-ink-3" />
        <div className="flex items-center justify-between px-3 pb-2 text-[11.5px] text-ink-3">
          <span>{CHANNEL_LABEL[m.channel]}{m.edited ? " · edited" : ""}</span>
          <span className={cx("num", over && "text-bad-ink")}>{text.trim().length} / {m.max_chars}</span>
        </div>
      </div>
      {err && <div className="mt-2"><ErrorState error={err} /></div>}
      <div className="mt-2.5 flex flex-wrap items-center gap-1.5">
        {!opened ? (
          <Button variant="accent" size="sm" disabled={over || open.isPending} onClick={copyAndOpen}>
            <Icon.Copy size={12} /> {m.channel === "email" ? "Copy and open email" : r.linkedin_url ? "Copy and open profile" : "Copy and find on LinkedIn"}
          </Button>
        ) : (
          <>
            <Button variant="accent" size="sm" disabled={status.isPending} onClick={() => status.mutate({ id: m.id, status: "sent" }, { onError: (e) => setErr(errText(e)) })}>
              <Icon.Check size={12} /> I sent it
            </Button>
            <Button size="sm" disabled={open.isPending} onClick={copyAndOpen}>{copied ? "Copy and open again" : "Copy and open"}</Button>
          </>
        )}
        {!opened && (
          <Popover label="Rewrite" align="left" trigger={(o) => (
            <span className={cx("flex h-7 items-center gap-1 rounded-[8px] px-2.5 text-[12.5px] transition-colors", o ? "bg-white/[0.1] text-ink" : "text-ink-2 hover:bg-white/[0.08] hover:text-ink")}>
              <Icon.Retry size={12} /> {draft.isPending ? "Writing…" : "Rewrite"}
            </span>
          )}>
            {(close) => (
              <div className="w-60">
                {presets.map((p) => (
                  <button key={p.id} onClick={() => { draft.mutate({ id: r.id, preset_id: p.id, regenerate: true }, { onError: (e) => setErr(errText(e)) }); close(); }}
                    className="flex w-full flex-col items-start rounded-[8px] px-2.5 py-1.5 text-left hover:bg-white/[0.08]">
                    <span className="text-[13px] text-ink">{p.name}{p.id === m.preset_id ? <span className="text-ink-3"> · current</span> : null}</span>
                    <span className="text-[11.5px] text-ink-3">{CHANNEL_LABEL[p.channel]}</span>
                  </button>
                ))}
              </div>
            )}
          </Popover>
        )}
        <Button variant="ghost" size="sm" onClick={() => status.mutate({ id: m.id, status: "skipped" })}>Skip</Button>
        {!opened && <Button variant="ghost" size="sm" className="ml-auto" onClick={() => dismiss.mutate(r.id)}>Not relevant</Button>}
      </div>
    </div>
  );
}

function ConfidenceBadge({ c }: { c: Confidence | null }) {
  if (!c) return null;
  const k = CONFIDENCE[c];
  return <span title={k.help} className={cx("inline-flex h-5 items-center rounded-[6px] px-1.5 text-[11px]", k.cls)}>{k.label}</span>;
}

/** Everything the research found and checked about one person: InternPilot's view of their profile. */
function RecruiterProfile({ r }: { r: Recruiter }) {
  const host = (u: string) => { try { return new URL(u).hostname.replace(/^www\./, ""); } catch { return u; } };
  return (
    <div className="mt-2.5 grid gap-3 rounded-[12px] bg-white/[0.04] px-3.5 py-3 text-[12.5px] leading-snug">
      <dl className="grid grid-cols-[96px_1fr] gap-x-3 gap-y-1.5">
        {r.headline && <><dt className="text-ink-3">Headline</dt><dd className="text-ink">{r.headline}</dd></>}
        {r.focus && <><dt className="text-ink-3">Focus</dt><dd className="text-ink">{FOCUS_LABEL[r.focus] ?? r.focus}</dd></>}
        {r.location && <><dt className="text-ink-3">Based in</dt><dd className="text-ink">{r.location}</dd></>}
        {r.verified_at && <><dt className="text-ink-3">Checked</dt><dd className="text-ink">{ago(r.verified_at)}</dd></>}
      </dl>
      {r.checks.length > 0 && (
        <ul className="grid gap-1">
          {r.checks.map((c) => (
            <li key={c} className="flex items-start gap-1.5 text-ink-2">
              {/non-recruiting|No job title/.test(c) ? <Icon.Alert size={12} className="mt-[2px] shrink-0 text-warn" /> : <Icon.Check size={12} className="mt-[2px] shrink-0 text-good-ink" />}
              {c}
            </li>
          ))}
        </ul>
      )}
      {r.doubts && <p className="text-ink-2"><span className="text-ink-3">Note from the research: </span>{r.doubts}</p>}
      {r.evidence.length > 0 && (
        <div className="flex flex-wrap gap-1.5">
          {r.evidence.map((e) => (
            <a key={e.url} href={e.url} target="_blank" rel="noopener noreferrer" title={e.title}
              className="inline-flex h-6 max-w-[260px] items-center gap-1 rounded-[7px] bg-white/[0.06] px-2 text-[11.5px] text-ink-2 hover:bg-white/[0.1] hover:text-ink">
              <span className="truncate">{e.url === r.linkedin_url ? "LinkedIn profile" : host(e.url)}</span><Icon.ArrowUpRight size={10} className="shrink-0" />
            </a>
          ))}
        </div>
      )}
    </div>
  );
}

function RecruiterRow({ r, presets, defaultPreset, selected, onSelect }: {
  r: Recruiter; presets: Preset[]; defaultPreset: number | null; selected: boolean; onSelect: (id: number) => void;
}) {
  const draft = useDraft();
  const dismiss = useDismissRecruiter();
  const [details, setDetails] = useState(false);
  const sent = r.message && (r.message.status === "sent" || r.message.status === "replied");
  const selectable = !r.message;
  const researched = r.source === "research";
  return (
    <div data-recruiter={r.id} className={cx("px-4 py-4 transition-colors", selected && "bg-white/[0.03]")}>
      <div className="flex items-start gap-3">
        <div className="relative">
          <Avatar name={r.name} />
          {selectable && (
            <input type="checkbox" aria-label={`Select ${r.name}`} checked={selected} onChange={() => onSelect(r.id)}
              className="absolute -bottom-1 -right-1 size-4 cursor-pointer accent-white" />
          )}
        </div>
        <div className="min-w-0 flex-1">
          <div className="flex flex-wrap items-center gap-x-2 gap-y-0.5">
            {r.linkedin_url
              ? <a href={r.linkedin_url} target="_blank" rel="noopener noreferrer" className="text-[14px] font-medium tracking-[-0.01em] text-ink hover:underline">{r.name}</a>
              : <span className="text-[14px] font-medium tracking-[-0.01em] text-ink">{r.name}</span>}
            <ConfidenceBadge c={r.confidence} />
            <span className="truncate text-[13px] text-ink-2">{r.title || "Title not shown"}</span>
          </div>
          <div className="mt-0.5 flex flex-wrap items-center gap-x-1.5 text-[12.5px] text-ink-3">
            <span>{r.reason}</span>
            {r.location && <span>· {r.location}</span>}
            {!researched && SOURCE_LABEL[r.source] && <span>· {SOURCE_LABEL[r.source]}</span>}
            {researched && (
              <button className="text-ink-2 underline-offset-2 hover:text-ink hover:underline" aria-expanded={details} onClick={() => setDetails((d) => !d)}>
                · {details ? "Hide details" : "Why this person"}
              </button>
            )}
          </div>
          {details && <RecruiterProfile r={r} />}
          {sent ? (
            <div className="mt-2 flex items-center gap-1.5 text-[12.5px] text-good-ink"><Icon.Check size={12} /> Sent {date(r.message!.sent_at)}</div>
          ) : r.message ? (
            <MessageBox r={r} presets={presets} />
          ) : (
            <div className="mt-2.5 flex gap-1.5">
              <Button size="sm" disabled={draft.isPending} onClick={() => draft.mutate({ id: r.id, preset_id: defaultPreset })}>
                <Icon.Sparkle size={12} /> {draft.isPending ? "Writing…" : "Write a message"}
              </Button>
              {r.linkedin_url && (
                <a href={r.linkedin_url} target="_blank" rel="noopener noreferrer"
                  className="flex h-7 items-center gap-1 rounded-[8px] px-2.5 text-[12.5px] text-ink-2 hover:bg-white/[0.08] hover:text-ink">
                  LinkedIn <Icon.ArrowUpRight size={11} />
                </a>
              )}
              <Button variant="ghost" size="sm" onClick={() => dismiss.mutate(r.id)}>Not relevant</Button>
            </div>
          )}
        </div>
      </div>
    </div>
  );
}

function AddRecruiter({ company, presetId, onDone, saveOnly }: { saveOnly?: boolean; company: string; presetId: number | null; onDone: () => void }) {
  const add = useAddRecruiter();
  const [url, setUrl] = useState("");
  const [name, setName] = useState("");
  const [title, setTitle] = useState("");
  const nameTouched = useRef(false);
  const field = "h-8 w-full rounded-[8px] border border-transparent bg-white/[0.06] px-2.5 text-[13px] text-ink outline-none placeholder:text-ink-3 focus:border-champagne/50";
  return (
    <form className="grid gap-2 border-t border-white/[0.06] px-4 py-3 sm:grid-cols-[1.4fr_1fr_1fr_auto]"
      onSubmit={(e) => {
        e.preventDefault();
        add.mutate({ company, name, title, linkedin_url: url.trim() || null, preset_id: presetId, draft: !saveOnly }, { onSuccess: onDone });
      }}>
      <input aria-label="LinkedIn profile link" required={saveOnly} placeholder="LinkedIn profile link" value={url} className={field} autoFocus
        onChange={(e) => { setUrl(e.target.value); if (!nameTouched.current) setName(nameFromProfile(e.target.value)); }} />
      <input aria-label="Name" placeholder="Full name" value={name} className={field}
        onChange={(e) => { nameTouched.current = true; setName(e.target.value); }} />
      <input aria-label="Title" placeholder="Title, e.g. University Recruiter" value={title} className={field} onChange={(e) => setTitle(e.target.value)} />
      <div className="flex gap-1.5">
        <Button type="submit" variant="accent" size="sm" className="h-8" disabled={add.isPending || name.trim().split(/\s+/).length < 2}>
          {saveOnly ? (add.isPending ? "Saving…" : "Save profile") : add.isPending ? "Writing…" : "Add"}
        </Button>
        <Button variant="ghost" size="sm" className="h-8" onClick={onDone}>Cancel</Button>
      </div>
      {add.error ? <div className="sm:col-span-4"><ErrorState error={errText(add.error)} /></div> : null}
    </form>
  );
}

function CompanyCard({ g, result, presets, defaultPreset, research, busy, selected, onSelect }: {
  g: CompanyGroup; result?: RunResult; presets: Preset[]; defaultPreset: number | null; research: boolean; busy: boolean;
  selected: Set<number>; onSelect: (id: number) => void;
}) {
  const name = useCompanyName(g.company);
  const again = useStartOutreach();
  const [adding, setAdding] = useState(false);
  const [showDropped, setShowDropped] = useState(false);
  const waiting = g.recruiters.filter((r) => !r.message || r.message.status === "draft");
  const done = g.recruiters.filter((r) => r.message && r.message.status !== "draft");
  const notes = (result?.notes ?? []).filter((n) => !/^Hunter found|^Public search found/.test(n) || result?.kept === 0);
  const rs = g.research;
  return (
    <section className="animate-rise overflow-hidden surface" data-company={g.company}>
      <header className="flex items-center gap-3 px-4 pb-1 pt-4">
        <CompanyLogo company={g.company} size={36} />
        <div className="min-w-0 flex-1">
          <div className="flex items-center gap-2">
            <span className="truncate text-[15px] font-medium tracking-[-0.02em] text-ink">{name}</span>
            {g.applied && <Tag>Applied</Tag>}
          </div>
          {g.job && <div className="truncate text-[12.5px] text-ink-3">{g.job.title}</div>}
        </div>
        {!research && <LinkedInSearches links={g.links} />}
        {research && (
          <Button variant="ghost" size="sm" disabled={busy || again.isPending} title="Research this company again"
            onClick={() => again.mutate({ companies: [g.company], refresh: true })}>
            <Icon.Retry size={12} /> Look again
          </Button>
        )}
        <Button variant="ghost" size="sm" onClick={() => setAdding((a) => !a)}><Icon.Plus size={12} /> Add</Button>
      </header>
      {rs && (
        <div className="px-4 pb-1 pl-[64px] text-[12px] text-ink-3">
          {rs.kept} of {rs.candidates} people passed verification · {rs.searches} searches · {Math.round(rs.seconds)}s · ${rs.cost_usd.toFixed(2)} · {ago(rs.started_at)}
          {rs.dropped.length > 0 && (
            <button className="ml-1.5 text-ink-2 underline-offset-2 hover:text-ink hover:underline" onClick={() => setShowDropped((d) => !d)}>
              {showDropped ? "Hide left out" : `${rs.dropped.length} left out`}
            </button>
          )}
          {showDropped && (
            <ul className="mt-1.5 grid gap-0.5 text-ink-3">
              {rs.dropped.map((d, i) => <li key={i}><span className="text-ink-2">{d.name}</span>: {d.why}</li>)}
            </ul>
          )}
        </div>
      )}
      {rs?.notes && <p className="px-4 pb-1 pl-[64px] text-[12.5px] leading-snug text-ink-2">{rs.notes}</p>}
      {!rs && notes.length > 0 && <div className="px-4 pb-1 pl-[64px] text-[12.5px] text-ink-3">{notes.join(" · ")}</div>}
      {result?.research && result.research.status !== "ok" && <div className="px-4 pb-1 pl-[64px] text-[12.5px] text-warn">{notes.join(" · ")}</div>}
      <div className="divide-y divide-white/[0.06]">
        {[...waiting, ...done].map((r) => (
          <RecruiterRow key={r.id} r={r} presets={presets} defaultPreset={defaultPreset} selected={selected.has(r.id)} onSelect={onSelect} />
        ))}
      </div>
      {!g.recruiters.length && !adding && (
        <div className="px-4 pb-4 pl-[64px] pt-1 text-[13px] text-ink-2">
          {rs ? "Nobody passed verification. Try Look again later, or add someone you know recruits here."
            : "No recruiters yet. Add the people who recruit interns here."}
        </div>
      )}
      {adding && <AddRecruiter company={g.company} presetId={defaultPreset} onDone={() => setAdding(false)} />}
    </section>
  );
}

// ------------------------------------------------------------------ starting a new round

function FindRecruiters({ open, onClose, view }: { open: boolean; onClose: () => void; view: OutreachView }) {
  const companies = useOutreachCompanies(open);
  const start = useStartOutreach();
  const [filter, setFilter] = useState<"all" | "applied" | "interested">("all");
  const [q, setQ] = useState("");
  const [picked, setPicked] = useState<Set<string>>(new Set());
  const [extra, setExtra] = useState<string[]>([]);
  useEffect(() => { if (open) { setPicked(new Set()); setExtra([]); setQ(""); start.reset(); } }, [open]); // eslint-disable-line react-hooks/exhaustive-deps
  const rows = useMemo(() => (companies.data ?? []).filter((c) =>
    (filter === "all" || (filter === "applied") === c.applied) && (!q || c.company.toLowerCase().includes(q.toLowerCase()))), [companies.data, filter, q]);
  const toggle = (c: string) => setPicked((s) => { const n = new Set(s); if (n.has(c)) n.delete(c); else n.add(c); return n; });
  const nApplied = companies.data?.filter((c) => c.applied).length ?? 0;
  const typed = q.trim();
  const known = (companies.data ?? []).some((c) => c.company.toLowerCase() === typed.toLowerCase()) || extra.some((c) => c.toLowerCase() === typed.toLowerCase());
  const addTyped = () => { if (typed && !known) { setExtra((e) => [...e, typed]); setPicked((s) => new Set(s).add(typed)); setQ(""); } };
  const est = Math.max(0.5, view.research.avg_seconds || 45);
  return (
    <Drawer open={open} onClose={onClose} title="Find recruiters" width={600}>
      <div className="flex flex-col gap-6">
        <p className="text-[13px] leading-relaxed text-ink-2">
          InternPilot searches the web for each company's university, early-career and technical recruiters. Then it checks every
          person against the search results: a real LinkedIn profile, the right name, still at the company. You see who passed and why.
        </p>
        <section>
          <div className="mb-2 flex items-center gap-2">
            <Segmented label="Which companies" value={filter} onChange={setFilter} items={[
              { value: "all", label: "All" }, { value: "applied", label: "Applied", count: nApplied },
              { value: "interested", label: "Interested" }]} />
            <form className="relative ml-auto flex h-[34px] w-56 items-center" onSubmit={(e) => { e.preventDefault(); addTyped(); }}>
              <Icon.Search size={13} className="pointer-events-none absolute left-2.5 text-ink-3" />
              <input aria-label="Search or add a company" placeholder="Search or add a company" value={q} onChange={(e) => setQ(e.target.value)}
                className="h-full w-full rounded-[8px] bg-white/[0.06] pl-8 pr-2 text-[13px] text-ink outline-none placeholder:text-ink-3 focus:bg-white/[0.08]" />
            </form>
          </div>
          {companies.isLoading ? <Loading rows={5} /> : companies.error ? <ErrorState error={companies.error} /> : (
            <div className="max-h-[50vh] divide-y divide-white/[0.05] overflow-y-auto rounded-[12px] bg-white/[0.03]">
              {typed && !known && (
                <button onClick={addTyped} className="flex w-full items-center gap-3 px-3 py-2.5 text-left hover:bg-white/[0.04]">
                  <span className="flex size-7 items-center justify-center rounded-[8px] bg-white/[0.08]"><Icon.Plus size={13} /></span>
                  <span className="text-[13.5px] text-ink">Add “{typed}”</span>
                  <span className="text-[12px] text-ink-3">any company, even one you haven't applied to</span>
                </button>
              )}
              {extra.map((c) => (
                <label key={`x-${c}`} className="flex cursor-pointer items-center gap-3 px-3 py-2.5 hover:bg-white/[0.03]">
                  <input type="checkbox" checked={picked.has(c)} onChange={() => toggle(c)} aria-label={c} />
                  <CompanyLogo company={c} size={28} />
                  <span className="min-w-0 flex-1 truncate text-[13.5px] text-ink">{c}</span>
                  <span className="text-[12px] text-ink-3">Added</span>
                </label>
              ))}
              {rows.map((c) => (
                <label key={c.company} className="flex cursor-pointer items-center gap-3 px-3 py-2.5 hover:bg-white/[0.03]">
                  <input type="checkbox" checked={picked.has(c.company)} onChange={() => toggle(c.company)} aria-label={c.company} />
                  <CompanyLogo company={c.company} size={28} />
                  <span className="min-w-0 flex-1">
                    <span className="flex items-center gap-2">
                      <PickName company={c.company} />
                      {c.applied && <Tag>Applied</Tag>}
                    </span>
                    <span className="block truncate text-[12px] text-ink-3">{c.job?.title}{c.jobs > 1 ? ` and ${c.jobs - 1} more` : ""}</span>
                  </span>
                  {c.sent > 0 ? <span className="text-[12px] text-ink-3">{c.sent} contacted</span>
                    : c.contacts > 0 ? <span className="text-[12px] text-ink-3">{c.contacts} found</span> : null}
                </label>
              ))}
              {!rows.length && !extra.length && !typed && <div className="px-3 py-6 text-center text-[13px] text-ink-3">No companies yet. Type a name to add one.</div>}
            </div>
          )}
        </section>
        {start.error ? <ErrorState error={errText(start.error)} /> : null}
        <div className="sticky bottom-0 -mx-6 -mb-6 flex items-center justify-between gap-3 border-t border-white/[0.06] bg-panel/95 backdrop-blur-md px-6 py-4">
          <span className="text-[12.5px] text-ink-3">
            {view.settings.research
              ? <>About {Math.round(est)}s and $0.50 per company, three at a time. Nothing is sent.</>
              : <>Research needs the Anthropic API key. Without it, add recruiters yourself.</>}
          </span>
          <Button variant="primary" disabled={!picked.size || start.isPending}
            onClick={() => start.mutate({ companies: [...picked] }, { onSuccess: onClose })}>
            {picked.size ? `Find recruiters at ${picked.size} ${picked.size === 1 ? "company" : "companies"}` : "Pick companies"}
          </Button>
        </div>
      </div>
    </Drawer>
  );
}

/** Pick recruiters on the page, then one preset for all of them. */
function SelectionBar({ ids, view, onClear }: { ids: number[]; view: OutreachView; onClear: () => void }) {
  const many = useDraftMany();
  const def = view.presets.find((p) => p.is_default) ?? view.presets[0];
  const [preset, setPreset] = useState<number | null>(def?.id ?? null);
  useEffect(() => { if (preset === null && def) setPreset(def.id); }, [def, preset]);
  if (!ids.length) return null;
  return (
    <div role="region" aria-label="Write messages" className="fixed inset-x-0 bottom-5 z-30 flex justify-center px-4">
      <div className="flex max-w-3xl flex-wrap items-center gap-2.5 glass-strong rounded-[12px] px-4 py-2.5">
        <span className="text-[13px] text-ink">{ids.length} selected</span>
        <select aria-label="Preset" value={preset ?? ""} onChange={(e) => setPreset(Number(e.target.value))}
          className="h-8 max-w-[260px] rounded-[8px] bg-white/[0.08] px-2.5 text-[13px] text-ink outline-none">
          {view.presets.map((p) => <option key={p.id} value={p.id}>{p.name} · {CHANNEL_LABEL[p.channel]}</option>)}
        </select>
        <Button variant="primary" size="sm" className="h-8" disabled={!preset || many.isPending}
          onClick={() => preset && many.mutate({ contact_ids: ids, preset_id: preset }, { onSuccess: onClear })}>
          <Icon.Sparkle size={12} /> {many.isPending ? "Writing…" : `Write ${ids.length} ${ids.length === 1 ? "message" : "messages"}`}
        </Button>
        <Button variant="ghost" size="sm" className="h-8" onClick={onClear}>Clear</Button>
        {many.error ? <span className="basis-full"><ErrorState error={errText(many.error)} /></span> : null}
        {many.data?.skipped.length ? <span className="basis-full text-[12px] text-ink-3">Skipped: {many.data.skipped.map((s) => s.why).join("; ")}</span> : null}
      </div>
    </div>
  );
}

function PickName({ company }: { company: string }) {
  return <span className="truncate text-[13.5px] text-ink">{useCompanyName(company)}</span>;
}

// ------------------------------------------------------------------ presets, history, sources

function PresetEditor({ p, onDone }: { p?: Preset; onDone?: () => void }) {
  const save = useSavePreset();
  const del = useDeletePreset();
  const [name, setName] = useState(p?.name ?? "");
  const [guidance, setGuidance] = useState(p?.guidance ?? "");
  const [channel, setChannel] = useState<Channel>(p?.channel ?? "linkedin_note");
  const dirty = !p || name !== p.name || guidance !== p.guidance || channel !== p.channel;
  const field = "rounded-[8px] border border-transparent bg-white/[0.06] px-2.5 text-[13px] text-ink outline-none placeholder:text-ink-3 focus:border-champagne/50";
  return (
    <div className="surface p-4">
      <div className="flex items-center gap-2">
        <input aria-label="Preset name" placeholder="Name" value={name} onChange={(e) => setName(e.target.value)} className={cx(field, "h-8 min-w-0 flex-1 font-medium")} />
        <select aria-label="Kind of message" value={channel} onChange={(e) => setChannel(e.target.value as Channel)} className={cx(field, "h-8 shrink-0")}>
          <option value="linkedin_note">Connection note (300 characters)</option>
          <option value="linkedin_message">LinkedIn message</option>
          <option value="email">Email (when an address is known)</option>
        </select>
        {p?.is_default ? <span className="text-[12px] text-ink-3">Default</span>
          : p ? <Button variant="ghost" size="sm" onClick={() => save.mutate({ id: p.id, name: p.name, guidance: p.guidance, channel: p.channel, is_default: true })}>Make default</Button> : null}
      </div>
      <textarea aria-label="Guidance" rows={3} value={guidance} onChange={(e) => setGuidance(e.target.value)}
        placeholder="What should the message do? For example: mention the role I applied to and one project that fits, then ask if they'd be open to connecting."
        className={cx(field, "mt-2 w-full resize-y py-2 leading-relaxed")} />
      <div className="mt-2 flex items-center gap-1.5">
        <Button variant="primary" size="sm" disabled={!dirty || !name.trim() || guidance.trim().length < 10 || save.isPending}
          onClick={() => save.mutate({ id: p?.id, name: name.trim(), guidance: guidance.trim(), channel, is_default: !!p?.is_default }, { onSuccess: onDone })}>
          Save
        </Button>
        {onDone && <Button variant="ghost" size="sm" onClick={onDone}>Cancel</Button>}
        {p && <Button variant="ghost" size="sm" className="ml-auto" disabled={del.isPending} onClick={() => del.mutate(p.id)}>Delete</Button>}
      </div>
      {save.error || del.error ? <div className="mt-2"><ErrorState error={errText(save.error ?? del.error)} /></div> : null}
    </div>
  );
}

function Presets({ presets }: { presets: Preset[] }) {
  const [adding, setAdding] = useState(false);
  return (
    <div className="grid max-w-3xl gap-3">
      <p className="text-[13.5px] leading-relaxed text-ink-2">A preset tells the writer what a message should do. Each message is still written for that recruiter from your profile, the role and whether you applied.</p>
      {presets.map((p) => <PresetEditor key={`${p.id}-${p.name}-${p.channel}-${p.is_default}`} p={p} />)}
      {adding ? <PresetEditor onDone={() => setAdding(false)} />
        : <div><Button onClick={() => setAdding(true)}><Icon.Plus size={13} /> New preset</Button></div>}
    </div>
  );
}

function History() {
  const h = useOutreachHistory();
  const status = useMessageStatus();
  if (h.isLoading) return <Loading rows={4} />;
  if (h.error) return <ErrorState error={h.error} />;
  if (!h.data?.length) return <EmptyState title="Nothing sent yet" icon={<Icon.Message size={18} />}>Messages you send show up here, so nobody gets a second one.</EmptyState>;
  return (
    <div className="divide-y divide-white/[0.06] overflow-hidden surface">
      {h.data.map((m) => (
        <div key={m.id} className="flex items-start gap-3 px-4 py-3.5">
          <CompanyLogo company={m.company} size={32} />
          <div className="min-w-0 flex-1">
            <div className="flex flex-wrap items-baseline gap-x-2">
              {m.linkedin_url ? <a className="text-[13.5px] font-medium text-ink hover:underline" href={m.linkedin_url} target="_blank" rel="noopener noreferrer">{m.name}</a>
                : <span className="text-[13.5px] font-medium text-ink">{m.name}</span>}
              <span className="truncate text-[12.5px] text-ink-3">{m.title} · <HistCompany company={m.company} /></span>
            </div>
            <p className="mt-1 line-clamp-2 text-[12.5px] leading-snug text-ink-2">{m.body}</p>
          </div>
          <div className="flex shrink-0 flex-col items-end gap-1">
            <span className={cx("text-[12.5px]", m.status === "replied" ? "text-good-ink" : m.status === "skipped" ? "text-ink-3" : "text-ink-2")}>
              {m.status === "replied" ? "Replied" : m.status === "skipped" ? "Skipped" : "Sent"} {date(m.sent_at ?? m.updated_at)}
            </span>
            {m.status === "sent" && <button className="text-[12px] text-ink-3 hover:text-ink" onClick={() => status.mutate({ id: m.id, status: "replied" })}>They replied</button>}
            {m.status === "skipped" && <button className="text-[12px] text-ink-3 hover:text-ink" onClick={() => status.mutate({ id: m.id, status: "draft" })}>Restore</button>}
          </div>
        </div>
      ))}
    </div>
  );
}

function HistCompany({ company }: { company: string }) {
  return <>{useCompanyName(company)}</>;
}

function Sources({ view }: { view: OutreachView }) {
  const key = useSourceKey();
  const settings = useOutreachSettings();
  const [which, setWhich] = useState<"hunter" | "brave" | null>(null);
  const [val, setVal] = useState("");
  const s = view.settings;
  const connected = Object.values(s.sources).filter(Boolean).length;
  const SRC = {
    hunter: { name: "Hunter.io", help: "Free plan: 50 credits a month. Finds recruiters whose work email is public, often with their LinkedIn.", url: "https://hunter.io/api-keys" },
    brave: { name: "Brave Search", help: "$5 of free credit a month, then $5 per 1,000 searches. One public search per company.", url: "https://api-dashboard.search.brave.com/app/keys" },
  } as const;
  return (
    <Popover label="Recruiter sources" trigger={(o) => (
      <span className={cx("flex h-[34px] items-center gap-1.5 rounded-[8px] px-3 text-[13.5px] transition-colors", o ? "bg-white/[0.12] text-ink" : "bg-white/[0.08] text-ink-2 hover:bg-white/[0.12] hover:text-ink")}>
        Sources{connected ? <span className="num text-ink-3">{connected}</span> : null}
      </span>
    )}>
      {() => (
        <div className="w-80 p-1">
          <div className="px-1.5 pb-2 pt-1 text-[12px] leading-snug text-ink-3">
            Recruiters are found by web research{view.settings.research ? "" : " (needs the Anthropic API key)"} and checked against the search results. InternPilot never opens or automates LinkedIn. Optional extra sources use your own key, kept in your Keychain.
          </div>
          {(Object.keys(SRC) as Array<"hunter" | "brave">).map((k) => (
            <div key={k} className="rounded-[10px] px-1.5 py-2">
              <div className="flex items-center justify-between">
                <span className="text-[13px] text-ink">{SRC[k].name}</span>
                {s.sources[k]
                  ? <button className="text-[12px] text-ink-3 hover:text-ink" onClick={() => key.mutate({ name: k, key: "" })}>Disconnect</button>
                  : <button className="text-[12px] text-ink-2 hover:text-ink" onClick={() => { setWhich(k); setVal(""); }}>Connect</button>}
              </div>
              <div className="mt-0.5 text-[11.5px] leading-snug text-ink-3">{s.sources[k] ? "Connected. " : ""}{SRC[k].help}</div>
              {which === k && !s.sources[k] && (
                <form className="mt-2 flex gap-1.5" onSubmit={(e) => { e.preventDefault(); key.mutate({ name: k, key: val }, { onSuccess: () => setWhich(null) }); }}>
                  <input type="password" autoFocus aria-label={`${SRC[k].name} API key`} placeholder="API key" value={val} onChange={(e) => setVal(e.target.value)}
                    className="h-7 min-w-0 flex-1 rounded-[7px] bg-white/[0.06] px-2 text-[12.5px] text-ink outline-none placeholder:text-ink-3" />
                  <Button type="submit" size="sm" variant="accent" disabled={!val.trim() || key.isPending}>Save</Button>
                </form>
              )}
              {which === k && !s.sources[k] && <a className="mt-1 inline-block text-[11.5px] text-ink-3 hover:text-ink" href={SRC[k].url} target="_blank" rel="noopener noreferrer">Get a key ↗</a>}
            </div>
          ))}
          {key.error ? <div className="px-1.5"><ErrorState error={errText(key.error)} /></div> : null}
          <div className="my-1 h-px bg-line" />
          <label className="flex items-center justify-between px-1.5 py-1.5 text-[13px] text-ink-2">
            Messages per day
            <select aria-label="Messages per day" value={s.daily_cap} onChange={(e) => settings.mutate({ daily_cap: Number(e.target.value) })}
              className="h-7 rounded-[7px] bg-white/[0.06] px-2 text-[12.5px] text-ink outline-none">
              {[5, 10, 15, 20].map((n) => <option key={n} value={n}>{n}</option>)}
            </select>
          </label>
          <label className="flex items-center justify-between px-1.5 py-1.5 text-[13px] text-ink-2">
            Research spend per day
            <select aria-label="Research spend per day" value={s.research_budget} onChange={(e) => settings.mutate({ research_budget: Number(e.target.value) })}
              className="h-7 rounded-[7px] bg-white/[0.06] px-2 text-[12.5px] text-ink outline-none">
              {[2, 5, 10, 15].map((n) => <option key={n} value={n}>${n}</option>)}
            </select>
          </label>
          <label className="flex items-center justify-between px-1.5 py-1.5 text-[13px] text-ink-2">
            Recruiters per company
            <select aria-label="Recruiters per company" value={s.per_company} onChange={(e) => settings.mutate({ per_company: Number(e.target.value) })}
              className="h-7 rounded-[7px] bg-white/[0.06] px-2 text-[12.5px] text-ink outline-none">
              {[1, 2, 3].map((n) => <option key={n} value={n}>{n}</option>)}
            </select>
          </label>
        </div>
      )}
    </Popover>
  );
}

// ------------------------------------------------------------------ page

function People({ group, result, view }: { group: CompanyGroup; result?: RunResult; view: OutreachView }) {
  const lookup = useStartOutreach();
  const [adding, setAdding] = useState(false);
  const available = view.settings.research || Object.values(view.settings.sources).some(Boolean);
  const active = view.run.active && view.run.companies?.includes(group.company) && !result;
  const searched = !!(group.research || result);
  const links = group.links.length ? group.links : result?.links ?? [];
  const reason = result?.notes?.join(" · ") || group.research?.notes;

  const company = useCompanyName(group.company);
  return (
    <section aria-label={company} className="surface overflow-hidden">
      <h2 className="flex items-center gap-3 bg-[#34404b] px-4 py-3 text-[19px] font-medium text-ivory">
        <CompanyLogo company={group.company} size={34} className="bg-panel" />{company}
      </h2>
      {adding ? <AddRecruiter company={group.company} presetId={null} saveOnly onDone={() => setAdding(false)} />
        : <button className="mx-4 min-h-11 text-sm font-medium underline underline-offset-4" onClick={() => setAdding(true)}>+ Add LinkedIn profile</button>}
      <ul className="divide-y divide-line">
        {group.recruiters.map(person => (
          <li key={person.id} className="flex flex-wrap items-center justify-between gap-3 px-4 py-3">
            <div className="min-w-0">
              <div className="flex flex-wrap items-center gap-2">
                <strong className="text-base font-medium">{person.name}</strong>
                <ConfidenceBadge c={person.confidence} />
              </div>
              <p className="text-ink-2">{person.title}</p>
            </div>
            {person.linkedin_url ? (
              <a href={person.linkedin_url} aria-label={`LinkedIn profile for ${person.name}`}
                 target="_blank" rel="noopener noreferrer"
                 className="inline-flex min-h-11 items-center gap-2 font-medium underline underline-offset-4">
                LinkedIn <Icon.ArrowUpRight size={14} />
              </a>
            ) : <span className="text-ink-3">No LinkedIn profile on file</span>}
          </li>
        ))}
      </ul>
      {!group.recruiters.length && <div className="space-y-2 px-4 pb-3 text-sm text-ink-2">
        {group.job && <p className="font-medium text-ink">{group.job.title}</p>}
        <p>{active ? "Looking for recruiters…" : searched ? "No profiles verified." : view.settings.automatic && view.settings.research ? "Waiting for automatic research." : "No recruiters saved yet."}</p>
        {!active && reason && <p className="break-words text-ink-3">{reason}</p>}
        {!available && !reason && <p>Automatic search is unavailable. Search LinkedIn directly or check Sources.</p>}
        <div className="flex flex-wrap items-center gap-x-5 gap-y-1">
          {available && <Button variant="primary" disabled={view.run.active || lookup.isPending}
            onClick={() => lookup.mutate({ companies: [group.company], refresh: searched })}>
            <Icon.Search size={14} /> {searched ? "Search again" : "Find recruiters"}
          </Button>}
          {!view.settings.automatic && links.map(link => <a key={link.url} href={link.url} target="_blank" rel="noopener noreferrer"
            className="inline-flex min-h-11 items-center gap-1 underline underline-offset-4">
            {link.label} on LinkedIn <Icon.ArrowUpRight size={13} />
          </a>)}
        </div>
        {lookup.error && <ErrorState error={errText(lookup.error)} />}
      </div>}
    </section>
  );
}

export default function Outreach() {
  const q = useOutreach();
  const settings = useOutreachSettings();
  const [tab, setTab] = useState<"people" | "send" | "sent" | "referrals" | "presets">("people");
  const [composing, setComposing] = useState(false);
  const [selected, setSelected] = useState<Set<number>>(new Set());
  const toggle = (id: number) => setSelected((s) => { const n = new Set(s); if (n.has(id)) n.delete(id); else n.add(id); return n; });
  const v = q.data;
  const run = v?.run;
  const results = useMemo(() => new Map((run?.results ?? []).map((r) => [r.company, r])), [run?.results]);
  // Companies from the latest round that turned up nobody still get a card, with LinkedIn searches to try.
  const groups = useMemo(() => {
    if (!v) return [];
    const have = new Set(v.groups.map((g) => g.company));
    const empty: CompanyGroup[] = (run?.results ?? []).filter((r) => !have.has(r.company))
      .map((r) => ({ company: r.company, applied: false, job: null, links: r.links, recruiters: [] as Recruiter[], research: null }));
    const open = (g: CompanyGroup) => g.recruiters.some((r) => !r.message || r.message.status === "draft")
      || (!g.recruiters.length && !!g.research);
    return [...v.groups.filter(open), ...empty];
  }, [v, run?.results]);
  const directory = useMemo(() => {
    const companies = new Map<string, CompanyGroup>();
    for (const g of [...groups, ...(v?.suggestions ?? []), ...(v?.groups ?? [])]) {
      companies.set(g.company.toLowerCase(), g);
    }
    return [...companies.values()].sort((a, b) => Number(!!b.recruiters.length) - Number(!!a.recruiters.length)
      || Number(results.has(b.company)) - Number(results.has(a.company)));
  }, [groups, v, results]);
  const sentCount = v?.groups.reduce((n, g) => n + g.recruiters.filter((r) => r.message && r.message.status !== "draft").length, 0) ?? 0;
  const toSend = groups.reduce((n, g) => n + g.recruiters.filter((r) => r.message?.status === "draft").length, 0);
  const defaultPreset = v?.presets.find((p) => p.is_default)?.id ?? v?.presets[0]?.id ?? null;

  return (
    <div className="pb-16">
      <PageHeader title="Outreach" sub="Recruiters by company. Open a profile to check their current role.">
        {v && <span className="num mr-2 text-[13px] text-ink-3" title="Messages opened or sent today">{v.today.sent} of {v.today.cap} today</span>}
        {v && <Sources view={v} />}
        <Button variant="primary" onClick={() => setComposing(true)} disabled={!v || !!run?.active}><Icon.Search size={13} /> Find recruiters</Button>
      </PageHeader>
      <div className="px-4 md:px-8">
        {q.isLoading ? <Loading rows={6} /> : q.error ? <ErrorState error={q.error} /> : v && (
          <>
            <div className="mb-5 overflow-x-auto">
              <Segmented label="Outreach view" value={tab} onChange={setTab} items={[
                { value: "people", label: "People" }, { value: "send", label: "Messages", count: toSend }, { value: "sent", label: "History", count: sentCount },
                { value: "referrals", label: "Referrals" }, { value: "presets", label: "Presets" }]} />
            </div>
            {run?.active && (
              <div role="status" className="mb-4 flex items-center gap-3 surface px-4 py-3 text-[13.5px]">
                <span className="relative flex size-2"><span className="absolute inline-flex size-full animate-ping rounded-full bg-white opacity-50" /><span className="relative inline-flex size-2 rounded-full bg-white" /></span>
                <span className="text-ink">
                  Researching{(run.researching?.length ?? 0) > 0
                    ? <> {run.researching!.map((c, i) => <span key={c}>{i ? ", " : ""}<CurrentName company={c} /></span>)}</>
                    : run.current ? <> <CurrentName company={run.current} /></> : null}
                  <span className="text-ink-3"> · searching the web, then checking each person</span>
                </span>
                <span className="num ml-auto text-ink-3">{run.done ?? 0} of {run.total ?? 0}</span>
              </div>
            )}
            {tab === "people" && (
              <div className="grid max-w-4xl gap-5">
                <div className="text-sm">
                  <label className="inline-flex min-h-10 items-center gap-2 font-medium">
                    <input type="checkbox" checked={!!v.settings.automatic} disabled={settings.isPending || (!v.settings.research && !v.settings.automatic)}
                      onChange={e => settings.mutate({ automatic: e.target.checked })} />
                    Automatically find recruiters for submitted applications
                  </label>
                  <p className="text-ink-2">Uses your existing research and AI budgets. No messages are drafted or sent.</p>
                  {settings.error && <ErrorState error={errText(settings.error)} />}
                </div>
                {directory.map(g => <People key={g.company} group={g} result={results.get(g.company)} view={v} />)}
                {!directory.length && !run?.active && <EmptyState title="No recruiter profiles yet">
                  Choose Find recruiters to pick companies from your applications or add a company by name.
                </EmptyState>}
              </div>
            )}
            {tab === "send" && (groups.length ? (
              <div className="grid max-w-4xl gap-4">
                {groups.map((g) => (
                  <CompanyCard key={g.company} g={g} result={results.get(g.company)} presets={v.presets} defaultPreset={defaultPreset}
                    research={v.settings.research} busy={!!run?.active} selected={selected} onSelect={toggle} />
                ))}
              </div>
            ) : !run?.active && (
              <EmptyState title={sentCount ? "Everything's sent" : "Say hello to the people who hire interns"} icon={<Icon.Message size={18} />}>
                {sentCount ? "Find more recruiters when you're ready." : "Pick companies you applied to or like, or type any company. InternPilot researches their university and technical recruiters, verifies each one, and writes a short note for the ones you pick. You send it from LinkedIn."}
                <div className="mt-5"><Button variant="primary" onClick={() => setComposing(true)}><Icon.Search size={13} /> Find recruiters</Button></div>
              </EmptyState>
            ))}
            {tab === "sent" && <History />}
            {tab === "referrals" && <Referrals />}
            {tab === "presets" && <Presets presets={v.presets} />}
            <FindRecruiters open={composing} onClose={() => setComposing(false)} view={v} />
            {tab === "send" && <SelectionBar ids={[...selected].filter((id) => groups.some((g) => g.recruiters.some((r) => r.id === id && !r.message)))} view={v} onClear={() => setSelected(new Set())} />}
          </>
        )}
      </div>
    </div>
  );
}

function CurrentName({ company }: { company: string }) {
  return <>{useCompanyName(company)}</>;
}
