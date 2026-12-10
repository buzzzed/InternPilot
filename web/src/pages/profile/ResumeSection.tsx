import { useQueryClient } from "@tanstack/react-query";
import { useRef, useState } from "react";
import { api, ApiError, del, post } from "../../api/client";
import type { Education, Experience, Profile, Project, ResumeReview } from "../../api/types";
import * as Icon from "../../components/icons";
import { Button, cx } from "../../components/ui";
import { ago } from "../../lib/format";

const SECTION_LABEL: Record<string, string> = {
  personal: "Contact details", education: "Education", experience: "Experience", projects: "Projects",
  skills: "Skills", certifications: "Certifications", achievements: "Honors and achievements",
};

/** A section's content as short readable lines, so current and proposed can be compared at a glance. */
function lines(section: string, v: unknown): string[] {
  if (v == null) return [];
  if (section === "personal") {
    const p = v as Record<string, unknown> & { address?: Record<string, string>; links?: Record<string, string> };
    const name = [p.first_name, p.middle_name, p.last_name].filter(Boolean).join(" ");
    const place = [p.address?.city, p.address?.state, p.address?.zip].filter(Boolean).join(", ");
    return [name, p.email as string, p.phone as string, place, ...Object.entries(p.links ?? {}).map(([k, u]) => `${k}: ${u}`)]
      .filter(Boolean) as string[];
  }
  if (section === "education") {
    return (v as Education[]).map((e) => [
      e.school, [e.degree, e.major].filter(Boolean).join(" "), e.minor && `minor ${e.minor}`, e.end,
      e.gpa ? `GPA ${e.gpa}` : e.gpa_status === "not_established" ? "GPA not yet established" : "",
    ].filter(Boolean).join(" · "));
  }
  if (section === "experience") return (v as Experience[]).map((e) => `${e.title} · ${e.company} · ${e.start}–${e.end} · ${e.bullets?.length ?? 0} bullets`);
  if (section === "projects") return (v as Project[]).map((p) => `${p.name}${p.tech?.length ? ` (${p.tech.join(", ")})` : ""}`);
  if (section === "skills") return Object.entries(v as Record<string, string[]>).map(([k, items]) => `${k.replace(/_/g, " ")}: ${items.join(", ")}`);
  return (v as string[]).map(String);
}

function Review({ review, onDone }: { review: ResumeReview; onDone: (p: Profile) => void }) {
  const changed = Object.entries(review.sections).filter(([, s]) => s.changed);
  const [picked, setPicked] = useState<Set<string>>(() => new Set(changed.map(([k]) => k)));
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState<string | null>(null);
  const apply = async () => {
    setBusy(true);
    setErr(null);
    try {
      onDone(await post<Profile>(`/api/profile/resumes/${review.id}/apply`, { sections: [...picked] }));
    } catch (e) { setErr(e instanceof ApiError ? e.message : String(e)); } finally { setBusy(false); }
  };
  return (
    <div className="mt-4 rounded-[12px] border border-line bg-white/[0.02]">
      <div className="border-b border-line px-4 py-3">
        <div className="text-[14px] text-ink">What's on this resume</div>
        <p className="mt-0.5 text-[12.5px] text-ink-3">
          {changed.length ? "Check the sections to update. Nothing changes until you save. GPAs stay with the school they're printed next to."
            : "Your profile already says what this resume says."}
          {review.error && <span className="text-warn-ink"> {review.error}</span>}
        </p>
      </div>
      <div className="divide-y divide-line">
        {changed.map(([k, s]) => (
          <label key={k} className="flex cursor-pointer gap-3 px-4 py-3">
            <input type="checkbox" className="mt-1" checked={picked.has(k)}
              onChange={(e) => setPicked((p) => { const n = new Set(p); if (e.target.checked) n.add(k); else n.delete(k); return n; })} />
            <div className="min-w-0 flex-1">
              <div className="text-[13px] text-ink">{SECTION_LABEL[k] ?? k}</div>
              <div className="mt-1.5 grid gap-3 text-[12px] sm:grid-cols-2">
                <div><div className="mb-0.5 text-ink-3">Now</div>{lines(k, s.current).map((l, i) => <div key={i} className="truncate text-ink-3" title={l}>{l}</div>)}
                  {lines(k, s.current).length === 0 && <div className="text-ink-3">Empty</div>}</div>
                <div><div className="mb-0.5 text-ink-3">From the resume</div>{lines(k, s.proposed).map((l, i) => <div key={i} className="truncate text-ink" title={l}>{l}</div>)}</div>
              </div>
            </div>
          </label>
        ))}
      </div>
      {changed.length > 0 && (
        <div className="flex items-center gap-3 border-t border-line px-4 py-3">
          <Button variant="primary" disabled={busy || picked.size === 0} onClick={apply}>{busy ? "Saving…" : `Update ${picked.size} section${picked.size === 1 ? "" : "s"}`}</Button>
          {err && <span className="text-[12.5px] text-bad-ink">{err}</span>}
        </div>
      )}
    </div>
  );
}

export function ResumeSection({ data, onChanged }: { data: Profile; onChanged: () => void }) {
  const qc = useQueryClient();
  const input = useRef<HTMLInputElement>(null);
  const [busy, setBusy] = useState<string | null>(null);
  const [err, setErr] = useState<string | null>(null);
  const [preview, setPreview] = useState(false);
  const [review, setReview] = useState<ResumeReview | null>(null);
  const active = data.resumes.find((r) => r.active);
  const older = data.resumes.filter((r) => !r.active);
  const set = (p: Profile) => { qc.setQueryData(["profile"], p); void qc.invalidateQueries({ queryKey: ["explorer"] }); };

  const run = async (label: string, fn: () => Promise<void>) => {
    setBusy(label);
    setErr(null);
    try { await fn(); } catch (e) { setErr(e instanceof ApiError ? e.message : String(e)); } finally { setBusy(null); }
  };
  const read = (id: number, force = false) => run("Reading your resume…", async () => {
    setReview(await post<ResumeReview>(`/api/profile/resumes/${id}/review${force ? "?force=true" : ""}`, {}));
  });
  const upload = (f: File) => run("Uploading…", async () => {
    const fd = new FormData();
    fd.append("file", f);
    const res = await api<Profile>("/api/profile/resume", { method: "POST", body: fd });
    set(res);
    if (res.uploaded) {
      setBusy("Reading your resume…");
      setReview(await post<ResumeReview>(`/api/profile/resumes/${res.uploaded}/review`, {}));
    }
  });

  return (
    <div>
      <input ref={input} type="file" accept="application/pdf" className="hidden" aria-label="Choose a resume PDF"
        onChange={(e) => { const f = e.target.files?.[0]; if (f) void upload(f); e.target.value = ""; }} />
      {!active ? (
        <button onClick={() => input.current?.click()} disabled={!!busy}
          onDragOver={(e) => e.preventDefault()} onDrop={(e) => { e.preventDefault(); const f = e.dataTransfer.files[0]; if (f) void upload(f); }}
          className="flex w-full flex-col items-center gap-2 rounded-[14px] border border-dashed border-white/20 px-6 py-10 text-center transition-colors hover:bg-white/[0.03]">
          <Icon.Doc size={22} className="text-ink-2" />
          <span className="text-[15px] text-ink">{busy ?? "Upload your resume"}</span>
          <span className="max-w-md text-[12.5px] text-ink-3">PDF, up to 10 MB. InternPilot reads it and fills in your profile for you to check, so you only answer what it doesn't cover.</span>
        </button>
      ) : (
        <div className="flex flex-wrap items-center gap-3 rounded-[12px] border border-line bg-white/[0.02] px-4 py-3">
          <Icon.Doc size={18} className="text-ink-2" />
          <div className="min-w-0 flex-1">
            <div className="truncate text-[13.5px] text-ink">{active.filename}</div>
            <div className="text-[12px] text-ink-3">
              Uploaded {ago(active.uploaded_at)} · {(active.bytes / 1024).toFixed(0)} KB · attached to every application
            </div>
          </div>
          <Button size="sm" variant="ghost" onClick={() => setPreview((v) => !v)}>{preview ? "Hide preview" : "Preview"}</Button>
          <a href="/api/profile/resume?download=true" className="inline-flex h-7 items-center rounded-[8px] px-2.5 text-[12.5px] text-ink-2 hover:bg-white/[0.06] hover:text-ink">Download</a>
          <Button size="sm" variant="ghost" disabled={!!busy} onClick={() => void read(active.id)}>Review what's on it</Button>
          <Button size="sm" disabled={!!busy} onClick={() => input.current?.click()}>Replace</Button>
        </div>
      )}
      {busy && active && <div className="mt-2 text-[12.5px] text-ink-3">{busy}</div>}
      {err && <div className="mt-2 text-[12.5px] text-bad-ink">{err}</div>}
      {data.resume.check && data.resume.check.readable && data.resume.check.missing.length > 0 && !review && (
        <div className="mt-3 rounded-[10px] bg-warn/10 px-3 py-2.5 text-[12.5px]">
          <span className="text-warn-ink">{data.resume.check.missing.length} profile item{data.resume.check.missing.length === 1 ? "" : "s"} aren't on this resume</span>
          <span className="text-ink-3"> ({data.resume.check.missing.slice(0, 3).map((m) => m.item).join(", ")}{data.resume.check.missing.length > 3 ? "…" : ""}). Use Review what's on it to bring your profile in line.</span>
        </div>
      )}
      {preview && active && (
        <iframe title="Resume preview" src="/api/profile/resume" className="mt-3 h-[640px] w-full rounded-[12px] border border-line bg-white" />
      )}
      {review && <Review key={review.id + String(review.model)} review={review} onDone={(p) => { set(p); setReview(null); onChanged(); }} />}
      {older.length > 0 && (
        <div className="mt-4">
          <div className="mb-1.5 text-[12px] text-ink-3">Earlier versions</div>
          <div className="divide-y divide-line rounded-[12px] border border-line">
            {older.map((r) => (
              <div key={r.id} className="flex items-center gap-3 px-4 py-2 text-[12.5px]">
                <span className="min-w-0 flex-1 truncate text-ink-2">{r.filename}</span>
                <span className="text-ink-3">{ago(r.uploaded_at)}</span>
                <a href={`/api/profile/resume?version=${r.id}`} target="_blank" rel="noreferrer" className="text-ink-3 hover:text-ink">Open</a>
                <button disabled={!!busy} className="text-ink-3 hover:text-ink" onClick={() => void run("Switching…", async () => set(await post<Profile>(`/api/profile/resumes/${r.id}/activate`, {})))}>Use this one</button>
                <button disabled={!!busy} className={cx("text-ink-3 hover:text-bad-ink")} onClick={() => void run("Deleting…", async () => set(await del<Profile>(`/api/profile/resumes/${r.id}`)))}>Delete</button>
              </div>
            ))}
          </div>
        </div>
      )}
    </div>
  );
}
