import { useEffect, useRef, useMemo, useState } from "react";
import { Link } from "react-router-dom";
import { useMutation, useQuery } from "@tanstack/react-query";
import { geoOrthographic, geoPath, geoInterpolate, geoGraticule10, geoDistance } from "d3-geo";
import { feature } from "topojson-client";
import type { Topology, GeometryCollection } from "topojson-specification";
import atlas from "world-atlas/land-110m.json";
import { api, post } from "../api/client";
import type { AppRow, Page } from "../api/types";
import { ErrorState, Loading } from "../components/ui";
import { locate, type Point } from "../lib/places";
import { headquarters } from "../lib/headquarters";
import { earthRenderer } from "../lib/earth";
import { CompanyLogo } from "../components/CompanyLogo";
import { FlightReport } from "../components/FlightReport";
import { LiveTimeline } from "../components/LiveTimeline";
import "./map.css";

const world = atlas as unknown as Topology<{ land: GeometryCollection }>;
const land = feature(world, world.objects.land);
const grid = geoGraticule10();
const home: Point = [-98, 38];
type Destination = Pick<AppRow, "id" | "title" | "company" | "location" | "remote"> & Partial<Pick<AppRow, "dry_run" | "status">> & {
  external?: boolean; receipt?: string | null;
};
type Entry = Destination & { point: Point | null; hq?: string };

function destination(row: Destination & { workplace?: string | null }): Entry {
  const remote = row.remote || row.workplace === "remote" || /\bremote\b/i.test(row.location ?? "");
  const point = locate(row.location, remote);
  if (point || remote) return { ...row, point };
  const hq = headquarters(row.company);
  return { ...row, hq, point: locate(hq) };
}

function locationLabel(row: Entry) {
  if (!row.hq) return row.location || "Location unavailable";
  return [row.location, "HQ estimate · " + row.hq].filter(Boolean).join(" · ");
}

function recordLink(row: Entry) {
  return row.external ? row.receipt || "/settings/email" : "/applications?app=" + row.id;
}

function ReceiptLocation({ row, onSaved }: { row: Entry; onSaved: () => void }) {
  const [editing, edit] = useState(false);
  const [city, setCity] = useState("");
  const save = useMutation({
    mutationFn: (city: string) => post("/api/mail/destinations/" + -row.id, { city }),
    onSuccess: () => { onSaved(); edit(false); setCity(""); },
  });
  if (!editing) return <button className="min-h-10 text-sm underline" onClick={() => edit(true)}>
    {row.point ? "Edit map location" : "Add city to map"}
  </button>;
  const valid = !!locate(city);
  return <form className="flex flex-wrap items-center gap-3 pb-3 text-sm" onSubmit={e => {
    e.preventDefault();
    if (valid && !save.isPending) save.mutate(city.trim());
  }}>
    <input autoFocus className="h-10 min-w-0 flex-1 rounded border px-2 text-base" aria-label="City and state or country"
      placeholder="Austin, TX" maxLength={100} value={city} onChange={e => setCity(e.target.value)} />
    <button disabled={!valid || save.isPending} className="min-h-10 disabled:opacity-50">Save</button>
    <button type="button" onClick={() => edit(false)}>Cancel</button>
    {row.point && !row.hq && <button type="button" disabled={save.isPending} onClick={() => save.mutate("")}>Reset</button>}
    {city && !valid && <span>Enter a city and state or country from the map.</span>}
    {save.error && <span role="alert">Couldn’t save the location.</span>}
  </form>;
}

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
        rows.set(row.job_id, destination(row));
    }
    offset += page.items.length;
  }
  return Array.from(rows.values());
}

// Share the public demo's projection, but keep the camera and markers driven
// exclusively by submitted jobs. The vector map stays available during loading.
function Satellite({ center }: { center: Point }) {
  const canvas = useRef<HTMLCanvasElement>(null);
  const [paint, setPaint] = useState<ReturnType<typeof earthRenderer>>();
  useEffect(() => {
    const image = new Image();
    image.onload = () => {
      const render = earthRenderer(canvas.current!, image);
      setPaint(() => render);
    };
    image.src = "/assets/brand/world.jpg";
    return () => { image.onload = null; };
  }, []);
  useEffect(() => {
    if (!paint) return;
    paint({ lon: center[0] * Math.PI / 180, lat: center[1] * Math.PI / 180 });
    canvas.current!.dataset.ready = "true";
  }, [center, paint]);
  return <canvas className="satellite" width={540} height={540} ref={canvas} aria-hidden="true" />;
}

function Globe({ rows, active, select }: { rows: Entry[]; active?: Entry; select: (id: number) => void }) {
  const surface = useRef<HTMLDivElement>(null);
  const drag = useRef<{ id: number; x: number; y: number; center: Point; moved: boolean } | null>(null);
  const frame = useRef(0);
  const [size, resize] = useState(420);
  const [preview, show] = useState<string>();
  const [spinning, spin] = useState(false);
  const target = active?.point;
  const [center, turn] = useState<Point>(() => (target && geoDistance(target, home) > 1.2 ? target : home));
  const [last, remember] = useState(target);
  const [origin, depart] = useState<Point | null>(null);

  // A pin selection never moves the city out from under the pointer. A selection
  // from the list can be on the far side, in which case frame both endpoints.
  if (target && last?.join() !== target.join()) {
    if (geoDistance(center, target) >= Math.PI / 2) turn(last ? geoInterpolate(last, target)(0.5) : target);
    depart(last ?? null);
    remember(target);
  }
  useEffect(() => {
    const node = surface.current!;
    const observer =
      typeof ResizeObserver !== "undefined" ? new ResizeObserver(() => resize(node.clientWidth || 420)) : null;
    observer?.observe(node);
    return () => {
      observer?.disconnect();
      cancelAnimationFrame(frame.current);
    };
  }, []);
  const groups = useMemo(() => {
    const cities = new Map<string, Entry[]>();
    for (const row of rows) {
      if (!row.point) continue;
      const key = row.point.join();
      if (!cities.has(key)) cities.set(key, []);
      cities.get(key)!.push(row);
    }
    return [...cities.values()];
  }, [rows]);
  const { path, markers, project } = useMemo(() => {
    const projection = geoOrthographic().translate([260, 260]).scale(226).rotate([-center[0], -center[1]]);
    const project = (p: Point) => (geoDistance(p, center) < Math.PI / 2 ? projection(p) : null);
    const path = geoPath(projection);
    const markers: { group: Entry[]; key: string; actual: Point; x: number; y: number }[] = [];
    // Preserve the geographic anchor, nudging only the hit target for close cities.
    const gap = (39 * 520) / size;
    for (const group of groups) {
      const point = group[0]!.point!;
      const actual = project(point);
      if (!actual) continue;
      let [x, y] = actual;
      for (let i = 0; i < 72 && markers.some((m) => (x - m.x) ** 2 + (y - m.y) ** 2 < gap * gap); i++) {
        const radius = gap * (1 + Math.floor(i / 12));
        const theta = (i * Math.PI) / 6;
        x = Math.max(gap / 2, Math.min(520 - gap / 2, actual[0] + radius * Math.cos(theta)));
        y = Math.max(gap / 2, Math.min(520 - gap / 2, actual[1] + radius * Math.sin(theta)));
      }
      markers.push({ group, key: point.join(), actual, x, y });
    }
    return { path: { land: path(land)!, grid: path(grid)! }, markers, project };
  }, [groups, center, size]);
  const tip = target && project(target);
  const source = origin && tip && target ? visibleOrigin(origin, target, project) : null;
  const curve = source && tip ? flightPath(source, tip) : "";
  const selected = markers.find((m) => m.key === preview && m.key === target?.join());
  function rotate(next: Point) {
    show(undefined);
    turn([next[0], Math.max(-89, Math.min(89, next[1]))]);
  }
  function end(e: React.PointerEvent) {
    if (drag.current?.id !== e.pointerId) return;
    drag.current = null;
    spin(false);
  }
  return (
    <div className="atlas">
      <div
        className="earth"
        ref={surface}
        tabIndex={0}
        role="group"
        aria-label="Application globe. Drag or use the arrow keys to rotate. Home recenters."
        data-spinning={spinning}
        onKeyDown={(e) => {
          if (e.key === "Escape") {
            show(undefined);
            return;
          }
          const [x, y] = center;
          const moves: Record<string, Point> = {
            ArrowLeft: [x - 15, y],
            ArrowRight: [x + 15, y],
            ArrowUp: [x, y + 10],
            ArrowDown: [x, y - 10],
            Home: target ?? home,
          };
          const next = moves[e.key];
          if (next) {
            e.preventDefault();
            surface.current?.focus({ preventScroll: true });
            rotate(next);
          }
        }}
        onPointerDown={(e) => {
          if (!e.isPrimary || e.button !== 0) return;
          (e.target as Element).setPointerCapture(e.pointerId);
          drag.current = { id: e.pointerId, x: e.clientX, y: e.clientY, center, moved: false };
        }}
        onPointerMove={(e) => {
          const start = drag.current;
          if (!start || e.pointerId !== start.id) return;
          const dx = e.clientX - start.x,
            dy = e.clientY - start.y;
          if (!start.moved && Math.hypot(dx, dy) < 4) return;
          if (!start.moved) {
            start.moved = true;
            e.currentTarget.setPointerCapture(e.pointerId);
            spin(true);
            show(undefined);
          }
          const speed = 180 / size;
          cancelAnimationFrame(frame.current);
          frame.current = requestAnimationFrame(() =>
            rotate([start.center[0] - dx * speed, start.center[1] + dy * speed]),
          );
        }}
        onPointerUp={end}
        onPointerCancel={end}
        onLostPointerCapture={(e) => {
          if (e.target === e.currentTarget) end(e);
        }}
        onPointerLeave={() => show(undefined)}
      >
        <Satellite center={center} />
        <svg viewBox="0 0 520 520" aria-hidden="true">
          <circle
            cx="260"
            cy="260"
            r="246"
            fill="none"
            stroke="#9bc7ee"
            strokeDasharray="1 7"
            strokeWidth="4"
          />
          <g className="continents">
          <circle cx="260" cy="260" r="226" fill="#112844" stroke="#86b7da" />
          <path d={path.land} fill="#668d97" />
          <path d={path.grid} fill="none" stroke="#e6f5df" strokeOpacity=".18" strokeWidth=".65" />
          </g>
          {markers.map(({ key, x, y, actual: [a, b] }) =>
            x === a && y === b ? null : (
              <g key={key} stroke="#ebf2dc">
                <line x1={a} y1={b} x2={x} y2={y} />
                <circle cx={a} cy={b} r="2" fill="white" />
              </g>
            ),
          )}
          {tip && <circle cx={tip[0]} cy={tip[1]} r="13" stroke="#ffda86" strokeWidth="1.5" fill="none" />}
          {curve && (
            <>
              <path
                className="flight-line"
                d={curve}
                stroke="#ffda86"
                strokeWidth="1.8"
                strokeDasharray="4 4"
                fill="none"
              />
              <path
                key={target?.join()}
                className="fly"
                style={{ offsetPath: `path("${curve}")` }}
                fill="#fff"
                d="M14 0Q12 -2 7 -2H3L-4 -12H-7L-4 -2H-10L-13 -5H-15L-14 0L-15 5H-13L-10 2H-4L-7 12H-4L3 2H7Q12 2 14 0"
              />
            </>
          )}
        </svg>
        {markers.map(({ group, key, x, y }) => {
          const first = group[0]!;
          const displayed = group.find((r) => r.id === active?.id) ?? first;
          const next = group[(group.findIndex((r) => r.id === active?.id) + 1) % group.length]!;
          function reveal() {
            show(key);
            if (key !== target?.join()) select(first.id);
          }
          return (
            <button
              key={key}
              type="button"
              className="map-pin"
              data-estimate={displayed.hq ? "HQ" : undefined}
              aria-label={locationLabel(next) + " · " + group.length + " · Show " + next.company}
              aria-pressed={key === target?.join()}
              style={{ left: x / 5.2 + "%", top: y / 5.2 + "%" }}
              onPointerEnter={(e) => {
                if (e.pointerType === "mouse" && !drag.current && !e.buttons) reveal();
              }}
              onPointerLeave={() => show(undefined)}
              onFocus={(e) => {
                if (e.currentTarget.matches(":focus-visible") && !drag.current) reveal();
              }}
              onBlur={() => show(undefined)}
              onClick={() => {
                show(key);
                select(next.id);
              }}
            >
              <CompanyLogo company={displayed.company ?? ""} size={27} />
              {group.length > 1 && <small>{group.length}</small>}
            </button>
          );
        })}
        {selected && (
          <div
            aria-hidden="true"
            className="city-preview"
            data-below={selected.y < 310}
            style={{
              left: `clamp(min(110px,37%),${selected.x / 5.2}%,max(100% - 110px,63%))`,
              top: (selected.y < 310 ? Math.max(selected.y, 271) : selected.y) / 5.2 + "%",
            }}
          >
            <strong>{selected.group[0]!.hq ?? selected.group[0]!.location}</strong>
            {selected.group.slice(0, 3).map((r) => (
              <div key={r.id}>
                <b>{r.company}</b>{r.hq && " · HQ estimate"} · {r.title}
              </div>
            ))}
            {selected.group.length > 3 && <div>+{selected.group.length - 3} more below</div>}
          </div>
        )}
      </div>
      <div className="map-turn">
        <button aria-label="Rotate west" onClick={() => rotate([center[0] - 45, center[1]])}>
          ←
        </button>
        <button onClick={() => rotate(target ?? home)}>Recenter</button>
        <button aria-label="Rotate east" onClick={() => rotate([center[0] + 45, center[1]])}>
          →
        </button>
      </div>
    </div>
  );
}

// Clip a flight that starts on the hidden hemisphere at the globe's horizon.
function visibleOrigin(from: Point, to: Point, project: (point: Point) => Point | null) {
  const visible = project(from);
  if (visible) return visible;
  const route = geoInterpolate(from, to);
  let a = 0,
    b = 1;
  for (let i = 0; i < 12; i++) {
    const mid = (a + b) / 2;
    if (project(route(mid))) b = mid;
    else a = mid;
  }
  return project(route(b));
}
function flightPath([x, y]: Point, [u, v]: Point) {
  const length = Math.hypot(u - x, v - y);
  if (length < 0.01) return "";
  const bend = Math.min(90, Math.max(45, length * 0.42)) * (u >= x ? 1 : -1);
  return `M ${x} ${y} Q ${(x + u) / 2 + ((v - y) * bend) / length} ${(y + v) / 2 - ((u - x) * bend) / length} ${u} ${v}`;
}
export default function MapHome() {
  const query = useQuery({ queryKey: ["applications", "map"], queryFn: ({ signal }) => submitted(signal) });
  const mail = useQuery({ queryKey: ["mail", "destinations"],
    queryFn: () => api<Destination[]>("/api/mail/destinations"), refetchInterval: 60000 });
  const [id, select] = useState<number>();
  if (query.error) return <ErrorState error={query.error} />;
  if (!query.data) return <Loading rows={5} />;
  const rows = [...query.data, ...(Array.isArray(mail.data) ? mail.data : []).map(destination)];
  const active = rows.find((r) => r.id === id) ?? rows.find((r) => r.point) ?? rows[0];
  const nearby = active?.point
    ? rows.filter((r) => r.point?.join() === active.point?.join() && r !== active)
    : [];
  const mapped = rows.filter((r) => r.point).length;
  return (
    <div className="map-home">
      <div className="map-title">
        <h1>Application map</h1>
        <Link className="btn-primary" to="/explore">
          Explore internships →
        </Link>
      </div>
      <FlightReport />
      <LiveTimeline />
      <div className="itinerary">
        <section className="map-stage" aria-label="Application destinations">
          <p className="map-help">Drag to spin · Select a city to see roles</p>
          <Globe rows={rows} active={active} select={select} />
          <div className="arrival" aria-live="polite">
            <strong>{active?.company ?? "Your first destination"}</strong>
            <span>
              {active
                ? [locationLabel(active), active.title].join(" · ")
                : "Submitted applications will appear here."}
            </span>
            {active && <Link to={recordLink(active)}>{active.external ? (active.receipt ? "View confirmation email →" : "Email settings →") : "View application →"}</Link>}
          </div>
          {nearby.length > 0 && (
            <div className="city-links" aria-label="Other applications here" role="group">
              {nearby.map((r) => (
                <Link key={r.id} to={recordLink(r)}>
                  {r.company} · {r.title} ↗
                </Link>
              ))}
            </div>
          )}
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
          {mail.error && <p role="status">Could not load email confirmations.</p>}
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
                  <CompanyLogo company={row.company ?? ""} size={34} />
                  <strong>{row.company || "Employer unavailable"}</strong>
                  <span>{row.title}</span>
                  <small>
                    {locationLabel(row)}
                    {row.external ? " · Email confirmation" : row.dry_run || row.status !== "submitted" ? " · Marked submitted" : ""}
                  </small>
                </button>
                <Link aria-label={(row.external ? "View email confirmation for " : "View application at ") + row.company} to={recordLink(row)}>
                  ↗
                </Link>
              </div>
            ))}
          </div>
          {active?.external && <ReceiptLocation key={active.id} row={active} onSaved={() => void mail.refetch()} />}
          <Link className="block" to="/applications">All applications and drafts →</Link>
        </section>
      </div>
      <p className="map-credit">
        Approximate job locations · <a href="/assets/campuses/credits.html">NASA Earth imagery</a> · Natural Earth /{" "}
        <a href="https://www.geonames.org/" rel="noreferrer">
          GeoNames
        </a>{" "}
        (CC BY 4.0)
      </p>
    </div>
  );
}
