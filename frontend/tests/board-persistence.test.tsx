import { afterAll, afterEach, beforeAll, expect, test, vi } from "vitest";
import { act, cleanup, configure, fireEvent, render, screen, waitFor, within } from "@testing-library/react";

// jsdom cannot draw Excalidraw's canvas: a thin fake at the module boundary exposes the props the board passes,
// keeps the scene elements, and reports every change like the real one. What it cannot cover: real drawing, drag,
// pan, the pointer handling of viewers inside the canvas, and the look of the controls (see the ticket report).
const h = vi.hoisted(() => ({
  ready: false, props: null as any, appStateUpdate: null as any, els: [] as any[], force: () => {},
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
    scrollToContent: () => {},
    updateScene: ({ elements, appState }: any) => {
      if (appState) h.appStateUpdate = appState;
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
// DiffView measures text on a canvas, which jsdom lacks: the fake shows the diff text and the mode it was given.
vi.mock("@git-diff-view/react", () => ({
  DiffModeEnum: { Split: 1, Unified: 4 },
  DiffView: (p: any) => {
    if (p.data.hunks[0] === "hello") throw new Error("cannot parse"); // stands in for a viewer that breaks on odd input
    return <pre data-testid="diff" data-mode={p.diffViewMode}>{p.data.hunks[0]}</pre>;
  },
}));
vi.mock("@git-diff-view/react/styles/diff-view.css", () => ({}));
vi.mock("@google/model-viewer", () => ({ ModelViewerElement: {} }));

import Board from "../src/board/Board";
// Under a loaded whole-suite run the default 1 s wait is too tight.
configure({ asyncUtilTimeout: 5000 });
vi.setConfig({ testTimeout: 20_000 });
import { BoardPanel } from "../src/shell/BoardPanel";

const base = (s: string) => `/api/projects/p/sessions/${s}/board`;
let seq = 0;
const item = (id: string, kind: string, extra: Record<string, unknown> = {}) => ({
  id, kind, title: id + " title", origin: "human", source: {}, content: { text: id + " text" },
  x: 10, y: 20, width: 300, height: 200, z: 0, hidden: false, created_at: "2026-12-19T10:00:" + String(++seq).padStart(2, "0"), updated_at: "", ...extra,
});
type Call = { method: string; url: string; body?: any; headers?: any; keepalive?: boolean };
const hold: { rev?: number; gate?: Promise<void> } = {}; // a PUT with this base revision waits for the gate
const calls: Call[] = [];
const boards: Record<string, { scene: any[]; viewport: any; revision: number; items: any[] }> = {};
const stale: Record<string, number> = {}; // how many PUTs to answer 409
let firstMove: Promise<void> | undefined;
const tooLarge: Record<string, boolean> = {};
const res = (status: number, data: unknown = {}) => ({ ok: status < 300, status, json: async () => data, text: async () => "", blob: async () => new Blob() });
const on = (method: string, sid: string) => calls.filter((c) => c.method === method && c.url.includes(`/${sid}/`));

beforeAll(() => {
  vi.stubGlobal("fetch", async (url: string, init: any = {}) => {
    const method = init.method ?? "GET";
    const call: Call = { method, url, headers: init.headers, keepalive: init.keepalive, body: init.body ? JSON.parse(init.body) : undefined };
    calls.push(call);
    const m = /^\/api\/projects\/p\/sessions\/([^/]+)\/(board|files)(.*)$/.exec(url.split("?")[0]);
    if (!m) throw new Error("Unexpected request " + url);
    const [, sid, area, rest] = m;
    if (area === "files") return res(404);
    const b = boards[sid] ?? (boards[sid] = { scene: [], viewport: null, revision: 0, items: [] });
    if (method === "GET") return res(200, b);
    if (rest === "/scene") {
      if (hold.gate && call.body.revision === hold.rev) await hold.gate;
      if (tooLarge[sid]) return res(413, { detail: { code: "too_large" } });
      if (stale[sid] > 0) { stale[sid]--; b.revision += 5; return res(409, { detail: { code: "stale", revision: b.revision } }); }
      if (call.body.revision !== b.revision) return res(409);
      b.scene = call.body.scene; b.revision++;
      return res(200, { revision: b.revision });
    }
    if (method === "POST") {
      const created = item("new" + b.items.length, call.body.kind, { ...call.body, hidden: false });
      b.items.push(created);
      return res(201, created);
    }
    const id = rest.split("/")[2];
    const found = b.items.find((i) => i.id === id)!;
    if ((sid === "move" || sid === "leave") && call.body.x === 120) await firstMove;
    Object.assign(found, call.body);
    return res(200, found);
  });
});
afterEach(() => cleanup());
afterAll(() => vi.unstubAllGlobals());

const sceneEl = (id: string, version = 1) => ({ id, type: "rectangle", version, isDeleted: false, link: null, x: 0, y: 0, width: 5, height: 5 });
const change = (fn: (els: any[]) => any[]) => act(() => { h.els = fn(h.els); h.force(); h.props.onChange(h.els, h.app); });
const mount = async (sid: string) => {
  h.ready = false;
  render(<Board projectId="p" sessionId={sid} />);
  await screen.findByTestId("canvas");
  // The canvas can be in the DOM a moment before its effects (api, first onChange) have run.
  for (let i = 0; i < 200 && !h.ready; i++) await new Promise((r) => setTimeout(r, 25));
};

test("loads the scene and items: each kind has its viewer, hidden items wait, file-backed items say so", async () => {
  boards.load = { scene: [sceneEl("pen")], viewport: null, revision: 3, items: [
    item("note", "note", { title: "Plan", content: { text: "ship it\nsoon" } }),
    item("code", "code", { content: { text: "const a = 1; // hi" }, x: 400 }),
    item("doc", "document", { content: { text: "# Heading\n\nsome **bold** text" }, x: 800 }),
    item("diff", "diff", { content: { text: "--- a/f.ts\n+++ b/f.ts\n@@ -1 +1 @@\n-old\n+new\n" }, x: 1200 }),
    item("file", "code", { title: "from file", content: { path: "src/a.ts", revision: "abc" } }),
    item("gone", "note", { title: "Old idea", hidden: true }),
  ] };
  await mount("load");
  expect(on("GET", "load")[0].headers).toEqual({ "X-Void-Foundry": "local" });
  // initialData: cards for visible items first, then the human's own elements.
  expect(h.props.initialData.elements.map((e: any) => e.id)).toEqual(["item-note", "item-code", "item-doc", "item-diff", "item-file", "pen"]);
  expect(h.props.validateEmbeddable("https://example.invalid/video")).toBe(false);
  expect(h.props.validateEmbeddable("foundry://item/note")).toBe(true);
  expect(h.props.renderEmbeddable({ link: "https://example.invalid/video" })).toBeTruthy();
  expect(h.props.initialData.elements[0]).toMatchObject({ type: "embeddable", link: "foundry://item/note", x: 10, y: 20, width: 300, height: 200 });
  expect(screen.getByText("Plan")).toBeTruthy();
  expect(screen.getByText(/ship it/).textContent).toBe("ship it\nsoon");
  expect(screen.getByText("const").closest("pre")!.textContent).toBe("const a = 1; // hi");
  expect(screen.getByText("const").className).toBe("tok-k");
  expect(screen.getByText("// hi").className).toBe("tok-c");
  expect(screen.getByRole("heading", { name: "Heading" })).toBeTruthy();
  expect(screen.getByTestId("diff").getAttribute("data-mode")).toBe("4"); // unified at card size
  expect(screen.queryByText("Old idea")).toBeNull();
  // File-backed: the viewer asks the reserved files route (with the guard header) and shows the fallback.
  await screen.findByText("File not available");
  const asked = calls.find((c) => c.url.startsWith("/api/projects/p/sessions/load/files"))!;
  expect(asked.url).toBe("/api/projects/p/sessions/load/files?path=src%2Fa.ts&revision=abc");
  expect(asked.headers).toEqual({ "X-Void-Foundry": "local" });
  // The saved scene is untouched by loading.
  expect(on("PUT", "load")).toHaveLength(0);
  expect(screen.queryByText("Items this session produces will appear here.")).toBeNull();
  // Hidden items are restored from the control; the card comes back where it was.
  fireEvent.click(screen.getByRole("button", { name: /Show hidden \(1\)/ }));
  fireEvent.click(screen.getByRole("button", { name: "Show Old idea" }));
  expect(await screen.findByText("Old idea")).toBeTruthy();
  await waitFor(() => expect(on("PATCH", "load")).toHaveLength(1));
  expect(on("PATCH", "load")[0]).toMatchObject({ url: base("load") + "/items/gone", body: { hidden: false } });
  expect(screen.queryByRole("button", { name: /Show hidden/ })).toBeNull();
});

test("moving a card sends one debounced PATCH with only what changed", async () => {
  boards.move = { scene: [], viewport: null, revision: 0, items: [item("a", "note")] };
  await mount("move");
  const moveTo = (x: number, y: number) => change((els) => els.map((e) => (e.id === "item-a" ? { ...e, x, y } : e)));
  let release = () => {};
  firstMove = new Promise<void>((resolve) => { release = resolve; });
  try {
    moveTo(50, 20); moveTo(80, 20); moveTo(120, 60);
    expect(on("PATCH", "move")).toHaveLength(0);
    await waitFor(() => expect(on("PATCH", "move")).toHaveLength(1));
    expect(on("PATCH", "move")[0]).toMatchObject({ url: base("move") + "/items/a", body: { x: 120, y: 60 } });
    moveTo(150, 60);
    await act(async () => { await new Promise((resolve) => setTimeout(resolve, 500)); });
    expect(on("PATCH", "move")).toHaveLength(1);
  } finally { release(); firstMove = undefined; }
  await waitFor(() => expect(boards.move.items[0]).toMatchObject({ x: 150, y: 60 }));
  expect(on("PATCH", "move")[1].body).toEqual({ x: 150 });
  // Resizing patches the size; deleting the card in Excalidraw hides the item.
  change((els) => els.map((e) => (e.id === "item-a" ? { ...e, width: 500 } : e)));
  await waitFor(() => expect(on("PATCH", "move")).toHaveLength(3));
  expect(on("PATCH", "move")[2].body).toEqual({ width: 500 });
  change((els) => els.map((e) => (e.id === "item-a" ? { ...e, isDeleted: true } : e)));
  await waitFor(() => expect(on("PATCH", "move")).toHaveLength(4));
  expect(on("PATCH", "move")[3].body).toEqual({ hidden: true });
  await screen.findByRole("button", { name: /Show hidden \(1\)/ });
});

test("drawings save to PUT /scene with the last revision, without cards or pasted images, and the revision advances", async () => {
  boards.scene = { scene: [], viewport: { x: 5, y: 6, zoom: 2 }, revision: 3, items: [item("a", "note")] };
  await mount("scene");
  expect(h.props.initialData.appState).toMatchObject({ scrollX: 5, scrollY: 6, zoom: { value: 2 } });
  expect(on("PUT", "scene")).toHaveLength(0); // loading alone saves nothing
  change((els) => [...els, sceneEl("pen"), { ...sceneEl("pic"), type: "image" }]);
  await waitFor(() => expect(on("PUT", "scene")).toHaveLength(1));
  const put = on("PUT", "scene")[0];
  expect(put.url).toBe(base("scene") + "/scene");
  expect(put.body.revision).toBe(3);
  expect(put.body.scene.map((e: any) => e.id)).toEqual(["pen"]);
  expect(put.body.viewport).toEqual({ x: 0, y: 0, zoom: 1 });
  expect(JSON.stringify(put.body)).not.toContain("files");
  change((els) => els.map((e) => (e.id === "pen" ? { ...e, version: 2 } : e)));
  await waitFor(() => expect(on("PUT", "scene")).toHaveLength(2));
  expect(on("PUT", "scene")[1].body.revision).toBe(4);
});

test("a stale revision reloads once, keeps the local drawing and saves again, never looping", async () => {
  boards.stale = { scene: [], viewport: null, revision: 1, items: [] };
  stale.stale = 1;
  await mount("stale");
  boards.stale.scene = [sceneEl("other-tab")];
  change((els) => [...els, sceneEl("mine")]);
  await waitFor(() => expect(on("PUT", "stale")).toHaveLength(2));
  expect(on("GET", "stale")).toHaveLength(2); // opening + the one reload
  expect(on("PUT", "stale").map((c) => c.body.revision)).toEqual([1, 6]);
  expect(on("PUT", "stale")[1].body.scene.map((e: any) => e.id)).toEqual(["other-tab", "mine"]);
  expect(boards.stale.scene.map((e: any) => e.id)).toEqual(["other-tab", "mine"]);
  // Stale twice in a row: one retry, then a message, no third attempt.
  stale.stale = 2;
  change((els) => els.map((e) => (e.id === "mine" ? { ...e, version: 2 } : e)));
  await screen.findByRole("alert");
  await new Promise((r) => setTimeout(r, 1700));
  expect(on("PUT", "stale")).toHaveLength(4);
  expect(on("GET", "stale")).toHaveLength(3);
});

test("a drawing made while the stale retry is saving is kept and saved after it", async () => {
  boards.race = { scene: [], viewport: null, revision: 1, items: [] };
  stale.race = 1;
  let release = () => {};
  hold.rev = 6; hold.gate = new Promise<void>((r) => { release = r; });
  await mount("race");
  boards.race.scene = [sceneEl("other-tab")];
  change((els) => [...els, sceneEl("first")]);
  await waitFor(() => expect(on("PUT", "race")).toHaveLength(2)); // 409, then the retry (held on the server)
  change((els) => {
    const first = els.find((el) => el.id === "first");
    first.version = 2;
    first.x = 12;
    return [...els, sceneEl("late")];
  });
  await new Promise((r) => setTimeout(r, 1700)); // longer than the debounce: its save now waits behind the retry
  release();
  await waitFor(() => expect(on("PUT", "race")).toHaveLength(3));
  expect(on("PUT", "race").map((c) => c.body.revision)).toEqual([1, 6, 7]);
  expect(on("PUT", "race")[2].body.scene.map((e: any) => e.id)).toEqual(["other-tab", "first", "late"]);
  expect(on("PUT", "race")[2].body.scene[1]).toMatchObject({ id: "first", version: 2, x: 12 });
  hold.gate = undefined;
});

test("a scene too large to save shows a short message and is not retried", async () => {
  boards.big = { scene: [], viewport: null, revision: 0, items: [] };
  tooLarge.big = true;
  await mount("big");
  change((els) => [...els, sceneEl("huge")]);
  expect((await screen.findByRole("alert")).textContent).toBe("Board too large to save; remove some drawings.");
  await new Promise((r) => setTimeout(r, 1700));
  expect(on("PUT", "big")).toHaveLength(1);
  expect(on("GET", "big")).toHaveLength(1);
});

test("minimizing a card keeps it on the board as its header bar and saves its height", async () => {
  boards.hide = { scene: [], viewport: null, revision: 0, items: [item("a", "note", { title: "Keep" }), item("b", "note", { title: "Drop" })] };
  await mount("hide");
  fireEvent.click(screen.getByRole("button", { name: "Minimize Drop" }));
  await waitFor(() => expect(screen.queryByText("b text")).toBeNull()); // the body is gone, the header stays
  expect(screen.getByText("Drop")).toBeTruthy();
  expect(screen.getByText("a text")).toBeTruthy();
  await waitFor(() => expect(on("PATCH", "hide")).toHaveLength(1));
  expect(on("PATCH", "hide")[0]).toMatchObject({ url: base("hide") + "/items/b", body: { height: 40 } });
  expect(h.els.find((e) => e.id === "item-b").isDeleted).toBe(false);
  expect(screen.queryByRole("button", { name: /Show hidden/ })).toBeNull();
});

test("+ Note posts a note at the centre of the board beside the panels, off any existing card, and renders it", async () => {
  boards.add = { scene: [], viewport: null, revision: 0, items: [] };
  h.app = { ...h.app, scrollX: -100, scrollY: -50, zoom: { value: 2 } };
  const spy = vi.spyOn(Element.prototype, "getBoundingClientRect").mockImplementation(function (this: Element) {
    const right = this.classList.contains("sh-chat") ? 400 : 0;
    return { left: 0, top: 0, right, bottom: 0, width: right, height: 0, x: 0, y: 0, toJSON: () => ({}) } as DOMRect;
  });
  render(<div className="sh-screen"><div className="sh-dock"><section className="sh-chat" /></div><Board projectId="p" sessionId="add" /></div>);
  await screen.findByTestId("canvas");
  expect(screen.queryByText("Items this session produces will appear here.")).toBeNull();
  fireEvent.click(screen.getByRole("button", { name: "Note" }));
  expect((screen.getByRole("button", { name: "Add note" }) as HTMLButtonElement).disabled).toBe(true);
  fireEvent.change(screen.getByLabelText("Note text"), { target: { value: "Remember the gem\nsecond line" } });
  fireEvent.click(screen.getByRole("button", { name: "Add note" }));
  await screen.findByText("Remember the gem", { selector: ".bd-title" });
  const post = on("POST", "add")[0];
  expect(post.url).toBe(base("add") + "/items");
  // Centre of the free area right of the panels (400 + 12 px of the 1000 px board), at zoom 2, minus half the card.
  expect(post.body).toEqual({ kind: "note", title: "Remember the gem", content: { text: "Remember the gem\nsecond line" },
    x: 100 + (412 + 294) / 2 - 140, y: 50 + 150 - 100, width: 280, height: 200 });
  // A second note at the same spot is nudged so it does not sit exactly on the first.
  fireEvent.click(screen.getByRole("button", { name: "Note" }));
  fireEvent.change(screen.getByLabelText("Note text"), { target: { value: "Another" } });
  fireEvent.click(screen.getByRole("button", { name: "Add note" }));
  await screen.findByText("Another", { selector: ".bd-title" });
  expect([on("POST", "add")[1].body.x, on("POST", "add")[1].body.y]).toEqual([post.body.x + 24, post.body.y + 24]);
  spy.mockRestore();
  expect(screen.queryByText("Items this session produces will appear here.")).toBeNull();
  expect(screen.queryByLabelText("Note text")).toBeNull();
  h.app = { ...h.app, scrollX: 0, scrollY: 0, zoom: { value: 1 } };
});

test("enlarge opens the viewer over everything and Esc closes it", async () => {
  boards.big2 = { scene: [], viewport: null, revision: 0, items: [item("a", "diff", { title: "Changes", content: { text: "--- a/f.ts\n+++ b/f.ts\n@@ -1 +1 @@\n-old\n+new\n" } })] };
  await mount("big2");
  expect(screen.queryByRole("dialog")).toBeNull();
  fireEvent.click(screen.getByRole("button", { name: "Enlarge Changes" }));
  const dialog = screen.getByRole("dialog", { name: "Changes enlarged" });
  expect(dialog.parentElement).toBe(document.body);
  expect(within(dialog).getByText("Esc to close")).toBeTruthy();
  expect(within(dialog).getByTestId("diff").getAttribute("data-mode")).toBe("1"); // split when enlarged
  fireEvent.keyDown(window, { key: "Escape" });
  expect(screen.queryByRole("dialog")).toBeNull();
  fireEvent.click(screen.getByRole("button", { name: "Enlarge Changes" }));
  fireEvent.click(screen.getByRole("button", { name: "Close" }));
  expect(screen.queryByRole("dialog")).toBeNull();
});

test("pagehide sends the queued edit at once with keepalive, even while an earlier write is still in flight", async () => {
  boards.leave = { scene: [], viewport: null, revision: 0, items: [item("a", "note")] };
  await mount("leave");
  const moveTo = (x: number) => change((els) => els.map((e) => (e.id === "item-a" ? { ...e, x } : e)));
  let release = () => {};
  firstMove = new Promise<void>((resolve) => { release = resolve; });
  try {
    moveTo(120);
    await waitFor(() => expect(on("PATCH", "leave")).toHaveLength(1)); // held open by the fake server
    moveTo(150); // queued behind it, still inside the debounce
    expect(on("PATCH", "leave")).toHaveLength(1);
    act(() => { window.dispatchEvent(new Event("pagehide")); });
    expect(on("PATCH", "leave")).toHaveLength(2); // not chained behind the held write
    expect(on("PATCH", "leave")[1]).toMatchObject({ body: { x: 150 }, keepalive: true });
    expect(on("PATCH", "leave")[0].keepalive).toBeUndefined();
  } finally { release(); firstMove = undefined; }
});

test("switching sessions flushes pending saves first and shows the other empty board", async () => {
  boards.s1 = { scene: [], viewport: null, revision: 0, items: [item("a", "note")] };
  boards.s2 = { scene: [], viewport: null, revision: 0, items: [] };
  const { rerender } = render(<BoardPanel projectId="p" sessionId="s1" />);
  await screen.findByTestId("canvas");
  change((els) => els.map((e) => (e.id === "item-a" ? { ...e, x: 77 } : e)));
  change((els) => [...els, sceneEl("pen")]);
  expect(on("PATCH", "s1")).toHaveLength(0);
  rerender(<BoardPanel projectId="p" sessionId="s2" />);
  // Sent at once on leaving, not after the debounce.
  expect(on("PATCH", "s1")).toHaveLength(1);
  expect(on("PATCH", "s1")[0].body).toEqual({ x: 77 });
  await waitFor(() => expect(on("PUT", "s1")).toHaveLength(1));
  // Saves made on the way out may outlive the page; the ones made while working are ordinary requests.
  expect([on("PATCH", "s1")[0].keepalive, on("PUT", "s1")[0].keepalive]).toEqual([true, true]);
  expect(on("PUT", "move")[0]?.keepalive).toBeUndefined();
  await screen.findByTestId("canvas");
  expect(screen.queryByText("Items this session produces will appear here.")).toBeNull();
  expect(on("GET", "s2")).toHaveLength(1);
  expect(on("PUT", "s2")).toHaveLength(0);
});

test("without a session the panel stays empty and loads nothing", () => {
  const before = calls.length;
  render(<BoardPanel projectId="p" sessionId="" />);
  expect(screen.getByRole("region", { name: "Board" })).toBeTruthy();
  expect(screen.getByRole("region", { name: "Board" }).textContent).toBe("");
  expect(calls.length).toBe(before);
});

test("a viewer that breaks shows a message in its card and the rest of the board stays", async () => {
  boards.broken = { scene: [], viewport: null, revision: 0, items: [
    item("ok", "note", { title: "Fine" }), item("bad", "diff", { title: "Odd", content: { text: "hello" } })] };
  const quiet = vi.spyOn(console, "error").mockImplementation(() => {});
  await mount("broken");
  expect(await screen.findByText("Can't show this item")).toBeTruthy();
  expect(screen.getByText("ok text")).toBeTruthy();
  expect(screen.getByRole("button", { name: "Minimize Odd" })).toBeTruthy(); // the card's own controls still work
  quiet.mockRestore();
});

test("with no saved viewport the content is fitted into the part of the board the panels do not cover", async () => {
  boards.fit = { scene: [], viewport: null, revision: 0, items: [item("a", "note")] };
  const rect = (right: number) => ({ left: 0, top: 0, right, bottom: 0, width: right, height: 0, x: 0, y: 0, toJSON: () => ({}) });
  const spy = vi.spyOn(Element.prototype, "getBoundingClientRect").mockImplementation(function (this: Element) {
    return rect(this.classList.contains("sh-list") ? 260 : this.classList.contains("sh-chat") ? 400 : 0) as DOMRect;
  });
  h.appStateUpdate = null;
  render(<div className="sh-screen"><div className="sh-dock"><aside className="sh-list" /><section className="sh-chat" /></div>
    <Board projectId="p" sessionId="fit" /></div>);
  await waitFor(() => expect(h.appStateUpdate).not.toBeNull());
  spy.mockRestore();
  // 1000 wide board, panels end at 400 (+12 gap): the 300x200 card is centred in the 588 px to their right at zoom 1.
  expect(h.appStateUpdate).toEqual({ scrollX: 546, scrollY: 180, zoom: { value: 1 } });
  expect(on("PUT", "fit")).toHaveLength(0);
});

test("highlighting stays cheap on hostile input: long text is left plain, runs of unterminated comments are bounded", async () => {
  const { highlight, HIGHLIGHT_MAX } = await import("../src/board/viewers");
  const started = Date.now();
  expect(highlight("/*".repeat(HIGHLIGHT_MAX))).toEqual(["/*".repeat(HIGHLIGHT_MAX)]);
  const nearCap = highlight("/* x ".repeat(HIGHLIGHT_MAX / 5 - 1));
  expect(nearCap.length).toBeGreaterThan(0);
  expect(Date.now() - started).toBeLessThan(2000);
});
