import {ShortlistProvider} from "./lib/Shortlist";
import {Jump} from "./components/Jump";
import { useQueryClient } from "@tanstack/react-query";
import { lazy, Suspense, useEffect, useRef, useState } from "react";
import { Link, Navigate, NavLink, Route, Routes, useLocation } from "react-router-dom";
import { outreachQuery } from "./api/outreach";
import { useAttention, useBatch, useCancelApply, useControl, useOverview } from "./api/queries";
import type { Batch } from "./api/types";
import * as Icon from "./components/icons";
import { Dot, MenuItem, Popover } from "./components/kit";
import { Wordmark } from "./components/Logo";
import { cx, ErrorState, Loading } from "./components/ui";
import { useLive } from "./lib/LiveProvider";
import type { ConnectionStatus } from "./lib/live";
import { attentionCount, cancelNote } from "./lib/status";
import { signOut } from "./gateway/api";
import { FeedbackDrawer } from "./gateway/Feedback";
import { useGateway } from "./gateway/Gate";

const MapHome = lazy(() => import("./pages/MapHome"));
const Explore = lazy(() => import("./pages/Explore"));
const Companies = lazy(() => import("./pages/Companies"));
const Attention = lazy(() => import("./pages/Attention"));
const Applications = lazy(() => import("./pages/Applications"));
const loadOutreach = () => import("./pages/Outreach");
const Outreach = lazy(loadOutreach);
const Settings = lazy(() => import("./pages/Settings"));
const MyProfile = lazy(() => import("./pages/MyProfile"));
const Verify = lazy(() => import("./pages/Verify"));
const Account = lazy(() => import("./gateway/Account"));
const Admin = lazy(() => import("./gateway/Admin"));

/** Start a page's code and first request when the pointer or a finger reaches its tab, before the click. */
function usePrefetch(to: string) {
  const qc = useQueryClient();
  return () => {
    if (to !== "/outreach") return;
    void loadOutreach();
    void qc.prefetchQuery(outreachQuery);
  };
}

function NavItem({ to, label, count }: { to: string; label: string; count?: number }) {
  const prefetch = usePrefetch(to);
  return (
    <NavLink to={to} end={to === "/"} data-nav={to} onPointerEnter={prefetch} onFocus={prefetch} onTouchStart={prefetch}
      className={({ isActive }) => cx(
        "relative z-10 flex h-8 items-center gap-1.5 rounded-[7px] px-2.5 text-[13.5px] transition-colors duration-200 xl:px-3.5",
        isActive ? "font-semibold text-accent-ink underline decoration-2 underline-offset-8" : "text-ink-2 hover:text-ink",
      )}>
      {label}
      {count ? <span className="num attention-count rounded-[7px] px-1.5 text-[11px] font-medium leading-[18px] text-warn-ink">{count}</span> : null}
    </NavLink>
  );
}

function MainNav({ attention }: { attention: number }) {
  return (
    <nav aria-label="Main" className="hidden items-center lg:flex">
      <NavItem to="/" label="Map" />
      <NavItem to="/explore" label="Explore" />
      <NavItem to="/companies" label="Companies" />
      <NavItem to="/attention" label="Needs Attention" count={attention} />
      <NavItem to="/applications" label="Applications" />
      <NavItem to="/outreach" label="Outreach" />
      <NavItem to="/profile" label="My Profile" />
    </nav>
  );
}

const CONN: Record<ConnectionStatus, { label: string; tone: "good" | "muted" | "warn" | "bad" }> = {
  live: { label: "Live", tone: "good" },
  connecting: { label: "Connecting", tone: "muted" },
  reconnecting: { label: "Reconnecting", tone: "warn" },
  stale: { label: "Stale", tone: "warn" },
  offline: { label: "Offline", tone: "bad" },
};

export function ConnectionIndicator() {
  const status = useLive((s) => s.status);
  const c = CONN[status];
  return <span className="text-[11px] text-ink-3" data-testid="connection" title="Dashboard event stream">{c.label}</span>;
}

/** Agent state in one chip; pause, resume and the emergency stop live in its menu. */
function AgentMenu() {
  const ov = useOverview();
  const control = useControl();
  const conn = useLive((s) => s.status);
  const metricsMode = useLive((s) => s.metrics?.mode);
  const alive = useLive((s) => s.metrics?.agent_alive) ?? ov.data?.agent_alive ?? false;
  const mode = metricsMode ?? ov.data?.mode ?? "…";
  const [confirm, setConfirm] = useState(false);
  const label = !alive ? "Agent offline" : mode === "running" ? "Running" : mode === "paused" ? "Paused" : "Stopped";
  const tone = !alive ? "muted" : mode === "running" ? "good" : mode === "paused" ? "warn" : "bad";
  return (
    <Popover label="Agent" trigger={(open) => (
      <span className={cx("flex h-8 items-center gap-1.5 rounded-[7px] px-3 text-[13px] transition-colors", open ? "bg-white/[0.1] text-ink" : "text-ink-2 hover:bg-white/[0.07] hover:text-ink")}>
        <Dot tone={tone} />
        <span data-testid="agent-state" className="max-xl:sr-only">{label}</span>
        <Icon.ChevronDown size={12} className="text-ink-3" />
      </span>
    )}>
      {(close) => (
        <div className="w-64">
          <strong className="block p-2">{label}</strong><div className="px-2 pb-1.5 pt-1 text-[11.5px] text-ink-3">
            {alive ? "The agent applies to queued internships in the background." : window.__ipGateway ? "Your agent is starting. It runs while you use InternPilot and at intervals in the background." : "No agent heartbeat. Start InternPilot with ./run.sh to process the queue."}
            <div className="mt-1 flex items-center gap-1.5"><Dot tone={CONN[conn].tone} /> Dashboard <ConnectionIndicator /></div>
          </div>
          <div className="my-1 h-px bg-line" />
          {mode === "running"
            ? <MenuItem onClick={() => { control.mutate("pause"); close(); }} disabled={control.isPending}><Icon.Pause /> Pause</MenuItem>
            : <MenuItem onClick={() => { control.mutate("resume"); close(); }} disabled={control.isPending}><Icon.Play /> Resume</MenuItem>}
          {confirm ? (
            <div className="flex items-center gap-1 px-1 py-1">
              <button className="h-7 flex-1 rounded-[6px] bg-bad/15 text-[12px] font-medium text-bad-ink hover:bg-bad/25"
                onClick={() => { control.mutate("emergency_stop"); setConfirm(false); close(); }}>Confirm stop</button>
              <button className="h-7 rounded-[6px] px-2 text-[12px] text-ink-2 hover:bg-hover" onClick={() => setConfirm(false)}>Cancel</button>
            </div>
          ) : (
            <MenuItem danger onClick={() => setConfirm(true)}><Icon.Stop /> Emergency stop</MenuItem>
          )}
        </div>
      )}
    </Popover>
  );
}

function Ring({ value, total }: { value: number; total: number }) {
  const r = 6, c = 2 * Math.PI * r, p = total ? value / total : 0;
  return (
    <svg width="16" height="16" viewBox="0 0 16 16" aria-hidden className="-rotate-90">
      <defs>
        <linearGradient id="ring-grad" x1="0" y1="0" x2="1" y2="1">
          <stop offset="0" stopColor="#ffd9b8" /><stop offset="1" stopColor="#ff6a2b" />
        </linearGradient>
      </defs>
      <circle cx="8" cy="8" r={r} fill="none" stroke="var(--color-line-strong)" strokeWidth="2" />
      <circle cx="8" cy="8" r={r} fill="none" stroke="url(#ring-grad)" strokeWidth="2" strokeLinecap="round"
        strokeDasharray={c} strokeDashoffset={c * (1 - p)} style={{ transition: "stroke-dashoffset 600ms cubic-bezier(0.22,1,0.36,1)" }} />
    </svg>
  );
}

function BatchRow({ label, n, tone }: { label: string; n: number; tone: Parameters<typeof Dot>[0]["tone"] }) {
  return (
    <div className="flex h-6 items-center justify-between px-2 text-[12px]">
      <span className="flex items-center gap-2 text-ink-2"><Dot tone={tone} />{label}</span>
      <span className="num text-ink">{n}</span>
    </div>
  );
}

const DISMISS_KEY = "internpilot.batch.dismissed";

/** Small, unobtrusive: "3 / 12" with a ring while a batch runs; a check when it is done (dismissable). */
export function BatchProgress() {
  const q = useBatch();
  const [dismissed, setDismissed] = useState(() => localStorage.getItem(DISMISS_KEY));
  const cancel = useCancelApply();
  const b: Batch | undefined = q.data;
  if (!b || b.total === 0) return null;
  const done = b.active === 0;
  if (done && dismissed && dismissed === b.started) return null;
  const waiting = !done && (!b.agent_alive || b.mode !== "running");
  const left = b.active - (b.cancelling ?? 0);
  const note = cancel.data && cancelNote(cancel.data);
  return (
    <Popover label="Application progress" trigger={(open) => (
      <span data-testid="batch-progress" className={cx("flex h-8 items-center gap-1.5 rounded-[7px] px-3 text-[13px] transition-colors", open ? "bg-white/[0.1]" : "hover:bg-white/[0.07]")}>
        {done ? <Icon.Check size={13} className="text-good-ink" /> : waiting ? <Icon.Pause size={13} className="text-warn" /> : <Ring value={b.done} total={b.total} />}
        <span className="num text-ink-2"><span className="text-ink">{b.done}</span> / {b.total}</span>
      </span>
    )}>
      {(close) => (
        <div className="w-60 py-0.5">
          <div className="px-2 pb-1 pt-1 text-[12px] font-medium text-ink">
            {done ? "Batch complete" : waiting ? (b.agent_alive ? "Agent paused" : "Waiting for the agent") : "Applying…"}
          </div>
          <div className="whitespace-normal px-2 pb-1.5 text-[11.5px] text-ink-3">
            {b.live ? "Applications are submitted where automation is allowed." : "Dry run: forms are filled and saved, never submitted."}
          </div>
          <BatchRow label="Submitted" n={b.submitted} tone="good" />
          <BatchRow label="Filled, not submitted" n={b.filled} tone="info" />
          <BatchRow label="Needs you" n={b.needs_you} tone="warn" />
          <BatchRow label="Failed" n={b.failed} tone="bad" />
          {b.active > 0 && <BatchRow label="Still to go" n={b.active} tone="accent" />}
          {(b.cancelled ?? 0) > 0 && <BatchRow label="Cancelled" n={b.cancelled!} tone="muted" />}
          {b.other > 0 && <BatchRow label="Skipped (closed or duplicate)" n={b.other} tone="muted" />}
          {(note || cancel.error) && <p role="status" className={cx("whitespace-normal px-2 py-1 text-[12px] leading-relaxed", note?.ok ? "text-ink-2" : "text-warn-ink")}>
            {note ? note.text : cancel.error instanceof Error ? cancel.error.message : "Couldn't cancel. Try again."}</p>}
          <div className="my-1 h-px bg-line" />
          {left > 0 && (
            <button disabled={cancel.isPending} onClick={() => cancel.mutate({ batch: true })}
              className="mb-1 flex h-8 w-full items-center justify-center rounded-[8px] bg-white/[0.08] text-[12.5px] font-medium text-ink hover:bg-white/[0.13] disabled:opacity-40">
              Cancel remaining ({left})
            </button>
          )}
          <div className="flex gap-1">
            {b.needs_you > 0 && <Link to="/attention" onClick={close} className="flex h-7 flex-1 items-center justify-center rounded-[8px] text-[12.5px] text-ink hover:bg-white/[0.08]">Resolve</Link>}
            <Link to="/applications" onClick={close} className="flex h-7 flex-1 items-center justify-center rounded-[8px] text-[12.5px] text-ink hover:bg-white/[0.08]">View applications</Link>
            {done && (
              <button className="flex h-7 items-center rounded-[6px] px-2 text-[12px] text-ink-3 hover:bg-hover hover:text-ink"
                onClick={() => { const k = b.started ?? ""; localStorage.setItem(DISMISS_KEY, k); setDismissed(k); close(); }}>Dismiss</button>
            )}
          </div>
        </div>
      )}
    </Popover>
  );
}

function ModeChip() {
  const ov = useOverview();
  if (!ov.data) return null;
  return ov.data.live_submissions ? (
    <span className="flex h-8 items-center gap-1.5 rounded-[7px] bg-bad/15 px-3 text-[13px] font-medium text-bad-ink" title="Real applications are submitted">
      <Dot tone="bad" /> Live
    </span>
  ) : (
    <Link to="/settings" className="flex h-8 items-center gap-1.5 rounded-[7px] px-3 text-[13px] text-ink-2 shadow-[inset_0_0_0_1px_rgb(214_226_250/0.12)] transition-colors hover:bg-white/[0.07] hover:text-ink" title="Forms are filled but never submitted. Change in Settings.">
      <span aria-hidden className="size-1.5 rounded-full bg-sage" />Dry run
    </Link>
  );
}

/** Reset a section only when navigating between sections. */
function PageTransition({ children }: { children: React.ReactNode }) {
  const loc = useLocation();
  const key = "/" + (loc.pathname.split("/")[1] ?? "");
  return <div key={key} className="workspace-page h-full">{children}</div>;
}

/** Beta server only: who is signed in, their account, the admin dashboard, feedback and signing out. */
function AccountMenu() {
  const g = useGateway();
  const [feedback, setFeedback] = useState(false);
  if (!g) return null;
  const u = g.user;
  const initials = (u.name || u.email).split(/[\s@.]+/).filter(Boolean).slice(0, 2).map((w) => w[0]!.toUpperCase()).join("");
  return (
    <>
      <Popover label="Account" trigger={(open) => (
        <span className={cx("ml-0.5 flex size-8 items-center justify-center rounded-full bg-copper/20 text-[11.5px] font-semibold text-ink shadow-[inset_0_0_0_1px_rgb(255_195_138/0.3)] transition-transform", open && "scale-105")}>{initials}</span>
      )}>
        {(close) => (
          <div className="w-64">
            <div className="px-2.5 pb-2 pt-1.5">
              <div className="truncate text-[13px] font-medium text-ink">{u.name || u.email}</div>
              <div className="truncate text-[12px] text-ink-3">{u.email}</div>
              <span className="mt-1.5 inline-flex h-5 items-center gap-1 rounded-[7px] bg-champagne/[0.08] px-2 text-[10.5px] font-medium text-champagne shadow-[inset_0_0_0_1px_rgb(255_195_138/0.3)]">Private beta</span>
            </div>
            <div className="my-1 h-px bg-line" />
            <Link to="/account" onClick={close} className="flex h-8 items-center gap-2 rounded-[10px] px-2.5 text-[13px] text-ink hover:bg-white/[0.08]"><Icon.Key /> Account and privacy</Link>
            {u.role === "admin" && <Link to="/admin" onClick={close} className="flex h-8 items-center gap-2 rounded-[10px] px-2.5 text-[13px] text-ink hover:bg-white/[0.08]"><Icon.Shield /> Beta admin</Link>}
            <MenuItem onClick={() => { setFeedback(true); close(); }}><Icon.Message /> Send feedback</MenuItem>
            <div className="my-1 h-px bg-line" />
            <MenuItem onClick={() => void signOut()}>Sign out</MenuItem>
          </div>
        )}
      </Popover>
      <FeedbackDrawer open={feedback} onClose={() => setFeedback(false)} />
    </>
  );
}

/** Only a live, already authorized form can trigger this viewer. Minimizing hides the dialog but keeps the
 * viewer connected, so the agent keeps waiting on the same form. */
function DashboardVerification() {
  const prompt = useLive(s => s.verification);
  const { pathname } = useLocation();
  const [hidden, setHidden] = useState<number | null>(null);
  const panel = useRef<HTMLDialogElement>(null);
  const current = pathname.startsWith("/verify/") ? null : prompt;
  const open = !!current && current.attempt !== hidden;
  useEffect(() => {
    const el = panel.current;
    if (!el) return;
    if (open && !el.open) el.showModal();
    if (!open && el.open) el.close();
  }, [open, current?.attempt]);
  if (!current) return null;
  return (
    <>
      {!open && <button className="fixed bottom-24 left-1/2 z-40 max-w-[95vw] -translate-x-1/2 rounded-lg bg-ink px-4 py-3 text-sm text-panel shadow-lg lg:bottom-6"
        onClick={() => setHidden(null)}>Continue verification · {current.company}</button>}
      <dialog ref={panel} aria-labelledby="check-title" onCancel={e => { e.preventDefault(); setHidden(current.attempt); }}
        className="surface fixed inset-0 m-auto h-[94dvh] max-h-none w-[min(96vw,70rem)] max-w-none rounded-xl p-0 text-ink shadow-xl backdrop:bg-black/60">
        <div className="flex h-full flex-col">
          <div className="flex items-center justify-between gap-2 border-b border-line px-4 py-3">
            <div className="min-w-0">
              <h2 id="check-title" className="truncate font-semibold">Verify with {current.company}</h2>
              <p className="text-sm text-ink-2">Complete the check here. InternPilot finishes the application once the portal accepts it.</p>
            </div>
            <button className="rounded-lg border border-line px-3 py-2 text-sm" onClick={() => setHidden(current.attempt)}>Minimize</button>
          </div>
          <div className="min-h-0 flex-1 overflow-auto">
            <Suspense fallback={<Loading rows={5} />}><Verify key={current.attempt} embeddedJob={current.job} /></Suspense>
          </div>
        </div>
      </dialog>
    </>
  );
}

export function App() {
  const { search } = useLocation();
  const gateway = useGateway();
  const a = useAttention();
  const attention = attentionCount(a.data?.counts);
  return (
    <>
      <ShortlistProvider key={gateway?.user.id ?? "personal"}>
      <DashboardVerification />
      <div className="relative z-10 flex h-full flex-col">
        <header className="workspace-head relative z-30 flex h-14 shrink-0 items-center gap-4 whitespace-nowrap px-4 md:h-[72px] md:px-6 lg:grid lg:grid-cols-[auto_1fr_auto] lg:gap-6 xl:grid-cols-[1fr_auto_1fr]">
          <Link to="/" className="shrink-0 justify-self-start rounded-[6px]"><Wordmark /></Link>
          <div className="hidden justify-self-center lg:block"><MainNav attention={attention} /></div>
          <div className="ml-auto flex items-center gap-1 justify-self-end lg:ml-0">
            <Jump/><BatchProgress />
            <span className="hidden sm:contents"><ModeChip /></span>
            <AgentMenu />
            <NavLink to="/settings" aria-label="Settings" title="Settings"
              className={({ isActive }) => cx("flex size-8 items-center justify-center rounded-full transition-colors", isActive ? "bg-white/[0.1] text-ink" : "text-ink-2 hover:bg-white/[0.07] hover:text-ink")}>
              <Icon.Gear size={15} />
            </NavLink>
            {gateway && <AccountMenu />}
          </div>
        </header>
        <main className="min-h-0 flex-1 overflow-y-auto pb-24 lg:pb-0">
          <Suspense fallback={<div className="p-6"><Loading rows={6} /></div>}>
            <PageTransition>
              <Routes>
                <Route path="/" element={new URLSearchParams(search).has("company") ? <Navigate replace to={"/explore" + search} /> : <MapHome />} />
                <Route path="/explore" element={<Explore />} />
                <Route path="/companies" element={<Companies />} />
                <Route path="/attention" element={<Attention />} />
                <Route path="/applications" element={<Applications />} />
                <Route path="/outreach" element={<Outreach />} />
                <Route path="/profile" element={<MyProfile />} />
                <Route path="/settings/*" element={<Settings />} />
                <Route path="/verify/:jobId" element={<Verify />} />
                {gateway && <Route path="/account" element={<Account />} />}
                {gateway?.user.role === "admin" && <Route path="/admin" element={<Admin />} />}
                <Route path="*" element={<div className="p-6"><ErrorState error="Page not found" /></div>} />
              </Routes>
            </PageTransition>
          </Suspense>
        </main>
        <MobileNav attention={attention} />
      </div>
      </ShortlistProvider>
    </>
  );
}

/** Phones: compact bottom navigation (the header has no room for them). */
function MobileNav({ attention }: { attention: number }) {
  const prefetchOutreach = usePrefetch("/outreach");
  const tab = (to: string, label: string, count?: number) => (
    <NavLink to={to} end={to === "/"} onTouchStart={to === "/outreach" ? prefetchOutreach : undefined}
      className={({ isActive }) => cx("relative flex min-h-14 flex-1 flex-col items-center justify-center rounded-[16px] text-[11.5px] transition-colors duration-200",
        isActive ? "bg-white/[0.1] text-ink" : "text-ink-3")}>
      {label}
      {count ? <span className="num attention-count absolute right-[12%] top-1 rounded-[7px] px-1 text-[10px] leading-[14px] text-warn-ink">{count}</span> : null}
    </NavLink>
  );
  return (
    <nav aria-label="Sections" className="fixed inset-x-0 bottom-0 z-30 flex border-t border-line bg-panel pb-[env(safe-area-inset-bottom)] lg:hidden">
      {tab("/", "Map")}
      {tab("/explore", "Explore")}
      {tab("/attention", "Attention", attention)}
      {tab("/applications", "Applied")}
      {tab("/outreach", "Outreach")}
      {tab("/profile", "Profile")}
    </nav>
  );
}
