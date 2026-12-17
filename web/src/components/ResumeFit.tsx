import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { api } from "../api/client";
import { datetime } from "../lib/format";
import { Badge, Button, Empty, ErrorState, Loading } from "./ui";

interface Kw { skill: string; weight: number; section: string; status: "matched" | "related" | "missing"; related: string; where: string[] }
interface Version { id: number; created_at: string; coverage: number | null; approved: boolean; keywords: { matched?: string[]; missing?: string[] } }
export interface ResumeFitView {
  fit: { score: number | null; keywords: Kw[]; matched: string[]; related: string[]; missing: string[] };
  has_description: boolean; mode: "off" | "approved" | "auto"; versions: Version[];
}

const TONE = { matched: "good", related: "neutral", missing: "warn" } as const;
const MODE = {
  off: "Applications always attach your uploaded résumé.",
  approved: "An application to this job attaches the version you approve here.",
  auto: "Auto-tailor is on: the agent makes and attaches a version for each job.",
};

/** How well the verified profile covers a posting's skills, and tailored versions made from it. Tailoring only
 * reorders and selects what's in My Profile; missing skills are listed, never added. */
export function ResumeFit({ jobId }: { jobId: string }) {
  const qc = useQueryClient();
  const key = ["resume-fit", jobId];
  const q = useQuery({ queryKey: key, queryFn: () => api<ResumeFitView>(`/api/jobs/${encodeURIComponent(jobId)}/resume-fit`) });
  const done = () => qc.invalidateQueries({ queryKey: key });
  const make = useMutation({ mutationFn: () => api(`/api/jobs/${encodeURIComponent(jobId)}/tailored-resume?approve=true`, { method: "POST" }), onSuccess: done });
  const approve = useMutation({ mutationFn: (id: number) => api(`/api/tailored-resumes/${id}/approve`, { method: "POST" }), onSuccess: done });
  const clear = useMutation({ mutationFn: () => api(`/api/jobs/${encodeURIComponent(jobId)}/tailored-resume/approval`, { method: "DELETE" }), onSuccess: done });
  if (q.isLoading) return <Loading />;
  if (q.error || !q.data) return <ErrorState error={q.error} />;
  const { fit, versions, mode, has_description } = q.data;
  const err = make.error ?? approve.error ?? clear.error;
  return (
    <div className="space-y-4 text-[12.5px]">
      <div className="flex items-baseline gap-3">
        <span className="num text-[26px] font-semibold text-ink">{fit.score == null ? "—" : `${fit.score}%`}</span>
        <span className="text-ink-2">of the skills this posting names are shown in your profile</span>
      </div>
      {fit.keywords.length ? (
        <ul className="flex flex-wrap gap-1.5" aria-label="Skills in this posting">
          {fit.keywords.map((k) => (
            <li key={k.skill} title={k.status === "matched" ? `Shown in ${k.where.join("; ")}` : k.status === "related" ? `Related: you show ${k.related}` : "Not in your profile"}>
              <Badge tone={TONE[k.status]}>
                <span aria-hidden className="text-[9px]">{k.status === "matched" ? "✓" : k.status === "related" ? "≈" : "–"}</span>
                {k.skill}{k.section === "required" ? " *" : ""}
              </Badge>
            </li>
          ))}
        </ul>
      ) : <Empty>No skills recognized in this posting</Empty>}
      {fit.missing.length > 0 && (
        <p className="text-ink-3">Missing skills are never added. If you have one, add it to My Profile with where you used it, then make a new version. * = listed as required.</p>
      )}
      <div className="flex flex-wrap items-center gap-2">
        <Button variant="primary" disabled={!has_description || make.isPending} onClick={() => make.mutate()}>
          {make.isPending ? "Making…" : versions.length ? "Make a new version" : "Make a tailored résumé"}
        </Button>
        {versions.some((v) => v.approved) && <Button disabled={clear.isPending} onClick={() => clear.mutate()}>Use my uploaded résumé instead</Button>}
      </div>
      <p className="text-ink-3">{MODE[mode]}</p>
      {err && <p role="alert" className="text-bad-ink">{err instanceof Error ? err.message : String(err)}</p>}
      {versions.length > 0 && (
        <ul className="divide-y divide-line rounded-md border border-line" aria-label="Tailored versions">
          {versions.map((v) => (
            <li key={v.id} className="flex flex-wrap items-center gap-2 p-2">
              <span className="text-ink">Version {v.id}</span>
              <span className="text-ink-3">{datetime(v.created_at)} · {v.coverage ?? "—"}% coverage</span>
              {v.approved ? <Badge tone="good"><span aria-hidden className="text-[9px]">✓</span>Attached to this application</Badge>
                : <Button size="sm" onClick={() => approve.mutate(v.id)} disabled={approve.isPending}>Use this version</Button>}
              <span className="ml-auto flex gap-3">
                <a className="text-accent-ink hover:underline" href={`/api/tailored-resumes/${v.id}/file`} target="_blank" rel="noreferrer">PDF</a>
                <a className="text-accent-ink hover:underline" href={`/api/tailored-resumes/${v.id}/file?format=docx`}>Word</a>
              </span>
            </li>
          ))}
        </ul>
      )}
    </div>
  );
}
