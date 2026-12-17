// The beta administrator's dashboard: invitations, accounts, waitlist, feedback, security, costs and controls.
// It shows account-level facts only; nobody's profile, resume, answers or applications appear here.
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { type ReactNode, useState } from "react";
import * as Icon from "../components/icons";
import { PageHeader, Segmented } from "../components/kit";
import { Button, cx, Input, Loading, Stat } from "../components/ui";
import { day, GwError, gw, when } from "./api";
import { Notice } from "./AuthPages";

type Overview = {
  users: number; active_users: number; max_users: number; pending_invitations: number; waitlist: number;
  feedback_new: number; security_events_24h: number; ai_usd_today: number | null; ai_usd_30d: number | null; ai_budget_month: number;
  over_budget: boolean; server_usd_month: number; server_share_per_user: number; max_running_agents: number;
  running_agents: Array<{ user_id: string; since: number; idle_s: number; reason: string; ready: boolean; rss_mb: number }>;
  disk_free_gb: number; disk_total_gb: number; email_configured: boolean; controls: Record<string, boolean>;
};
type Invitation = {
  id: number; email: string | null; note: string; max_uses: number; uses: number; expires_at: number;
  revoked_at: number | null; created_at: number; emailed: number; state: string; accepted_by: Array<{ email: string | null; at: number }>;
};
type AdminUser = {
  id: string; email: string; name: string; role: string; status: string; email_verified: boolean; mfa: boolean;
  agent_authorized: boolean; created_at: number; last_login_at: number | null; sessions: number; running: boolean;
  limits: Record<string, number>; ai_usd_today: number | null; ai_usd_30d: number | null; applications_today: number;
  applications_30d: number; storage_mb: number;
};
type Wait = { id: number; email: string; name: string; school: string; note: string; status: string; created_at: number };
type Fb = { id: number; kind: string; message: string; context: Record<string, string>; status: string; admin_note: string | null; created_at: number; email: string | null };
type Audit = { id: number; ts: number; actor_email: string | null; action: string; target: string; detail: Record<string, unknown>; ip: string };
type Sec = { events: Array<{ id: number; ts: number; kind: string; ip: string; subject: string; detail: Record<string, unknown> }>; week: Array<{ kind: string; n: number }> };
type Mail = { id: number; ts: number; to_addr: string; subject: string; status: string; error: string };
type HealthStatus = "healthy" | "degraded" | "unavailable" | "unknown";
type HealthCard = { key: string; label: string; status: HealthStatus; summary: string; action: string; facts: Record<string, unknown> };
type HealthAlert = { ts: number; key: string; label: string; status: HealthStatus; kind: string; summary: string; action: string };
type HealthEvent = { ts: number; kind: string; account: string; detail: string };
export type HealthReport = {
  as_of: number; status: HealthStatus; headline: string; cards: HealthCard[]; alerts: HealthAlert[];
  events: HealthEvent[]; problems_24h: number;
};

const usd = (n: number | null) => n == null ? "Unknown" : `$${n < 1 ? n.toFixed(3) : n.toFixed(2)}`;

function useAdmin<T>(key: string) {
  return useQuery({ queryKey: ["gw", "admin", key], queryFn: () => gw<T>(`/gw/admin/${key}`) });
}
function useAct<A, R = unknown>(fn: (a: A) => Promise<R>) {
  const qc = useQueryClient();
  return useMutation({ mutationFn: fn, onSuccess: () => qc.invalidateQueries({ queryKey: ["gw", "admin"] }) });
}

function Panel({ title, actions, children }: { title?: string; actions?: ReactNode; children: ReactNode }) {
  return (
    <section className="surface rounded-[20px] p-4 md:p-5">
      {(title || actions) && (
        <div className="mb-3 flex flex-wrap items-center justify-between gap-2">
          {title && <h2 className="font-display text-[22px] leading-tight text-ink">{title}</h2>}
          {actions}
        </div>
      )}
      {children}
    </section>
  );
}

function Table({ head, children, empty }: { head: string[]; children: ReactNode; empty?: boolean }) {
  return (
    <div className="-mx-1 overflow-x-auto">
      <table className="w-full min-w-[640px] text-left text-[13px]">
        <thead><tr className="text-[11.5px] uppercase tracking-[0.06em] text-ink-3">{head.map((h) => <th key={h} className="px-2 pb-2 font-medium">{h}</th>)}</tr></thead>
        <tbody className="[&>tr]:border-t [&>tr]:border-white/[0.05] [&_td]:px-2 [&_td]:py-2 [&_td]:align-top">{children}</tbody>
      </table>
      {empty && <div className="py-6 text-center text-[13px] text-ink-3">Nothing yet.</div>}
    </div>
  );
}

function Pill({ tone, children }: { tone: "good" | "warn" | "bad" | "muted" | "info"; children: ReactNode }) {
  const t = { good: "bg-good/15 text-good-ink", warn: "bg-warn/15 text-warn-ink", bad: "bg-bad/15 text-bad-ink", muted: "bg-white/[0.07] text-ink-3", info: "bg-info/15 text-info-ink" }[tone];
  return <span className={cx("inline-flex rounded-[7px] px-2 py-0.5 text-[11.5px] font-medium", t)}>{children}</span>;
}

function Copy({ text, label }: { text: string; label: string }) {
  const [done, setDone] = useState(false);
  return (
    <Button size="sm" onClick={() => { void navigator.clipboard.writeText(text); setDone(true); setTimeout(() => setDone(false), 1500); }}>
      {done ? <Icon.Check size={12} /> : <Icon.Copy size={12} />}{done ? "Copied" : label}
    </Button>
  );
}

// ------------------------------------------------------------------ health
// What the owner needs without terminal logs: is each part working, what's wrong, and what to do about it.
const HEALTH: Record<HealthStatus, { word: string; tone: "good" | "warn" | "bad" | "muted"; glyph: string }> = {
  healthy: { word: "Working", tone: "good", glyph: "●" },
  degraded: { word: "Needs attention", tone: "warn", glyph: "▲" },
  unavailable: { word: "Not working", tone: "bad", glyph: "■" },
  unknown: { word: "Unknown", tone: "muted", glyph: "○" },
};

function HealthPill({ status }: { status: HealthStatus }) {
  const h = HEALTH[status];
  return <Pill tone={h.tone}><span aria-hidden className="mr-1 text-[9px]">{h.glyph}</span>{h.word}</Pill>;
}

const ago = (ts: number) => {
  const s = Math.max(0, Date.now() / 1000 - ts);
  return s < 120 ? "just now" : s < 7200 ? `${Math.round(s / 60)} min ago` : s < 172800 ? `${Math.round(s / 3600)} h ago` : `${Math.round(s / 86400)} days ago`;
};
const TIME_FACT = /(_at|^last_success|^last_backup|^last_failure|^last_restore_test|^off_server_copy)$/;
function factValue(k: string, v: unknown): string {
  if (v == null) return k.startsWith("last") || TIME_FACT.test(k) ? "never" : "—";
  if (typeof v === "boolean") return v ? "yes" : "no";
  if (typeof v === "number" && TIME_FACT.test(k) && v > 1e9) return ago(v);
  if (typeof v === "object") return Object.entries(v as Record<string, number>).map(([a, n]) => `${n} ${a}`).join(" · ") || "none";
  return String(v);
}

export function HealthTab() {
  const q = useAdmin<HealthReport>("health");
  const qc = useQueryClient();
  const check = useMutation({ mutationFn: () => gw<HealthReport>("/gw/admin/health/check", {}),
    onSuccess: (r) => qc.setQueryData(["gw", "admin", "health"], r) });
  if (q.error) return <Notice>{q.error instanceof Error ? q.error.message : "Health could not be loaded."} Try again in a minute; if the whole admin page fails, the server itself may be down.</Notice>;
  if (!q.data) return <Loading rows={6} />;
  const h = q.data;
  return (
    <div className="space-y-4">
      <Panel>
        <div className="flex flex-wrap items-center justify-between gap-3">
          <div className="min-w-0">
            <div className="flex items-center gap-2"><HealthPill status={h.status} /><span className="text-[12px] text-ink-3">checked {ago(h.as_of)}</span></div>
            <h2 className="mt-2 font-display text-[22px] leading-tight text-ink">{h.headline}</h2>
            <p className="mt-1 text-[12.5px] text-ink-3">“Unknown” means there is no recent evidence either way (for example no AI call yet); it is never counted as working. Problems are emailed to you as they start and when they clear.</p>
          </div>
          <Button size="sm" onClick={() => check.mutate()} disabled={check.isPending}>{check.isPending ? "Checking…" : "Check now"}</Button>
        </div>
      </Panel>
      <div className="grid gap-3 md:grid-cols-2">
        {h.cards.map((c) => (
          <section key={c.key} aria-label={c.label} className={cx("surface rounded-[20px] p-4", c.status === "unavailable" && "ring-1 ring-inset ring-bad/40")}>
            <div className="flex items-center justify-between gap-2">
              <h3 className="text-[14px] font-medium text-ink">{c.label}</h3>
              <HealthPill status={c.status} />
            </div>
            <p className="mt-2 text-[13px] leading-snug text-ink-2">{c.summary}</p>
            {c.action && c.status !== "healthy" && <p className="mt-2 text-[12.5px] leading-snug text-ink"><span className="text-ink-3">What to do: </span>{c.action}</p>}
            {Object.keys(c.facts).length > 0 && (
              <dl className="mt-3 grid grid-cols-2 gap-x-3 gap-y-1 text-[11.5px]">
                {Object.entries(c.facts).slice(0, 6).map(([k, v]) => (
                  <div key={k} className="min-w-0"><dt className="truncate text-ink-3">{k.replace(/_/g, " ")}</dt><dd className="num truncate text-ink-2" title={factValue(k, v)}>{factValue(k, v)}</dd></div>
                ))}
              </dl>
            )}
          </section>
        ))}
      </div>
      <Panel title="Recent alerts">
        {h.alerts.length === 0 ? <div className="text-[13px] text-ink-3">No alerts yet. When an area stops working or recovers, it is listed here and emailed to you.</div> : (
          <Table head={["When", "Area", "Change", "Details"]}>
            {h.alerts.map((a) => <tr key={`${a.ts}-${a.key}`}><td className="whitespace-nowrap text-ink-3">{ago(a.ts)}</td><td className="text-ink">{a.label}</td><td>{a.kind === "recovered" ? <Pill tone="good">Recovered</Pill> : <HealthPill status={a.status} />}</td><td className="text-ink-2">{a.summary}</td></tr>)}
          </Table>
        )}
      </Panel>
      <Panel title="Agent activity">
        <p className="mb-2 text-[12px] text-ink-3">Starts, stops and problems for each account's agent (accounts are shown by a short reference, not by name). {h.problems_24h} problem{h.problems_24h === 1 ? "" : "s"} in the last 24 hours.</p>
        <Table head={["When", "Account", "Event", "Reason"]} empty={!h.events.length}>
          {h.events.map((e, i) => <tr key={i}><td className="whitespace-nowrap text-ink-3">{ago(e.ts)}</td><td className="num text-ink-2">{e.account || "catalog"}</td><td>{e.kind === "crashed" ? <Pill tone="bad">stopped unexpectedly</Pill> : e.kind === "refused" ? <Pill tone="warn">had to wait</Pill> : e.kind === "not_ready" ? <Pill tone="warn">slow to start</Pill> : <Pill tone="muted">{e.kind.replace(/_/g, " ")}</Pill>}</td><td className="text-ink-2">{e.detail}</td></tr>)}
        </Table>
      </Panel>
    </div>
  );
}

// ------------------------------------------------------------------ overview
function OverviewTab() {
  const q = useAdmin<Overview>("overview");
  if (!q.data) return <Loading rows={5} />;
  const o = q.data;
  return (
    <div className="space-y-4">
      {!o.email_configured && <Notice tone="info">Email isn't set up, so invitations, confirmations and resets aren't sent. Copy invitation links from Invitations and send them yourself; give people reset links from Accounts. Set INTERNPILOT_SMTP_* on the server to send email.</Notice>}
      {o.over_budget && <Notice>The monthly AI budget for beta users is used up, so their agents are paused. Raise it in Controls or wait for the month to roll over.</Notice>}
      <div className="grid grid-cols-2 gap-3 md:grid-cols-4">
        <Stat label="Beta accounts" value={`${o.users} / ${o.max_users}`} sub={`${o.active_users} active`} />
        <Stat label="Open invitations" value={o.pending_invitations} sub={`${o.waitlist} on the waitlist`} />
        <Stat label="AI spend, 30 days" value={usd(o.ai_usd_30d)} sub={`budget ${usd(o.ai_budget_month)} · today ${usd(o.ai_usd_today)}`} tone={o.over_budget ? "bad" : undefined} />
        <Stat label="New feedback" value={o.feedback_new} sub={`${o.security_events_24h} security events today`} />
      </div>
      <Panel title="System">
        <div className="grid gap-3 text-[13px] md:grid-cols-3">
          <div><div className="text-ink-3">Agents running</div><div className="text-ink">{o.running_agents.length} of {o.max_running_agents} at once</div></div>
          <div><div className="text-ink-3">Disk free</div><div className="text-ink">{o.disk_free_gb} of {o.disk_total_gb} GB</div></div>
          <div><div className="text-ink-3">Server</div><div className="text-ink">{usd(o.server_usd_month)}/month · {usd(o.server_share_per_user)} per account</div></div>
        </div>
        {o.running_agents.length > 0 && (
          <div className="mt-3 flex flex-wrap gap-2">
            {o.running_agents.map((a) => <Pill key={a.user_id} tone={a.ready ? "good" : "warn"}>{a.user_id.slice(0, 6)} · {a.reason} · idle {Math.round(a.idle_s / 60)}m{a.rss_mb ? ` · ${a.rss_mb} MB` : ""}</Pill>)}
          </div>
        )}
      </Panel>
    </div>
  );
}

// ------------------------------------------------------------------ invitations
function InvitationsTab() {
  const q = useAdmin<Invitation[]>("invitations");
  const [email, setEmail] = useState("");
  const [uses, setUses] = useState(1);
  const [days, setDays] = useState(7);
  const [note, setNote] = useState("");
  const [send, setSend] = useState(true);
  const [made, setMade] = useState<{ url: string; code: string; emailed: boolean; email: string | null } | null>(null);
  const create = useAct(() => gw<{ url: string; code: string; emailed: boolean; email: string | null }>("/gw/admin/invitations",
    { email: email.trim() || null, max_uses: uses, days, note, send_email: send && !!email.trim() }));
  const revoke = useAct((id: number) => gw(`/gw/admin/invitations/${id}/revoke`, {}));
  return (
    <div className="space-y-4">
      <Panel title="New invitation">
        <form className="grid gap-3 md:grid-cols-[1.4fr_0.6fr_0.6fr_1fr_auto] md:items-end" onSubmit={async (e) => {
          e.preventDefault();
          const r = await create.mutateAsync(undefined);
          setMade(r); setEmail(""); setNote("");
        }}>
          <label className="grid gap-1 text-[12px] text-ink-3">Email (optional: locks it to one address)<Input type="email" value={email} onChange={(e) => setEmail(e.target.value)} placeholder="name@school.edu" className="h-9" /></label>
          <label className="grid gap-1 text-[12px] text-ink-3">Uses<Input type="number" min={1} max={50} value={uses} onChange={(e) => setUses(Number(e.target.value))} className="h-9" /></label>
          <label className="grid gap-1 text-[12px] text-ink-3">Expires in (days)<Input type="number" min={1} max={90} value={days} onChange={(e) => setDays(Number(e.target.value))} className="h-9" /></label>
          <label className="grid gap-1 text-[12px] text-ink-3">Note (only you see it)<Input value={note} onChange={(e) => setNote(e.target.value)} className="h-9" /></label>
          <Button variant="primary" type="submit" disabled={create.isPending}>Create</Button>
          <label className="flex items-center gap-2 text-[12.5px] text-ink-2 md:col-span-5"><input type="checkbox" checked={send} onChange={(e) => setSend(e.target.checked)} />Email it to that address (when email is set up)</label>
        </form>
        {create.error && <div className="mt-3"><Notice>{create.error instanceof GwError ? create.error.message : "Couldn't create it."}</Notice></div>}
        {made && (
          <div className="mt-4 space-y-2 rounded-[14px] bg-black/20 p-3.5">
            <div className="text-[13px] text-ink-2">{made.emailed ? `Emailed to ${made.email}.` : "Send this to the person yourself. It's shown only now."}</div>
            <div className="flex flex-wrap items-center gap-2"><code className="min-w-0 flex-1 break-all text-[12.5px] text-ink">{made.url}</code><Copy text={made.url} label="Copy link" /></div>
            <div className="flex flex-wrap items-center gap-2"><span className="text-[12.5px] text-ink-3">Code</span><code className="font-mono text-[14px] tracking-[0.08em] text-champagne">{made.code}</code><Copy text={made.code} label="Copy code" /></div>
          </div>
        )}
      </Panel>
      <Panel title="All invitations">
        <Table head={["For", "State", "Used", "Expires", "Accepted by", ""]} empty={!q.data?.length}>
          {(q.data ?? []).map((i) => (
            <tr key={i.id}>
              <td><div className="text-ink">{i.email ?? "Anyone with the link"}</div>{i.note && <div className="text-[12px] text-ink-3">{i.note}</div>}</td>
              <td><Pill tone={i.state === "active" ? "good" : i.state === "used" ? "info" : "muted"}>{i.state}</Pill></td>
              <td className="num">{i.uses} / {i.max_uses}</td>
              <td className="text-ink-2">{day(i.expires_at)}</td>
              <td className="text-ink-2">{i.accepted_by.map((a) => a.email ?? "deleted account").join(", ") || "—"}</td>
              <td className="text-right">{i.state === "active" && <Button size="sm" variant="ghost" onClick={() => revoke.mutate(i.id)}>Revoke</Button>}</td>
            </tr>
          ))}
        </Table>
      </Panel>
    </div>
  );
}

// ------------------------------------------------------------------ accounts
function UsersTab() {
  const q = useAdmin<AdminUser[]>("users");
  const patch = useAct(({ id, body }: { id: string; body: Record<string, unknown> }) => gw(`/gw/admin/users/${id}`, body, "PATCH"));
  const revoke = useAct((id: string) => gw(`/gw/admin/users/${id}/revoke-sessions`, {}));
  const stop = useAct((id: string) => gw(`/gw/admin/users/${id}/stop-agent`, {}));
  const remove = useAct((id: string) => gw(`/gw/admin/users/${id}`, undefined, "DELETE"));
  const [reset, setReset] = useState<{ id: string; url: string } | null>(null);
  const [confirmDel, setConfirmDel] = useState<string | null>(null);
  const err = patch.error ?? revoke.error ?? remove.error;
  return (
    <Panel title="Accounts">
      {err && <div className="mb-3"><Notice>{err instanceof GwError ? err.message : "That didn't work."}</Notice></div>}
      {reset && <div className="mb-3 flex flex-wrap items-center gap-2 rounded-[14px] bg-black/20 p-3"><span className="text-[12.5px] text-ink-2">Reset link (30 minutes, once):</span><code className="min-w-0 flex-1 break-all text-[12px]">{reset.url}</code><Copy text={reset.url} label="Copy" /></div>}
      <Table head={["Account", "Status", "Usage (today / 30 days)", "Storage", "Last sign-in", "Actions"]} empty={!q.data?.length}>
        {(q.data ?? []).map((u) => (
          <tr key={u.id}>
            <td>
              <div className="text-ink">{u.name || u.email}</div>
              <div className="text-[12px] text-ink-3">{u.email}{u.role === "admin" && " · administrator"}</div>
              <div className="mt-1 flex flex-wrap gap-1">
                {!u.email_verified && <Pill tone="warn">email not confirmed</Pill>}
                {u.mfa && <Pill tone="info">2FA</Pill>}
                {!u.agent_authorized && <Pill tone="warn">agent permission revoked</Pill>}
                {u.running && <Pill tone="good">agent running</Pill>}
              </div>
            </td>
            <td><Pill tone={u.status === "active" ? "good" : u.status === "pending" ? "warn" : "bad"}>{u.status}</Pill></td>
            <td className="text-ink-2"><span className="num">{usd(u.ai_usd_today)} / {usd(u.ai_usd_30d)}</span> AI<br /><span className="num">{u.applications_today ?? "?"} / {u.applications_30d ?? "?"}</span> applications</td>
            <td className="num text-ink-2">{u.storage_mb} MB</td>
            <td className="text-ink-2">{when(u.last_login_at)}<div className="text-[12px] text-ink-3">{u.sessions} device{u.sessions === 1 ? "" : "s"}</div></td>
            <td>
              {u.role !== "admin" && (
                <div className="flex flex-wrap gap-1">
                  {u.status === "pending" && <Button size="sm" variant="primary" onClick={() => patch.mutate({ id: u.id, body: { status: "active" } })}>Approve</Button>}
                  {u.status === "active" && <Button size="sm" onClick={() => patch.mutate({ id: u.id, body: { status: "suspended" } })}>Suspend</Button>}
                  {u.status === "suspended" && <Button size="sm" onClick={() => patch.mutate({ id: u.id, body: { status: "active" } })}>Restore</Button>}
                  {!u.email_verified && <Button size="sm" variant="ghost" onClick={() => patch.mutate({ id: u.id, body: { email_verified: true } })}>Mark email confirmed</Button>}
                  <Button size="sm" variant="ghost" onClick={() => revoke.mutate(u.id)}>Sign out everywhere</Button>
                  {u.running && <Button size="sm" variant="ghost" onClick={() => stop.mutate(u.id)}>Stop agent</Button>}
                  <Button size="sm" variant="ghost" onClick={async () => setReset({ id: u.id, url: (await gw<{ url: string }>(`/gw/admin/users/${u.id}/reset-link`, {})).url })}>Reset link</Button>
                  {confirmDel === u.id
                    ? <Button size="sm" variant="danger" onClick={() => { remove.mutate(u.id); setConfirmDel(null); }}>Confirm delete</Button>
                    : <Button size="sm" variant="ghost" onClick={() => setConfirmDel(u.id)}>Delete</Button>}
                </div>
              )}
            </td>
          </tr>
        ))}
      </Table>
    </Panel>
  );
}

// ------------------------------------------------------------------ waitlist
function WaitlistTab() {
  const q = useAdmin<Wait[]>("waitlist");
  const approve = useAct((id: number) => gw<{ url: string; code: string; emailed: boolean } | { already_approved: true }>(`/gw/admin/waitlist/${id}/approve`, {}));
  const deny = useAct((id: number) => gw(`/gw/admin/waitlist/${id}/deny`, {}));
  const [made, setMade] = useState<{ url: string; code: string; emailed: boolean } | null>(null);
  return (
    <Panel title="Waitlist">
      {approve.data && "already_approved" in approve.data && <p role="status">Already approved. No new invitation was issued.</p>}
      {(approve.error || deny.error) && <p role="alert">Decision could not be confirmed. Refresh the waitlist before retrying.</p>}
      {made && <div className="mb-3 space-y-1 rounded-[14px] bg-black/20 p-3 text-[12.5px]"><div className="text-ink-2">{made.emailed ? "Invitation emailed." : "Send this invitation yourself:"}</div><div className="flex flex-wrap items-center gap-2"><code className="min-w-0 flex-1 break-all">{made.url}</code><Copy text={made.url} label="Copy link" /></div></div>}
      <Table head={["Person", "School", "Note", "Asked", "Status", ""]} empty={!q.data?.length}>
        {(q.data ?? []).map((w) => (
          <tr key={w.id}>
            <td><div className="text-ink">{w.name || "—"}</div><div className="text-[12px] text-ink-3">{w.email}</div></td>
            <td className="text-ink-2">{w.school || "—"}</td>
            <td className="max-w-xs text-ink-2">{w.note || "—"}</td>
            <td className="text-ink-2">{day(w.created_at)}</td>
            <td><Pill tone={w.status === "pending" ? "warn" : w.status === "denied" ? "muted" : "good"}>{w.status}</Pill></td>
            <td className="text-right">{w.status === "pending" && (
              <div className="flex justify-end gap-1">
                <Button size="sm" variant="primary" disabled={approve.isPending || deny.isPending} onClick={() => approve.mutate(w.id, {
                  onSuccess: (result) => { if ("url" in result) setMade(result); },
                })}>Invite</Button>
                <Button size="sm" variant="ghost" disabled={approve.isPending || deny.isPending} onClick={() => deny.mutate(w.id)}>Decline</Button>
              </div>
            )}</td>
          </tr>
        ))}
      </Table>
    </Panel>
  );
}

// ------------------------------------------------------------------ feedback
const FB_LABEL: Record<string, string> = { bug: "Bug", inaccurate_answer: "Wrong answer", improvement: "Idea", broken_listing: "Broken listing", application_failure: "Application failed", general: "General" };

function FeedbackTab() {
  const q = useAdmin<Fb[]>("feedback");
  const patch = useAct(({ id, status }: { id: number; status: string }) => gw(`/gw/admin/feedback/${id}`, { status }, "PATCH"));
  const [filter, setFilter] = useState<"open" | "all">("open");
  const rows = (q.data ?? []).filter((f) => filter === "all" || f.status !== "resolved");
  return (
    <Panel title="Feedback" actions={<Segmented label="Show" value={filter} onChange={setFilter} items={[{ value: "open", label: "Open" }, { value: "all", label: "All" }]} />}>
      <div className="space-y-2">
        {rows.length === 0 && <div className="py-6 text-center text-[13px] text-ink-3">Nothing to read.</div>}
        {rows.map((f) => (
          <div key={f.id} className="rounded-[14px] bg-white/[0.04] p-3.5">
            <div className="flex flex-wrap items-center gap-2 text-[12px] text-ink-3">
              <Pill tone={f.kind === "bug" || f.kind === "application_failure" ? "bad" : f.kind === "improvement" ? "info" : "muted"}>{FB_LABEL[f.kind] ?? f.kind}</Pill>
              <span>{f.email ?? "deleted account"}</span><span>· {when(f.created_at)}</span>
              {f.context.page && <span>· {f.context.page}</span>}{f.context.job_id && <span>· job {f.context.job_id.slice(0, 10)}</span>}
            </div>
            <p className="mt-2 whitespace-pre-wrap text-[13.5px] leading-relaxed text-ink">{f.message}</p>
            <div className="mt-2 flex gap-1">
              {f.status !== "triaged" && f.status !== "resolved" && <Button size="sm" variant="ghost" onClick={() => patch.mutate({ id: f.id, status: "triaged" })}>Mark seen</Button>}
              {f.status !== "resolved" ? <Button size="sm" onClick={() => patch.mutate({ id: f.id, status: "resolved" })}>Resolve</Button>
                : <Button size="sm" variant="ghost" onClick={() => patch.mutate({ id: f.id, status: "new" })}>Reopen</Button>}
            </div>
          </div>
        ))}
      </div>
    </Panel>
  );
}

// ------------------------------------------------------------------ security and audit
function SecurityTab() {
  const s = useAdmin<Sec>("security");
  const a = useAdmin<Audit[]>("audit");
  return (
    <div className="space-y-4">
      <Panel title="Security events" actions={<div className="flex flex-wrap gap-1">{(s.data?.week ?? []).map((w) => <Pill key={w.kind} tone="muted">{w.kind.replace(/_/g, " ")} · {w.n} this week</Pill>)}</div>}>
        <Table head={["When", "What", "From", "Detail"]} empty={!s.data?.events.length}>
          {(s.data?.events ?? []).slice(0, 100).map((e) => (
            <tr key={e.id}><td className="text-ink-2">{when(e.ts)}</td><td className="text-ink">{e.kind.replace(/_/g, " ")}</td><td className="font-mono text-[12px] text-ink-3">{e.ip || "—"}</td><td className="text-[12px] text-ink-3">{Object.entries(e.detail).map(([k, v]) => `${k}: ${String(v)}`).join(", ")}</td></tr>
          ))}
        </Table>
      </Panel>
      <Panel title="Admin and account audit log">
        <Table head={["When", "Who", "Action", "Target", "Detail"]} empty={!a.data?.length}>
          {(a.data ?? []).map((e) => (
            <tr key={e.id}><td className="text-ink-2">{when(e.ts)}</td><td className="text-ink-2">{e.actor_email ?? "—"}</td><td className="text-ink">{e.action}</td><td className="font-mono text-[12px] text-ink-3">{e.target ? e.target.slice(0, 10) : ""}</td><td className="text-[12px] text-ink-3">{Object.entries(e.detail).map(([k, v]) => `${k}: ${JSON.stringify(v)}`).join(", ")}</td></tr>
          ))}
        </Table>
      </Panel>
    </div>
  );
}

// ------------------------------------------------------------------ controls
const SWITCHES: Array<[string, string, string]> = [
  ["registration_enabled", "Invitations can be redeemed", "Off: nobody can create an account, even with an invitation."],
  ["agents_enabled", "Beta users' agents may run", "Off: every beta user's agent is paused at once (your own keeps running)."],
  ["live_submissions", "Real submissions for beta users", "Off: their applications are filled in dry run and never submitted. Leave off until you've validated the beta."],
  ["waitlist_enabled", "Waitlist is open", "Off: the early-access form says the list is closed."],
  ["require_approval", "Approve new accounts", "On: new accounts wait for you before their agent starts."],
];
const NUMBERS: Array<[string, string, number, number, number]> = [
  ["max_users", "Most beta accounts", 0, 100, 1], ["max_per_day", "Applications per person per day", 0, 50, 1],
  ["daily_ai_usd", "AI spend per person per day ($)", 0, 20, 0.25], ["monthly_ai_usd_platform", "AI spend, all beta users, per month ($)", 0, 500, 5],
  ["outreach_per_day", "Recruiter research per person per day", 1, 25, 1], ["storage_mb", "Storage per person (MB)", 10, 2000, 10],
  ["workers", "Applications filled at once per person", 1, 3, 1], ["max_running_agents", "Agents running at once", 1, 6, 1],
  ["idle_minutes", "Stop an idle agent after (minutes)", 2, 240, 1], ["invite_days", "Invitations last (days)", 1, 90, 1],
  ["server_usd_month", "Server cost per month ($, for estimates)", 0, 1000, 1],
];

function ControlsTab() {
  const q = useAdmin<Record<string, number | boolean>>("settings");
  const set = useAct((values: Record<string, unknown>) => gw("/gw/admin/settings", { values }, "PATCH"));
  const [draft, setDraft] = useState<Record<string, number>>({});
  const [confirmLive, setConfirmLive] = useState(false);
  if (!q.data) return <Loading rows={6} />;
  const st = q.data;
  return (
    <div className="space-y-4">
      {set.error && <Notice>{set.error instanceof GwError ? set.error.message : "Couldn't save."}</Notice>}
      <Panel title="Switches">
        <div className="space-y-2">
          {SWITCHES.map(([k, label, help]) => {
            const on = Boolean(st[k]);
            const flip = () => {
              if (k === "live_submissions" && !on && !confirmLive) { setConfirmLive(true); return; }
              setConfirmLive(false);
              set.mutate({ [k]: !on });
            };
            return (
              <div key={k} className="flex items-center justify-between gap-4 rounded-[14px] bg-white/[0.04] px-3.5 py-3">
                <div><div className="text-[13.5px] text-ink">{label}</div><div className="text-[12px] text-ink-3">{help}</div>
                  {k === "live_submissions" && confirmLive && <div className="mt-1 text-[12px] text-bad-ink">Beta users' agents will submit real applications they've queued. Click again to confirm.</div>}
                </div>
                <button type="button" role="switch" aria-checked={on} aria-label={label} onClick={flip} disabled={set.isPending}
                  className={cx("relative h-6 w-11 shrink-0 rounded-full transition-colors", on ? (k === "live_submissions" ? "bg-bad/70" : "bg-sage/70") : "bg-white/[0.12]")}>
                  <span className={cx("absolute top-0.5 size-5 rounded-full bg-ink shadow transition-transform", on ? "translate-x-[22px]" : "translate-x-0.5")} />
                </button>
              </div>
            );
          })}
        </div>
      </Panel>
      <Panel title="Limits" actions={Object.keys(draft).length > 0 && <Button variant="primary" onClick={() => { set.mutate(draft); setDraft({}); }}>Save limits</Button>}>
        <div className="grid gap-3 md:grid-cols-2">
          {NUMBERS.map(([k, label, min, max, step]) => (
            <label key={k} className="flex items-center justify-between gap-3 rounded-[14px] bg-white/[0.04] px-3.5 py-2.5 text-[13px] text-ink-2">
              {label}
              <Input type="number" min={min} max={max} step={step} value={draft[k] ?? Number(st[k])} className="h-8 w-24 text-right"
                onChange={(e) => setDraft({ ...draft, [k]: Number(e.target.value) })} />
            </label>
          ))}
        </div>
      </Panel>
    </div>
  );
}

function OutboxTab() {
  const q = useAdmin<Mail[]>("outbox");
  return (
    <Panel title="Email">
      <p className="mb-3 text-[13px] text-ink-3">Messages with sign-in or reset links are recorded without their contents.</p>
      <Table head={["When", "To", "Subject", "Status"]} empty={!q.data?.length}>
        {(q.data ?? []).map((m) => (
          <tr key={m.id}><td className="text-ink-2">{when(m.ts)}</td><td className="text-ink-2">{m.to_addr}</td><td className="text-ink">{m.subject}</td><td><Pill tone={m.status === "sent" ? "good" : m.status === "held" ? "warn" : "bad"}>{m.status}</Pill>{m.error && <div className="text-[11.5px] text-ink-3">{m.error}</div>}</td></tr>
        ))}
      </Table>
    </Panel>
  );
}

type DiscoveryHealth = {
  catalog: { available: boolean; reason?: string; minutes_since_last_pass?: number | null;
    employers?: { monitored: number; with_internships: number; never_read: number; failing: number; disabled: number;
      flagged: Array<{ name: string; flag: string }>; by_tier: Record<string, { employers: number; with_internships: number; failing: number }>;
      by_platform: Record<string, number> };
    syncs_24h?: { total: number; ok: number; success_rate: number | null; not_modified: number; median_ms: number | null; worst_ms: number | null };
    internships?: { open: number; uncertain_kind: number; new_24h: number; published_24h: number; duplicate_rate: number | null;
      expired_rate: number | null; by_season: Record<string, number> };
    discovery_delay_minutes?: { n: number; median: number | null; p90: number | null; worst: number | null; note: string };
    source_errors?: Array<{ error: string; employers: number }>; regressions?: string[]; ai_cost_usd?: number };
  directory: { employers: number; supported: number; unsupported: number; priority: number;
    by_industry: Record<string, { employers: number; supported: number }> };
};

const mins = (m: number | null | undefined) => m == null ? "—" : m < 90 ? `${Math.round(m)} min` : `${(m / 60).toFixed(1)} h`;
const pct = (x: number | null | undefined) => x == null ? "—" : `${(100 * x).toFixed(1)}%`;

function DStat({ label, value, sub }: { label: string; value: ReactNode; sub?: ReactNode }) {
  return (
    <div className="rounded-[14px] bg-white/[0.04] p-3">
      <div className="text-[11.5px] text-ink-3">{label}</div>
      <div className="num mt-1 text-[20px] text-ink">{value}</div>
      {sub && <div className="mt-0.5 text-[11.5px] text-ink-3">{sub}</div>}
    </div>
  );
}

function DiscoveryTab() {
  const q = useAdmin<DiscoveryHealth>("discovery");
  const d = q.data;
  if (!d) return <Panel><div className="text-[13px] text-ink-3">{q.error ? String(q.error) : "Loading…"}</div></Panel>;
  const c = d.catalog;
  return (
    <div className="space-y-4">
      {!c.available && <Notice tone="info">{c.reason}</Notice>}
      {c.regressions && c.regressions.length > 0 && <Notice tone="bad">{c.regressions.join(" · ")}</Notice>}
      {c.available && (
        <Panel title="Shared catalog">
          <div className="grid grid-cols-2 gap-2 md:grid-cols-4">
            <DStat label="Last full pass" value={mins(c.minutes_since_last_pass)} sub="ago" />
            <DStat label="Open internships" value={c.internships?.open ?? "—"} sub={`${c.internships?.uncertain_kind ?? 0} labelled "may not be an internship"`} />
            <DStat label="New in 24 h" value={c.internships?.new_24h ?? "—"} sub={`${c.internships?.published_24h ?? 0} published by employers in 24 h`} />
            <DStat label="Employers read" value={c.employers?.monitored ?? "—"} sub={`${c.employers?.with_internships ?? 0} with internships · ${c.employers?.never_read ?? 0} not read yet`} />
            <DStat label="Sync success (24 h)" value={pct(c.syncs_24h?.success_rate)} sub={`${c.syncs_24h?.total ?? 0} reads · ${c.syncs_24h?.not_modified ?? 0} unchanged (304)`} />
            <DStat label="Read time" value={c.syncs_24h?.median_ms != null ? `${Math.round(c.syncs_24h.median_ms)} ms` : "—"} sub={`worst ${c.syncs_24h?.worst_ms ?? "—"} ms`} />
            <DStat label="Discovery delay" value={mins(c.discovery_delay_minutes?.median)} sub={`p90 ${mins(c.discovery_delay_minutes?.p90)} · worst ${mins(c.discovery_delay_minutes?.worst)} · n=${c.discovery_delay_minutes?.n ?? 0}`} />
            <DStat label="Duplicates / expired" value={`${pct(c.internships?.duplicate_rate)} / ${pct(c.internships?.expired_rate)}`} sub={`AI cost $${(c.ai_cost_usd ?? 0).toFixed(2)}`} />
          </div>
          <p className="mt-2 text-[11.5px] text-ink-3">{c.discovery_delay_minutes?.note}</p>
        </Panel>
      )}
      <Panel title="Employer directory">
        <div className="mb-3 text-[13px] text-ink-2">{d.directory.employers} employers · {d.directory.supported} readable automatically · {d.directory.unsupported} link only (for example Workday) · {d.directory.priority} priority</div>
        <Table head={["Industry", "Employers", "Readable"]} empty={!Object.keys(d.directory.by_industry).length}>
          {Object.entries(d.directory.by_industry).map(([k, v]) => <tr key={k}><td className="text-ink">{k.replace(/_/g, " ")}</td><td className="num text-ink-2">{v.employers}</td><td className="num text-ink-2">{v.supported}</td></tr>)}
        </Table>
      </Panel>
      {c.available && (
        <Panel title="Problems">
          <Table head={["Source error", "Employers"]} empty={!c.source_errors?.length}>
            {(c.source_errors ?? []).map((e) => <tr key={e.error}><td className="text-ink-2">{e.error}</td><td className="num text-ink-2">{e.employers}</td></tr>)}
          </Table>
          {!!c.employers?.flagged.length && (
            <div className="mt-3 space-y-1 text-[12.5px]">{c.employers.flagged.map((f) => <div key={f.name}><Pill tone="warn">{f.name}</Pill> <span className="text-ink-3">{f.flag}</span></div>)}</div>
          )}
        </Panel>
      )}
    </div>
  );
}


// ------------------------------------------------------------------ costs
// One accounting path: every number comes from the usage rows each model call writes (internpilot/costs.py).
type CostGroup = { usd: number; calls: number; cached: number; input: number; output: number; cache_read: number; reasoning: number; failed: number } & Record<string, string | number>;
type CostUser = { user: string; usd: number; attempted: number; completed: number; plan?: string; role?: string };
export type Costs = {
  window_days: number; total_usd: number; calls: number; cache_hits: number; cache_hit_rate: number | null;
  escalations: number; escalation_rate: number | null; failed_requests: number; failed_usd: number; retry_and_escalation_usd: number;
  tokens: { input: number; output: number; cache_read: number; cache_write: number; reasoning: number };
  latency_ms: { mean: number | null; p50: number | null; p95: number | null; samples: number };
  periods: { today: number; "7d": number; "30d": number }; daily: Array<{ day: string; usd: number }>;
  applications: { attempted: number; completed: number; application_usd: number; completion_rate: number | null;
    usd_per_completed: number | null; usd_per_attempted: number | null; all_ai_usd_per_completed: number | null };
  by_agent: CostGroup[]; by_model: CostGroup[]; by_provider: CostGroup[]; by_tier: CostGroup[]; by_user: CostUser[];
  routine_ops: { without_model: number; with_model: number; share_without_model: number | null; by_kind: Record<string, number>; model_answers_by_tier: Record<string, number> };
  savings: { baseline_usd: number; actual_usd: number; saved_usd: number; saved_share: number | null; note: string };
  revenue: { estimated_month_usd: number; ai_month_usd: number; server_month_usd: number; gross_margin: number | null; note: string };
  unreadable_accounts: number; limits: Record<string, number>;
  targets: { usd_per_completed_application: number; ceiling_per_application: number; share_without_model: number; gross_margin: number };
};

const cents = (n: number | null | undefined) => n == null ? "—" : n < 0.01 ? `$${n.toFixed(4)}` : `$${n.toFixed(n < 1 ? 3 : 2)}`;
const share = (n: number | null | undefined) => n == null ? "—" : `${(n * 100).toFixed(n < 0.1 ? 1 : 0)}%`;
const num = (n: number) => n >= 1e6 ? `${(n / 1e6).toFixed(1)}M` : n >= 1e4 ? `${Math.round(n / 1e3)}K` : n.toLocaleString();

function Breakdown({ title, rows, k }: { title: string; rows: CostGroup[]; k: string }) {
  return (
    <Panel title={title}>
      <Table head={[k === "tier" ? "Tier" : k.charAt(0).toUpperCase() + k.slice(1), "Spend", "Calls", "Cache hits", "Failed", "Tokens in / out", "Cached in"]} empty={!rows.length}>
        {rows.map((r) => (
          <tr key={String(r[k])}>
            <td className="font-mono text-[12px] text-ink">{String(r[k])}</td><td className="tabular-nums text-ink">{cents(r.usd)}</td>
            <td className="tabular-nums">{r.calls}</td><td className="tabular-nums">{r.cached}</td>
            <td className="tabular-nums">{r.failed ? <Pill tone="warn">{r.failed}</Pill> : 0}</td>
            <td className="tabular-nums">{num(r.input)} / {num(r.output)}</td><td className="tabular-nums">{num(r.cache_read)}</td>
          </tr>
        ))}
      </Table>
    </Panel>
  );
}

export function CostsTab() {
  const [days, setDays] = useState<"1" | "7" | "30">("30");
  const q = useQuery({ queryKey: ["gw", "admin", "costs", days], queryFn: () => gw<Costs>(`/gw/admin/costs?days=${days}`) });
  const c = q.data;
  const t = c?.targets;
  const per = c?.applications.usd_per_completed;
  return (
    <div className="space-y-4">
      <Segmented label="Cost window" value={days} onChange={setDays} items={[{ value: "1", label: "Today" }, { value: "7", label: "7 days" }, { value: "30", label: "30 days" }]} />
      {q.error && <Notice>{(q.error as Error).message}</Notice>}
      {!c || !t ? <Loading rows={6} /> : (
        <>
          {c.unreadable_accounts > 0 && <Notice tone="info">{c.unreadable_accounts} account{c.unreadable_accounts === 1 ? "'s" : "s'"} usage couldn't be read, so these totals leave {c.unreadable_accounts === 1 ? "it" : "them"} out.</Notice>}
          <div className="grid grid-cols-2 gap-3 md:grid-cols-4">
            <Stat label="AI spend" value={cents(c.total_usd)} sub={`today ${cents(c.periods.today)} · 7d ${cents(c.periods["7d"])} · 30d ${cents(c.periods["30d"])}`} />
            <Stat label="Per completed application" value={cents(per)} sub={`target ${cents(t.usd_per_completed_application)} · ceiling ${cents(t.ceiling_per_application)}`}
              tone={per == null ? undefined : per > t.ceiling_per_application ? "bad" : per > t.usd_per_completed_application ? "warn" : "good"} />
            <Stat label="Work done without a model" value={share(c.routine_ops.share_without_model)} sub={`target ${share(t.share_without_model)} · ${c.routine_ops.without_model} of ${c.routine_ops.without_model + c.routine_ops.with_model}`}
              tone={c.routine_ops.share_without_model == null ? undefined : c.routine_ops.share_without_model >= t.share_without_model ? "good" : "warn"} />
            <Stat label="Estimated gross margin" value={share(c.revenue.gross_margin)} sub={`revenue ${cents(c.revenue.estimated_month_usd)}/mo · target ${share(t.gross_margin)}`}
              tone={c.revenue.gross_margin == null ? undefined : c.revenue.gross_margin >= t.gross_margin ? "good" : "warn"} />
          </div>
          <div className="grid grid-cols-2 gap-3 md:grid-cols-4">
            <Stat label="Applications" value={`${c.applications.completed} / ${c.applications.attempted}`} sub={`completed / attempted · ${share(c.applications.completion_rate)} · ${cents(c.applications.usd_per_attempted)} per attempt`} />
            <Stat label="Cache hits" value={share(c.cache_hit_rate)} sub={`${c.cache_hits} answers reused · ${num(c.tokens.cache_read)} cached input tokens`} />
            <Stat label="Escalations" value={share(c.escalation_rate)} sub={`${c.escalations} calls · failed ${c.failed_requests} (${cents(c.failed_usd)}) · retry and escalation ${cents(c.retry_and_escalation_usd)}`} />
            <Stat label="Latency" value={c.latency_ms.p50 == null ? "—" : `${(c.latency_ms.p50 / 1000).toFixed(1)} s`} sub={`median · p95 ${c.latency_ms.p95 == null ? "—" : `${(c.latency_ms.p95 / 1000).toFixed(1)} s`} · mean ${c.latency_ms.mean == null ? "—" : `${(c.latency_ms.mean / 1000).toFixed(1)} s`}`} />
          </div>
          <Panel title="Savings against the old routing">
            <div className="grid gap-3 text-[13px] md:grid-cols-4">
              <div><div className="text-ink-3">Same tokens, old routing</div><div className="text-ink tabular-nums">{cents(c.savings.baseline_usd)}</div></div>
              <div><div className="text-ink-3">Actual</div><div className="text-ink tabular-nums">{cents(c.savings.actual_usd)}</div></div>
              <div><div className="text-ink-3">Saved</div><div className="text-ink tabular-nums">{cents(c.savings.saved_usd)} ({share(c.savings.saved_share)})</div></div>
              <div><div className="text-ink-3">Tokens</div><div className="text-ink tabular-nums">{num(c.tokens.input)} in · {num(c.tokens.output)} out · {num(c.tokens.reasoning)} reasoning</div></div>
            </div>
            <p className="mt-3 text-[12.5px] text-ink-3">{c.savings.note} {c.revenue.note}</p>
          </Panel>
          <div className="grid gap-4 lg:grid-cols-2">
            <Breakdown title="By agent" rows={c.by_agent} k="agent" />
            <Breakdown title="By model" rows={c.by_model} k="model" />
            <Breakdown title="By provider" rows={c.by_provider} k="provider" />
            <Breakdown title="By tier" rows={c.by_tier} k="tier" />
          </div>
          <Panel title="By account">
            <Table head={["Account", "Plan", "AI spend", "Applications completed / attempted", "Per completed"]} empty={!c.by_user.length}>
              {c.by_user.map((u) => (
                <tr key={u.user}>
                  <td className="font-mono text-[12px] text-ink">{u.user}</td><td>{u.plan ? <Pill tone="muted">{u.plan}</Pill> : "—"}</td>
                  <td className="tabular-nums text-ink">{cents(u.usd)}</td><td className="tabular-nums">{u.completed} / {u.attempted}</td>
                  <td className="tabular-nums">{u.completed ? cents(u.usd / u.completed) : "—"}</td>
                </tr>
              ))}
            </Table>
          </Panel>
          <Panel title="Daily spend">
            <Table head={["Day", "Spend"]} empty={!c.daily.length}>
              {[...c.daily].reverse().map((d) => <tr key={d.day}><td className="tabular-nums">{d.day}</td><td className="tabular-nums text-ink">{cents(d.usd)}</td></tr>)}
            </Table>
          </Panel>
          <Panel title="Limits">
            <div className="grid gap-3 text-[13px] md:grid-cols-4">
              {Object.entries(c.limits).map(([k, v]) => <div key={k}><div className="text-ink-3">{k.replace(/_/g, " ")}</div><div className="text-ink tabular-nums">{cents(v)}</div></div>)}
            </div>
            <p className="mt-3 text-[12.5px] text-ink-3">Change these in Controls. Each call reserves its worst-case cost first, so in-flight calls count against every limit.</p>
          </Panel>
        </>
      )}
    </div>
  );
}

type Tab = "health" | "overview" | "costs" | "discovery" | "invitations" | "users" | "waitlist" | "feedback" | "security" | "controls" | "email";

export default function Admin() {
  const [tab, setTab] = useState<Tab>("health");
  const o = useAdmin<Overview>("overview");
  const hq = useAdmin<HealthReport>("health");
  const attention = hq.data?.cards.filter((c) => c.status === "degraded" || c.status === "unavailable").length;
  const items: Array<{ value: Tab; label: string; count?: number }> = [
    { value: "health", label: "Health", count: attention || undefined }, { value: "overview", label: "Overview" }, { value: "costs", label: "Costs" }, { value: "discovery", label: "Discovery" }, { value: "invitations", label: "Invitations", count: o.data?.pending_invitations },
    { value: "users", label: "Accounts", count: o.data?.users }, { value: "waitlist", label: "Waitlist", count: o.data?.waitlist },
    { value: "feedback", label: "Feedback", count: o.data?.feedback_new }, { value: "security", label: "Security" },
    { value: "controls", label: "Controls" }, { value: "email", label: "Email" },
  ];
  if (o.error instanceof GwError && o.error.code === "mfa_setup") {
    return <div className="mx-auto max-w-3xl p-6"><Notice tone="info">{o.error.message} Open Account to add one, then sign in again.</Notice></div>;
  }
  return (
    <div className="mx-auto max-w-6xl pb-16">
      <PageHeader title="Beta admin" sub="Service health, invitations, accounts and the beta's limits. Nobody's profile or applications are shown here." />
      <div className="px-4 md:px-8">
        <div className="mb-4"><Segmented label="Admin sections" value={tab} onChange={setTab} items={items} /></div>
        {tab === "health" && <HealthTab />}
        {tab === "overview" && <OverviewTab />}
        {tab === "costs" && <CostsTab />}
        {tab === "discovery" && <DiscoveryTab />}
        {tab === "invitations" && <InvitationsTab />}
        {tab === "users" && <UsersTab />}
        {tab === "waitlist" && <WaitlistTab />}
        {tab === "feedback" && <FeedbackTab />}
        {tab === "security" && <SecurityTab />}
        {tab === "controls" && <ControlsTab />}
        {tab === "email" && <OutboxTab />}
      </div>
    </div>
  );
}
