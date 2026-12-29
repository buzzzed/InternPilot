import { lazy, Suspense, useMemo, useState, type ReactNode } from "react";
import { Navigate, NavLink, Route, Routes } from "react-router-dom";
import { useConfig, useSaveConfig } from "../api/queries";
import { Button, cx, ErrorState, Loading, Select } from "../components/ui";
import Advanced, { LiveGate } from "./settings/Advanced";

const Monitor = lazy(() => import("./Monitor"));
const Pipeline = lazy(() => import("./Pipeline"));
const Analytics = lazy(() => import("./Analytics"));
const Email = lazy(() => import("./settings/Email"));
const Accounts = lazy(() => import("./settings/Accounts"));
const Sources = lazy(() => import("./settings/Sources"));

type Patch = Record<string, Record<string, unknown>>;

function Row({ label, help, children }: { label: string; help?: ReactNode; children: ReactNode }) {
  return (
    <div className="grid grid-cols-1 items-center gap-2.5 px-5 py-3.5 sm:grid-cols-[minmax(0,1fr)_260px] sm:gap-6">
      <div className="min-w-0">
        <div className="text-[14px] text-ink">{label}</div>
        {help && <div className="mt-0.5 text-[12.5px] leading-relaxed text-ink-2">{help}</div>}
      </div>
      <div className="flex sm:justify-end">{children}</div>
    </div>
  );
}

function Group({ title, children }: { title: string; children: ReactNode }) {
  return (
    <section className="mb-6">
      <h2 className="desk-heading mb-3 px-1 font-display text-[22px] leading-none text-ink">{title}</h2>
      <div className="divide-y divide-white/[0.06] surface">{children}</div>
    </section>
  );
}

const field = "h-8 rounded-[10px] border border-transparent bg-white/[0.06] px-2.5 text-[13px] text-ink outline-none transition-colors placeholder:text-ink-3 hover:bg-white/[0.08] focus:border-champagne/50";

function NumberField({ label, value, onChange, min, max, step = 1, suffix }: {
  label: string; value: number; onChange: (v: number) => void; min: number; max: number; step?: number; suffix?: string;
}) {
  const [t, setT] = useState(String(value));
  return (
    <span className="flex items-center gap-2">
      <input type="number" aria-label={label} value={t} min={min} max={max} step={step} className={cx(field, "num w-20 text-right")}
        onChange={(e) => { setT(e.target.value); const n = Number(e.target.value); if (e.target.value !== "" && !Number.isNaN(n)) onChange(n); }} />
      {suffix && <span className="w-14 text-[12px] text-ink-3">{suffix}</span>}
    </span>
  );
}

function ListField({ label, value, onChange, placeholder }: { label: string; value: string[]; onChange: (v: string[]) => void; placeholder: string }) {
  const [t, setT] = useState(value.join(", "));
  return <input aria-label={label} value={t} placeholder={placeholder} className={cx(field, "w-full")}
    onChange={(e) => { setT(e.target.value); onChange(e.target.value.split(",").map((s) => s.trim()).filter(Boolean)); }} />;
}

function General() {
  const q = useConfig();
  const save = useSaveConfig();
  const [patch, setPatch] = useState<Patch>({});
  const [k, setK] = useState(0);
  const dirty = useMemo(() => Object.values(patch).reduce((n, s) => n + Object.keys(s).length, 0), [patch]);
  if (q.isLoading) return <Loading rows={10} />;
  if (q.error) return <ErrorState error={q.error} />;
  const cfg = q.data!;
  const get = (sec: string, key: string): unknown => (patch[sec] && key in patch[sec]! ? patch[sec]![key] : cfg.settings[sec]?.[key]);
  const set = (sec: string, key: string) => (v: unknown) => setPatch((p) => ({ ...p, [sec]: { ...p[sec], [key]: v } }));
  const num = (sec: string, key: string) => Number(get(sec, key) ?? 0);
  const list = (sec: string, key: string) => (get(sec, key) as string[] | undefined) ?? [];
  return (
    <div key={k}>
      <div className="mb-8 flex items-end justify-between gap-4">
        <div>
          <h1 className="font-display text-[40px] leading-none">General</h1>
          <p className="mt-2 text-[14px] text-ink-2">Sensible defaults are already set. Changes apply at the agent's next cycle.</p>
        </div>
        <div className="flex items-center gap-2">
          {dirty > 0 && <span className="text-[11.5px] text-ink-3">{dirty} unsaved</span>}
          <Button variant="ghost" disabled={!dirty} onClick={() => { setPatch({}); setK((x) => x + 1); }}>Discard</Button>
          <Button variant="primary" disabled={!dirty || save.isPending} onClick={() => save.mutate({ patch }, { onSuccess: () => { setPatch({}); setK((x) => x + 1); } })}>Save</Button>
        </div>
      </div>
      {save.error && <div className="mb-4"><ErrorState error={save.error} /></div>}

      <div className="mb-6"><LiveGate /></div>

      <Group title="Matching">
        <Row label="Minimum match score" help="Postings below this are hidden as low matches.">
          <NumberField label="Minimum match score" value={num("matching", "review_threshold")} onChange={set("matching", "review_threshold")} min={0} max={100} />
        </Row>
        <Row label="Target roles" help="Comma-separated categories, e.g. embedded, firmware, software.">
          <ListField label="Target roles" value={list("targets", "interests")} onChange={set("targets", "interests")} placeholder="embedded, firmware, software" />
        </Row>
        <Row label="Locations" help="Preferred locations. Leave empty for anywhere.">
          <ListField label="Locations" value={list("targets", "preferred_locations")} onChange={set("targets", "preferred_locations")} placeholder="Atlanta, Remote" />
        </Row>
      </Group>

      <Group title="Applying">
        <Row label="Daily application limit" help="The most applications submitted in a day.">
          <NumberField label="Daily application limit" value={num("application", "max_per_day")} onChange={set("application", "max_per_day")} min={0} max={100} suffix="per day" />
        </Row>
        <Row label="Questions on forms" help="Answer for me: anything not on your profile is No, and standard consents are accepted. Every such answer is marked on the application. CAPTCHAs, sign-ins and legal waivers always wait for you.">
          <Select label="Questions on forms" value={String(get("application", "autonomy") ?? "full")} onChange={set("application", "autonomy")}
            options={[{ value: "full", label: "Answer for me" }, { value: "ask", label: "Ask me when unsure" }]} />
        </Row>
        <Row label="Tailored résumés" help="Made from your verified profile only: skills and bullets reordered for each job, nothing added. Review any version in a job's Résumé tab.">
          <Select label="Tailored résumés" value={String(get("application", "tailor") ?? "approved")} onChange={set("application", "tailor")}
            options={[{ value: "approved", label: "Use versions I approve" }, { value: "auto", label: "Auto-tailor every application" }, { value: "off", label: "Always my uploaded résumé" }]} />
        </Row>
        <Row label="Browser concurrency" help="Applications filled at the same time. About 120 MB of memory each.">
          <NumberField label="Browser concurrency" value={num("application", "workers")} onChange={set("application", "workers")} min={1} max={8} suffix="at once" />
        </Row>
      </Group>

      <Group title="AI">
        <Row label="Daily API budget" help="The agent stops making model calls for the day once this is reached.">
          <NumberField label="Daily API budget" value={num("llm", "daily_budget_usd")} onChange={set("llm", "daily_budget_usd")} min={0} max={50} step={0.5} suffix="USD" />
        </Row>
        <Row label="Writing model" help="Writes answers to open-ended questions.">
          <input aria-label="Writing model" defaultValue={String(get("llm", "model") ?? "")} onChange={(e) => set("llm", "model")(e.target.value)} className={cx(field, "w-full font-mono text-[12px]")} />
        </Row>
        <Row label="Fast model" help="Eligibility checks and classification.">
          <input aria-label="Fast model" defaultValue={String(get("llm", "fast_model") ?? "")} onChange={(e) => set("llm", "fast_model")(e.target.value)} className={cx(field, "w-full font-mono text-[12px]")} />
        </Row>
      </Group>
    </div>
  );
}

function Diagnostics() {
  const tab = (to: string, label: string) => (
    <NavLink to={to} end className={({ isActive }) => cx("-mb-px border-b-2 px-2.5 pb-2.5 text-[13.5px] transition-colors", isActive ? "border-ink text-ink" : "border-transparent text-ink-2 hover:text-ink")}>{label}</NavLink>
  );
  return (
    <div>
      <div className="mb-1">
        <h1 className="font-display text-[40px] leading-none">Diagnostics</h1>
        <p className="mt-2 text-[14px] text-ink-2">Technical detail for troubleshooting: the live log, workers and resources, the full lifecycle, and analytics.</p>
      </div>
      <div className="mb-4 mt-3 flex gap-1 border-b border-line">
        {tab("/settings/diagnostics", "Activity")}
        {tab("/settings/diagnostics/pipeline", "Pipeline")}
        {tab("/settings/diagnostics/analytics", "Analytics")}
      </div>
      <Routes>
        <Route index element={<Monitor />} />
        <Route path="pipeline" element={<Pipeline />} />
        <Route path="analytics" element={<Analytics />} />
      </Routes>
    </div>
  );
}

const SECTIONS = [
  { to: "/settings", label: "General" },
  { to: "/settings/accounts", label: "Accounts" },
  { to: "/settings/sources", label: "Sources" },
  { to: "/settings/email", label: "Email" },
  { to: "/settings/advanced", label: "All settings" },
  { to: "/settings/diagnostics", label: "Diagnostics" },
];

export default function Settings() {
  return (
    <div className="flex min-h-full flex-col md:flex-row">
      <aside className="shrink-0 border-b border-line px-3 py-3 md:w-52 md:border-b-0 md:border-r md:py-8">
        <div className="mb-3 hidden px-2.5 text-[13px] text-ink-3 md:block">Settings</div>
        <nav aria-label="Settings" className="flex flex-wrap gap-1 md:block md:space-y-px">
          {SECTIONS.map((s) => (
            <NavLink key={s.to} to={s.to} end={s.to === "/settings"}
              className={({ isActive }) => cx("flex h-8 shrink-0 items-center whitespace-nowrap rounded-[8px] px-2.5 text-[14px] transition-colors", isActive ? "bg-white/[0.08] text-ink" : "text-ink-2 hover:text-ink")}>
              {s.label}
            </NavLink>
          ))}
        </nav>
      </aside>
      <div className="min-w-0 flex-1 px-4 py-6 md:px-10 md:py-10">
        <div className="mx-auto max-w-5xl">
          <Suspense fallback={<Loading rows={8} />}>
            <Routes>
              <Route index element={<div className="max-w-3xl"><General /></div>} />
              <Route path="profile" element={<Navigate to="/profile" replace />} />
              <Route path="accounts" element={<Accounts />} />
              <Route path="sources" element={<div className="max-w-4xl"><Sources /></div>} />
              <Route path="email" element={<div className="max-w-3xl"><Email /></div>} />
              <Route path="advanced" element={<Advanced />} />
              <Route path="diagnostics/*" element={<Diagnostics />} />
            </Routes>
          </Suspense>
        </div>
      </div>
    </div>
  );
}
