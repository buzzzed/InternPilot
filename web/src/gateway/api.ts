// The multi-user beta's account API (/gw/*). On a personal install there is no gateway and none of this is used.
import { useQuery, useQueryClient } from "@tanstack/react-query";

export type GwUser = {
  id: string; email: string; name: string; role: "admin" | "user"; status: "active" | "pending" | "suspended";
  email_verified: boolean; mfa: boolean; agent_authorized: boolean; created_at: number;
  terms_version: string | null; mfa_session: boolean | null;
};
export type GwMe = { user: GwUser; live_submissions: boolean; agents_enabled: boolean };
export type GwConfig = {
  beta: true; registration_enabled: boolean; waitlist_enabled: boolean; terms_version: string;
  email_configured: boolean; setup_needed: boolean;
  /** Engineering disciplines the request-access form offers (older servers don't send it). */
  waitlist_fields?: string[];
};

export class GwError extends Error {
  constructor(readonly status: number, message: string, readonly code: string = "") {
    super(message);
  }
}

export async function gw<T>(path: string, json?: unknown, method?: string): Promise<T> {
  const m = method ?? (json === undefined ? "GET" : "POST");
  const res = await fetch(path, {
    method: m, credentials: "same-origin",
    headers: m === "GET" ? {} : { "Content-Type": "application/json", "X-InternPilot": "1" },
    body: m === "GET" ? undefined : JSON.stringify(json ?? {}),
  });
  const text = await res.text();
  let data: unknown = null;
  try { data = text ? JSON.parse(text) : null; } catch { data = text; }
  if (!res.ok) {
    const d = data as { detail?: unknown; code?: string } | null;
    const msg = typeof d?.detail === "string" ? d.detail
      : Array.isArray(d?.detail) ? "Check the form and try again." : `Something went wrong (${res.status}).`;
    throw new GwError(res.status, msg, d?.code ?? "");
  }
  return data as T;
}

/** Whether this page is served by the beta gateway (JSON at /gw/config) or by a personal install (the app's HTML). */
export async function detectGateway(): Promise<GwConfig | null> {
  const res = await fetch("/gw/config", { credentials: "same-origin", signal: AbortSignal.timeout(15000) });
  const type = res.headers.get("content-type") ?? "";
  if (res.ok && type.includes("text/html") && (await res.text()).includes('id="root"')) return null;
  if (res.ok && type.includes("application/json")) {
    const config = await res.json();
    if (config?.beta === true) return config;
  }
  throw new Error("Unexpected gateway configuration response.");
}

export function useMe(enabled = true) {
  return useQuery({
    queryKey: ["gw", "me"], enabled, retry: false, staleTime: 60_000,
    // A focus refresh while copying recovery codes would unmount the only copy.
    refetchOnWindowFocus: (q) => q.state.data?.user.mfa !== false,
    refetchOnReconnect: (q) => q.state.data?.user.mfa !== false,
    queryFn: async () => {
      try {
        const r = await gw<GwMe | { user: null }>("/gw/me");
        return r.user ? (r as GwMe) : null;
      } catch (e) {
        if (e instanceof GwError && e.status === 401) return null;
        throw e;
      }
    },
  });
}

export function useRefreshMe() {
  const qc = useQueryClient();
  return () => qc.invalidateQueries({ queryKey: ["gw", "me"] });
}

export async function signOut() {
  await gw("/gw/logout", {});
  window.location.assign("/");
}

export const when = (ts: number | null | undefined) =>
  ts ? new Date(ts * 1000).toLocaleString(undefined, { month: "short", day: "numeric", hour: "numeric", minute: "2-digit" }) : "—";
export const day = (ts: number | null | undefined) =>
  ts ? new Date(ts * 1000).toLocaleDateString(undefined, { month: "short", day: "numeric", year: "numeric" }) : "—";
