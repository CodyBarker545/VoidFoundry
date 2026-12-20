import { afterAll, afterEach, beforeAll, beforeEach, expect, test, vi } from "vitest";
import { cleanup, configure, createEvent, fireEvent, render, screen, waitFor, within } from "@testing-library/react";

// Dropped files, upload- and compare-backed viewers, the agent badge and cards sent to the chat.
// Excalidraw cannot draw in jsdom: a thin fake at the module boundary keeps the scene elements and renders the cards
// (the same approach as board-persistence.test.tsx). Real dragging, the look and the real browser drop are not covered.
const h = vi.hoisted(() => ({
  ready: false, props: null as any, els: [] as any[], force: () => {},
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
    updateScene: ({ elements }: any) => { if (elements) { h.els = elements; h.force(); setTimeout(() => h.props.onChange(h.els, h.app), 0); } },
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
    Excalidraw, MainMenu, CaptureUpdateAction: { IMMEDIATELY: "i", NEVER: "n" },
    convertToExcalidrawElements: (list: any[]) => list.map((s) => ({ version: 1, isDeleted: false, link: null, ...s })),
    // The scene is the viewport shifted by (100, 50): lets the test see the conversion happen.
    viewportCoordsToSceneCoords: ({ clientX, clientY }: any) => ({ x: clientX - 100, y: clientY - 50 }),
  };
});
vi.mock("@git-diff-view/react", () => ({
  DiffModeEnum: { Split: 1, Unified: 4 },
  DiffView: (p: any) => <pre data-testid="diff" data-mode={p.diffViewMode}>{p.data.hunks[0]}</pre>,
}));
vi.mock("@git-diff-view/react/styles/diff-view.css", () => ({}));
vi.mock("@google/model-viewer", () => ({ ModelViewerElement: {} }));

// Under a loaded whole-suite run the default 1 s wait is too tight.
configure({ asyncUtilTimeout: 5000 });
vi.setConfig({ testTimeout: 20_000 });

import Board, { MAX_DROP } from "../src/board/Board";
import { ReferenceProvider, ITEM_DRAG_TYPE, useReferenceBridge, type ReferenceBridge } from "../src/shell/reference";

const B = "/api/projects/p/sessions/s/board";
const F = "/api/projects/p/sessions/s/files";
let seq = 0;
const item = (id: string, kind: string, extra: Record<string, unknown> = {}) => ({
  id, kind, title: id + " title", origin: "human", source: {}, content: { text: id + " text" },
  x: 10, y: 20, width: 300, height: 200, z: 0, hidden: false, created_at: "2026-12-19T10:00:" + String(++seq).padStart(2, "0"), updated_at: "", ...extra,
});
type Call = { method: string; url: string; headers: any; body?: any };
let calls: Call[] = [];
let items: any[] = [];
let uploadReply: (file: File, n: number) => { status: number; item?: any };
let gate: Promise<void> | null = null;
const filesBody: Record<string, { type: string; text?: string }> = {}; // "path@revision" -> what /files returns
const res = (status: number, data: unknown = {}, blob?: Blob, text = "") =>
  ({ ok: status < 300, status, json: async () => data, text: async () => text, blob: async () => blob ?? new Blob() });

beforeAll(() => {
  let n = 0;
  vi.stubGlobal("URL", Object.assign(URL, { createObjectURL: () => "blob:fake/" + ++n, revokeObjectURL: () => {} }));
  vi.stubGlobal("fetch", async (url: string, init: any = {}) => {
    const method = init.method ?? "GET";
    calls.push({ method, url, headers: init.headers, body: init.body });
    const [path, query = ""] = url.split("?");
    if (path === B && method === "GET") return res(200, { scene: [], viewport: null, revision: 1, items });
    if (path === B + "/uploads" && method === "POST") {
      if (gate) await gate;
      const file = (init.body as FormData).get("file") as File;
      const reply = uploadReply(file, calls.filter((c) => c.method === "POST").length);
      return reply.status < 300 ? res(reply.status, reply.item) : res(reply.status, { detail: "no" });
    }
    if (path.startsWith(B + "/uploads/")) {
      return path.endsWith("doc") ? res(200, {}, undefined, "# Upload heading") : res(200, {}, new Blob([new Uint8Array([1])], { type: "image/png" }));
    }
    if (path === F) {
      const p = new URLSearchParams(query);
      const body = filesBody[p.get("path") + "@" + p.get("revision")];
      if (!body) return res(404);
      return body.text !== undefined ? res(200, {}, undefined, body.text) : res(200, {}, new Blob([new Uint8Array([2])], { type: body.type }));
    }
    throw new Error("Unexpected request " + method + " " + url);
  });
});
afterAll(() => vi.unstubAllGlobals());
beforeEach(() => { calls = []; items = []; gate = null; for (const k of Object.keys(filesBody)) delete filesBody[k]; });
afterEach(() => cleanup());

const png = (name: string) => new File([new Uint8Array([137, 80, 78, 71])], name, { type: "image/png" });
const uploaded = (file: File, n: number, extra: Record<string, unknown> = {}) => item("up" + n, file.name.endsWith(".glb") ? "model" : "image", {
  title: file.name, content: { upload: "a".repeat(63) + n, media_type: file.type, name: file.name, bytes: 4 }, ...extra });
const posts = () => calls.filter((c) => c.method === "POST");
let bridge: ReferenceBridge | null = null;
const Probe = () => { bridge = useReferenceBridge(); return null; };

// The canvas can be in the DOM a moment before its effects (api, first onChange) have run: wait for them.
const ready = () => waitFor(() => expect(h.ready).toBe(true));
async function mount() {
  h.ready = false;
  const view = render(<ReferenceProvider><Probe /><Board projectId="p" sessionId="s" /></ReferenceProvider>);
  await screen.findByTestId("canvas");
  await ready();
  return view.container.querySelector(".bd-root") as HTMLElement;
}
// jsdom's drop event has no coordinates of its own: add them.
const dropAt = (target: Element, files: File[], x: number, y: number) => {
  const event = createEvent.drop(target, { dataTransfer: { types: ["Files"], files } });
  Object.defineProperties(event, { clientX: { value: x }, clientY: { value: y } });
  return fireEvent(target, event);
};
const drop = (root: Element, files: File[], x = 400, y = 300) => dropAt(root, files, x, y);

test("dropping files uploads each with the guard header at scene coordinates, shows progress, and cards appear", async () => {
  uploadReply = (file, n) => ({ status: 201, item: uploaded(file, n, { x: 300, y: 250 }) });
  const root = await mount();
  // The board accepts the drag (so the browser does not open the file); Excalidraw does not also see the drop.
  expect(fireEvent.dragOver(root, { dataTransfer: { types: ["Files"] } })).toBe(false);
  let release!: () => void;
  gate = new Promise((r) => { release = r; });
  drop(root, [png("one.png"), png("two.png")]);
  expect((await screen.findByRole("status")).textContent).toBe("Uploading 2 files…");
  release();
  await screen.findByText("one.png");
  await screen.findByText("two.png");
  await waitFor(() => expect(screen.queryByRole("status")).toBeNull());
  expect(posts().map((c) => c.url)).toEqual([B + "/uploads", B + "/uploads"]);
  expect(posts()[0].headers).toEqual({ "X-Void-Foundry": "local" }); // no Content-Type: the browser sets the multipart boundary
  const form = posts().map((c) => c.body as FormData);
  expect(form.map((f) => (f.get("file") as File).name)).toEqual(["one.png", "two.png"]);
  // Drop point (400, 300) in the viewport is (300, 250) in the scene; the second file sits one step further down and right.
  expect(form.map((f) => [f.get("x"), f.get("y")])).toEqual([["300", "250"], ["324", "274"]]);
  // A card is an upload-backed image: its bytes come from the upload route with the guard header.
  const get = calls.find((c) => c.url === B + "/uploads/" + "a".repeat(63) + "1");
  expect(get?.headers).toEqual({ "X-Void-Foundry": "local" });
  expect(await screen.findAllByRole("img", { name: "one.png" })).toBeTruthy();
});

test("at most 10 files per drop, and a notice says so", async () => {
  uploadReply = (file, n) => ({ status: 201, item: uploaded(file, n) });
  const root = await mount();
  drop(root, Array.from({ length: 12 }, (_, i) => png(`f${i}.png`)));
  expect((await screen.findByRole("alert")).textContent).toBe(`Only the first ${MAX_DROP} of 12 files were added.`);
  await waitFor(() => expect(posts()).toHaveLength(10));
  await screen.findByText("f9.png");
  expect(screen.queryByText("f10.png")).toBeNull();
});

test("upload refusals appear as toasts and do not stop the other files", async () => {
  const refusals: Record<string, number> = { "big.png": 413, "page.svg": 415, "more.png": 409 };
  uploadReply = (file, n) => refusals[file.name] ? { status: refusals[file.name] } : { status: 201, item: uploaded(file, n) };
  const root = await mount();
  drop(root, [png("big.png"), new File(["<svg/>"], "page.svg", { type: "image/svg+xml" }), png("more.png"), png("fine.png")]);
  await screen.findByText("fine.png");
  const toasts = screen.getAllByRole("alert").map((a) => a.textContent);
  expect(toasts).toEqual([
    "big.png is too large (at most 25 MiB).",
    "page.svg is not a type the board can show (images, .glb models, PDF and .docx files, .md and .txt files, and common code files).",
    "more.png was not added: this board already has the most uploads it can hold.",
  ]);
  expect(posts()).toHaveLength(4);
});

test("only file drops upload: other drags and the docked panels never do", async () => {
  uploadReply = (file, n) => ({ status: 201, item: uploaded(file, n) });
  h.ready = false;
  const view = render(<ReferenceProvider><div className="sh-dock" data-testid="dock">chat</div><Board projectId="p" sessionId="s" /></ReferenceProvider>);
  await screen.findByTestId("canvas");
  await ready();
  const root = view.container.querySelector(".bd-root") as HTMLElement;
  fireEvent.drop(root, { dataTransfer: { types: [ITEM_DRAG_TYPE], files: [] } });
  dropAt(screen.getByTestId("dock"), [png("dock.png")], 5, 5);
  // Nothing to wait for: let any (wrongly) started upload reach the fake server before asserting there was none.
  await new Promise((r) => setTimeout(r, 100));
  expect(posts()).toHaveLength(0);
});

test("upload-backed cards read the upload route; a text upload renders as a document", async () => {
  items = [
    item("img", "image", { title: "Shot", content: { upload: "b".repeat(64), media_type: "image/png", name: "shot.png", bytes: 4 } }),
    item("doc", "document", { title: "Memo", content: { upload: "c".repeat(60) + "0doc", media_type: "text/markdown", name: "notes.md", bytes: 9 } }),
  ];
  await mount();
  await screen.findByRole("img", { name: "Shot" });
  await screen.findByRole("heading", { name: "Upload heading" });
  const gets = calls.filter((c) => c.method === "GET" && c.url.includes("/uploads/")).map((c) => c.url).sort();
  expect(gets).toEqual([B + "/uploads/" + "b".repeat(64), B + "/uploads/" + "c".repeat(60) + "0doc"]);
  // The Notes filter hides uploads: they count as files.
  fireEvent.click(screen.getByRole("button", { name: "Notes" }));
  await waitFor(() => expect(screen.queryByText("Shot")).toBeNull());
});

test("an image comparison has a slider, both files, and says when Before is the session start", async () => {
  filesBody["a.png@t0"] = { type: "image/png" };
  filesBody["a.png@t3"] = { type: "image/png" };
  items = [item("cmp", "compare", { title: "Logo", origin: "agent", source: { turn: 3 },
    content: { before: { path: "a.png", revision: "t0" }, after: { path: "a.png", revision: "t3" }, before_from: "session_start" } })];
  await mount();
  const slider = await screen.findByRole("slider", { name: "Before and after slider" });
  expect(calls.filter((c) => c.url.startsWith(F)).map((c) => c.url).sort()).toEqual([`${F}?path=a.png&revision=t0`, `${F}?path=a.png&revision=t3`]);
  expect(screen.getByText("Before (session start)")).toBeTruthy();
  expect(screen.getByText("After")).toBeTruthy();
  const before = screen.getByRole("img", { name: "Logo before" });
  expect(before.style.clipPath).toBe("inset(0 50% 0 0)");
  fireEvent.change(slider, { target: { value: "25" } });
  expect(before.style.clipPath).toBe("inset(0 75% 0 0)");
});

test("a text comparison diffs the two /files responses; without before_from the label is plain Before", async () => {
  filesBody["src/a.gltf@t3"] = { type: "text/plain", text: '{"buffers":[{"uri":"fixture.bin"}]}\nold line\nend\n' };
  filesBody["src/b.glb@t3"] = { type: "text/plain", text: '{"images":[{"uri":"https://example.invalid/dummy.png"}]}\nnew line\nend\n' };
  items = [item("cmp", "compare", { title: "Two files", origin: "agent", source: { turn: 1 },
    content: { before: { path: "src/a.gltf", revision: "t3" }, after: { path: "src/b.glb", revision: "t3" } } })];
  await mount();
  const diff = await screen.findByTestId("diff");
  expect(diff.textContent).toContain("-old line");
  expect(diff.textContent).toContain("+new line");
  expect(diff.textContent).toContain("--- a/src/b.glb");
  expect(document.querySelector("model-viewer")).toBeNull();
  expect(calls.filter((c) => c.url.startsWith(F)).map((c) => c.url).sort())
    .toEqual([`${F}?path=src%2Fa.gltf&revision=t3`, `${F}?path=src%2Fb.glb&revision=t3`]);
  expect(screen.getByText("Before")).toBeTruthy();
  expect(screen.queryByText(/session start/)).toBeNull();
});

test("each side of a text comparison is capped at 1 MiB", async () => {
  filesBody["big.txt@t0"] = { type: "text/plain", text: "same\n".repeat(300_000) }; // ~1.5 MiB
  filesBody["big.txt@t1"] = { type: "text/plain", text: "same\n".repeat(300_000) + "tail\n" };
  items = [item("cmp", "compare", { content: { before: { path: "big.txt", revision: "t0" }, after: { path: "big.txt", revision: "t1" }, before_from: "session_start" } })];
  await mount();
  await screen.findByText("Comparing only the first 1 MiB of each file.");
  // The change is past the cap, so nothing differs in what is compared.
  expect(screen.getByText("No differences")).toBeTruthy();
  expect(screen.getByText("Before (session start)")).toBeTruthy();
});

test("cards the agent posted carry the badge and turn; the human's and automatic ones do not", async () => {
  items = [
    item("a", "note", { title: "Agent card", origin: "agent", source: { turn: 2 } }),
    item("b", "note", { title: "Auto card", origin: "auto", source: { turn: 2 } }),
    item("c", "note", { title: "Mine" }),
  ];
  await mount();
  const card = (title: string) => screen.getByText(title).closest(".bd-card") as HTMLElement;
  expect(within(card("Agent card")).getByText("Posted by agent")).toBeTruthy();
  expect(within(card("Agent card")).getByText("Turn 2")).toBeTruthy();
  expect(within(card("Auto card")).queryByText("Posted by agent")).toBeNull();
  expect(within(card("Mine")).queryByText("Posted by agent")).toBeNull();
});

test("a card is a drag source for the chat and has Send to chat; an image card brings its picture", async () => {
  items = [
    item("note", "note", { title: "Idea" }),
    item("code", "code", { title: "Main", origin: "auto", source: { turn: 4 }, content: { path: "src/main.ts", revision: "t4" } }),
    item("img", "image", { title: "Shot", origin: "auto", source: { turn: 5 }, content: { path: "out/shot.png", revision: "t5" } }),
  ];
  filesBody["src/main.ts@t4"] = { type: "text/plain", text: "x" };
  filesBody["out/shot.png@t5"] = { type: "image/png" };
  await mount();
  await screen.findByRole("img", { name: "Shot" });
  // Dragging the grip puts the item id in the drag data.
  const data: Record<string, string> = {};
  fireEvent.dragStart(screen.getByRole("img", { name: "Drag Main to the chat" }), { dataTransfer: { setData: (k: string, v: string) => { data[k] = v; } } });
  expect(data).toEqual({ [ITEM_DRAG_TYPE]: "code" });
  // The composer resolves a dropped id through the bridge.
  expect(bridge!.resolve!("code")!.text).toBe("[Board: Main — src/main.ts, turn 4]");
  expect(bridge!.resolve!("note")!.text).toBe("[Board: Idea — note]");
  expect(bridge!.resolve!("nothing")).toBeNull();
  // The button does the same through addReference.
  const added: [string, File | undefined][] = [];
  bridge!.addReference = (text, image) => { added.push([text, image]); };
  fireEvent.click(screen.getByRole("button", { name: "Send Main to chat" }));
  await waitFor(() => expect(added).toHaveLength(1));
  expect(added[0]).toEqual(["[Board: Main — src/main.ts, turn 4]", undefined]);
  fireEvent.click(screen.getByRole("button", { name: "Send Shot to chat" }));
  await waitFor(() => expect(added).toHaveLength(2));
  expect(added[1][0]).toBe("[Board: Shot — out/shot.png, turn 5]");
  expect(added[1][1]).toBeInstanceOf(File);
  expect(added[1][1]!.name).toBe("shot.png");
  expect(added[1][1]!.type).toBe("image/png");
  // With no chat to receive it, the board says so.
  bridge!.addReference = null;
  fireEvent.click(screen.getByRole("button", { name: "Send Idea to chat" }));
  expect((await screen.findByRole("alert")).textContent).toBe("Open a session in the chat to send this card.");
});
