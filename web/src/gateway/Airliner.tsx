import { useEffect, useRef } from "react";

// Surface samples in aircraft coordinates: nose along X, span on Y, height on Z.
function aircraft() {
  const points: number[][] = [];
  let seed = 91;
  function random() {
    seed = (seed * 16807) % 2147483647;
    return seed / 2147483647;
  }
  function point(x: number, y: number, z: number, gold = false) {
    points.push([x, y, z, gold ? 1 : 0, random() - .5, random() - .5]);
  }
  for (let i = 0; i < 3000; i++) {
    const x = random() * 2 - 1;
    const t = random() * Math.PI * 2;
    const r = .095 * Math.sqrt(Math.max(0, 1 - x ** (x > 0 ? 8 : 4)));
    point(x, r * Math.cos(t), r * Math.sin(t) + .06 * Math.max(0, -x), x > .83);
  }
  for (const sign of [-1, 1]) {
    for (let i = 0; i < 1600; i++) {
      const d = random(), chord = random();
      point(.23 - .55*d - (.42 - .32*d)*chord, sign*(.065 + .86*d), .095*d - .04, d > .91 || chord < .045);
      if (i < 355) point(-.61 - .25*d - (.19 - .12*d)*chord, sign*(.04 + .31*d), .04, d > .85);
      if (i < 480) {
        const a = d*Math.PI*2;
        point(.215 - chord*.22, sign*.39 + .068*Math.sin(a), -.1 + .068*Math.cos(a), chord < .14);
      }
    }
    for (let i = 0; i < 48; i++) point(.775 - i*.028, sign*.096, .025, true);
  }
  for (let i = 0; i < 410; i++) {
    const d = random();
    point(-.55 - .36*d - random()*(.29 - .21*d), 0, .07 + .29*d, true);
  }
  return points;
}

export function Airliner({ stage }: { stage: number }) {
  const ref = useRef<HTMLCanvasElement>(null);
  useEffect(() => {
    if (!window.IntersectionObserver) return;
    const el = ref.current!;
    const ctx = el.getContext("2d");
    if (!ctx) return;
    const points = aircraft();
    const reduced = matchMedia("(prefers-reduced-motion: reduce)");
    let frame = 0, start = 0, visible = false;
    const draw = (now: number) => {
      if (!start) start = now;
      const t = reduced.matches ? 1 : Math.min(1, (now - start) / 1500);
      const angle = -.5 + .23 * Math.sin(stage * 1.4) + .45 * (1-t)**2;
      const roll = .55 + .28 * Math.cos(stage * 1.15) + .9 * (1-t)**2;
      const ca = Math.cos(angle), sa = Math.sin(angle), cr = Math.cos(roll), sr = Math.sin(roll);
      ctx.clearRect(0, 0, el.width, el.height);
      for (const p of points) {
        const x = p[0]!, y = p[1]!*cr - p[2]!*sr, depth = p[1]!*sr + p[2]!*cr;
        const scatter = (1 - Math.min(1, t*1.4 / (1.1 + p[4]!*.6)))**3;
        const scale = 486 / (1.12 - depth*.17);
        const px = 550 + scale*(x*ca - y*sa + scatter*p[4]!*3);
        const py = 410 + scale*(x*sa + y*ca + scatter*p[5]!*2);
        const size = (p[3] ? 3.9 : 2.6) + p[4]!*1.9;
        ctx.fillStyle = p[3] ? "#ffd376" : "#eef5ff";
        ctx.globalAlpha = Math.max(.12, .63 + depth*.38 + p[5]!*.5 - scatter*.35);
        ctx.fillRect(px, py, size, size);
      }
      if (t < 1) frame = requestAnimationFrame(draw);
    }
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
  return <canvas className="airliner" ref={ref} width="1100" height="820" aria-hidden="true" />;
}
