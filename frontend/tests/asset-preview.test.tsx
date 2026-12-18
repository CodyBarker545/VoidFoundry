import { test, expect, vi, afterEach } from "vitest";
import { render, screen, fireEvent, cleanup, waitFor } from "@testing-library/react";
import { QueryClientProvider, QueryClient } from "@tanstack/react-query";
import { ChangeAssets, WebGLUnavailable, UnsupportedModel, type Viewer, type ViewerFactory } from "../src/changes/AssetPreview";
import { ChangesPage } from "../src/Execution";

afterEach(() => { cleanup(); vi.unstubAllGlobals(); });

const sha = "0123456789abcdef".repeat(4);
const list = { read_only: true, branch_available: true, max_bytes: 52428800, assets: [
  { path: "models/new.glb", size: 1536, sha256: sha, valid: true, too_large: false, reason: null },
  { path: "models/bad.glb", size: 40, sha256: "f".repeat(64), valid: false, too_large: false, reason: "missing glTF magic" },
  { path: "models/huge.glb", size: 60000000, sha256: null, valid: false, too_large: true, reason: "larger than the 50 MiB preview limit" },
] };
const base = "/api/projects/p/changes/c1/assets";

function stubList(body: unknown = list) {
  vi.stubGlobal("fetch", async () => ({ ok: true, status: 200, json: async () => body }));
}
const wrap = (ui: React.ReactNode) => render(<QueryClientProvider client={new QueryClient()}>{ui}</QueryClientProvider>);

function fakeViewer(overrides: Partial<Viewer> = {}) {
  const viewer = { load: vi.fn(async () => {}), reset: vi.fn(), dispose: vi.fn(), ...overrides };
  const factory = vi.fn<ViewerFactory>(async () => viewer);
  return { viewer, factory };
}

test("assets area lists path, size, short hash and validity; only valid files have Preview", async () => {
  stubList();
  const { factory } = fakeViewer();
  wrap(<ChangeAssets projectId="p" changeId="c1" createViewer={factory} />);
  expect(await screen.findByText("models/new.glb")).toBeTruthy();
  expect(screen.getByText(/1\.5 KiB/)).toBeTruthy();
  expect(screen.getByText(sha.slice(0, 12))).toBeTruthy();
  expect(screen.getByText(/invalid: missing glTF magic/)).toBeTruthy();
  expect(screen.getByText(/invalid: larger than the 50 MiB/)).toBeTruthy();
  expect(screen.getAllByRole("button", { name: /^Preview / }).map(b => b.getAttribute("aria-label"))).toEqual(["Preview models/new.glb"]);
  expect(factory).not.toHaveBeenCalled();
});

test("nothing renders when the change has no assets", async () => {
  stubList({ ...list, assets: [] });
  const { container } = wrap(<ChangeAssets projectId="p" changeId="c1" />);
  await waitFor(() => expect(container.innerHTML).toBe(""));
});

test("Preview opens the viewer with the asset route, Reset works, Close disposes", async () => {
  stubList();
  const { viewer, factory } = fakeViewer();
  wrap(<ChangeAssets projectId="p" changeId="c1" createViewer={factory} />);
  fireEvent.click(await screen.findByRole("button", { name: "Preview models/new.glb" }));
  await waitFor(() => expect(viewer.load).toHaveBeenCalledWith(`${base}/models/new.glb`));
  const reset = await screen.findByRole("button", { name: "Reset view" });
  await waitFor(() => expect((reset as HTMLButtonElement).disabled).toBe(false));
  fireEvent.click(reset);
  expect(viewer.reset).toHaveBeenCalledTimes(1);
  fireEvent.click(screen.getByRole("button", { name: "Close preview" }));
  expect(viewer.dispose).toHaveBeenCalledTimes(1);
  expect(screen.queryByLabelText(/Preview of/)).toBeNull();
});

test("WebGL unavailable shows a clear fallback", async () => {
  stubList();
  const factory = vi.fn<ViewerFactory>(async () => { throw new WebGLUnavailable(); });
  wrap(<ChangeAssets projectId="p" changeId="c1" createViewer={factory} />);
  fireEvent.click(await screen.findByRole("button", { name: "Preview models/new.glb" }));
  expect((await screen.findByRole("alert")).textContent).toMatch(/needs WebGL/);
});

test("compressed meshes and other load failures show their own message and still dispose", async () => {
  stubList();
  const compressed = fakeViewer({ load: vi.fn(async () => { throw new UnsupportedModel("Compressed meshes are not supported yet."); }) });
  wrap(<ChangeAssets projectId="p" changeId="c1" createViewer={compressed.factory} />);
  fireEvent.click(await screen.findByRole("button", { name: "Preview models/new.glb" }));
  expect((await screen.findByRole("alert")).textContent).toBe("Compressed meshes are not supported yet.");
  cleanup();
  const broken = fakeViewer({ load: vi.fn(async () => { throw new Error("boom"); }) });
  wrap(<ChangeAssets projectId="p" changeId="c1" createViewer={broken.factory} />);
  fireEvent.click(await screen.findByRole("button", { name: "Preview models/new.glb" }));
  expect((await screen.findByRole("alert")).textContent).toMatch(/could not be loaded/);
  cleanup();
  expect(broken.viewer.dispose).toHaveBeenCalled();
  expect(compressed.viewer.dispose).toHaveBeenCalled();
});

test("unmounting an open preview disposes the viewer", async () => {
  stubList();
  const { viewer, factory } = fakeViewer();
  const { unmount } = wrap(<ChangeAssets projectId="p" changeId="c1" createViewer={factory} />);
  fireEvent.click(await screen.findByRole("button", { name: "Preview models/new.glb" }));
  await waitFor(() => expect(viewer.load).toHaveBeenCalled());
  unmount();
  expect(viewer.dispose).toHaveBeenCalledTimes(1);
});

test("a viewer created after the preview closed is disposed at once", async () => {
  stubList();
  let release: (v: Viewer) => void = () => {};
  const viewer = fakeViewer().viewer;
  const factory = vi.fn<ViewerFactory>(() => new Promise<Viewer>(resolve => { release = resolve; }));
  wrap(<ChangeAssets projectId="p" changeId="c1" createViewer={factory} />);
  fireEvent.click(await screen.findByRole("button", { name: "Preview models/new.glb" }));
  fireEvent.click(await screen.findByRole("button", { name: "Close preview" }));
  release(viewer);
  await waitFor(() => expect(viewer.dispose).toHaveBeenCalledTimes(1));
  expect(viewer.load).not.toHaveBeenCalled();
});

test("the Changes card shows the Assets area for a change with a kept branch", async () => {
  const execution = { id: "e1", run_id: "r1", plan_version: 1, task_key: "mesh", attempt: 1, state: "completed", role: "gameplay_engineer",
    title: "Mesh", provider: "mock", model: null, error: null, error_text: null, usage: null, created_at: "", base_revision: "03d556a4",
    output: { status: "implemented", summary: "ok", branch: "vf/x" }, patch: null };
  vi.stubGlobal("fetch", async (url: string) => ({ ok: true, status: 200, json: async () => url.endsWith("/assets") ? list
    : { apply_note: "Applying patches is disabled.", changes: [{ id: "c1", sha256: sha, status: "proposed", base_revision: "03d556a4",
      files: [], unclaimed: [], claimed_unchanged: [], created_at: "", execution }] } }));
  wrap(<ChangesPage projectId="p" />);
  expect(await screen.findByText("models/new.glb")).toBeTruthy();
  expect(screen.getByText("Assets")).toBeTruthy();
});

test("the GP-ASSET-1 review note shows only for a path the change flags, never for other or invalid assets", async () => {
  stubList();
  wrap(<ChangeAssets projectId="p" changeId="c1" createViewer={fakeViewer().factory}
    findings={[{ rule: "GP-ASSET-1 binary 3D asset: review required", path: "models/new.glb" }, { rule: "GP-FS-6 binary content", path: "models/bad.glb" }]} />);
  await screen.findByText("models/new.glb");
  expect(screen.getAllByText(/3D asset: review before merging/)).toHaveLength(1);
  cleanup();
  wrap(<ChangeAssets projectId="p" changeId="c1" createViewer={fakeViewer().factory} />);
  await screen.findByText("models/new.glb");
  expect(screen.queryByText(/3D asset: review before merging/)).toBeNull();
});
