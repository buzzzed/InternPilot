type View = { lon: number; lat: number };

// Inverse orthographic projection. Cache the visible hemisphere, then sample
// the local equirectangular texture only when the visitor changes the view.
export function earthRenderer(canvas: HTMLCanvasElement, image: HTMLImageElement) {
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
