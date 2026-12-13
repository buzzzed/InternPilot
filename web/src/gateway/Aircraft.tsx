import { useEffect, useRef } from "react";
import { Mark } from "../components/Logo";

const clamp = (n: number) => Math.max(0, Math.min(1, n));
const ease = (n: number) => n * n * (3 - 2 * n);

// Keep the route in document coordinates. The outer lane is reserved for flight on all widths.
// Read geometry on layout changes only, and stop requesting frames when the plane settles.
export function Aircraft() {
  const ref = useRef<HTMLDivElement>(null);
  useEffect(() => {
    const layer = ref.current!;
    const page = layer.parentElement!;
    const sky = page.querySelector<HTMLElement>(".sky")!;
    const land = page.querySelector<HTMLElement>(".land")!;
    const plane = layer.querySelector<HTMLElement>(".airframe")!;
    const tail = layer.querySelector<SVGPathElement>(".wake")!;
    const trail = layer.querySelector<SVGLinearGradientElement>("linearGradient")!;
    if (!window.matchMedia) return;
    const motion = matchMedia("(prefers-reduced-motion: reduce)");
    let w = 0,
      h = 0,
      start = 0,
      end = 0,
      limit = 0,
      lane = 0,
      px = 0,
      py = 0;
    let reverse = false,
      heading = 0;
    let frame = 0,
      last = 0,
      offset = scrollY,
      driftX = 0,
      driftY = 0;
    function point(y: number) {
      const launch = ease(clamp(y / (h * 0.76)));
      const arrive = ease(clamp(1 - (limit - y) / (h * 0.65)));
      const t = clamp(y / limit);
      const curve = Math.sin(t * Math.PI * 6);
      const left = w * 0.848;
      const outer = w - lane * 0.5 - Math.max(0, lane * 0.5 - 21) * curve;
      const right = w * (w < 760 ? 0.945 : 0.815);
      const x = left + (outer - left) * launch + (right - outer) * arrive;
      const height = start + (h * 0.5 - start) * launch + (end - limit - h * 0.5) * arrive;
      return { x: x + driftX, y: y + height + driftY };
    }
    function paint(time: number) {
      frame = 0;
      const dt = Math.min(48, time - last || 16);
      last = time;
      const dest = Math.min(limit, Math.max(0, scrollY));
      const blend = 1 - Math.exp(-dt / 72);
      const speed = dest - offset;
      if (Math.abs(speed) > 1) reverse = speed < 0;
      const target = reverse ? 180 : 0;
      heading += (target - heading) * (1 - Math.exp(-dt / 96));
      tail.style.opacity = String(clamp(Math.abs(speed) / 12));
      offset += speed * blend;
      driftX += (px - driftX) * blend;
      driftY += (py - driftY) * blend;
      // Clamp lag on a scrollbar jump so the aircraft never cuts across a control.
      if (Math.abs(offset - dest) > h * 0.15) offset = dest;
      const p = point(offset);
      const q = point(offset + 4);
      const tangent = (Math.atan2(q.y - p.y, q.x - p.x) * 180) / Math.PI;
      const turn = Math.sin((offset / limit) * Math.PI * 6);
      const angle = 15 + (tangent + 45 - 15 - heading) * ease(clamp(offset / (h * 0.48)));
      const bank = Math.cos(turn * 0.55);
      const scale = (w < 760 ? 1 : 0.97) - ease(clamp(offset / (h * 0.47))) * 0.42;
      plane.style.transform = `translate3d(${p.x}px,${p.y}px,0) translate(-50%,-50%) rotate(${angle}deg) scale(${scale},${scale * bank})`;
      const length = (reverse ? -1 : 1) * Math.min(reverse ? limit - offset : offset, 120 + Math.abs(speed) * 0.55);
      const from = point(offset - length);
      const mid = point(offset - length / 2);
      tail.setAttribute(
        "d",
        `M${from.x} ${from.y} Q${mid.x * 2 - (from.x + p.x) / 2} ${mid.y * 2 - (from.y + p.y) / 2} ${p.x} ${p.y}`,
      );
      trail.setAttribute("x1", String(from.x));
      trail.setAttribute("x2", String(p.x));
      trail.setAttribute("y1", String(from.y));
      trail.setAttribute("y2", String(p.y));
      if (
        Math.abs(target - heading) + Math.abs(dest - offset) + Math.abs(px - driftX) + Math.abs(py - driftY) >
        0.15
      )
        wake();
    }
    function wake() {
      if (!frame && !motion.matches) frame = requestAnimationFrame(paint);
    }
    function measure() {
      w = page.clientWidth;
      h = window.innerHeight;
      lane = (w - page.querySelector<HTMLElement>(".demo-scene")!.offsetWidth) / 2;
      start = sky.offsetHeight * (w <= 720 ? 0.695 : 0.64);
      end = land.offsetTop + land.offsetHeight * 0.48;
      limit = Math.max(1, document.documentElement.scrollHeight - h);
      if (motion.matches) {
        cancelAnimationFrame(frame);
        frame = 0;
        plane.style.transform = "";
        tail.setAttribute("d", "");
      } else wake();
    }
    function move(e: PointerEvent) {
      if (e.pointerType !== "mouse" || w < 900 || motion.matches) return;
      px = (e.clientX / w - 0.5) * Math.min(16, lane * 0.16);
      py = (e.clientY / h - 0.5) * 16;
      wake();
    }
    const observer = typeof ResizeObserver === "undefined" ? null : new ResizeObserver(measure);
    observer?.observe(page);
    observer?.observe(sky);
    measure();
    window.addEventListener("scroll", wake, { passive: true });
    window.addEventListener("pointermove", move, { passive: true });
    window.addEventListener("resize", measure);
    motion.addEventListener("change", measure);
    return () => {
      observer?.disconnect();
      cancelAnimationFrame(frame);
      window.removeEventListener("scroll", wake);
      window.removeEventListener("resize", measure);
      window.removeEventListener("pointermove", move);
      motion.removeEventListener("change", measure);
    };
  }, []);
  return (
    <div ref={ref} className="flight-layer" aria-hidden>
      <svg width="100%" height="100%" className="wake-layer">
        <defs>
          <linearGradient id="contrail" gradientUnits="userSpaceOnUse">
            <stop stopColor="#ffcf9c" stopOpacity="0" />
            <stop offset="1" stopColor="#fff5de" stopOpacity=".85" />
          </linearGradient>
        </defs>
        <path className="wake" stroke="url(#contrail)" strokeWidth="1.6" fill="none" />
      </svg>
      <div className="airframe">
        <div className="matrix">
          <Mark size={60} mono />
        </div>
        <Mark size={60} className="resolved" />
      </div>
    </div>
  );
}
