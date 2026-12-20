import { cpSync, createReadStream, realpathSync, statSync } from "node:fs";
import { isAbsolute, relative, resolve, sep } from "node:path";
import { configDefaults, defineConfig } from "vitest/config";
import type { Plugin } from "vite";

// The board's fonts and decoders come from our own server (path "/board-assets/"), never from a CDN.
const BOARD_ASSETS: Record<string, string> = {
  fonts: "node_modules/@excalidraw/excalidraw/dist/prod/fonts",
  draco: "node_modules/three/examples/jsm/libs/draco",
  basis: "node_modules/three/examples/jsm/libs/basis",
};
const inside = (root: string, file: string) => {
  const child = relative(root, file);
  return child && child !== ".." && !child.startsWith(".." + sep) && !isAbsolute(child);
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
        if (!inside(root, file)) return next();
        try {
          file = realpathSync(file);
          if (!inside(realpathSync(root), file) || !statSync(file).isFile()) return next();
        } catch { return next(); }
        res.setHeader("Content-Type", file.endsWith(".woff2") ? "font/woff2" : file.endsWith(".wasm") ? "application/wasm" : "text/javascript");
        const stream = createReadStream(file);
        stream.on("error", () => {
          if (res.headersSent) { res.destroy(); return; }
          res.statusCode = 404;
          res.end();
        });
        stream.pipe(res);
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
  // Archived pages and their tests (T-DIR-9a) are kept in the repository but never run or bundled.
  test: { environment: "jsdom", exclude: [...configDefaults.exclude, "src/archive/**", "tests/archive/**"] },
});
