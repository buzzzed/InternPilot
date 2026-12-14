import { useEffect, useRef } from "react";

import { earthRenderer } from "../lib/earth";

export function World() {
  const ref = useRef<HTMLCanvasElement>(null);
  useEffect(() => {
    const canvas = ref.current!;
    const demo = canvas.closest(".voyage")!.querySelector<HTMLElement>(".destinations")!;
    let paint: ReturnType<typeof earthRenderer> | undefined;
    const view = { lon: -1.66, lat: 0.53 };
    let frame = 0;
    let drag: { id: number; x: number; y: number } | null = null;
    const image = new Image();
    image.onload = () => {
      paint = earthRenderer(canvas, image);
      paint(view);
      canvas.dataset.ready = "true";
    };
    image.src = "/assets/brand/world.jpg";
    function move(dx: number, dy: number) {
      view.lon -= dx;
      view.lat = Math.min(1.48, Math.max(-1.48, view.lat + dy));
      if (!frame) frame = requestAnimationFrame(() => { frame = 0; paint?.(view); });
    }
    function down(e: PointerEvent) {
      if (!e.isPrimary || e.button !== 0) return;
      drag = { id: e.pointerId, x: e.clientX, y: e.clientY };
      canvas.setPointerCapture(e.pointerId);
    }
    function turn(e: PointerEvent) {
      if (drag?.id !== e.pointerId) return;
      const scale = Math.PI / canvas.getBoundingClientRect().width;
      move((e.clientX - drag.x) * scale, (e.clientY - drag.y) * scale);
      drag.x = e.clientX;
      drag.y = e.clientY;
    }
    function end() { drag = null; }
    function key(e: KeyboardEvent) {
      if (!["ArrowLeft","ArrowRight","ArrowUp","ArrowDown","Home"].includes(e.key)) return;
      e.preventDefault();
      if (e.key === "Home") { view.lon = -1.66; view.lat = 0.53; }
      move(e.key === "ArrowLeft" ? -.35 : e.key === "ArrowRight" ? .35 : 0,
           e.key === "ArrowUp" ? -.22 : e.key === "ArrowDown" ? .22 : 0);
    }
    canvas.addEventListener("pointerdown", down);
    canvas.addEventListener("pointermove", turn);
    canvas.addEventListener("lostpointercapture", end);
    demo.addEventListener("keydown", key);
    return () => {
      image.onload = null;
      cancelAnimationFrame(frame);
      canvas.removeEventListener("pointerdown", down);
      canvas.removeEventListener("pointermove", turn);
      canvas.removeEventListener("lostpointercapture", end);
      demo.removeEventListener("keydown", key);
    };
  }, []);
  return <canvas ref={ref} className="world" width="540" height="540" />;
}
