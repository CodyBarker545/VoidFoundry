import { cpSync, existsSync } from "node:fs";
import { resolve } from "node:path";
import { defineConfig } from "vitest/config";
import type { Plugin } from "vite";

// The board's fonts and decoders come from our own server (path "/board-assets/"), never from a CDN.
const BOARD_ASSETS: Record<string, string> = {
  fonts: "node_modules/@excalidraw/excalidraw/dist/prod/fonts",
  draco: "node_modules/three/examples/jsm/libs/draco",
  basis: "node_modules/three/examples/jsm/libs/basis",
};
function boardAssets(): Plugin {
  return {
    name: "board-assets",
    configureServer(server) {
      server.middlewares.use("/board-assets", (req, res, next) => {
        const [, kind, ...rest] = (req.url ?? "").split("?")[0].split("/");
        const root = BOARD_ASSETS[kind];
        if (!root || rest.some((p) => p === ".." || p === "")) return next();
        const file = resolve(root, ...rest.map(decodeURIComponent));
        if (!file.startsWith(resolve(root)) || !existsSync(file)) return next();
        res.setHeader("Content-Type", file.endsWith(".woff2") ? "font/woff2" : file.endsWith(".wasm") ? "application/wasm" : "text/javascript");
        import("node:fs").then(({ createReadStream }) => createReadStream(file).pipe(res));
      });
    },
    closeBundle() {
      for (const [kind, from] of Object.entries(BOARD_ASSETS)) cpSync(resolve(from), resolve("dist/board-assets", kind), { recursive: true });
    },
  };
}

export default defineConfig({
  esbuild: { jsx: "automatic" },
  plugins: [boardAssets()],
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
