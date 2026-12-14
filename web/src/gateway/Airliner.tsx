import { useEffect, useRef } from "react";

type Dot = { x: number; y: number; z: number; gold: boolean };
type Part = "hull" | "wing" | "engine" | "tail" | "gear";

// Sample the same aircraft in each view so the parts line up again at the end.
// X points toward the nose, Y along the wings and Z up.
function aircraft() {
  const parts: Record<Part, Dot[]> = { hull: [], wing: [], engine: [], tail: [], gear: [] };
  let seed = 91;
  function random() {
    seed = (seed * 16807) % 2147483647;
    return seed / 2147483647;
  }
  function point(part: Part, x: number, y: number, z: number, gold = false) {
    parts[part].push({ x, y, z, gold });
  }
  for (let i = 0; i < 5600; i++) {
    const x = random() * 2 - 1;
    const t = random() * Math.PI * 2;
    const r = .095 * Math.sqrt(Math.max(0, 1 - x ** (x > 0 ? 8 : 4)));
    const z = r * Math.sin(t) + .06 * Math.max(0, -x);
    const windshield = x > .81 && x < .94 && z > .012 && z < .052;
    point("hull", x, r * Math.cos(t), z, windshield);
  }
  // Windshield panes, trim and cabin windows remain visible in the nose study.
  for (let i = 0; i < 1600; i++) {
    const a = random()*Math.PI*2;
    const x = .52 + random()*.48;
    const r = .095*Math.sqrt(1-x**8);
    point("hull", x, r*Math.cos(a), r*Math.sin(a));
  }
  for (const sign of [-1, 1]) {
    for (let i = 0; i < 360; i++) {
      const u = random(), v = random();
      const x = .8 + u*.126 - v*.03;
      if (Math.abs(u-.44) > .035)
        point("hull", x, sign*Math.sqrt(.095**2*(1-x**8)-(.021+.025*v)**2), .021+.025*v, true);
    }
    for (let i = 0; i < 480; i++) {
      const a = Math.PI*2*random();
      point("hull", .555 + (i%6)*.04+.008*Math.cos(a), sign*.095, .009+.013*Math.sin(a), true);
    }
    for (let i = 0; i < 2200; i++) {
      const d = random(), chord = random();
      point("wing", .23 - .55*d - (.42 - .32*d)*chord, sign*(.065 + .86*d),
        .095*d - .04 + Math.max(0, d-.94)*1.6, d > .94 || chord < .045 || Math.abs(chord-.77) < .012);
      if (i < 750) point("tail", -.61 - .25*d - (.19 - .12*d)*chord, sign*(.04 + .31*d), .04, d > .85);
      if (i < 800) {
        const a = d*Math.PI*2;
        point("engine", .215 - chord*.22, sign*.39 + .068*Math.sin(a), -.1 + .068*Math.cos(a), chord < .14);
      }
    }
    for (let i = 0; i < 48; i++) point("hull", .775 - i*.028, sign*.096, .025, true);
    for (let i = 0; i < 1900; i++) {
      const d = random();
      const angle = (i % 18 + .63*d + .21*random()) * Math.PI / 9;
      const r = .064*d;
      point("engine", .212, sign*.39 + r*Math.sin(angle), -.1 + r*Math.cos(angle), d < .19);
    }
  }
  for (let i = 0; i < 1150; i++) {
    const d = random(), chord = random();
    point("tail", -.55 - .36*d - chord*(.29 - .21*d), 0, .07 + .29*d, chord < .14 || d > .9);
  }
  for (const x of [-.18, -.1, .71]) {
    for (let i = 0; i < 160; i++) {
      const a = i * Math.PI / 80;
      point("gear", x, 0, -.08 - random()*.135);
      point("gear", x + .036*Math.cos(a), 0, -.215 + .036*Math.sin(a), true);
    }
  }
  return parts;
}

const views = [
  { part: "Airframe", pitch: -.48, roll: .75, yaw: 0 },
  { part: "Turbine", pitch: 0, roll: 1.57, yaw: 1.48 },
  { part: "Wing", pitch: .97, roll: .74, yaw: 0 },
  { part: "Cockpit", pitch: -.14, roll: 1.48, yaw: .32 },
  { part: "Tail", pitch: -.12, roll: 1.08, yaw: -.7 },
  { part: "Landing", pitch: -.09, roll: 1.47, yaw: .05 },
];

function formations() {
  const { hull, wing, engine, tail, gear } = aircraft();
  const whole = [...hull, ...wing, ...engine, ...tail];
  const groups = [
    whole, engine.filter(p => p.y > 0),
    [...wing, ...engine].filter(p => p.y > 0),
    hull.filter(p => p.x > .52), [...tail, ...hull.filter(p => p.x < -.43)], [...whole, ...gear],
  ];
  return views.map(({ pitch, roll, yaw }, i) => {
    const projected = groups[i]!.map(({x, y, z, gold}) => {
      const side = y*Math.cos(roll) - z*Math.sin(roll);
      const depth = y*Math.sin(roll) + z*Math.cos(roll);
      const horizontal = x*Math.cos(yaw) - depth*Math.sin(yaw);
      return {
        x: horizontal*Math.cos(pitch) - side*Math.sin(pitch),
        y: horizontal*Math.sin(pitch) + side*Math.cos(pitch),
        z: x*Math.sin(yaw) + depth*Math.cos(yaw), gold,
      };
    });
    const xs = projected.map(p => p.x), ys = projected.map(p => p.y);
    const left = Math.min(...xs), top = Math.min(...ys);
    const w = Math.max(...xs)-left, h = Math.max(...ys)-top;
    const scale = Math.min(980/w, 690/h);
    return projected.map(p => ({
      ...p, x: 550 + (p.x-left-w/2)*scale, y: 410 + (p.y-top-h/2)*scale,
    }));
  });
}

export function Airliner({ stage }: { stage: number }) {
  const ref = useRef<HTMLCanvasElement>(null);
  const model = useRef<ReturnType<typeof formations> | null>(null);
  const last = useRef<number | null>(null);
  useEffect(() => {
    if (!window.IntersectionObserver) return;
    const el = ref.current!;
    const ctx = el.getContext("2d");
    if (!ctx) return;
    const reduced = matchMedia("(prefers-reduced-motion: reduce)");
    let frame = 0, start = 0;
    const draw = (now: number) => {
      if (!start) start = now;
      const scenes = model.current ??= formations();
      const to = scenes[stage]!;
      const from = last.current === null ? undefined : scenes[last.current];
      const t = reduced.matches || last.current === stage ? 1 : Math.min(1, (now - start) / 950);
      const mix = t*t*(3-2*t);
      ctx.clearRect(0, 0, el.width, el.height);
      const count = Math.max(to.length, from?.length ?? 0);
      for (let i = 0; i < count; i++) {
        const p = to[i % to.length]!;
        const prev = from?.[i % from.length];
        const opacity = i >= to.length ? 1-mix : from && i >= from.length ? mix : 1;
        if (!opacity) continue;
        const px = p.x + ((prev?.x ?? (i*97)%1100) - p.x)*(1-mix);
        const py = p.y + ((prev?.y ?? (i*73)%820) - p.y)*(1-mix);
        const size = (p.gold ? 4 : 2.5) + (to.length < 3000 ? 1.5 : 0) + (i%5)*.2;
        ctx.fillStyle = p.gold ? "#ffd376" : "#eef5ff";
        ctx.globalAlpha = opacity * Math.max(.2, Math.min(1, .61 + p.z*.32 + (i%7)*.024));
        ctx.fillRect(px, py, size, size);
      }
      if (t < 1) frame = requestAnimationFrame(draw);
      else last.current = stage;
    };
    let visible = false;
    function play() {
      cancelAnimationFrame(frame);
      start = 0;
      if (visible) frame = requestAnimationFrame(draw);
    }
    const observer = new IntersectionObserver(([entry]) => {
      visible = !!entry?.isIntersecting;
      play();
    }, { threshold: .15 });
    observer.observe(el);
    reduced.addEventListener("change", play);
    return () => {
      cancelAnimationFrame(frame);
      observer.disconnect();
      reduced.removeEventListener("change", play);
    };
  }, [stage]);
  return <canvas className="airliner" ref={ref} width="1100" height="820" role="img"
    aria-label={"Particle illustration · " + views[stage]!.part} />;
}
