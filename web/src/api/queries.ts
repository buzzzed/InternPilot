import { keepPreviousData, useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { api, del, post, put } from "./client";
import type {
  Analytics, ApplyResult, AppRow, Attention, Batch, CancelResult, CompaniesPage, ConfigView, Discovery, EventRow, JobDetail, JobRow, Overview, Page,
  PipelineData,
  Profile,
} from "./types";

export const useOverview = () => useQuery({ queryKey: ["overview"], queryFn: () => api<Overview>("/api/overview") });

export interface ExplorerParams {
  q?: string;
  status?: string[];
  lifecycle?: string[];
  ats?: string[];
  minScore?: number | null;
  company?: string;
  role?: string;
  location?: string;
  season?: string;
  postedDays?: number | null;
  foundAfter?: string | null;
  kind?: string;
  industry?: string;
  sort: string;
  desc: boolean;
  offset: number;
  limit: number;
}

export function explorerUrl(p: ExplorerParams): string {
  const u = new URLSearchParams({ sort: p.sort, desc: String(p.desc), offset: String(p.offset), limit: String(p.limit) });
  if (p.q) u.set("q", p.q);
  if (p.status?.length) u.set("status", p.status.join(","));
  if (p.lifecycle?.length) u.set("lifecycle", p.lifecycle.join(","));
  if (p.ats?.length) u.set("ats", p.ats.join(","));
  if (p.minScore !== null && p.minScore !== undefined) u.set("min_score", String(p.minScore));
  if (p.company) u.set("company", p.company);
  if (p.role) u.set("role", p.role);
  if (p.location) u.set("location", p.location);
  if (p.season) u.set("season", p.season);
  if (p.postedDays) u.set("posted_days", String(p.postedDays));
  if (p.foundAfter) u.set("found_after", p.foundAfter);
  if (p.kind) u.set("kind", p.kind);
  if (p.industry) u.set("industry", p.industry);
  return `/api/explorer?${u}`;
}

/** Discovery status. Polls every 2 s while a pass runs, otherwise every minute. */
export const useDiscovery = (since?: string | null) =>
  useQuery({
    queryKey: ["discovery", since ?? null],
    queryFn: () => api<Discovery>(`/api/discovery${since ? `?since=${encodeURIComponent(since)}` : ""}`),
    refetchInterval: (q) => (q.state.data?.progress?.running || q.state.data?.pending ? 2_000 : 60_000),
  });

export const useExplorer = (p: ExplorerParams, enabled = true) =>
  useQuery({ queryKey: ["explorer", p], enabled, queryFn: () => api<Page<JobRow>>(explorerUrl(p)), placeholderData: keepPreviousData });

export interface CompaniesParams { q?: string; industry?: string; status?: string; discipline?: string; offset?: number; limit?: number }

export const useCompanies = (p: CompaniesParams) => {
  const u = new URLSearchParams();
  for (const [k, v] of Object.entries(p)) if (v !== undefined && v !== "") u.set(k, String(v));
  return useQuery({ queryKey: ["companies", p], queryFn: () => api<CompaniesPage>(`/api/companies/browse?${u}`),
                    placeholderData: keepPreviousData, refetchInterval: 120_000 });
};

export const useJob = (id: string | null) =>
  useQuery({ queryKey: ["job", id], queryFn: () => api<JobDetail>(`/api/jobs/${id}`), enabled: !!id });

export const useApplication = (id: number | null) =>
  useQuery({ queryKey: ["applications", "detail", id], queryFn: () => api<JobDetail>(`/api/applications/${id}`), enabled: id !== null });

export const usePipeline = () => useQuery({ queryKey: ["pipeline"], queryFn: () => api<PipelineData>("/api/pipeline") });

/** Application attempts. `jobStatus` groups by where each job stands now and returns each job's latest attempt. */
export const useApplications = (status: string[], offset: number, limit = 50, jobStatus: string[] = [], board = "") =>
  useQuery({
    queryKey: ["applications", status, offset, limit, jobStatus, board],
    queryFn: () => api<Page<AppRow> & { drafts: number; cleared: number; snapshot: string; authorized: string[] }>(`/api/applications/page?board=${board}&offset=${offset}&limit=${limit}${status.length ? `&status=${status.join(",")}` : ""}${jobStatus.length ? `&job_status=${jobStatus.join(",")}` : ""}`),
    placeholderData: keepPreviousData,
  });

export const useAttention = () => useQuery({ queryKey: ["attention"], queryFn: () => api<Attention>("/api/attention") });

export const useMonitor = () =>
  useQuery({ queryKey: ["monitor"], queryFn: () => api<Record<string, unknown>>("/api/monitor") });

export const useEvents = (limit = 200) =>
  useQuery({ queryKey: ["events", limit], queryFn: () => api<EventRow[]>(`/api/events?limit=${limit}`), staleTime: Infinity });

export const useAnalytics = () =>
  useQuery({ queryKey: ["analytics"], queryFn: () => api<Analytics>("/api/analytics"), staleTime: 30_000 });

export const useConfig = () => useQuery({ queryKey: ["config"], queryFn: () => api<ConfigView>("/api/config") });

export const useProfile = () => useQuery({ queryKey: ["profile"], queryFn: () => api<Profile>("/api/profile") });

function useInvalidating<TArgs, TOut>(fn: (a: TArgs) => Promise<TOut>, keys: string[][]) {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: fn,
    onSettled: () => keys.forEach((k) => void qc.invalidateQueries({ queryKey: k })),
  });
}

export const useDraftDisplay = () =>
  useInvalidating((snapshot: string | null) => post("/api/applications/drafts", { snapshot }), [["applications"]]);

export const useJobAction = () =>
  useInvalidating(({ id, action }: { id: string; action: string }) => post<{ ok: boolean; status: string }>(`/api/jobs/${id}/action`, { action }),
    [["job"], ["explorer"], ["attention"], ["overview"], ["pipeline"], ["applications"], ["recovery"]]);

export const useBulk = () =>
  useInvalidating(({ ids, action }: { ids: string[]; action: "approve" | "skip" }) => post<{ changed: number }>("/api/jobs/bulk", { ids, action }),
    [["explorer"], ["attention"], ["overview"], ["pipeline"]]);

export interface RecoveryStep { job_id: string; company: string; title: string; status: string; action: string; why: string; questions_closed: number[]; questions_left: number }
export interface RecoveryPlan { steps: RecoveryStep[]; actionable: number; rechecks: number }

export const useRecovery = () => useQuery({ queryKey: ["recovery"], queryFn: () => api<RecoveryPlan>("/api/recovery") });

export const useRunRecovery = () =>
  useInvalidating(() => post<{ ok: boolean; done: Record<string, number> }>("/api/recovery", {}),
    [["recovery"], ["attention"], ["overview"], ["job"], ["explorer"], ["applications"]]);

export const useAnswer = () =>
  useInvalidating(({ id, answer }: { id: number; answer: string }) => post<{ ok: boolean; resumed: string[] }>(`/api/questions/${id}`, { answer }),
    [["attention"], ["overview"], ["profile"], ["answers"], ["job"], ["applications"], ["explorer"], ["recovery"]]);

export const useControl = () =>
  useInvalidating((action: string) => post<{ mode: string }>("/api/control", { action }), [["overview"], ["monitor"], ["config"]]);

export const useSaveConfig = () =>
  useInvalidating(({ patch, confirm }: { patch: Record<string, Record<string, unknown>>; confirm?: string }) =>
    put<ConfigView>("/api/config", { patch, confirm }), [["config"], ["overview"]]);

export const useSaveProfile = () =>
  useInvalidating(({ section, value }: { section: string; value: unknown }) => put<Profile>(`/api/profile/${section}`, { value }),
    [["profile"], ["explorer"], ["overview"]]);

export const useSaveKb = () =>
  useInvalidating(({ question, answer }: { question: string; answer: string }) => put<{ ok: boolean }>("/api/kb", { question, answer }), [["profile"]]);

export const useDeleteKb = () =>
  useInvalidating((qkey: string) => del<{ ok: boolean }>(`/api/kb/${encodeURIComponent(qkey)}`), [["profile"]]);

// ------------------------------------------------------------------ applying

export interface AutoSubmitView { auto_submit: boolean; blocked: string[]; forced_dry_run: boolean }

export const useAutoSubmit = () =>
  useQuery({ queryKey: ["auto-submit"], queryFn: () => api<AutoSubmitView>("/api/auto-submit"), refetchInterval: 15_000 });

export const useSetAutoSubmit = () =>
  useInvalidating((on: boolean) => post<AutoSubmitView>("/api/auto-submit", { on }),
    [["auto-submit"], ["config"], ["overview"], ["apply-preview"], ["explorer"], ["batch"]]);

export interface ApplyTarget {
  ids?: string[];
  q?: string;
  status?: string[];
  ats?: string[];
  min_score?: number | null;
  company?: string;
  role?: string;
  location?: string;
  season?: string;
  posted_days?: number | null;
  found_after?: string | null;
  kind?: string;
  industry?: string;
}

/** How many jobs an Apply All would queue right now (no side effects). */
export const useApplyPreview = (t: ApplyTarget, enabled = true) =>
  useQuery({
    queryKey: ["apply-preview", t],
    queryFn: () => post<ApplyResult>("/api/apply", { ...t, preview: true }),
    enabled,
    staleTime: 5_000,
  });

export const useApply = () =>
  useInvalidating((t: ApplyTarget) => post<ApplyResult>("/api/apply", t),
    [["explorer"], ["batch"], ["apply-preview"], ["applications"], ["overview"]]);

/** Cancel applications before they are submitted: these jobs, or everything the current batch hasn't finished. */
export const useCancelApply = () =>
  useInvalidating((t: { ids: string[] } | { batch: true }) => post<CancelResult>("/api/apply/cancel", t),
    [["explorer"], ["job"], ["batch"], ["apply-preview"], ["applications"], ["overview"], ["attention"]]);

/** Progress of the current Apply batch. Live events refresh it; while work is active it also re-checks every 4 s. */
export const useBatch = () =>
  useQuery({
    queryKey: ["batch"],
    queryFn: () => api<Batch>("/api/batch"),
    refetchInterval: (q) => (q.state.data && q.state.data.active > 0 ? 4_000 : false),
  });
