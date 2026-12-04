const nf = new Intl.NumberFormat("en-US");

export const num = (v: number | null | undefined, digits = 0): string =>
  v === null || v === undefined || Number.isNaN(v) ? "—" : digits ? v.toFixed(digits) : nf.format(Math.round(v));

export const usd = (v: number | null | undefined): string => {
  if (v === null || v === undefined) return "—";
  if (v === 0) return "$0";
  if (Math.abs(v) < 0.01) return `$${v.toFixed(4)}`;
  return `$${v.toFixed(2)}`;
};

export const pct = (v: number | null | undefined, digits = 0): string =>
  v === null || v === undefined ? "—" : `${(v * 100).toFixed(digits)}%`;

export function duration(s: number | null | undefined): string {
  if (s === null || s === undefined) return "—";
  if (s < 60) return `${s.toFixed(s < 10 ? 1 : 0)}s`;
  const m = Math.floor(s / 60);
  if (m < 60) return `${m}m ${Math.round(s % 60)}s`;
  const h = Math.floor(m / 60);
  if (h < 48) return `${h}h ${m % 60}m`;
  return `${Math.floor(h / 24)}d ${h % 24}h`;
}

export function ago(iso: string | number | null | undefined, now = Date.now()): string {
  if (iso === null || iso === undefined || iso === "") return "—";
  const t = typeof iso === "number" ? iso * (iso < 1e12 ? 1000 : 1) : Date.parse(iso);
  if (Number.isNaN(t)) return "—";
  const s = Math.round((now - t) / 1000);
  if (Math.abs(s) < 45) return s >= 0 ? "just now" : "in a moment";
  const fmt = (v: number, u: string) => (s >= 0 ? `${v}${u} ago` : `in ${v}${u}`);
  const a = Math.abs(s);
  if (a < 3600) return fmt(Math.round(a / 60), "m");
  if (a < 86400) return fmt(Math.round(a / 3600), "h");
  return fmt(Math.round(a / 86400), "d");
}

export const date = (iso: string | null | undefined): string =>
  iso ? new Date(iso).toLocaleDateString("en-US", { month: "short", day: "numeric" }) : "—";

export const time = (iso: string | null | undefined): string =>
  iso ? new Date(iso).toLocaleTimeString("en-US", { hour: "2-digit", minute: "2-digit", second: "2-digit", hour12: false }) : "—";

export const datetime = (iso: string | null | undefined): string =>
  iso
    ? new Date(iso).toLocaleString("en-US", { month: "short", day: "numeric", hour: "2-digit", minute: "2-digit", hour12: false })
    : "—";

const ACRONYMS: Record<string, string> = { llm: "LLM", us: "US", api: "API", ats: "ATS", gpa: "GPA", eeo: "EEO", url: "URL", usd: "USD", ml: "ML", ai: "AI" };

export const humanize = (s: string | null | undefined): string =>
  s
    ? s.replace(/_/g, " ").toLowerCase().replace(/\b[a-z]+\b/g, (w) => ACRONYMS[w] ?? w).replace(/^\w/, (c) => c.toUpperCase())
    : "—";
