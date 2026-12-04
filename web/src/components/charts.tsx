import type { ReactNode } from "react";
import { Bar, BarChart, CartesianGrid, Legend, ResponsiveContainer, Tooltip, XAxis, YAxis } from "recharts";

// Categorical slots in fixed order (validated on the #111114 surface). Color follows the entity, never its rank.
export const SERIES = ["#338ced", "#e76624", "#00a888", "#d28e05", "#e24d8b", "#0aac23", "#9887ef", "#eb6263"] as const;

// Application outcomes always use the same slot, on every chart that shows them.
export const OUTCOME_GROUPS: Array<{ key: string; label: string; statuses: string[]; color: string }> = [
  { key: "submitted", label: "Submitted", statuses: ["submitted"], color: SERIES[0] },
  { key: "dry_run", label: "Dry run OK", statuses: ["dry_run_ok"], color: SERIES[2] },
  { key: "needs_you", label: "Needs you", statuses: ["needs_input", "needs_human", "needs_login", "uncertain"], color: SERIES[3] },
  { key: "failed", label: "Failed", statuses: ["failed", "expired"], color: SERIES[1] },
  { key: "other", label: "Other", statuses: [], color: SERIES[6] },
];

export function groupOutcomes(rows: Array<Record<string, string | number>>): Array<Record<string, string | number>> {
  const known = new Set(OUTCOME_GROUPS.flatMap((g) => g.statuses));
  return rows.map((r) => {
    const out: Record<string, string | number> = { day: String(r.day ?? "").slice(5) };
    for (const g of OUTCOME_GROUPS) out[g.key] = 0;
    for (const [k, v] of Object.entries(r)) {
      if (k === "day" || typeof v !== "number") continue;
      const g = OUTCOME_GROUPS.find((x) => x.statuses.includes(k)) ?? (known.has(k) ? undefined : OUTCOME_GROUPS[4]);
      if (g) out[g.key] = (out[g.key] as number) + v;
    }
    return out;
  });
}

export const axis = { stroke: "#26262c", tickLine: false, tick: { fill: "#9c9c9c", fontSize: 11 } } as const;

export function ChartTooltip({ active, payload, label, format }: {
  active?: boolean; payload?: Array<{ name?: string; value?: number | string; color?: string }>; label?: ReactNode;
  format?: (v: number) => string;
}) {
  if (!active || !payload?.length) return null;
  return (
    <div className="rounded-md border border-line-strong bg-raised px-2.5 py-1.5 text-[11px] shadow-lg">
      {label !== undefined && <div className="mb-1 text-ink-2">{label}</div>}
      {payload.filter((p) => p.value !== 0).map((p) => (
        <div key={p.name} className="flex items-center gap-2">
          <span className="size-2 rounded-sm" style={{ background: p.color }} />
          <span className="text-ink-2">{p.name}</span>
          <span className="num ml-auto pl-3 text-ink">{typeof p.value === "number" && format ? format(p.value) : p.value}</span>
        </div>
      ))}
    </div>
  );
}

export function legendFormatter(v: string) {
  return <span className="text-[11px] text-ink-2">{v}</span>;
}

/** Stacked daily outcomes. Used on Overview (30 days) and Analytics (60 days). */
export function OutcomesChart({ data, height = 200 }: { data: Array<Record<string, string | number>>; height?: number }) {
  const rows = groupOutcomes(data);
  const used = OUTCOME_GROUPS.filter((g) => rows.some((r) => (r[g.key] as number) > 0));
  return (
    <ResponsiveContainer width="100%" height={height}>
      <BarChart data={rows} margin={{ top: 4, right: 4, bottom: 0, left: -18 }} barCategoryGap={2}>
        <CartesianGrid vertical={false} />
        <XAxis dataKey="day" {...axis} />
        <YAxis allowDecimals={false} {...axis} axisLine={false} />
        <Tooltip cursor={{ fill: "#ffffff08" }} content={<ChartTooltip />} />
        {used.length > 1 && <Legend iconType="square" iconSize={8} formatter={legendFormatter} />}
        {used.map((g, i) => (
          <Bar key={g.key} dataKey={g.key} name={g.label} stackId="a" fill={g.color} stroke="#111114" strokeWidth={1}
            radius={i === used.length - 1 ? [3, 3, 0, 0] : 0} maxBarSize={22} />
        ))}
      </BarChart>
    </ResponsiveContainer>
  );
}

/** Single-series horizontal bar for ranked categories (roles, companies). */
export function RankBars({ data, nameKey, valueKey, height, color = SERIES[0], format }: {
  data: Array<Record<string, string | number | null>>; nameKey: string; valueKey: string; height?: number; color?: string;
  format?: (v: number) => string;
}) {
  return (
    <ResponsiveContainer width="100%" height={height ?? Math.max(120, data.length * 24 + 24)}>
      <BarChart data={data} layout="vertical" margin={{ top: 0, right: 12, bottom: 0, left: 0 }} barCategoryGap={4}>
        <CartesianGrid horizontal={false} />
        <XAxis type="number" allowDecimals={false} {...axis} tickFormatter={format} />
        <YAxis type="category" dataKey={nameKey} width={150} {...axis} axisLine={false} interval={0} />
        <Tooltip cursor={{ fill: "#ffffff08" }} content={<ChartTooltip format={format} />} />
        <Bar dataKey={valueKey} name={valueKey === "count" ? "Applications" : valueKey} fill={color} radius={[0, 3, 3, 0]} maxBarSize={14} />
      </BarChart>
    </ResponsiveContainer>
  );
}
