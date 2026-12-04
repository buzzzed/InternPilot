import { lazy, Suspense, useState } from "react";
import { NavLink, Route, Routes } from "react-router-dom";
import { useAttention, useControl, useOverview } from "./api/queries";
import { Badge, Button, cx, ErrorState, Loading } from "./components/ui";
import { useLive } from "./lib/LiveProvider";
import type { ConnectionStatus } from "./lib/live";

// Each page is its own chunk: the overview loads without the charting or table code of the other pages.
const Overview = lazy(() => import("./pages/Overview"));
const Explorer = lazy(() => import("./pages/Explorer"));
const Pipeline = lazy(() => import("./pages/Pipeline"));
const Actions = lazy(() => import("./pages/Actions"));
const Monitor = lazy(() => import("./pages/Monitor"));
const Analytics = lazy(() => import("./pages/Analytics"));
const Profile = lazy(() => import("./pages/Profile"));
const Settings = lazy(() => import("./pages/Settings"));

const NAV = [
  { to: "/", label: "Overview" },
  { to: "/explorer", label: "Internships" },
  { to: "/pipeline", label: "Pipeline" },
  { to: "/actions", label: "Action center", badge: true },
  { to: "/monitor", label: "Live monitor" },
  { to: "/analytics", label: "Analytics" },
  { to: "/profile", label: "Profile" },
  { to: "/settings", label: "Settings" },
];

const CONN: Record<ConnectionStatus, { label: string; dot: string; hint: string }> = {
  live: { label: "Live", dot: "bg-good", hint: "Receiving events" },
  connecting: { label: "Connecting", dot: "bg-ink-3", hint: "Opening the event stream" },
  reconnecting: { label: "Reconnecting", dot: "bg-warn", hint: "Stream dropped; resuming from the last event" },
  stale: { label: "Stale", dot: "bg-serious", hint: "No events for 20 s; data may be out of date" },
  offline: { label: "Offline", dot: "bg-bad", hint: "Dashboard server unreachable" },
};

export function ConnectionIndicator() {
  const status = useLive((s) => s.status);
  const reconnects = useLive((s) => s.reconnects);
  const c = CONN[status];
  return (
    <span className="flex items-center gap-1.5 text-[11px] text-ink-2" title={`${c.hint}${reconnects ? ` · ${reconnects} reconnects` : ""}`} data-testid="connection">
      <span className={cx("size-1.5 rounded-full", c.dot)} />
      {c.label}
    </span>
  );
}

function AgentControls() {
  const ov = useOverview();
  const control = useControl();
  const metricsMode = useLive((s) => s.metrics?.mode);
  const alive = useLive((s) => s.metrics?.agent_alive);
  const mode = metricsMode ?? ov.data?.mode ?? "…";
  const agentAlive = alive ?? ov.data?.agent_alive ?? false;
  const [confirmStop, setConfirmStop] = useState(false);
  const running = mode === "running";
  return (
    <div className="flex items-center gap-2">
      {ov.data && (
        ov.data.live_submissions
          ? <Badge tone="bad" title="Real applications will be submitted">◆ LIVE SUBMISSIONS</Badge>
          : <Badge tone="info" title="Applications are filled but never submitted">◌ DRY RUN</Badge>
      )}
      <Badge tone={!agentAlive ? "neutral" : running ? "good" : mode === "paused" ? "warn" : "serious"} title={agentAlive ? "Agent process heartbeat is current" : "No agent heartbeat in the last 45 s"}>
        {agentAlive ? `Agent ${mode}` : "Agent not running"}
      </Badge>
      {running
        ? <Button size="sm" onClick={() => control.mutate("pause")} disabled={control.isPending}>Pause</Button>
        : <Button size="sm" onClick={() => control.mutate("resume")} disabled={control.isPending}>Resume</Button>}
      {confirmStop ? (
        <span className="flex items-center gap-1">
          <Button size="sm" variant="danger" onClick={() => { control.mutate("emergency_stop"); setConfirmStop(false); }}>Confirm stop</Button>
          <Button size="sm" variant="ghost" onClick={() => setConfirmStop(false)}>Cancel</Button>
        </span>
      ) : (
        <Button size="sm" variant="danger" onClick={() => setConfirmStop(true)} title="Halt in-flight applications before their next step and stop the queue">
          Emergency stop
        </Button>
      )}
    </div>
  );
}

function NavCount() {
  const a = useAttention();
  const c = a.data?.counts;
  if (!c) return null;
  const n = (c.authentication ?? 0) + (c.verification ?? 0) + (c.questions ?? 0) + (c.uncertain ?? 0);
  return n ? <span className="num ml-auto rounded bg-serious/15 px-1.5 text-[10px] text-serious">{n}</span> : null;
}

export function App() {
  return (
    <div className="flex h-full">
      <nav className="flex w-48 shrink-0 flex-col border-r border-line bg-panel" aria-label="Main">
        <div className="flex h-11 items-center gap-2 border-b border-line px-3">
          <svg width="16" height="16" viewBox="0 0 16 16" aria-hidden><path d="M2 13 8 3l6 10H2Z" fill="none" stroke="#338ced" strokeWidth="1.6" strokeLinejoin="round" /></svg>
          <span className="text-[13px] font-semibold tracking-tight">InternPilot</span>
        </div>
        <ul className="flex-1 space-y-px p-2">
          {NAV.map((n) => (
            <li key={n.to}>
              <NavLink
                to={n.to}
                end={n.to === "/"}
                className={({ isActive }) => cx(
                  "flex h-7 items-center rounded-md px-2 text-[12px]",
                  isActive ? "bg-raised text-ink" : "text-ink-2 hover:bg-hover hover:text-ink",
                )}
              >
                {n.label}
                {n.badge && <NavCount />}
              </NavLink>
            </li>
          ))}
        </ul>
        <div className="border-t border-line p-3"><ConnectionIndicator /></div>
      </nav>
      <div className="flex min-w-0 flex-1 flex-col">
        <header className="flex h-11 shrink-0 items-center justify-end gap-3 border-b border-line px-4">
          <AgentControls />
        </header>
        <main className="min-h-0 flex-1 overflow-y-auto px-5 py-4">
          <Suspense fallback={<Loading rows={6} />}>
            <Routes>
              <Route path="/" element={<Overview />} />
              <Route path="/explorer" element={<Explorer />} />
              <Route path="/pipeline" element={<Pipeline />} />
              <Route path="/actions" element={<Actions />} />
              <Route path="/monitor" element={<Monitor />} />
              <Route path="/analytics" element={<Analytics />} />
              <Route path="/profile" element={<Profile />} />
              <Route path="/settings" element={<Settings />} />
              <Route path="*" element={<ErrorState error="Page not found" />} />
            </Routes>
          </Suspense>
        </main>
      </div>
    </div>
  );
}
