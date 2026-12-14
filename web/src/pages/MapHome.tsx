import { useMemo, useState } from "react";
import { Link } from "react-router-dom";
import { useQuery } from "@tanstack/react-query";
import { geoOrthographic, geoPath, geoGraticule10, geoDistance } from "d3-geo";
import { feature } from "topojson-client";
import type { Topology, GeometryCollection } from "topojson-specification";
import atlas from "world-atlas/land-110m.json";
import { api } from "../api/client";
import type { AppRow, Page } from "../api/types";
import { ErrorState, Loading } from "../components/ui";
import { locate, type Point } from "../lib/places";
import "./map.css";

const world = atlas as unknown as Topology<{ land: GeometryCollection }>;
const land = feature(world, world.objects.land);
const grid = geoGraticule10();
const home: Point = [-98, 38];
type Entry = AppRow & { point: Point | null };

export async function submitted(signal: AbortSignal) {
  const rows = new Map<string, Entry>();
  let offset = 0;
  let total = Infinity;
  while (offset < total) {
    const page = await api<Page<AppRow>>(
      `/api/applications/page?job_status=submitted&limit=200&offset=${offset}`,
      { signal },
    );
    total = Math.min(total, page.total);
    if (!page.items.length) break;
    for (const row of page.items) {
      if (row.job_status === "submitted")
        rows.set(row.job_id, { ...row, point: locate(row.location, row.remote || row.workplace === "remote") });
    }
    offset += page.items.length;
  }
  return Array.from(rows.values());
}

function Globe({ rows, active, select }: { rows: Entry[]; active?: Entry; select: (id: number) => void }) {
  const [view, turn] = useState<{ id?: number; angle: number } | null>(null);
  const rotation = view && view.id === active?.id ? view.angle : null;
  const target = active?.point;
  const center = target && geoDistance(target, home) > 1.1 ? target : home;
  const lon = rotation ?? center[0],
    lat = rotation === null ? center[1] : 24;
  const { path, project, markers } = useMemo(() => {
    const projection = geoOrthographic().translate([260, 260]).scale(226).rotate([-lon, -lat]);
    const project = (point: Point) => (geoDistance(point, [lon, lat]) < Math.PI / 2 ? projection(point) : null);
    const path = geoPath(projection);
    const groups = new Map<string, Entry[]>();
    for (const row of rows) {
      if (!row.point || !project(row.point)) continue;
      const key = row.point.join();
      if (!groups.has(key)) groups.set(key, []);
      groups.get(key)!.push(row);
    }
    return { path: { land: path(land)!, grid: path(grid)! }, project, markers: [...groups.values()] };
  }, [rows, lon, lat]);
  const tip = target && project(target);
  const curve = tip ? `M 38 344 Q ${tip[0] * 0.45} ${Math.min(155, tip[1] - 72)} ${tip[0]} ${tip[1]}` : "";
  return (
    <div className="atlas">
      <svg viewBox="0 0 520 520" aria-hidden="true">
        <circle cx="260" cy="260" r="246" fill="none" stroke="#889edb" strokeDasharray="1 7" strokeWidth="4" />
        <circle cx="260" cy="260" r="226" fill="#17254f" stroke="#96b1ff" />
        <path d={path.land} fill="#6477c2" />
        <path d={path.grid} fill="none" stroke="#f2f5ff" strokeOpacity=".18" strokeWidth=".65" />
        {tip && (
          <>
            <path d={curve} stroke="#81fff2" strokeWidth="1.6" strokeDasharray="4 4" fill="none" />
            <path
              key={active?.id}
              className="fly"
              style={{ offsetPath: `path("${curve}")` }}
              fill="#ffffff"
              d="M14 0Q12 -2 7 -2H3L-4 -12H-7L-4 -2H-10L-13 -5H-15L-14 0L-15 5H-13L-10 2H-4L-7 12H-4L3 2H7Q12 2 14 0"
            />
            <circle cx={tip[0]} cy={tip[1]} r="13" stroke="#81fff2" strokeWidth="1.5" fill="none" />
          </>
        )}
      </svg>
      {markers.map((group) => {
        const first = group[0]!;
        const [x, y] = project(first.point!)!;
        const next = group[(group.findIndex((r) => r.id === active?.id) + 1) % group.length]!;
        return (
          <button
            key={first.job_id}
            type="button"
            className="map-pin"
            aria-label={first.location + " · " + group.length + " · Show " + next.company}
            aria-pressed={group.some((row) => row.id === active?.id)}
            style={{ left: x / 5.2 + "%", top: y / 5.2 + "%" }}
            onClick={() => select(next.id)}
          >
            <span>{group.length > 1 ? group.length : ""}</span>
          </button>
        );
      })}
      <div className="map-turn">
        <button aria-label="Rotate west" onClick={() => turn({ id: active?.id, angle: lon - 55 })}>
          ←
        </button>
        <button onClick={() => turn(null)}>Recenter</button>
        <button aria-label="Rotate east" onClick={() => turn({ id: active?.id, angle: lon + 55 })}>
          →
        </button>
      </div>
    </div>
  );
}

export default function MapHome() {
  const query = useQuery({ queryKey: ["applications", "map"], queryFn: ({ signal }) => submitted(signal) });
  const [id, select] = useState<number>();
  if (query.error) return <ErrorState error={query.error} />;
  if (!query.data) return <Loading rows={5} />;
  const rows = query.data;
  const active = rows.find((r) => r.id === id) ?? rows.find((r) => r.point) ?? rows[0];
  const mapped = rows.filter((r) => r.point).length;
  return (
    <div className="map-home">
      <div className="map-title">
        <h1>Application map</h1>
        <Link className="btn-primary" to="/explore">
          Explore internships →
        </Link>
      </div>
      <div className="itinerary">
        <section className="map-stage" aria-label="Application destinations">
          <Globe rows={rows} active={active} select={select} />
          <div className="arrival">
            <strong>{active?.company ?? "Your first destination"}</strong>
            <span>
              {active
                ? [active.location || "Location unavailable", active.title].join(" · ")
                : "Submitted applications will appear here."}
            </span>
            {active && <Link to={"/applications?app=" + active.id}>View application →</Link>}
          </div>
        </section>
        <section className="manifest">
          <h2>
            Submitted <span>{rows.length}</span>
          </h2>
          {rows.length ? (
            <p>
              {mapped} mapped · {rows.length - mapped} remote or unmapped
            </p>
          ) : (
            <p>No submissions yet. Browse internships to find a match, or check your drafts in Applications.</p>
          )}
          <div className="manifest-list">
            {rows.map((row) => (
              <div
                key={row.id}
                className="manifest-row"
                data-current={row === active}
                onPointerEnter={(e) => {
                  if (e.pointerType === "mouse") select(row.id);
                }}
                onFocus={() => select(row.id)}
              >
                <button
                  onClick={() => {
                    select(row.id);
                    if (window.matchMedia("(max-width:800px)").matches)
                      document.querySelector(".map-stage")?.scrollIntoView({ block: "start" });
                  }}
                  aria-pressed={row === active}
                >
                  <strong>{row.company}</strong>
                  <span>{row.title}</span>
                  <small>
                    {row.location || "Location unavailable"}
                    {row.dry_run || row.status !== "submitted" ? " · Marked submitted" : ""}
                  </small>
                </button>
                <Link aria-label={"View application at " + row.company} to={"/applications?app=" + row.id}>
                  ↗
                </Link>
              </div>
            ))}
          </div>
          <Link to="/applications">All applications and drafts →</Link>
        </section>
      </div>
      <p className="map-credit">
        Approximate job locations · Natural Earth /{" "}
        <a href="https://www.geonames.org/" rel="noreferrer">
          GeoNames
        </a>{" "}
        (CC BY 4.0)
      </p>
    </div>
  );
}
