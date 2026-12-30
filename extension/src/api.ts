// The connection to the local backend. The native messaging host (registered by scripts/install.sh) tells the
// extension where the backend listens and the token to send; Chrome lets only this extension start that host.
// The token is kept in chrome.storage.session: memory only, never written to disk by the extension.
import type { CancelResult, CompanyInfo, NeedsState, PanelJob, Summary } from "./logic.js";

export const HOST = "com.internpilot.host";

interface Conn { base: string; token: string }

export class NotInstalled extends Error {}
export class Offline extends Error {}

function native<T>(msg: object): Promise<T> {
  return new Promise((resolve, reject) => {
    chrome.runtime.sendNativeMessage(HOST, msg, (resp: T) => {
      const err = chrome.runtime.lastError;
      if (err) reject(new NotInstalled(err.message ?? "native host unavailable"));
      else resolve(resp);
    });
  });
}

async function conn(fresh = false): Promise<Conn> {
  if (!fresh) {
    const { conn: c } = (await chrome.storage.session.get("conn")) as { conn?: Conn };
    if (c?.base && c?.token) return c;
  }
  const r = await native<{ ok: boolean; base?: string; token?: string; error?: string }>({ cmd: "hello" });
  if (!r?.ok || !r.base || !r.token) throw new NotInstalled(r?.error ?? "native host gave no connection");
  const c = { base: r.base, token: r.token };
  await chrome.storage.session.set({ conn: c });
  return c;
}

export async function call<T>(path: string, init: RequestInit = {}): Promise<T> {
  for (const fresh of [false, true]) {
    const c = await conn(fresh);
    let res: Response;
    try {
      res = await fetch(c.base + path, {
        ...init,
        headers: { ...(init.headers ?? {}), Authorization: `Bearer ${c.token}`, "X-InternPilot": "1", "Content-Type": "application/json" },
        cache: "no-store",
      });
    } catch {
      throw new Offline("the InternPilot backend is not answering");
    }
    if (res.status === 401 && !fresh) continue; // token rotated (data folder reset): ask the host again
    if (!res.ok) throw new Error(`${res.status} ${(await res.text()).slice(0, 120)}`);
    return (await res.json()) as T;
  }
  throw new Error("unauthorized");
}

export const getSummary = () => call<Summary>("/api/summary");

export const control = (action: "pause" | "resume" | "discover") =>
  call<{ mode: string }>("/api/ext/control", { method: "POST", body: JSON.stringify({ action }) });

/** Ask launchd to start the background service (it normally starts at login and restarts after a crash). */
export const startService = () => native<{ ok: boolean; error?: string }>({ cmd: "start" });

export async function dashboardBase(): Promise<string> {
  try {
    return (await conn()).base;
  } catch {
    return "http://127.0.0.1:8765";
  }
}

/** Focus an open dashboard tab (navigating it to `path`) or open a new one. */
export async function openDashboard(path = "/"): Promise<void> {
  const base = await dashboardBase();
  const url = base + path;
  const tabs = await chrome.tabs.query({ url: `${base}/*` });
  const t = tabs[0];
  if (t?.id !== undefined) {
    await chrome.tabs.update(t.id, { url, active: true });
    if (t.windowId !== undefined) await chrome.windows.update(t.windowId, { focused: true });
  } else {
    await chrome.tabs.create({ url });
  }
}

// ------------------------------------------------------------------ side panel

export interface JobsPage { total: number; items: PanelJob[]; live: boolean; mode: string; agent_alive: boolean }
export interface ApplyResult { count: number; already_queued: number; excluded: Record<string, number>; live: boolean; auto_submit?: boolean; batch_id?: string | null; mode: string; agent_alive: boolean }

export const getJobs = (view: "open" | "eligible", q = "") =>
  call<JobsPage>(`/api/ext/jobs?view=${view}${q ? `&q=${encodeURIComponent(q)}` : ""}`);

export const applyJobs = (body: { ids: string[] } | { all: true }, preview = false) =>
  call<ApplyResult>("/api/ext/apply", { method: "POST", body: JSON.stringify({ ...body, preview }) });

/** Cancel one application before it is submitted (the server refuses once Submit was clicked). */
export const cancelApply = (id: string) =>
  call<CancelResult>("/api/ext/apply/cancel", { method: "POST", body: JSON.stringify({ ids: [id] }) });

export const setAutoSubmit = (on: boolean) =>
  call<{ auto_submit: boolean; blocked: string[]; forced_dry_run: boolean }>("/api/ext/auto-submit",
    { method: "POST", body: JSON.stringify({ on }) });

export const importPosting = (url: string) =>
  call<{ added: boolean; job: { id: string; company: string; title: string; status: string; score: number | null } }>(
    "/api/ext/import", { method: "POST", body: JSON.stringify({ url }) });

export const getLogos = () => call<{ companies: Record<string, CompanyInfo>; pending: number }>("/api/logos");

/** A logo image as an object URL. It is fetched with the token (an <img> could not send it) and kept for the
 * panel's lifetime; null when it cannot be loaded, so the caller shows initials. */
const logoCache = new Map<string, Promise<string | null>>();
export function logoUrl(path: string): Promise<string | null> {
  let p = logoCache.get(path);
  if (!p) {
    p = (async () => {
      try {
        const c = await conn();
        const res = await fetch(c.base + path, { headers: { Authorization: `Bearer ${c.token}` } });
        if (!res.ok || res.headers.get("content-type") !== "image/png") return null;
        return URL.createObjectURL(await res.blob());
      } catch {
        return null;
      }
    })();
    logoCache.set(path, p);
  }
  return p;
}

// ------------------------------------------------------------------ Needs you: verification you finish, the agent submits
export const getNeeds = () => call<NeedsState>("/api/ext/attention");

export const verify = (job_id: string) =>
  call<{ ok: boolean; job_id: string }>("/api/ext/verify", { method: "POST", body: JSON.stringify({ job_id }) });
