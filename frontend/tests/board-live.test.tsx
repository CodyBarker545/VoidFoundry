import { afterAll, afterEach, beforeAll, beforeEach, expect, test, vi } from "vitest";
import { act, cleanup, configure, fireEvent, render, screen, waitFor } from "@testing-library/react";

// Same fake canvas as board-persistence.test.tsx (jsdom cannot draw Excalidraw); one fake server for this file.
const h = vi.hoisted(() => ({
  ready: false, props: null as any, els: [] as any[], force: () => {}, views: [] as any[],
  app: { scrollX: 0, scrollY: 0, zoom: { value: 1 }, width: 1000, height: 600 },
}));
vi.mock("@excalidraw/excalidraw", async () => {
  const React = await import("react");
  const MainMenu: any = ({ children }: any) => <div>{children}</div>;
  MainMenu.DefaultItems = { ChangeCanvasBackground: () => null, Help: () => null };
  const api = () => ({
    getSceneElementsIncludingDeleted: () => h.els,
    getSceneElements: () => h.els.filter((e: any) => !e.isDeleted),
    getAppState: () => h.app,
    updateScene: ({ elements, appState }: any) => {
      if (appState) { Object.assign(h.app, appState); h.views.push(appState); }
      if (elements) { h.els = elements; h.force(); setTimeout(() => h.props.onChange(h.els, h.app), 0); }
    },
  });
  const Excalidraw = (props: any) => {
    const [, set] = React.useState(0);
    h.props = props; h.force = () => set((n) => n + 1);
    React.useState(() => { h.els = props.initialData.elements; });
    React.useEffect(() => { props.excalidrawAPI(api()); props.onChange(h.els, h.app); h.ready = true; }, []);
    return <div data-testid="canvas">
      {h.els.filter((e: any) => !e.isDeleted && e.link).map((e: any) => <div key={e.id}>{props.renderEmbeddable(e)}</div>)}
      {props.children}
    </div>;
  };
  return {
    Excalidraw, MainMenu, CaptureUpdateAction: { IMMEDIATELY: "i" },
    convertToExcalidrawElements: (list: any[]) => list.map((s) => ({ version: 1, isDeleted: false, link: null, ...s })),
    viewportCoordsToSceneCoords: () => ({ x: 0, y: 0 }),
  };
});
vi.mock("@git-diff-view/react", () => ({
  DiffModeEnum: { Split: 1, Unified: 4 },
  DiffView: (p: any) => <pre data-testid="diff">{p.data.hunks[0]}</pre>,
}));
vi.mock("@git-diff-view/react/styles/diff-view.css", () => ({}));
vi.mock("@google/model-viewer", () => ({ ModelViewerElement: {} }));

import Board from "../src/board/Board";
// Under a loaded whole-suite run the default 1 s wait is too tight.
configure({ asyncUtilTimeout: 5000 });
vi.setConfig({ testTimeout: 20_000 });

const GUARD = { "X-Void-Foundry": "local" };
const FILES = "/api/projects/p/sessions/s/files";
let seq = 0;
const item = (id: string, kind: string, extra: Record<string, unknown> = {}) => ({
  id, kind, title: id + " title", origin: "human", source: {}, content: { text: id + " text" },
  x: 10, y: 20, width: 300, height: 200, z: 0, hidden: false,
  created_at: "2026-12-19T10:00:" + String(++seq).padStart(2, "0"), updated_at: "", ...extra,
});
const auto = (id: string, kind: string, path: string, turn: number, extra: Record<string, unknown> = {}) => item(id, kind, {
  title: path.split("/").pop(), origin: "auto", source: { turn, prompt: "p", path, revision: "t" + turn },
  content: { path, revision: "t" + turn, previous: null, deleted: false }, ...extra,
});

let board: { scene: any[]; viewport: any; revision: number; items: any[] };
const files: Record<string, { status: number; body?: string | Uint8Array<ArrayBuffer> }> = {}; // keyed by the full request url
const calls: { url: string; headers: any; method: string }[] = [];
const boardGets = () => calls.filter((c) => c.url.endsWith("/board")).length;
const created: string[] = [];

beforeAll(() => {
  vi.stubGlobal("fetch", async (url: string, init: any = {}) => {
    calls.push({ url, headers: init.headers, method: init.method ?? "GET" });
    if (url.endsWith("/board")) return { ok: true, status: 200, json: async () => JSON.parse(JSON.stringify(board)) };
    if (url.startsWith(FILES)) {
      const f = files[url] ?? { status: 404 };
      return { ok: f.status < 300, status: f.status, text: async () => typeof f.body === "string" ? f.body : "",
        blob: async () => new Blob([f.body ?? ""]),
        arrayBuffer: async () => typeof f.body === "string" ? new TextEncoder().encode(f.body).buffer : f.body?.buffer };
    }
    throw new Error("Unexpected request " + url);
  });
  vi.stubGlobal("URL", Object.assign(URL, {
    createObjectURL: () => { const u = "blob:fake/" + created.length; created.push(u); return u; },
    revokeObjectURL: () => {},
  }));
});
beforeEach(() => {
  calls.length = 0; created.length = 0; h.views.length = 0;
  Object.assign(h.app, { scrollX: 0, scrollY: 0, zoom: { value: 1 } });
  for (const k of Object.keys(files)) delete files[k];
});
// Only the polling tests fake the interval; everything else (waitFor included) runs on real timers.
const fakePoll = () => vi.useFakeTimers({ toFake: ["setInterval", "clearInterval"] });
afterEach(() => { cleanup(); vi.useRealTimers(); });
afterAll(() => vi.unstubAllGlobals());

const mount = async (live = true) => {
  h.ready = false;
  const view = render(<Board projectId="p" sessionId="s" live={live} />);
  await screen.findByTestId("canvas");
  // The canvas can be in the DOM a moment before its effects (api, first onChange) have run.
  for (let i = 0; i < 200 && !h.ready; i++) await new Promise((r) => setTimeout(r, 25));
  return view;
};
// waitFor cannot be used while the interval is faked: wait on the real clock, up to 5 s, until the condition holds.
const until = async (done: () => boolean) => { for (let i = 0; i < 200 && !done(); i++) await new Promise((r) => setTimeout(r, 25)); };
// One poll interval. By default it waits until the read (and merge) it caused has finished; pass false when no read is expected.
const tickPoll = async (expectRead = true) => {
  const before = boardGets();
  await act(async () => { vi.advanceTimersByTime(4000); await Promise.resolve(); });
  if (!expectRead) { await new Promise((r) => setTimeout(r, 50)); return; }
  await until(() => boardGets() > before);
  await new Promise((r) => setTimeout(r, 50));
};

test("polling adds a new automatic item and updates a changed one without moving any card", async () => {
  fakePoll();
  board = { scene: [], viewport: null, revision: 1, items: [
    item("note", "note", { x: 50, y: 60 }), auto("a", "code", "src/a.ts", 1, { x: 500, y: 40 })] };
  files[`${FILES}?path=src%2Fa.ts&revision=t1`] = { status: 200, body: "old" };
  await mount();
  await screen.findByText("old");
  expect(boardGets()).toBe(1);
  // The server (not the user) now has a second card, and the first card's file changed in turn 2.
  board.items[1] = { ...board.items[1], title: "a-renamed.ts", x: 9999, y: 9999,
    source: { turn: 2, prompt: "p", path: "src/a.ts", revision: "t2" },
    content: { path: "src/a.ts", revision: "t2", previous: "t1", deleted: false } };
  board.items.push(auto("b", "code", "src/b.ts", 2, { x: 940, y: 0 }));
  files[`${FILES}?path=src%2Fa.ts&revision=t2`] = { status: 200, body: "newer" };
  files[`${FILES}?path=src%2Fb.ts&revision=t2`] = { status: 200, body: "bee" };
  await tickPoll();
  await screen.findByText("bee");
  await screen.findByText("newer");
  expect(boardGets()).toBe(2);
  const byId = Object.fromEntries(h.els.map((e: any) => [e.id, e]));
  expect(byId["item-b"]).toMatchObject({ x: 940, y: 0 });
  expect(byId["item-a"]).toMatchObject({ x: 500, y: 40 }); // kept where it was, whatever the server says
  expect(byId["item-note"]).toMatchObject({ x: 50, y: 60 });
  expect(screen.getByText("a-renamed.ts")).toBeTruthy(); // title follows
  expect(document.querySelector('[data-item-id="b"]')!.className).toContain("bd-fresh"); // new card highlighted
  expect(document.querySelector('[data-item-id="a"]')!.className).not.toContain("bd-fresh");
});

test("a card the user has moved keeps the user's position when a poll arrives", async () => {
  fakePoll();
  board = { scene: [], viewport: null, revision: 1, items: [item("n", "note", { x: 10, y: 20 })] };
  await mount();
  act(() => { h.els = h.els.map((e: any) => (e.id === "item-n" ? { ...e, x: 321, y: 123 } : e)); h.force(); h.props.onChange(h.els, h.app); });
  await tickPoll(); // the server still has the old position (the PATCH has not been sent yet)
  expect(boardGets()).toBe(2); // tickPoll awaits the read
  await act(async () => { await new Promise((r) => setTimeout(r, 20)); });
  expect(h.els.find((e: any) => e.id === "item-n")).toMatchObject({ x: 321, y: 123 });
});

test("polling stops when the session ends, after one final read; a session that is not live never polls", async () => {
  fakePoll();
  board = { scene: [], viewport: null, revision: 1, items: [] };
  const view = await mount(true);
  await tickPoll(); await tickPoll();
  expect(boardGets()).toBe(3);
  board.items.push(auto("late", "code", "x.ts", 3));
  files[`${FILES}?path=x.ts&revision=t3`] = { status: 200, body: "final turn" };
  view.rerender(<Board projectId="p" sessionId="s" live={false} />);
  await screen.findByText("final turn"); // the final read picked up the last turn's file
  expect(boardGets()).toBe(4);
  await tickPoll(false); await tickPoll(false);
  expect(boardGets()).toBe(4);
  cleanup();
  calls.length = 0;
  await mount(false);
  await tickPoll(false); await tickPoll(false);
  expect(boardGets()).toBe(1);
});

test("a hidden page does not poll", async () => {
  fakePoll();
  board = { scene: [], viewport: null, revision: 1, items: [] };
  await mount();
  const spy = vi.spyOn(document, "visibilityState", "get").mockReturnValue("hidden");
  await tickPoll(false);
  expect(boardGets()).toBe(1);
  spy.mockReturnValue("visible");
  await tickPoll();
  expect(boardGets()).toBe(2);
  spy.mockRestore();
});

function glb(document: object) {
  const json = JSON.stringify(document);
  const chunk = new TextEncoder().encode(json.padEnd(Math.ceil(json.length / 4) * 4));
  const data = new Uint8Array(20 + chunk.length);
  const header = new DataView(data.buffer);
  [0x46546c67, 2, data.length, chunk.length, 0x4e4f534a].forEach((word, i) => header.setUint32(i * 4, word, true));
  data.set(chunk, 20);
  return data;
}

test("images and models load from the files route with the guard header", async () => {
  board = { scene: [], viewport: null, revision: 1, items: [
    auto("img", "image", "art/pic.png", 1), auto("mod", "model", "art/ship.glb", 1, { x: 400 })] };
  files[`${FILES}?path=art%2Fpic.png&revision=t1`] = { status: 200, body: "png" };
  files[`${FILES}?path=art%2Fship.glb&revision=t1`] = { status: 200, body: glb({ asset: { version: "2.0" } }) };
  await mount();
  const img = (await screen.findByRole("img", { name: "pic.png" })) as HTMLImageElement;
  expect(img.src).toMatch(/^blob:fake\//);
  await waitFor(() => expect(document.querySelector("model-viewer")?.getAttribute("src")).toMatch(/^blob:fake\//));
  for (const path of ["art%2Fpic.png", "art%2Fship.glb"]) {
    const c = calls.find((x) => x.url === `${FILES}?path=${path}&revision=t1`)!;
    expect(c.headers).toEqual(GUARD);
  }
});

test("glTF and GLB dependencies are rejected before mounting the 3D viewer", async () => {
  board = { scene: [], viewport: null, revision: 1, items: [auto("g", "model", "m/scene.gltf", 1), auto("b", "model", "m/scene.glb", 1)] };
  files[`${FILES}?path=m%2Fscene.gltf&revision=t1`] = { status: 200, body: JSON.stringify({ asset: { version: "2.0" }, buffers: [{ uri: "mesh.bin" }] }) };
  files[`${FILES}?path=m%2Fscene.glb&revision=t1`] = { status: 200, body: glb({ asset: { version: "2.0" }, images: [{ uri: "https://example.invalid/dummy.png" }] }) };
  await mount();
  await waitFor(() => expect(screen.getAllByText("This model references other files")).toHaveLength(2));
  expect(document.querySelector("model-viewer")).toBeNull();
  expect(created).toHaveLength(0);
});

test("a model that fails to load says a glTF references other files", async () => {
  board = { scene: [], viewport: null, revision: 1, items: [auto("g", "model", "m/scene.gltf", 1)] };
  files[`${FILES}?path=m%2Fscene.gltf&revision=t1`] = { status: 200, body: '{"asset":{"version":"2.0"}}' };
  await mount();
  await waitFor(() => {
    act(() => { document.querySelector("model-viewer")?.dispatchEvent(new Event("error")); });
    expect(screen.getByText("This glTF references other files")).toBeTruthy();
  });
});

test("code shows File and Changes; Changes asks the diff route (added file: empty from)", async () => {
  board = { scene: [], viewport: null, revision: 1, items: [
    auto("c", "code", "src/c.ts", 2, { content: { path: "src/c.ts", revision: "t2", previous: "t1", deleted: false } }),
    auto("d", "code", "src/new.ts", 2, { x: 450 })] };
  files[`${FILES}?path=src%2Fc.ts&revision=t2`] = { status: 200, body: "const c = 2;" };
  files[`${FILES}?path=src%2Fnew.ts&revision=t2`] = { status: 200, body: "let n = 1;" };
  files[`${FILES}/diff?path=src%2Fc.ts&from=t1&to=t2`] = { status: 200, body: "--- a/src/c.ts\n+++ b/src/c.ts\n-const c = 1;\n+const c = 2;\n" };
  files[`${FILES}/diff?path=src%2Fnew.ts&from=&to=t2`] = { status: 200, body: "" };
  await mount();
  await screen.findByText("const c = 2;".split(" ")[0]);
  const tabs = screen.getAllByRole("tab", { name: "Changes" });
  fireEvent.click(tabs[0]);
  expect((await screen.findByTestId("diff")).textContent).toContain("+const c = 2;");
  const diffCall = calls.find((x) => x.url === `${FILES}/diff?path=src%2Fc.ts&from=t1&to=t2`)!;
  expect(diffCall.headers).toEqual(GUARD);
  fireEvent.click(tabs[1]);
  await screen.findByText("No changes");
  expect(calls.some((x) => x.url === `${FILES}/diff?path=src%2Fnew.ts&from=&to=t2`)).toBe(true);
  fireEvent.click(screen.getAllByRole("tab", { name: "File" })[0]);
  expect(screen.queryByTestId("diff")).toBeNull();
});

test("a code file over 1 MiB shows only the first 1 MiB with a note", async () => {
  board = { scene: [], viewport: null, revision: 1, items: [auto("big", "code", "big.json", 1)] };
  files[`${FILES}?path=big.json&revision=t1`] = { status: 200, body: "x".repeat(1024 * 1024 + 500) };
  await mount();
  await screen.findByText(/first 1 MiB/);
  expect(document.querySelector("pre.bd-code")!.textContent!.length).toBe(1024 * 1024);
});

test("documents: Markdown renders, .txt stays plain", async () => {
  board = { scene: [], viewport: null, revision: 1, items: [
    auto("m", "document", "docs/readme.md", 1), auto("t", "document", "docs/notes.txt", 1, { x: 450 })] };
  files[`${FILES}?path=docs%2Freadme.md&revision=t1`] = { status: 200, body: "# Big heading\n\nbody" };
  files[`${FILES}?path=docs%2Fnotes.txt&revision=t1`] = { status: 200, body: "# not a heading" };
  await mount();
  await screen.findByRole("heading", { name: "Big heading" });
  expect((await screen.findByText("# not a heading")).tagName).toBe("PRE");
});

test("a deleted file says so, and a missing file says File not available", async () => {
  board = { scene: [], viewport: null, revision: 1, items: [
    auto("del", "code", "old.ts", 4, { content: { path: "old.ts", revision: "t4", previous: "t3", deleted: true } }),
    auto("gone", "code", "gone.ts", 1, { x: 450 })] };
  await mount();
  await screen.findByText("Deleted in turn 4");
  await screen.findByText("File not available");
  expect(calls.some((x) => x.url.includes("path=old.ts"))).toBe(false); // nothing to fetch for a deleted file
});

test("automatic cards carry the turn label and the path as a hover title; notes do not", async () => {
  board = { scene: [], viewport: null, revision: 1, items: [auto("a", "code", "src/deep/a.ts", 3), item("n", "note")] };
  files[`${FILES}?path=src%2Fdeep%2Fa.ts&revision=t3`] = { status: 200, body: "x" };
  await mount();
  expect(await screen.findByText("Turn 3")).toBeTruthy();
  expect(screen.getAllByText(/^Turn /)).toHaveLength(1);
  expect(document.querySelector('[data-item-id="a"] .bd-titlebar')!.getAttribute("title")).toBe("src/deep/a.ts");
});

test("the filter hides cards locally and saves nothing", async () => {
  // A saved viewport: without one the first fit (200 ms in) moves the view, and a later scene change would then legitimately save it.
  board = { scene: [], viewport: { x: 0, y: 0, zoom: 1 }, revision: 1, items: [auto("a", "code", "a.ts", 1), item("n", "note", { x: 400 })] };
  files[`${FILES}?path=a.ts&revision=t1`] = { status: 200, body: "x" };
  await mount();
  const shown = () => [...document.querySelectorAll("[data-item-id]")].map((e) => e.getAttribute("data-item-id"));
  await waitFor(() => expect(shown().sort()).toEqual(["a", "n"]));
  fireEvent.click(screen.getByRole("button", { name: "Files" }));
  await waitFor(() => expect(shown()).toEqual(["a"]));
  fireEvent.click(screen.getByRole("button", { name: "Notes" }));
  await waitFor(() => expect(shown()).toEqual(["n"]));
  fireEvent.click(screen.getByRole("button", { name: "All" }));
  await waitFor(() => expect(shown().sort()).toEqual(["a", "n"]));
  // Longer than twice the 800 ms scene-save debounce (the longest in Board.tsx): a save would have gone out by now.
  await new Promise((r) => setTimeout(r, 1800));
  expect(calls.filter((c) => c.method !== "GET")).toEqual([]); // no PATCH or PUT
  expect(screen.queryByRole("button", { name: /Show hidden/ })).toBeNull(); // filtering is not hiding
}, 20_000);

const farItem = (x: number) => auto("far", "code", "far.ts", 2, { x, y: 0, width: 400, height: 300 });
const filesFor = (path: string) => { files[`${FILES}?path=${path}&revision=t2`] = { status: 200, body: "far" }; };

test("the first cards of a board that started empty get the first fit when they arrive by polling", async () => {
  fakePoll();
  board = { scene: [], viewport: null, revision: 1, items: [] };
  await mount();
  await new Promise((r) => setTimeout(r, 300));
  expect(h.views).toHaveLength(0); // nothing to fit yet
  board.items.push(auto("first", "code", "a.ts", 1, { x: 0, y: 0, width: 400, height: 300 }));
  files[`${FILES}?path=a.ts&revision=t1`] = { status: 200, body: "a" };
  await tickPoll();
  await until(() => h.views.length > 0);
  await new Promise((r) => setTimeout(r, 100)); // and a moment for any second, unwanted, update
  expect(h.views).toHaveLength(1);
  expect(h.views[0]).toMatchObject({ zoom: { value: 1 } }); // fitted (centred), not left at the scene origin
  expect(h.views[0].scrollX).toBeGreaterThan(0);
});

test("new cards entirely off screen are scrolled into view, never zoomed", async () => {
  fakePoll();
  board = { scene: [], viewport: { x: 0, y: 0, zoom: 1 }, revision: 1, items: [item("n", "note")] };
  await mount();
  board.items.push(farItem(2000)); filesFor("far.ts");
  await tickPoll();
  await until(() => h.views.length > 0);
  await new Promise((r) => setTimeout(r, 100)); // and a moment for any second, unwanted, update
  expect(h.views).toHaveLength(1);
  expect(h.views[0]).toEqual({ scrollX: 1000 - 24 - 2400, scrollY: 0 });
  expect(h.views[0].zoom).toBeUndefined();
});

test("cards already on screen, or a view the user has moved, are left alone (only highlighted)", async () => {
  fakePoll();
  board = { scene: [], viewport: { x: 0, y: 0, zoom: 1 }, revision: 1, items: [item("n", "note")] };
  await mount();
  board.items.push(auto("near", "code", "near.ts", 2, { x: 100, y: 50, width: 400, height: 300 }));
  files[`${FILES}?path=near.ts&revision=t2`] = { status: 200, body: "near" };
  await tickPoll();
  await screen.findByText("near");
  await new Promise((r) => setTimeout(r, 100)); // settle: no late view change
  expect(h.views).toHaveLength(0);
  // The user pans; a card far away arrives: the view stays.
  h.app.scrollX = -300;
  board.items.push(farItem(5000)); filesFor("far.ts");
  await tickPoll();
  await screen.findByText("far");
  await new Promise((r) => setTimeout(r, 100)); // settle: no late view change
  expect(h.views).toHaveLength(0);
  expect(document.querySelector('[data-item-id="far"]')!.className).toContain("bd-fresh");
});
