// Card buttons, layers and the board background (T-BOARD-FX). Excalidraw is the same thin fake as board-close.test.tsx:
// real dragging, the look of the grid and the real properties panel are not covered.
import { afterAll, afterEach, beforeAll, beforeEach, expect, test, vi } from "vitest";
import { act, cleanup, configure, fireEvent, render, screen, waitFor, within } from "@testing-library/react";

const h = vi.hoisted(() => ({
  ready: false, props: null as any, els: [] as any[], force: () => {},
  app: { scrollX: 0, scrollY: 0, zoom: { value: 1 }, width: 1000, height: 600, selectedElementIds: {} as Record<string, boolean> },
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
      if (typeof patch.text === "string") { // a note edit: the server rewrites content.text and a title taken from the first line
        const row0 = [...open, ...closed].find((i) => i.id === id);
        if (row0) {
          const noteTitle = (text: string) => text.split("\n")[0].slice(0, 60) || "Note";
          if (row0.title === noteTitle(row0.content.text)) patch.title = noteTitle(patch.text);
          patch.content = { ...row0.content, text: patch.text };
          delete patch.text;
        }
      }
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

const cardsShown = () => h.els.filter((e: any) => !e.isDeleted && e.link).map((e: any) => e.link.replace("foundry://item/", ""));

const chosen = (ids: string[]) => act(() => { h.app = { ...h.app, selectedElementIds: Object.fromEntries(ids.map((i) => [i, true])) }; h.props.onChange(h.els, h.app); });
const bodyShown = (id: string) => !!screen.queryByText(id + " text");

test("Minimize collapses a card to its header in place, saves its height, and Expand brings the old height back", async () => {
  localStorage.clear();
  open = [item("a"), item("b")];
  await mount();
  expect(screen.queryByRole("button", { name: /^Hide / })).toBeNull();
  fireEvent.click(screen.getByRole("button", { name: "Minimize a title" }));
  await waitFor(() => expect(bodyShown("a")).toBe(false));
  expect(screen.getByText("a title")).toBeTruthy();
  expect(bodyShown("b")).toBe(true);
  expect(cardsShown()).toEqual(["a", "b"]); // still on the board
  const el = h.els.find((e: any) => e.id === "item-a");
  expect(el).toMatchObject({ x: 10, y: 20, height: 40, isDeleted: false });
  await waitFor(() => expect(patches().map((c) => JSON.parse(c.body))).toEqual([{ height: 40 }]));
  fireEvent.click(screen.getByRole("button", { name: "Expand a title" }));
  await waitFor(() => expect(bodyShown("a")).toBe(true));
  expect(h.els.find((e: any) => e.id === "item-a").height).toBe(200);
  await waitFor(() => expect(patches().map((c) => JSON.parse(c.body)).pop()).toEqual({ height: 200 }));
});

test("a minimized card is still minimized after the board loads again, and a double-click on its header expands it", async () => {
  localStorage.setItem("vf.board.restore.s", JSON.stringify({ a: 320 }));
  open = [item("a", { x: 10, y: 20, height: 40 })];
  await mount();
  expect(bodyShown("a")).toBe(false);
  expect(screen.getByRole("button", { name: "Expand a title" })).toBeTruthy();
  fireEvent.doubleClick(document.querySelector(".bd-titlebar") as HTMLElement, { clientX: 20, clientY: 30 });
  await waitFor(() => expect(bodyShown("a")).toBe(true));
  expect(screen.queryByRole("dialog")).toBeNull(); // it expanded; it did not open the enlarged view
  expect(h.els.find((e: any) => e.id === "item-a").height).toBe(320);
  localStorage.clear();
});

test("layer menu: front, forward, backward and back reorder the cards and save each z", async () => {
  open = [item("a", { z: 0 }), item("b", { z: 1 }), item("c", { z: 2 }), item("n", { z: 3, kind: "note" })];
  await mount();
  const choose = async (card: string, name: string) => {
    fireEvent.click(document.querySelector(`[data-item-id="${card}"] .bd-grip`) as HTMLElement);
    fireEvent.click(await screen.findByRole("menuitem", { name }));
    await waitFor(() => expect(screen.queryByRole("menu")).toBeNull());
  };
  expect(cardsShown()).toEqual(["a", "b", "c", "n"]);
  await choose("a", "Bring to front");
  await waitFor(() => expect(cardsShown()).toEqual(["b", "c", "n", "a"]));
  await choose("a", "Send backward");
  await waitFor(() => expect(cardsShown()).toEqual(["b", "c", "a", "n"]));
  await choose("b", "Bring forward");
  await waitFor(() => expect(cardsShown()).toEqual(["c", "b", "a", "n"]));
  await choose("n", "Send to back");
  await waitFor(() => expect(cardsShown()).toEqual(["n", "c", "b", "a"]));
  // Every type of card has the control: the note is one of them, and the stack is saved as z.
  await waitFor(() => expect(open.map((i) => [i.id, i.z]).sort()).toEqual([["a", 3], ["b", 2], ["c", 1], ["n", 0]]));
});

test("the layer menu also opens from a right-click on the header, and Escape closes it", async () => {
  open = [item("a"), item("b")];
  await mount();
  fireEvent.contextMenu(document.querySelector(".bd-titlebar") as HTMLElement, { clientX: 5, clientY: 5 });
  expect(await screen.findByRole("menu")).toBeTruthy();
  expect(screen.getAllByRole("menuitem").map((m) => m.textContent)).toEqual(["Bring to front", "Bring forward", "Send backward", "Send to back"]);
  fireEvent.keyDown(window, { key: "Escape" });
  await waitFor(() => expect(screen.queryByRole("menu")).toBeNull());
});

test("selecting a card, or pressing on it, brings it to the front and saves the order; the top card causes no change", async () => {
  open = [item("a", { z: 0 }), item("b", { z: 1 }), item("c", { z: 2 })];
  await mount();
  await chosen(["item-a"]);
  await waitFor(() => expect(cardsShown()).toEqual(["b", "c", "a"]));
  await waitFor(() => expect(open.find((i) => i.id === "a").z).toBe(2));
  const before = patches().length;
  await chosen(["item-a"]); // already on top
  await new Promise((r) => setTimeout(r, 50));
  expect(patches().length).toBe(before);
  await chosen([]);
  fireEvent.pointerDown(document.querySelector('[data-item-id="b"]') as HTMLElement);
  await waitFor(() => expect(cardsShown()).toEqual(["c", "a", "b"]));
});

test("the order survives a reload: cards load in the z the server holds", async () => {
  open = [item("a", { z: 5 }), item("b", { z: 1 }), item("c", { z: 3 })];
  await mount();
  expect(cardsShown()).toEqual(["b", "c", "a"]);
});

test("the effect layer takes no pointer events, follows the board's pan and zoom, and glows near the pointer", async () => {
  (window as any).requestAnimationFrame = (f: () => void) => { f(); return 1; };
  open = [item("a")];
  await mount();
  const fx = screen.getByTestId("board-fx");
  expect(fx.style.pointerEvents).toBe("none");
  expect((fx.firstElementChild as HTMLElement).style.pointerEvents).toBe("none");
  expect(fx.classList.contains("bd-fx-static")).toBe(false);
  act(() => { h.app = { ...h.app, scrollX: -30, scrollY: 10, zoom: { value: 2 } }; h.props.onChange(h.els, h.app); });
  expect(fx.style.getPropertyValue("--bd-z")).toBe("2");
  expect(fx.style.getPropertyValue("--bd-sx")).toBe("-60px");
  expect(fx.style.getPropertyValue("--bd-sy")).toBe("20px");
  const root = document.querySelector(".bd-root") as HTMLElement;
  fireEvent(root, new MouseEvent("pointermove", { clientX: 100, clientY: 80, bubbles: true }));
  expect(fx.style.getPropertyValue("--bd-glow")).toBe("1");
  expect(fx.style.getPropertyValue("--bd-mx")).toBe("100px");
  fireEvent.pointerLeave(root);
  expect(fx.style.getPropertyValue("--bd-glow")).toBe("0");
  h.app = { ...h.app, scrollX: 0, scrollY: 0, zoom: { value: 1 } };
  delete (window as any).matchMedia; delete (window as any).requestAnimationFrame;
});

test("with reduced motion the grid is static: no glow follows the pointer", async () => {
  const mq = { matches: true, addEventListener: () => {}, removeEventListener: () => {} };
  (window as any).matchMedia = () => mq;
  (window as any).requestAnimationFrame = (f: () => void) => { f(); return 1; };
  open = [item("a")];
  await mount();
  const fx = screen.getByTestId("board-fx");
  expect(fx.classList.contains("bd-fx-static")).toBe(true);
  expect(fx.style.pointerEvents).toBe("none");
  fireEvent(document.querySelector(".bd-root") as HTMLElement, new MouseEvent("pointermove", { clientX: 100, clientY: 80, bubbles: true }));
  expect(fx.style.getPropertyValue("--bd-glow")).toBe("");
  delete (window as any).matchMedia; delete (window as any).requestAnimationFrame;
});

test("the properties panel is hidden for a selection of only cards and shown for shapes", async () => {
  open = [item("a"), item("b")];
  await mount();
  const root = document.querySelector(".bd-root") as HTMLElement;
  h.els = [...h.els, { id: "s1", type: "rectangle", version: 1, versionNonce: 1, index: "a0", isDeleted: false, link: null, x: 0, y: 0, width: 5, height: 5 }];
  expect(root.classList.contains("bd-cards-only")).toBe(false);
  await chosen(["item-a"]);
  expect(root.classList.contains("bd-cards-only")).toBe(true);
  await chosen(["item-a", "item-b"]);
  expect(root.classList.contains("bd-cards-only")).toBe(true);
  await chosen(["s1"]);
  expect(root.classList.contains("bd-cards-only")).toBe(false);
  await chosen(["item-a", "s1"]);
  expect(root.classList.contains("bd-cards-only")).toBe(false);
  await chosen([]);
  expect(root.classList.contains("bd-cards-only")).toBe(false);
});

test("the title keeps room (ellipsis, full text in a tooltip) and the layer menu opens from the drag handle", async () => {
  open = [item("a", { title: "A rather long note title that cannot fit" })];
  await mount();
  const title = document.querySelector(".bd-titlebar .bd-title") as HTMLElement;
  expect(title.textContent).toBe("A rather long note title that cannot fit");
  expect(title.getAttribute("title")).toBe("A rather long note title that cannot fit");
  expect(screen.queryByRole("button", { name: /^Layer order of/ })).toBeNull(); // no extra header button
  fireEvent.click(screen.getByRole("img", { name: /^Drag .* to the chat$/ }));
  const menu = await screen.findByRole("menu");
  expect(within(menu).getAllByRole("menuitem")).toHaveLength(4);
});

const noteBody = () => document.querySelector(".bd-note") as HTMLElement;
const editNote = async () => {
  fireEvent.doubleClick(noteBody());
  return (await screen.findByRole("textbox", { name: "Edit note" })) as HTMLTextAreaElement;
};

test("Ctrl+Enter saves a note and an older board poll cannot restore its old title or text", async () => {
  open = [item("a", { title: "Old title", content: { text: "Old title\nOld body" } })];
  await mount();
  const poll = () => act(async () => { document.dispatchEvent(new Event("visibilitychange")); });
  let release!: () => void;
  getGate = new Promise<void>((resolve) => { release = resolve; });
  try {
    await poll();
    expect(getGate).toBeNull();
    const box = await editNote();
    expect(box.value).toBe("Old title\nOld body");
    const text = "New title\nNew body";
    fireEvent.change(box, { target: { value: text } });
    fireEvent.keyDown(box, { key: "Enter", ctrlKey: true });
    await waitFor(() => expect(screen.queryByRole("textbox", { name: "Edit note" })).toBeNull());
    const expectSavedNote = () => {
      expect(screen.getByRole("button", { name: "Minimize New title" })).toBeTruthy();
      expect(noteBody().textContent).toBe(text);
    };
    expectSavedNote();
    expect(patches().map((c) => JSON.parse(c.body))).toEqual([{ text }]);

    await act(async () => { release(); });
    expectSavedNote();

    open = [...open, item("b")];
    await poll();
    expect(screen.getByText("b text")).toBeTruthy();
    expectSavedNote();
  } finally {
    await act(async () => { release(); });
  }
});

test("leaving the box saves, Cmd+Enter saves, and an unchanged note saves nothing", async () => {
  open = [item("a")];
  await mount();
  let box = await editNote();
  fireEvent.blur(box);
  await waitFor(() => expect(screen.queryByRole("textbox", { name: "Edit note" })).toBeNull());
  expect(patches()).toHaveLength(0);
  box = await editNote();
  fireEvent.change(box, { target: { value: "by blur" } });
  fireEvent.blur(box);
  await waitFor(() => expect(screen.getByText("by blur")).toBeTruthy());
  box = await editNote();
  fireEvent.change(box, { target: { value: "by cmd" } });
  fireEvent.keyDown(box, { key: "Enter", metaKey: true });
  await waitFor(() => expect(screen.getByText("by cmd")).toBeTruthy());
  expect(patches().map((c) => JSON.parse(c.body))).toEqual([{ text: "by blur" }, { text: "by cmd" }]);
});

test("Esc cancels the edit: the old text stays and nothing is saved, even though the box loses focus", async () => {
  open = [item("a")];
  await mount();
  const box = await editNote();
  fireEvent.change(box, { target: { value: "never saved" } });
  fireEvent.keyDown(box, { key: "Escape" });
  fireEvent.blur(box);
  await waitFor(() => expect(screen.queryByRole("textbox", { name: "Edit note" })).toBeNull());
  expect(screen.getByText("a text")).toBeTruthy();
  await new Promise((r) => setTimeout(r, 50));
  expect(patches()).toHaveLength(0);
});

test("while editing, keys never reach the whiteboard (letters, Delete, Backspace, Esc, shortcuts)", async () => {
  open = [item("a")];
  await mount();
  const seen: string[] = [];
  const spy = (e: KeyboardEvent) => seen.push(e.key);
  document.addEventListener("keydown", spy);
  document.addEventListener("keyup", spy);
  fireEvent.keyDown(document.body, { key: "r" });
  expect(seen).toEqual(["r"]); // the listener works
  seen.length = 0;
  const box = await editNote();
  for (const key of ["r", "Delete", "Backspace", "Escape", "z"]) { fireEvent.keyDown(box, { key }); fireEvent.keyUp(box, { key }); }
  fireEvent.keyDown(box, { key: "z", ctrlKey: true });
  expect(seen).toEqual([]);
  document.removeEventListener("keydown", spy);
  document.removeEventListener("keyup", spy);
});

test("a failed save shows an error inline and keeps the text for another try", async () => {
  open = [item("a")];
  await mount();
  const box = await editNote();
  fireEvent.change(box, { target: { value: "keep me" } });
  patchStatus = 500;
  fireEvent.keyDown(box, { key: "Enter", ctrlKey: true });
  expect((await screen.findByRole("alert")).textContent).toMatch(/could not be saved/);
  expect((screen.getByRole("textbox", { name: "Edit note" }) as HTMLTextAreaElement).value).toBe("keep me");
  patchStatus = 200;
  fireEvent.keyDown(screen.getByRole("textbox", { name: "Edit note" }), { key: "Enter", ctrlKey: true });
  await waitFor(() => expect(screen.queryByRole("textbox", { name: "Edit note" })).toBeNull());
  expect(screen.getByText("keep me")).toBeTruthy();
});

test("only notes are editable: a document card has no edit box", async () => {
  open = [item("d", { kind: "document", content: { text: "doc words" } })];
  await mount();
  fireEvent.doubleClick(screen.getByText("doc words"));
  expect(screen.queryByRole("textbox", { name: "Edit note" })).toBeNull();
});
