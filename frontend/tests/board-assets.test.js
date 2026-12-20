// @vitest-environment node
import { EventEmitter } from "node:events";
import { join } from "node:path";
import { expect, test, vi } from "vitest";

const fs = vi.hoisted(() => ({
  existsSync: vi.fn(() => true),
  realpathSync: vi.fn((path) => path),
  statSync: vi.fn(() => ({ isFile: () => true })),
  createReadStream: vi.fn(),
}));
vi.mock("node:fs", async (original) => ({ ...await original(), ...fs }));

import config from "../vite.config";

function request() {
  let handler;
  const install = config.plugins[0];
  install.configureServer({ middlewares: { use: (_path, fn) => { handler = fn; } } });
  const next = vi.fn();
  const res = { setHeader: vi.fn(), end: vi.fn(), destroy: vi.fn(), headersSent: false, statusCode: 200 };
  handler({ url: "/fonts/fixture.woff2" }, res, next);
  return { next, res };
}

test("board assets serve regular files confined to their resolved root", () => {
  const pipe = vi.fn();
  fs.createReadStream.mockReturnValue({ pipe, on: vi.fn() });
  expect(request().res.setHeader).toHaveBeenCalledWith("Content-Type", "font/woff2");
  expect(pipe).toHaveBeenCalledOnce();

  fs.realpathSync.mockImplementation((path) => path.endsWith("fixture.woff2") ? join(process.cwd(), "synthetic-outside.woff2") : path);
  const outside = request();

  fs.realpathSync.mockImplementation((path) => path);
  fs.statSync.mockReturnValue({ isFile: () => false });
  const directory = request();

  expect(outside.next).toHaveBeenCalledOnce();
  expect(directory.next).toHaveBeenCalledOnce();
  expect(pipe).toHaveBeenCalledOnce();
});

test("a board asset stream error ends the response", () => {
  fs.statSync.mockReturnValue({ isFile: () => true });
  const stream = Object.assign(new EventEmitter(), { pipe: vi.fn() });
  fs.createReadStream.mockReturnValue(stream);
  const { res } = request();
  expect(stream.listenerCount("error")).toBe(1);
  stream.emit("error", new Error("synthetic disappearance"));
  expect(res.end).toHaveBeenCalledOnce();
  expect(res.statusCode).toBe(404);
});
