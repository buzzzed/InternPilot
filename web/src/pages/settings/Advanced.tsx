import { useMemo, useState } from "react";
import { useConfig, useControl, useOverview, useSaveConfig } from "../../api/queries";
import { Badge, Button, Card, cx, ErrorState, Input, KV, Loading, PageHeader } from "../../components/ui";
import { humanize } from "../../lib/format";

type Patch = Record<string, Record<string, unknown>>;

const LABELS: Record<string, string> = {
  "application.max_per_day": "Daily application limit",
  "application.workers": "Max workers",
  "application.per_domain_concurrency": "Per-domain concurrency",
  "application.min_seconds_between": "Seconds between application starts",
  "application.max_retries": "Max retries",
  "application.retry_base_minutes": "Retry backoff (minutes)",
  "application.human_wait_minutes": "Wait for you (minutes)",
  "matching.auto_queue": "Queue high matches without me (autonomous)",
  "matching.auto_apply_threshold": "Autonomous queue minimum score",
  "matching.review_threshold": "Review minimum score",
  "matching.priority_threshold": "Priority score",
  "llm.daily_budget_usd": "Daily API spend limit (USD)",
  "llm.model": "LLM model",
  "llm.fast_model": "Fast model",
  "discovery.interval_minutes": "Discovery interval (minutes)",
  "discovery.max_age_days": "Ignore postings older than (days)",
  "targets.preferred_locations": "Locations",
  "targets.excluded_companies": "Excluded companies",
  "targets.interests": "Target categories",
};
// Live-submission switches live in their own panel with the operating-rule gate.
const GATED = new Set(["application.dry_run", "application.auto_submit"]);

function Field({ path, value, onChange }: { path: string; value: unknown; onChange: (v: unknown) => void }) {
  const label = LABELS[path] ?? humanize(path.split(".")[1]);
  const [text, setText] = useState(() => (Array.isArray(value) ? value.join(", ") : typeof value === "object" && value !== null ? JSON.stringify(value) : String(value ?? "")));
  let input: React.ReactNode;
  if (typeof value === "boolean") {
    input = <input type="checkbox" aria-label={label} checked={value} onChange={(e) => onChange(e.target.checked)} className="accent-[#338ced]" />;
  } else if (typeof value === "number") {
    input = <Input type="number" aria-label={label} value={text} className="w-28" step="any"
      onChange={(e) => { setText(e.target.value); if (e.target.value !== "" && !Number.isNaN(Number(e.target.value))) onChange(Number(e.target.value)); }} />;
  } else if (Array.isArray(value)) {
    input = <Input aria-label={label} value={text} className="w-full"
      onChange={(e) => { setText(e.target.value); onChange(e.target.value.split(",").map((s) => s.trim()).filter(Boolean)); }} />;
  } else if (typeof value === "object" && value !== null) {
    input = <Input aria-label={label} value={text} className="w-full font-mono"
      onChange={(e) => { setText(e.target.value); try { onChange(JSON.parse(e.target.value)); } catch { /* keep typing */ } }} />;
  } else {
    input = <Input aria-label={label} value={text} className="w-full" onChange={(e) => { setText(e.target.value); onChange(e.target.value); }} />;
  }
  return (
    <label className="grid grid-cols-[220px_1fr] items-center gap-3 py-1 text-[12px]">
      <span className="text-ink-2">{label}</span>
      <span className="min-w-0">{input}</span>
    </label>
  );
}

export function Controls() {
  const ov = useOverview();
  const control = useControl();
  const mode = ov.data?.mode ?? "…";
  return (
    <Card title="Agent controls">
      <div className="mb-2 flex items-center gap-2 text-[12px]">
        Mode <Badge tone={mode === "running" ? "good" : mode === "paused" ? "warn" : "serious"}>{mode}</Badge>
        {!ov.data?.agent_alive && <span className="text-ink-3">No agent heartbeat: start the agent with <code className="text-ink-2">./run.sh</code>.</span>}
      </div>
      <div className="flex flex-wrap gap-2">
        <Button onClick={() => control.mutate("start")} disabled={control.isPending || mode === "running"}>Start / resume</Button>
        <Button onClick={() => control.mutate("pause")} disabled={control.isPending || mode !== "running"}>Pause</Button>
        <Button onClick={() => control.mutate("stop")} disabled={control.isPending || mode === "stopped"}>Stop</Button>
        <Button onClick={() => control.mutate("run_now")} disabled={control.isPending}>Run a cycle now</Button>
        <Button variant="danger" onClick={() => window.confirm("Emergency stop: in-flight applications stop before their next step (never between Submit and its verification). Continue?") && control.mutate("emergency_stop")} disabled={control.isPending}>Emergency stop</Button>
      </div>
      <p className="mt-2 text-[11px] text-ink-3">Pause and stop finish the current step and idle the agent; the process keeps running so the dashboard stays connected. Closing this page never affects the agent.</p>
      {control.error && <ErrorState error={control.error} />}
    </Card>
  );
}

export function LiveGate({ live, gate, phrase, dry, auto }: { live: boolean; gate: string[]; phrase: string; dry: boolean; auto: boolean }) {
  const save = useSaveConfig();
  const [confirm, setConfirm] = useState("");
  return (
    <Card title="Submission mode" className={cx(live && "border-bad/50")}>
      <div className="mb-2 flex items-center gap-2 text-[12px]" title={`dry_run=${String(dry)} · auto_submit=${String(auto)}`}>
        {live ? <Badge tone="bad">Live: real applications are submitted</Badge> : <Badge tone="info">Dry run: forms are filled, never submitted</Badge>}
      </div>
      {live ? (
        <Button onClick={() => save.mutate({ patch: { application: { dry_run: true } } })} disabled={save.isPending}>Return to dry run</Button>
      ) : (
        <div className="space-y-2">
          {gate.length > 0 ? (
            <div className="rounded-md border border-line p-2 text-[12px]">
              <div className="mb-1 text-ink-2">Live submissions stay off until these operating rules are met:</div>
              <ul className="list-disc space-y-0.5 pl-4 text-ink-3">{gate.map((g) => <li key={g}>{g}</li>)}</ul>
            </div>
          ) : <p className="text-[12px] text-ink-2">All operating rules are met. Type the phrase below to enable live submissions.</p>}
          <div className="flex gap-2">
            <Input aria-label="Confirmation phrase" placeholder={`Type ${phrase}`} value={confirm} onChange={(e) => setConfirm(e.target.value)} className="w-72" disabled={gate.length > 0} />
            <Button variant="danger" disabled={gate.length > 0 || confirm !== phrase || save.isPending}
              onClick={() => save.mutate({ patch: { application: { dry_run: false, auto_submit: true } }, confirm })}>Enable live submissions</Button>
          </div>
        </div>
      )}
      {save.error && <div className="mt-2"><ErrorState error={save.error} /></div>}
    </Card>
  );
}

export default function Advanced() {
  const q = useConfig();
  const save = useSaveConfig();
  const [patch, setPatch] = useState<Patch>({});
  const [formKey, setFormKey] = useState(0);
  const dirty = useMemo(() => Object.values(patch).reduce((n, s) => n + Object.keys(s).length, 0), [patch]);
  if (q.isLoading) return <Loading rows={10} />;
  if (q.error) return <ErrorState error={q.error} />;
  const cfg = q.data!;
  const set = (sec: string, key: string, v: unknown) => setPatch((p) => ({ ...p, [sec]: { ...p[sec], [key]: v } }));
  const app = cfg.settings.application ?? {};
  return (
    <>
      <PageHeader title="All settings" sub={`Writes ${cfg.readonly.config_path ?? "config.yaml"} (a backup is kept). The agent picks changes up at its next cycle.`}
        actions={<>
          {dirty > 0 && <span className="text-[11px] text-ink-3">{dirty} unsaved change{dirty > 1 ? "s" : ""}</span>}
          <Button variant="ghost" disabled={!dirty} onClick={() => { setPatch({}); setFormKey((k) => k + 1); }}>Discard</Button>
          <Button variant="primary" disabled={!dirty || save.isPending} onClick={() => save.mutate({ patch }, { onSuccess: () => { setPatch({}); setFormKey((k) => k + 1); } })}>Save changes</Button>
        </>} />
      {save.error && <div className="mb-3"><ErrorState error={save.error} /></div>}
      <div className="grid gap-3 xl:grid-cols-2">
        <div className="space-y-3">
          <Controls />
          <LiveGate live={cfg.live} gate={cfg.live_gate} phrase={cfg.live_phrase} dry={Boolean(app.dry_run)} auto={Boolean(app.auto_submit)} />
          <Card title="Fixed at startup">
            <KV items={[
              ["LLM provider", cfg.readonly.llm_provider],
              ["Dashboard bound to", cfg.readonly.dashboard_host],
              ["Forced by CLI/env", Object.keys(cfg.readonly.forced).length ? Object.entries(cfg.readonly.forced).map(([k, v]) => `${k}=${String(v)}`).join(", ") : "nothing"],
            ]} />
          </Card>
        </div>
        <div key={formKey} className="space-y-3">
          {Object.entries(cfg.settings).map(([sec, fields]) => (
            <Card key={sec} title={humanize(sec)}>
              {Object.entries(fields).filter(([k]) => !GATED.has(`${sec}.${k}`)).map(([k, v]) => (
                <Field key={k} path={`${sec}.${k}`} value={v} onChange={(nv) => set(sec, k, nv)} />
              ))}
            </Card>
          ))}
        </div>
      </div>
    </>
  );
}
