import { defineConfig } from "vitest/config";
export default defineConfig({
  esbuild: { jsx: "automatic" },
  server: {
    host: "127.0.0.1",
    port: 5173,
    strictPort: true,
    cors: false,
    proxy: { "/api": { target: process.env.VF_ALTERNATE_CHECK === "1"
      ? "http://127.0.0.1:8001" : "http://127.0.0.1:8000", ws: true } },
  },
  test: { environment: "jsdom" },
});
