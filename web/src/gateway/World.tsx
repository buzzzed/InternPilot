import { useEffect, useRef } from "react";

type View = { lon: number; lat: number };

// Inverse orthographic projection. Cache the visible hemisphere, then sample
// the local equirectangular texture only when the visitor changes the view.
function renderer(canvas: HTMLCanvasElement, image: HTMLImageElement) {
  const source = document.createElement("canvas");
  const w = source.width = image.naturalWidth;
  const h = source.height = image.naturalHeight;
  const texture = source.getContext("2d")!;
  texture.drawImage(image, 0, 0);
  const pixels = new Uint32Array(texture.getImageData(0, 0, w, h).data.buffer);
  const ctx = canvas.getContext("2d")!;
  const size = canvas.width;
  const frame = ctx.createImageData(size, size);
  const colors = new Uint32Array(frame.data.buffer);
  const z = new Float32Array(size * size);
  for (let i = 0; i < z.length; i++) {
    const x = (i % size + 0.5) * 2 / size - 1;
    const y = (Math.floor(i / size) + 0.5) * 2 / size - 1;
    z[i] = Math.sqrt(Math.max(0, 1 - x*x - y*y));
  }
  return ({ lon, lat }: View) => {
    const sin = Math.sin(lat), cos = Math.cos(lat);
    const offset = (1.5 + (lon % (2 * Math.PI)) / (2 * Math.PI)) * w;
    for (let j = 0; j < size; j++) {
      const y = 1 - (j + 0.5) * 2 / size;
      for (let i = 0; i < size; i++) {
        const index = j * size + i;
        const depth = z[index]!;
        if (!depth) continue;
        const x = (i + 0.5) * 2 / size - 1;
        const u = Math.floor(offset + Math.atan2(x, depth*cos - y*sin) * w / (2*Math.PI)) % w;
        const v = Math.min(h-1, Math.floor((0.5 - Math.asin(y*cos + depth*sin) / Math.PI) * h));
        colors[index] = pixels[v*w + u]!;
      }
    }
    ctx.putImageData(frame, 0, 0);
  };
}

export function World() {
  const ref = useRef<HTMLCanvasElement>(null);
  useEffect(() => {
    const canvas = ref.current!;
    const demo = canvas.closest(".voyage")!.querySelector<HTMLElement>(".destinations")!;
    let paint: ReturnType<typeof renderer> | undefined;
    const view = { lon: -1.66, lat: 0.53 };
    let frame = 0;
    let drag: { id: number; x: number; y: number } | null = null;
    const image = new Image();
    image.onload = () => {
      paint = renderer(canvas, image);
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
