import { cpSync, createReadStream, existsSync } from "node:fs";
import { resolve, sep } from "node:path";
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
        if (!Object.hasOwn(BOARD_ASSETS, kind) || rest.some((p) => p === ".." || p === "")) return next();
        const root = resolve(BOARD_ASSETS[kind]);
        let file: string;
        try { file = resolve(root, ...rest.map(decodeURIComponent)); } catch { res.statusCode = 400; return res.end(); }
        if (!file.startsWith(root + sep) || !existsSync(file)) return next();
        res.setHeader("Content-Type", file.endsWith(".woff2") ? "font/woff2" : file.endsWith(".wasm") ? "application/wasm" : "text/javascript");
        createReadStream(file).pipe(res);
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
