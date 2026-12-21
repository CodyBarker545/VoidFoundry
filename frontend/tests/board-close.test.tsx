import { afterAll, afterEach, beforeAll, beforeEach, expect, test, vi } from "vitest";
import { act, cleanup, configure, fireEvent, render, screen, waitFor, within } from "@testing-library/react";

// Closing cards (T-DIR-11b): Close + Undo, the Closed (N) list, polling and the scene save. Against a fake of the 11a contract:
// GET board omits closed items and adds closed_count; GET board/closed lists them; PATCH {closed} closes and reopens.
// Excalidraw cannot draw in jsdom: the same thin fake as board-drop.test.tsx. The look and real dragging are not covered.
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
    viewportCoordsToSceneCoords: ({ clientX, clientY }: any) => ({ x: clientX, y: clientY }),
  };
});
vi.mock("@git-diff-view/react", () => ({
  DiffModeEnum: { Split: 1, Unified: 4 },
  DiffView: (p: any) => <pre data-testid="diff" data-mode={p.diffViewMode}>{p.data.hunks[0]}</pre>,
}));
vi.mock("@git-diff-view/react/styles/diff-view.css", () => ({}));
vi.mock("@google/model-viewer", () => ({ ModelViewerElement: {} }));

configure({ asyncUtilTimeout: 5000 });
vi.setConfig({ testTimeout: 20_000 });

import Board from "../src/board/Board";
import { ReferenceProvider } from "../src/shell/reference";

const B = "/api/projects/p/sessions/s/board";
let seq = 0;
const item = (id: string, extra: Record<string, unknown> = {}) => ({
  id, kind: "note", title: id + " title", origin: "human", source: {}, content: { text: id + " text" },
  x: 10 + 40 * seq, y: 20, width: 300, height: 200, z: 0, hidden: false, created_at: "2026-12-19T10:00:" + String(++seq).padStart(2, "0"), updated_at: "", ...extra,
});
type Call = { method: string; url: string; headers: any; body?: any };
let calls: Call[] = [];
let open: any[] = [];      // what the server lists on the board
let closed: any[] = [];    // what it holds as closed
let patchStatus = 200;
let patchGate: Promise<void> | null = null;
let closedGate: Promise<void> | null = null;
let sceneConflict = false;
let getGate: Promise<void> | null = null; // holds the answer to the next board read
const res = (status: number, data: unknown = {}) => ({ ok: status < 300, status, json: async () => data, text: async () => "", blob: async () => new Blob() });

beforeAll(() => {
  vi.stubGlobal("fetch", async (url: string, init: any = {}) => {
    const method = init.method ?? "GET";
    calls.push({ method, url, headers: init.headers, body: init.body });
    if (url === B && method === "GET") {
      const answer = { scene: [], viewport: null, revision: 1, items: [...open], closed_count: closed.length };
      if (getGate) { const g = getGate; getGate = null; await g; }
      return res(200, answer);
    }
    if (url === B + "/closed" && method === "GET") {
      const items = closed.map(({ content, ...row }) => ({ ...row, closed_at: null }));
      if (closedGate) { const gate = closedGate; closedGate = null; await gate; }
      return res(200, { items });
    }
    if (url === B + "/scene" && method === "PUT") {
      if (sceneConflict) { sceneConflict = false; return res(409); }
      return res(200, { revision: 2 });
    }
    if (url.startsWith(B + "/items/") && method === "PATCH") {
      if (patchGate) { const gate = patchGate; patchGate = null; await gate; }
      if (patchStatus >= 300) return res(patchStatus, { detail: "no" });
      const id = decodeURIComponent(url.slice((B + "/items/").length));
      const patch = JSON.parse(init.body);
      const all = [...open, ...closed];
      const row = all.find((i) => i.id === id);
      if (!row) return res(404);
      const updated = { ...row, ...patch, hidden: patch.closed === false ? false : (patch.hidden ?? row.hidden) };
      if (patch.closed === true) {
        open = open.filter((i) => i.id !== id);
        closed = [updated, ...closed.filter((i) => i.id !== id)];
      } else if (patch.closed === false) {
        closed = closed.filter((i) => i.id !== id);
        open = [...open.filter((i) => i.id !== id), updated];
      } else {
        open = open.map((i) => i.id === id ? updated : i);
        closed = closed.map((i) => i.id === id ? updated : i);
      }
      return res(200, updated);
    }
    throw new Error("Unexpected request " + method + " " + url);
  });
});
afterAll(() => vi.unstubAllGlobals());
beforeEach(() => { calls = []; open = []; closed = []; patchStatus = 200; patchGate = null; getGate = null; closedGate = null; sceneConflict = false; });
afterEach(() => cleanup());

const patches = () => calls.filter((c) => c.method === "PATCH");
const ready = () => waitFor(() => expect(h.ready).toBe(true));
async function mount() {
  h.ready = false;
  render(<ReferenceProvider><Board projectId="p" sessionId="s" live /></ReferenceProvider>);
  await screen.findByTestId("canvas");
  await ready();
}
/** A poll without waiting four seconds: the board reads again when the page becomes visible. */
const poll = async () => { await act(async () => { document.dispatchEvent(new Event("visibilitychange")); }); };
const cardsShown = () => h.els.filter((e: any) => !e.isDeleted && e.link).map((e: any) => e.link.replace("foundry://item/", ""));
const closeBtn = (title: string) => screen.getByRole("button", { name: `Close ${title}` });
const reopenBtn = (id: string) => screen.getByRole("button", { name: `Reopen ${id} title` });
const closedList = () => screen.queryByRole("region", { name: "Closed items" });
const undoBtn = () => screen.getByRole("button", { name: "Undo" });

test("removing a hidden card closes it without showing it first", async () => {
  open = [item("a", { hidden: true }), item("b", { hidden: true })];
  await mount();
  fireEvent.click(screen.getByRole("button", { name: "Show hidden (2)" }));
  const list = screen.getByRole("list", { name: "Hidden items" });
  fireEvent.click(within(list).getByRole("button", { name: "Remove a title from board" }));

  expect(within(list).queryByRole("button", { name: "Show a title" })).toBeNull();
  expect(within(list).getByRole("button", { name: "Show b title" })).toBeTruthy();
  expect(cardsShown()).toEqual([]);
  await waitFor(() => expect(closed.map((row) => row.id)).toEqual(["a"]));
  expect(patches().map((call) => JSON.parse(call.body))).toEqual([{ closed: true }]);
  fireEvent.click(screen.getByRole("button", { name: "Closed (1)" }));
  expect(await screen.findByRole("button", { name: "Reopen a title" })).toBeTruthy();
});

const deferred = () => {
  let release!: () => void;
  const pending = new Promise<void>((resolve) => { release = resolve; });
  return { pending, release };
};
const click = async (button: HTMLElement) => { await act(async () => { fireEvent.click(button); }); };
const move = (id: string, x: number) => {
  act(() => {
    h.els = h.els.map((el: any) => el.id === `item-${id}` ? { ...el, x } : el);
    h.props.onChange(h.els, h.app);
  });
};
const advance = async (ms: number) => { await act(async () => { await vi.advanceTimersByTimeAsync(ms); }); };
const draw = () => {
  const drawing = { id: "d1", type: "rectangle", version: 1, isDeleted: false, link: null, x: 0, y: 0, width: 5, height: 5 };
  act(() => { h.props.onChange([...h.els, drawing], h.app); });
};

test("Close sends the guarded PATCH, removes the card at once, and Undo brings it back", async () => {
  open = [item("a"), item("b", { origin: "agent", source: { turn: 2 } })];
  await mount();
  expect(cardsShown()).toEqual(["a", "b"]);
  expect(screen.queryByRole("button", { name: /^Closed \(/ })).toBeNull();

  fireEvent.click(closeBtn("a title"));
  await waitFor(() => expect(cardsShown()).toEqual(["b"]));
  expect(screen.queryByRole("button", { name: "Close a title" })).toBeNull();
  await waitFor(() => expect(patches()).toHaveLength(1));
  expect(patches()[0].url).toBe(B + "/items/a");
  expect(JSON.parse(patches()[0].body)).toEqual({ closed: true });
  expect(patches()[0].headers["X-Void-Foundry"]).toBe("local");
  expect(await screen.findByText("Closed a title")).toBeTruthy();
  expect(screen.getByRole("button", { name: "Closed (1)" })).toBeTruthy();

  fireEvent.click(screen.getByRole("button", { name: "Undo" }));
  await waitFor(() => expect(cardsShown().sort()).toEqual(["a", "b"]));
  expect(JSON.parse(patches()[1].body)).toEqual({ closed: false });
  expect(screen.queryByText("Closed a title")).toBeNull();
  expect(screen.queryByRole("button", { name: /^Closed \(/ })).toBeNull();
});

test("the Closed toast goes away by itself after six seconds", async () => {
  open = [item("a")];
  await mount();
  vi.useFakeTimers({ shouldAdvanceTime: true });
  try {
    fireEvent.click(closeBtn("a title"));
    expect(screen.getByText("Closed a title")).toBeTruthy();
    act(() => { vi.advanceTimersByTime(5900); });
    expect(screen.getByText("Closed a title")).toBeTruthy();
    act(() => { vi.advanceTimersByTime(200); });
    expect(screen.queryByText("Closed a title")).toBeNull();
  } finally { vi.useRealTimers(); }
});

test("a failed close restores the card and shows an error", async () => {
  open = [item("a")];
  await mount();
  patchStatus = 500;
  fireEvent.click(closeBtn("a title"));
  expect(await screen.findByText("a title could not be closed.")).toBeTruthy();
  await waitFor(() => expect(cardsShown()).toEqual(["a"]));
  expect(screen.queryByText("Closed a title")).toBeNull();
  expect(screen.queryByRole("button", { name: /^Closed \(/ })).toBeNull();
});

test("Closed (N) counts closed cards from the board response and the list reopens them", async () => {
  open = [item("a")];
  closed = [item("z", { origin: "agent", kind: "code", source: { turn: 3 } }), item("y")];
  await mount();
  const button = screen.getByRole("button", { name: "Closed (2)" });
  expect(calls.some((c) => c.url === B + "/closed")).toBe(false); // fetched only when opened
  fireEvent.click(button);
  const list = await screen.findByRole("region", { name: "Closed items" });
  expect(calls.filter((c) => c.url === B + "/closed")[0].headers["X-Void-Foundry"]).toBe("local");
  const rows = await within(list).findAllByRole("listitem");
  expect(rows).toHaveLength(2);
  expect(rows[0].textContent).toContain("z title");
  // Layout is CSS-only (jsdom has none); this checks the hooks it relies on: a full-title tooltip and a Reopen button inside the closed list.
  expect(within(rows[0]).getByText("z title").getAttribute("title")).toBe("z title");
  expect(within(rows[0]).getByRole("button", { name: "Reopen z title" }).closest(".bd-closed-list")).not.toBeNull();
  expect(rows[0].textContent).toContain("Turn 3");
  expect(rows[0].textContent).toContain("Posted by agent");
  expect(rows[1].textContent).toContain("You");

  const pending = deferred();
  patchGate = pending.pending;
  const reopenZ = reopenBtn("z");
  fireEvent.click(reopenZ);
  fireEvent.click(reopenZ);
  await act(async () => { pending.release(); });
  await waitFor(() => expect(cardsShown().sort()).toEqual(["a", "z"]));
  expect(patches()).toHaveLength(1);
  expect(JSON.parse(patches()[0].body)).toEqual({ closed: false });
  expect(patches()[0].url).toBe(B + "/items/z");
  expect(screen.getByRole("button", { name: "Closed (1)" })).toBeTruthy();
  expect(within(list).queryByRole("button", { name: "Reopen z title" })).toBeNull();
  fireEvent.click(within(list).getByRole("button", { name: "Reopen y title" }));
  await waitFor(() => expect(cardsShown().sort()).toEqual(["a", "y", "z"]));
  expect(screen.queryByRole("button", { name: /^Closed \(/ })).toBeNull();
  expect(closedList()).toBeNull();
});

test("the enlarged view has one close control, and it only shrinks the card back", async () => {
  open = [item("a")];
  await mount();
  fireEvent.click(screen.getByRole("button", { name: "Enlarge a title" }));
  let dialog = await screen.findByRole("dialog", { name: "a title enlarged" });
  const closers = within(dialog).getAllByRole("button").filter((b) => /close/i.test(b.getAttribute("aria-label") ?? ""));
  expect(closers.map((b) => b.getAttribute("aria-label"))).toEqual(["Close"]); // no second control that closes the card
  expect(within(dialog).queryByRole("button", { name: "Close a title" })).toBeNull();
  fireEvent.click(closers[0]);
  await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
  expect(cardsShown()).toEqual(["a"]);       // the card is still on the board
  expect(patches()).toHaveLength(0);          // and nothing was closed on the server
  fireEvent.click(screen.getByRole("button", { name: "Enlarge a title" }));
  await screen.findByRole("dialog", { name: "a title enlarged" });
  fireEvent.keyDown(window, { key: "Escape" }); // Esc does the same
  await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
  expect(cardsShown()).toEqual(["a"]);
  expect(patches()).toHaveLength(0);
});

test("a poll does not bring a closed card back, even while the server still lists it", async () => {
  open = [item("a"), item("b")];
  await mount();
  const saving = deferred();
  const stale = deferred();
  getGate = stale.pending;
  await poll(); // a read snapshots both open cards and a zero count
  patchGate = saving.pending;
  fireEvent.click(closeBtn("a title"));
  await waitFor(() => expect(patches()).toHaveLength(1));
  expect(cardsShown()).toEqual(["b"]);
  await act(async () => { saving.release(); });
  expect(closed.map((i) => i.id)).toEqual(["a"]);
  await act(async () => { stale.release(); });
  expect(cardsShown()).toEqual(["b"]);
  expect(screen.getByRole("button", { name: "Closed (1)" })).toBeTruthy();
});

test("a poll removes a card closed elsewhere and keeps a closed auto item gone when its file changes", async () => {
  open = [item("a"), item("auto", { origin: "auto", source: { turn: 1, path: "x.md" }, kind: "document" })];
  await mount();
  expect(cardsShown()).toEqual(["a", "auto"]);
  // Closed in another window.
  closed = [open[1]]; open = [open[0]];
  await poll();
  await waitFor(() => expect(cardsShown()).toEqual(["a"]));
  expect(screen.getByRole("button", { name: "Closed (1)" })).toBeTruthy();
  // The file changes in a later turn: the server updates the closed item, which stays out of the board response.
  closed = [{ ...closed[0], content: { text: "v2" }, source: { turn: 2, path: "x.md" } }];
  await poll();
  expect(cardsShown()).toEqual(["a"]);
  // A new agent post arrives open and appears.
  open = [...open, item("c", { origin: "agent" })];
  await poll();
  await waitFor(() => expect(cardsShown().sort()).toEqual(["a", "c"]));
});

test("a card restored while a poll was in flight survives that poll\u2019s older answer", async () => {
  open = [item("a")];
  await mount();
  fireEvent.click(closeBtn("a title"));
  await screen.findByText("Closed a title");
  await waitFor(() => expect(closed).toHaveLength(1));
  // A poll starts now (the server lists no cards) and is held; Undo completes meanwhile.
  let release!: () => void;
  getGate = new Promise<void>((r) => { release = r; });
  await poll();
  await click(undoBtn());
  expect(cardsShown()).toEqual(["a"]);
  await act(async () => { release(); });
  expect(cardsShown()).toEqual(["a"]);
});

test("items hidden before Minimize existed stay restorable next to Close", async () => {
  open = [item("a", { hidden: true })];
  await mount();
  expect(cardsShown()).toEqual([]);
  fireEvent.click(await screen.findByRole("button", { name: "Show hidden (1)" }));
  fireEvent.click(screen.getByRole("button", { name: "Show a title" }));
  await waitFor(() => expect(cardsShown()).toEqual(["a"]));
  await waitFor(() => expect(patches().map((c) => JSON.parse(c.body))).toEqual([{ hidden: false }]));
  expect(screen.queryByRole("button", { name: /^Closed \(/ })).toBeNull();
  // Close sits after Minimize in the header, and there is no Hide.
  const buttons = within(document.querySelector(".bd-titlebar") as HTMLElement).getAllByRole("button").map((b) => b.getAttribute("aria-label"));
  expect(buttons.slice(-2)).toEqual(["Minimize a title", "Close a title"]);
  expect(buttons.some((b) => /^Hide /.test(b ?? ""))).toBe(false);
});

test("the scene save never includes cards, closed or open, and sends nothing for a close", async () => {
  open = [item("a"), item("b")];
  await mount();
  fireEvent.click(closeBtn("a title"));
  await waitFor(() => expect(cardsShown()).toEqual(["b"]));
  draw();
  await waitFor(() => expect(calls.some((c) => c.method === "PUT")).toBe(true));
  const saved = JSON.parse(calls.find((c) => c.method === "PUT")!.body);
  expect(saved.scene.map((e: any) => e.id)).toEqual(["d1"]);
  expect(JSON.stringify(saved)).not.toContain("foundry://item/");
  // The closed card's element is deleted in the scene and did not turn into a hide patch.
  expect(patches().map((c) => JSON.parse(c.body))).toEqual([{ closed: true }]);
});

test("an open Closed list refreshes after Close and Undo and ignores superseded replies", async () => {
  open = [item("a")];
  closed = [item("z")];
  await mount();
  await click(screen.getByRole("button", { name: "Closed (1)" }));
  expect(reopenBtn("z")).toBeTruthy();

  const afterClose = deferred();
  closedGate = afterClose.pending;
  await click(closeBtn("a title"));
  const requestedAfterClose = calls.filter((c) => c.url === B + "/closed").length;
  await click(undoBtn());
  const requestedAfterUndo = calls.filter((c) => c.url === B + "/closed").length;
  await act(async () => { afterClose.release(); });

  expect(requestedAfterClose).toBe(2);
  expect(requestedAfterUndo).toBe(3);
  expect(reopenBtn("z")).toBeTruthy();
  expect(screen.queryByRole("button", { name: "Reopen a title" })).toBeNull();

  await click(closeBtn("a title"));
  expect(reopenBtn("a")).toBeTruthy();
  await click(reopenBtn("z"));
  await click(undoBtn());
  expect(closedList()).toBeNull();
});

test("Undo and Reopen for the same card send one write and decrement the count once", async () => {
  open = [item("a")];
  closed = [item("z")];
  await mount();
  await click(closeBtn("a title"));
  await click(screen.getByRole("button", { name: "Closed (2)" }));

  const pending = deferred();
  patchGate = pending.pending;
  const reopenA = reopenBtn("a");
  fireEvent.click(reopenA);
  await click(undoBtn());
  await act(async () => { pending.release(); });

  expect(cardsShown()).toEqual(["a"]);
  expect(patches()).toHaveLength(2);
  expect(screen.getByRole("button", { name: "Closed (1)" })).toBeTruthy();
  expect(reopenBtn("z")).toBeTruthy();
});

test("a scene conflict reload cannot restore a card a newer poll removed", async () => {
  open = [item("a"), item("b")];
  await mount();
  vi.useFakeTimers();
  try {
    const stale = deferred();
    sceneConflict = true;
    getGate = stale.pending;
    draw();
    await advance(800);
    expect(getGate).toBeNull();
    closed = [open[0]];
    open = [open[1]];
    await poll();
    expect(cardsShown()).toEqual(["b"]);
    await act(async () => { stale.release(); });
    expect(cardsShown()).toEqual(["b"]);
    expect(screen.getByRole("button", { name: "Closed (1)" })).toBeTruthy();
    expect(calls.filter((c) => c.method === "PUT")).toHaveLength(2);
  } finally { vi.useRealTimers(); }
});

test("a drag queued before Close rides with it and Undo restores the new position", async () => {
  open = [item("a")];
  await mount();
  vi.useFakeTimers();
  try {
    move("a", 150);
    await click(closeBtn("a title"));
    await advance(400);
    expect(patches().map((c) => JSON.parse(c.body))).toEqual([{ x: 150, closed: true }]);
    await click(undoBtn());
    expect(h.els.find((el) => el.id === "item-a" && !el.isDeleted)?.x).toBe(150);
  } finally { vi.useRealTimers(); }
});

test("Close waits for a sent edit and preserves geometry from the later queued drag", async () => {
  open = [item("a")];
  await mount();
  vi.useFakeTimers();
  try {
    const sentEdit = deferred();
    patchGate = sentEdit.pending;
    move("a", 150);
    await advance(400);
    expect(patches().map((c) => JSON.parse(c.body))).toEqual([{ x: 150 }]);

    move("a", 250);
    await click(closeBtn("a title"));
    const beforeEditSettles = patches().length;
    expect(cardsShown()).toEqual([]);
    await act(async () => { sentEdit.release(); });
    await advance(400);
    expect(beforeEditSettles).toBe(1);
    expect(patches().map((c) => JSON.parse(c.body))).toEqual([{ x: 150 }, { x: 250, closed: true }]);
    await click(undoBtn());
    expect(h.els.find((el) => el.id === "item-a" && !el.isDeleted)?.x).toBe(250);
  } finally { vi.useRealTimers(); }
});
