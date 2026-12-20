// Outreach: recruiters at companies you pick, one drafted message each, sent by you from your own browser.
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { api, del, post, put } from "./client";

export type Channel = "linkedin_note" | "linkedin_message" | "email";
export type MessageStatus = "draft" | "sent" | "replied" | "skipped";

export interface OutreachMessage {
  id: number;
  channel: Channel;
  subject: string | null;
  body: string;
  status: MessageStatus;
  preset_id: number | null;
  edited: boolean;
  opened_at: string | null;
  sent_at: string | null;
  updated_at: string | null;
  max_chars: number;
}
export interface Recruiter {
  id: number;
  name: string;
  title: string | null;
  reason: string | null;
  relevance: number;
  source: "hunter" | "brave" | "manual" | string;
  linkedin_url: string | null;
  has_email: boolean;
  /** What web research verified (null for people from other sources). */
  confidence: Confidence | null;
  headline: string | null;
  location: string | null;
  focus: string | null;
  doubts: string | null;
  checks: string[];
  evidence: Evidence[];
  verified_at: string | null;
  message: OutreachMessage | null;
}
export type Confidence = "verified" | "likely" | "unconfirmed";
export interface Evidence { url: string; title: string }
export interface ResearchSummary {
  started_at: string;
  seconds: number;
  searches: number;
  cost_usd: number;
  kept: number;
  candidates: number;
  dropped: { name: string; why: string }[];
  notes: string | null;
}
export interface SearchLink { label: string; url: string }
export interface CompanyGroup {
  company: string;
  applied: boolean;
  job: { id: string; title: string } | null;
  links: SearchLink[];
  recruiters: Recruiter[];
  research: ResearchSummary | null;
}
export interface Preset {
  id: number;
  name: string;
  guidance: string;
  channel: Channel;
  is_default: number;
}
export interface RunResult {
  company: string; found: number; kept: number; drafted?: number; notes: string[]; links: SearchLink[];
  research?: { status: string; kept: number; searches: number; cost_usd: number; seconds: number; reused?: boolean } | null;
}
export interface RunState {
  active: boolean;
  companies?: string[];
  done?: number;
  total?: number;
  current?: string | null;
  researching?: string[];
  results?: RunResult[];
  started?: number;
  finished?: number;
}
export interface OutreachSettings {
  automatic?: boolean; daily_cap: number; per_company: number; research_budget: number; research: boolean;
  sources: Record<"hunter" | "brave", boolean>;
}
export interface OutreachView {
  groups: CompanyGroup[];
  suggestions?: CompanyGroup[];
  research: { companies: number; usd: number; avg_seconds: number };
  presets: Preset[];
  settings: OutreachSettings;
  today: { sent: number; cap: number };
  run: RunState;
  channels: Record<Channel, { label: string; max_chars: number }>;
}
export interface PickCompany {
  company: string;
  applied: boolean;
  jobs: number;
  job: { id: string; title: string; score: number | null; status: string } | null;
  contacts: number;
  drafts: number;
  sent: number;
}
export interface HistoryRow {
  id: number;
  contact_id: number;
  company: string;
  channel: Channel;
  body: string;
  status: MessageStatus;
  sent_at: string | null;
  updated_at: string;
  name: string;
  title: string | null;
  linkedin_url: string | null;
}
export interface OpenResult { url: string; body: string; subject: string | null; channel: Channel; profile: boolean; sent_today: number; cap: number }

/** The Outreach page's one request; also prefetched when the pointer reaches the Outreach tab. */
export const outreachQuery = { queryKey: ["outreach"], queryFn: () => api<OutreachView>("/api/outreach") } as const;

export const useOutreach = () =>
  useQuery({
    ...outreachQuery,
    refetchInterval: (q) => (q.state.data?.run.active ? 1500 : q.state.data?.settings.automatic ? 15000 : false),
  });

export const useOutreachCompanies = (enabled: boolean) =>
  useQuery({ queryKey: ["outreach", "companies"], queryFn: () => api<PickCompany[]>("/api/outreach/companies"), enabled });

export const useOutreachHistory = () =>
  useQuery({ queryKey: ["outreach", "history"], queryFn: () => api<HistoryRow[]>("/api/outreach/history") });

function useOutreachMutation<V, R = unknown>(fn: (v: V) => Promise<R>) {
  const qc = useQueryClient();
  return useMutation({ mutationFn: fn, onSettled: () => qc.invalidateQueries({ queryKey: ["outreach"] }) });
}

export const useStartOutreach = () =>
  useOutreachMutation((v: { companies: string[]; preset_id?: number | null; refresh?: boolean }) => post<RunState>("/api/outreach/start", v));
export const useDraftMany = () =>
  useOutreachMutation((v: { contact_ids: number[]; preset_id: number }) =>
    post<{ drafted: number[]; skipped: { id: number; why: string }[] }>("/api/outreach/draft", v));
export const useAddRecruiter = () =>
  useOutreachMutation((v: { company: string; name: string; title: string; linkedin_url: string | null; preset_id: number | null; draft?: boolean }) =>
    post<OutreachMessage | { id: number }>("/api/outreach/recruiters", v));
export const useDismissRecruiter = () => useOutreachMutation((id: number) => post(`/api/outreach/recruiters/${id}/dismiss`));
export const useDraft = () =>
  useOutreachMutation((v: { id: number; preset_id?: number | null; regenerate?: boolean }) =>
    post<OutreachMessage & { writer: string; note: string }>(`/api/outreach/recruiters/${v.id}/draft`, { preset_id: v.preset_id ?? null, regenerate: !!v.regenerate }));
export const useEditMessage = () =>
  useOutreachMutation((v: { id: number; body: string; subject?: string | null }) => put<OutreachMessage>(`/api/outreach/messages/${v.id}`, { body: v.body, subject: v.subject ?? null }));
export const useOpenMessage = () => useOutreachMutation((id: number) => post<OpenResult>(`/api/outreach/messages/${id}/open`));
export const useMessageStatus = () =>
  useOutreachMutation((v: { id: number; status: MessageStatus }) => post<OutreachMessage>(`/api/outreach/messages/${v.id}/status`, { status: v.status }));
export const useSavePreset = () =>
  useOutreachMutation((v: { id?: number; name: string; guidance: string; channel: Channel; is_default: boolean }) =>
    v.id ? put<Preset>(`/api/outreach/presets/${v.id}`, v) : post<Preset>("/api/outreach/presets", v));
export const useDeletePreset = () => useOutreachMutation((id: number) => del(`/api/outreach/presets/${id}`));
export const useOutreachSettings = () =>
  useOutreachMutation((v: { automatic?: boolean; daily_cap?: number; per_company?: number; research_budget?: number }) => put<OutreachSettings>("/api/outreach/settings", v));
export const useSourceKey = () =>
  useOutreachMutation((v: { name: "hunter" | "brave"; key: string }) => put<OutreachSettings>(`/api/outreach/keys/${v.name}`, { key: v.key }));

/** "jane-doe-4a1b2c" in a profile link reads "Jane Doe": a starting point the user can correct. */
export function nameFromProfile(url: string): string {
  const m = url.match(/linkedin\.com\/in\/([A-Za-z0-9\-_%]+)/i);
  if (!m) return "";
  return m[1]!.split("-").filter((w) => w.length > 1 && !/\d/.test(w)).slice(0, 3)
    .map((w) => w[0]!.toUpperCase() + w.slice(1).toLowerCase()).join(" ");
}
