import { useEffect, useRef } from "react";

// Coordinates are relative to a globe of radius 500. Far-side markers disappear
// behind its limb. The labels keep their orientation as the tracks cross.
const routes = [
  { tilt: -25, radius: 695, height: 244, period: 28, stops: [
    ["spotify", "#1ed760"], ["netflix", "#d70618"], ["github", "#181818"],
  ] },
  { tilt: 51, radius: 635, height: 226, period: 35, stops: [
    ["airbnb", "#ff385c"], ["meta", "#0866ff"], ["dropbox", "#064bf0"],
  ] },
  { tilt: 13, radius: 744, height: 357, period: 12, stops: [] },
] as const;

export function FlightDemo({ paused }: { paused: boolean }) {
  const svg = useRef<SVGSVGElement>(null);
  const elapsed = useRef(0);
  useEffect(() => {
    if (!window.IntersectionObserver || !window.matchMedia) return;
    const scene = svg.current!;
    const motion = matchMedia("(prefers-reduced-motion: reduce)");
    const markers = Array.from(scene.querySelectorAll<SVGGElement>("[data-marker]"));
    const wake = scene.querySelector<SVGPathElement>(".wake")!;
    let frame = 0;
    let previous = 0;
    let visible = false;
    function draw(now: number) {
      if (previous) elapsed.current += Math.min(now - previous, 80) / 1000;
      previous = now;
      let index = 0;
      for (const { tilt, radius, height, period, stops } of routes) {
        const count = stops.length || 1;
        for (let i = 0; i < count; i++) {
          const marker = markers[index++]!;
          const angle = (i / count - elapsed.current / period) * Math.PI * 2 + (stops.length ? tilt * Math.PI / 180 : 2.5);
          const x = radius * Math.cos(angle);
          const y = height * Math.sin(angle);
          const depth = Math.sin(angle);
          const alpha = y < 0 ? Math.max(0, Math.min(1, (Math.hypot(x, y) - 455) / 90)) : 1;
          const heading = Math.atan2(-height * Math.cos(angle), radius * depth) * 180 / Math.PI;
          marker.setAttribute("opacity", String(alpha));
          marker.setAttribute("transform",
            `rotate(${tilt}) translate(${x} ${y}) scale(${0.88 + depth * 0.16}) rotate(${stops.length ? -tilt : heading})`);
          if (!stops.length) {
            const tail = angle + 0.52;
            wake.setAttribute("mask", y < 0 ? "url(#far-side)" : "none");
            wake.setAttribute("d", `M${x} ${y} A${radius} ${height} 0 0 1 ${radius * Math.cos(tail)} ${height * Math.sin(tail)}`);
          }
        }
      }
      if (visible && !paused && !motion.matches) frame = requestAnimationFrame(draw);
    }
    function sync() {
      cancelAnimationFrame(frame);
      previous = 0;
      draw(0);
    }
    const observer = new IntersectionObserver(([entry]) => {
      visible = !!entry?.isIntersecting;
      sync();
    });
    observer.observe(scene.closest(".voyage")!.querySelector(".destinations")!);
    motion.addEventListener("change", sync);
    return () => {
      cancelAnimationFrame(frame);
      observer.disconnect();
      motion.removeEventListener("change", sync);
    };
  }, [paused]);

  return (
    <svg ref={svg} className="demo-orbits" viewBox="-500 -500 1000 1000" aria-hidden="true">
      <defs>
        <mask id="far-side" maskUnits="userSpaceOnUse" x="-800" y="-800" width="1600" height="1600">
          <rect x="-800" y="-800" width="1600" height="1600" fill="white" />
          <circle r="500" fill="black" />
        </mask>
      </defs>
      {routes.map(({ tilt, radius, height, stops }) => (
        <g key={tilt} transform={`rotate(${tilt})`} fill="none" stroke="#dcf3ff" strokeWidth="4"
           strokeLinecap="round" strokeDasharray="1 16">
          <path d={`M-${radius} 0 A${radius} ${height} 0 0 1 ${radius} 0`} mask="url(#far-side)" opacity=".45" />
          <path d={`M-${radius} 0 A${radius} ${height} 0 0 0 ${radius} 0`} opacity=".83" />
          {!stops.length && <path className="wake" mask="url(#far-side)" strokeDasharray="none" strokeWidth="6" />}
        </g>
      ))}
      {routes.flatMap(({ stops }) => stops.map(([name, fill]) => (
        <g data-marker="" key={name}>
          <path d="M0 7 Q-56 -44 -56 -81 A56 56 0 1 1 56 -81 Q56 -44 0 7Z"
            fill={fill} stroke="white" strokeWidth="5" />
          <image href={`/assets/companies/${name}.svg`} x="-34" y="-115" width="68" height="68" />
        </g>
      )))}
      <g data-marker="" className="demo-plane">
        <path fill="white" d="M57 0Q54-8 37-8H14L-15-56H-26L-13-8H-40L-51-25H-58L-54 0L-58 25H-51L-40 8H-13L-26 56H-15L14 8H37Q54 8 57 0Z" />
      </g>
    </svg>
  );
}
