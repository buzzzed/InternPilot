// Pure helpers for the side panel's Outreach section (unit-tested in test/outreach.test.mjs).

export type Confidence = "verified" | "likely" | "unconfirmed";
export type Channel = "linkedin_note" | "linkedin_message" | "email";

export interface OMessage {
  id: number; channel: Channel; subject: string | null; body: string; status: "draft" | "sent" | "replied" | "skipped";
  preset_id: number | null; edited: boolean; opened_at: string | null; sent_at: string | null; max_chars: number;
}
export interface ORecruiter {
  id: number; name: string; title: string | null; reason: string | null; relevance: number; source: string;
  linkedin_url: string | null; confidence: Confidence | null; headline: string | null; location: string | null;
  focus: string | null; doubts: string | null; checks: string[]; evidence: { url: string; title: string }[];
  message: OMessage | null;
}
export interface OResearch {
  started_at: string; seconds: number; searches: number; cost_usd: number; kept: number; candidates: number;
  dropped: { name: string; why: string }[]; notes: string | null;
}
export interface OGroup { company: string; applied: boolean; job: { id: string; title: string } | null; recruiters: ORecruiter[]; research: OResearch | null }
export interface OPreset { id: number; name: string; guidance: string; channel: Channel; is_default: number }
export interface ORun { active: boolean; done?: number; total?: number; current?: string | null; researching?: string[] }
export interface OView {
  groups: OGroup[]; presets: OPreset[]; run: ORun; today: { sent: number; cap: number };
  settings: { daily_cap: number; per_company: number; research: boolean };
}
export interface OCompany { company: string; applied: boolean; jobs: number; job: { title: string } | null; contacts: number; sent: number }
export interface OHistory { id: number; company: string; name: string; title: string | null; status: string; sent_at: string | null; updated_at: string; linkedin_url: string | null }

export const CONFIDENCE: Record<Confidence, { label: string; help: string }> = {
  verified: { label: "Verified", help: "LinkedIn headline shows the company, and a second source confirms them" },
  likely: { label: "Likely", help: "One check passed: the headline shows the company, or another source confirms them" },
  unconfirmed: { label: "Unconfirmed", help: "Found in search results, but nothing confirms they still recruit there" },
};

export const CHANNEL_LABEL: Record<Channel, string> = {
  linkedin_note: "Connection note", linkedin_message: "LinkedIn message", email: "Email",
};

export function ago(iso: string, now = Date.now()): string {
  const d = Math.floor((now - new Date(iso).getTime()) / 86400000);
  return d <= 0 ? "today" : d === 1 ? "yesterday" : `${d} days ago`;
}

/** "2 of 3 passed verification · 11 searches · 41s · $0.52 · today" */
export function researchLine(r: OResearch | null, now = Date.now()): string {
  if (!r) return "";
  return `${r.kept} of ${r.candidates} passed verification · ${r.searches} searches · ${Math.round(r.seconds)}s · $${r.cost_usd.toFixed(2)} · ${ago(r.started_at, now)}`;
}

/** Companies to offer: history matches first (applied first, as the backend sorts), then "Add <typed>" if new. */
export function companyChoices(all: OCompany[], q: string, extra: string[], limit = 8): { rows: OCompany[]; add: string | null } {
  const t = q.trim().toLowerCase();
  const rows = all.filter((c) => !t || c.company.toLowerCase().includes(t)).slice(0, limit);
  const known = all.some((c) => c.company.toLowerCase() === t) || extra.some((c) => c.toLowerCase() === t);
  return { rows, add: t && !known ? q.trim() : null };
}

/** Recruiters that can still be picked for a new message: no message yet. */
export function selectable(groups: OGroup[]): Set<number> {
  const out = new Set<number>();
  for (const g of groups) for (const r of g.recruiters) if (!r.message) out.add(r.id);
  return out;
}

/** Cards worth showing: anyone left to write to or send, or a researched company with nobody verified. */
export function openGroups(groups: OGroup[]): OGroup[] {
  return groups.filter((g) => g.recruiters.some((r) => !r.message || r.message.status === "draft") || (!g.recruiters.length && !!g.research));
}

export function runText(run: ORun): string {
  const names = run.researching?.length ? run.researching.join(", ") : run.current ?? "";
  return `Researching${names ? ` ${names}` : ""} · ${run.done ?? 0} of ${run.total ?? 0} done`;
}

export function initialsOf(name: string): string {
  return name.split(/\s+/).filter(Boolean).slice(0, 2).map((w) => w[0]!.toUpperCase()).join("");
}
