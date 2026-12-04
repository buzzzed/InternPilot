/// <reference types="vitest/config" />
import react from "@vitejs/plugin-react";
import tailwindcss from "@tailwindcss/vite";
import { defineConfig } from "vite";

// The production build is served by FastAPI from internpilot/dashboard/static/dist.
// `npm run dev` proxies the API to a running dashboard on 127.0.0.1:8765.
export default defineConfig({
  plugins: [react(), tailwindcss()],
  build: {
    outDir: "../internpilot/dashboard/static/dist",
    emptyOutDir: true,
    sourcemap: false,
    chunkSizeWarningLimit: 600,
  },
  server: {
    port: 5173,
    proxy: {
      "/api": { target: "http://127.0.0.1:8765", changeOrigin: false },
      "/receipts": { target: "http://127.0.0.1:8765", changeOrigin: false },
    },
  },
  test: {
    environment: "jsdom",
    globals: true,
    setupFiles: ["./src/test/setup.ts"],
    css: false,
  },
});
