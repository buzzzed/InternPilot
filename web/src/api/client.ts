// Thin fetch wrapper. The session cookie is set when the page loads; mutations carry the CSRF header.

export class ApiError extends Error {
  readonly status: number;
  readonly detail: unknown;
  constructor(status: number, detail: unknown) {
    super(typeof detail === "string" ? detail : describe(detail) || `HTTP ${status}`);
    this.status = status;
    this.detail = detail;
  }
}

function describe(detail: unknown): string {
  if (detail && typeof detail === "object") {
    const d = detail as { message?: string; reasons?: string[] };
    if (d.message) return d.reasons?.length ? `${d.message}: ${d.reasons.join("; ")}` : d.message;
    if (Array.isArray(detail)) return detail.map((e: { msg?: string }) => e.msg ?? "").join("; ");
  }
  return "";
}

let reloading = false;

export async function api<T>(path: string, init?: RequestInit & { json?: unknown }): Promise<T> {
  const headers = new Headers(init?.headers);
  let body = init?.body;
  if (init?.json !== undefined) {
    headers.set("Content-Type", "application/json");
    body = JSON.stringify(init.json);
  }
  const method = (init?.method ?? "GET").toUpperCase();
  if (method !== "GET") headers.set("X-InternPilot", "1");
  const res = await fetch(path, { ...init, method, headers, body, credentials: "same-origin" });
  if (res.status === 401 && !reloading) {
    reloading = true;
    if (window.__ipGateway) {
      // Beta server: the session ended (signed out elsewhere, expired, or revoked). Back to sign-in.
      window.location.assign(`/login?next=${encodeURIComponent(window.location.pathname + window.location.search)}`);
    } else {
      // The server restarted with a new session secret: reloading the page picks up a fresh cookie.
      window.location.reload();
    }
  }
  const text = await res.text();
  const data: unknown = text ? safeJson(text) : null;
  if (!res.ok) {
    const detail = data && typeof data === "object" && "detail" in data ? (data as { detail: unknown }).detail : text;
    throw new ApiError(res.status, detail);
  }
  return data as T;
}

function safeJson(text: string): unknown {
  try {
    return JSON.parse(text);
  } catch {
    return text;
  }
}

export const post = <T>(path: string, json?: unknown) => api<T>(path, { method: "POST", json: json ?? {} });
export const put = <T>(path: string, json: unknown) => api<T>(path, { method: "PUT", json });
export const del = <T>(path: string) => api<T>(path, { method: "DELETE" });
