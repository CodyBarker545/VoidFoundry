import { afterAll, afterEach, beforeAll, beforeEach, expect, test, vi } from "vitest";
// @ts-expect-error: the frontend has no Node types; the test runner does
import { readFileSync } from "node:fs";
import { act, cleanup, configure, fireEvent, render, screen, waitFor } from "@testing-library/react";

// Overlapping cards (T-BOARD-FILES): a card's body, buttons and iframe (a PDF) take the pointer themselves, so where a card lies under
// another they would swallow the press meant for the top card. Board clips each card to the part no higher card covers, from the
// scene's geometry and order alone (no pointer event is involved: an iframe never reports the pointer). jsdom does no hit-testing, so
// what is checked is the clip, not the browser's pointer routing. Same thin Excalidraw fake as board-close.test.tsx.
const h = vi.hoisted(() => ({
  ready: false, props: null as any, els: [] as any[], force: () => {}, nativeMenus: 0,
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
      <canvas data-testid="drawing" onContextMenu={() => { h.nativeMenus++; }} />
      {props.children}
    </div>;
  };
  return {
    Excalidraw, MainMenu, CaptureUpdateAction: { IMMEDIATELY: "i", NEVER: "n" },
    convertToExcalidrawElements: (list: any[]) => list.map((s) => ({ version: 1, isDeleted: false, link: null, ...s })),
    viewportCoordsToSceneCoords: ({ clientX, clientY }: any) => ({ x: clientX, y: clientY }),
  };
});
vi.mock("@git-diff-view/react", () => ({ DiffModeEnum: { Split: 1, Unified: 4 }, DiffView: () => null }));
vi.mock("@git-diff-view/react/styles/diff-view.css", () => ({}));
vi.mock("@google/model-viewer", () => ({ ModelViewerElement: {} }));

configure({ asyncUtilTimeout: 5000 });
vi.setConfig({ testTimeout: 20_000 });

import Board, { clipPath, coveredBy } from "../src/board/Board";
import { LayerMenu } from "../src/board/viewers";
import { ReferenceProvider } from "../src/shell/reference";

const B = "/api/projects/p/sessions/s/board";
const note = (id: string, x: number, z: number, extra: Record<string, unknown> = {}) => ({
  id, kind: "note", title: id + " title", origin: "human", source: {}, content: { text: id + " text" },
  x, y: 20, width: 300, height: 200, z, hidden: false, created_at: "2026-12-19T10:00:0" + z, updated_at: "", ...extra,
});
let open: any[] = [];
const readPdfBytes = vi.fn(async () => new TextEncoder().encode("%PDF-1.4").buffer);
const res = (status: number, data: unknown = {}) => ({ ok: status < 300, status, json: async () => data, text: async () => "", blob: async () => new Blob() });

beforeAll(() => {
  vi.stubGlobal("fetch", async (url: string, init: any = {}) => {
    const method = init.method ?? "GET";
    if (url === B && method === "GET") return res(200, { scene: [], viewport: null, revision: 1, items: [...open], closed_count: 0 });
    if (url === B + "/scene" && method === "PUT") return res(200, { revision: 2 });
    if (url.startsWith(B + "/items/") && method === "PATCH") return res(200, { ...open.find((i) => url.endsWith("/" + i.id)), ...JSON.parse(init.body) });
    if (url.includes("/uploads/")) return { ...res(200), arrayBuffer: readPdfBytes };
    throw new Error("Unexpected request " + method + " " + url);
  });
});
afterAll(() => vi.unstubAllGlobals());
beforeEach(() => { open = []; });
afterEach(() => cleanup());

async function mount() {
  h.ready = false;
  render(<ReferenceProvider><Board projectId="p" sessionId="s" live /></ReferenceProvider>);
  await screen.findByTestId("canvas");
  await waitFor(() => expect(h.ready).toBe(true));
}
const card = (id: string) => document.querySelector(`.bd-card[data-item-id="${id}"]`) as HTMLElement;
const covered = (id: string) => card(id).hasAttribute("data-covered");

test("clipPath keeps the uncovered part of a card as disjoint pieces", () => {
  expect(coveredBy({ x: 10, y: 20, width: 300, height: 200 }, [{ x: 150, y: 20, width: 300, height: 200 }, { x: 500, y: 0, width: 5, height: 5 }]))
    .toEqual([[140, 0, 160, 200]]);
  expect(clipPath(300, 200, [[140, 0, 160, 200]])).toBe('path("M0 0h140v200h-140z")');
  expect(clipPath(100, 100, [[0, 0, 100, 100]])).toBe('path("M0 0z")');          // fully covered: nothing can be hit
  const two = clipPath(100, 100, [[0, 0, 50, 100], [25, 0, 50, 100]]);                  // overlapping holes are not filled in again
  expect(two).toBe('path("M75 0h25v100h-25z")');
});

test("a covered PDF card is inert without clipping before and after its iframe mounts", async () => {
  let finishPdf!: (bytes: ArrayBuffer) => void;
  const pendingBytes = new Promise<ArrayBuffer>((resolve) => { finishPdf = resolve; });
  readPdfBytes.mockClear().mockReturnValueOnce(pendingBytes);
  open = [note("low", 10, 0, { kind: "document", content: { upload: "a".repeat(64), media_type: "application/pdf", name: "check.pdf", bytes: 5 } }), note("high", 150, 1)];
  const expectCoveredPdf = () => {
    expect(card("low").hasAttribute("data-covered-whole")).toBe(true);
    expect(card("low").style.getPropertyValue("clip-path")).toBe("");
    expect(covered("low")).toBe(false);
  };
  try {
    await mount();
    expect(h.els.filter((e: any) => e.link).map((e: any) => e.link.replace("foundry://item/", ""))).toEqual(["low", "high"]); // high is on top
    await waitFor(() => expect(readPdfBytes).toHaveBeenCalledOnce());
    expect(card("low").querySelector("iframe.bd-pdf")).toBeNull();
    await waitFor(expectCoveredPdf);
  } finally {
    finishPdf(new TextEncoder().encode("%PDF-1.4").buffer);
  }
  await waitFor(() => expect(card("low").querySelector("iframe.bd-pdf")).toBeTruthy());
  expectCoveredPdf();
  expect(card("high").hasAttribute("data-covered-whole") || covered("high")).toBe(false); // the top card gets the press anywhere
  // moved clear: the PDF card is whole again (and, having no clip ever, was never made to repaint)
  act(() => { h.els = h.els.map((e: any) => e.link?.endsWith("high") ? { ...e, x: 900, version: e.version + 1 } : e); h.force(); h.props.onChange(h.els, h.app); });
  await waitFor(() => expect(card("low").hasAttribute("data-covered-whole")).toBe(false));
  expect(card("low").querySelector("iframe.bd-pdf")).toBeTruthy();
});

test("a card without an iframe is clipped to its uncovered part", async () => {
  open = [note("low", 10, 0), note("high", 150, 1)];
  await mount();
  await waitFor(() => expect(covered("low")).toBe(true));
  expect(covered("high")).toBe(false);
  expect(card("low").dataset.coveredKey).toBe("140,0,160,200@300x200"); // low spans x 10..310, high starts at 150
  expect(card("low").hasAttribute("data-covered-whole")).toBe(false);
});

test("a card that overlaps nothing is not clipped, and moving the top card away frees the lower one", async () => {
  open = [note("low", 10, 0), note("far", 900, 1)];
  await mount();
  expect(covered("low")).toBe(false);
  expect(covered("far")).toBe(false);
  act(() => { // drag "far" onto "low" the way Excalidraw reports it: new element geometry, then onChange
    h.els = h.els.map((e: any) => e.link?.endsWith("far") ? { ...e, x: 100, version: e.version + 1 } : e);
    h.force();
    h.props.onChange(h.els, h.app);
  });
  await waitFor(() => expect(covered("low")).toBe(true));
  act(() => { h.els = h.els.map((e: any) => e.link?.endsWith("far") ? { ...e, x: 900, version: e.version + 1 } : e); h.force(); h.props.onChange(h.els, h.app); });
  await waitFor(() => expect(covered("low")).toBe(false));
});

test("sending a card to the front swaps which card is clipped", async () => {
  open = [note("low", 10, 0), note("high", 150, 1)];
  await mount();
  await waitFor(() => expect(covered("low")).toBe(true));
  act(() => { fireEvent.contextMenu(card("low").querySelector(".bd-titlebar")!, { clientX: 20, clientY: 30 }); });
  fireEvent.click(await screen.findByRole("menuitem", { name: "Bring to front" }));
  await waitFor(() => expect(h.els.filter((e: any) => e.link).map((e: any) => e.link.replace("foundry://item/", ""))).toEqual(["high", "low"]));
  await waitFor(() => { expect(covered("high")).toBe(true); expect(covered("low")).toBe(false); });
});

// Change one card's element the way Excalidraw reports a resize: new geometry, then onChange.
const resize = (id: string, geometry: Record<string, number>) => act(() => {
  h.els = h.els.map((e: any) => e.link?.endsWith("/" + id) ? { ...e, ...geometry, version: e.version + 1 } : e);
  h.force();
  h.props.onChange(h.els, h.app);
});

test("resizing a covered card redraws its clip, also when the overlap itself does not change", async () => {
  open = [note("low", 10, 0), note("high", 150, 1)];
  await mount();
  await waitFor(() => expect(card("low").style.clipPath).toBe('path("M0 0h140v200h-140z")'));
  resize("low", { height: 400 }); // the overlap stays 140,0,160,200: only the card grew
  await waitFor(() => expect(card("low").style.clipPath).toBe('path("M0 200h300v200h-300zM0 0h140v200h-140z")'));
  resize("low", { width: 600, height: 200 }); // wider than the card on top: the part right of it is usable too
  await waitFor(() => expect(card("low").style.clipPath).toBe('path("M0 0h140v200h-140zM440 0h160v200h-160z")'));
});

test("a burst of changes keeps one cover check pending, and unmounting drops it", async () => {
  open = [note("low", 10, 0), note("high", 150, 1)];
  await mount();
  await act(() => new Promise((r) => setTimeout(r, 300))); // the mount's own timers are done
  vi.useFakeTimers();
  try {
    act(() => { for (let i = 0; i < 5; i++) h.props.onChange(h.els, h.app); });
    expect(vi.getTimerCount()).toBe(1);
    cleanup();
    expect(vi.getTimerCount()).toBe(0);
  } finally {
    vi.useRealTimers();
  }
});

const order = () => h.els.filter((e: any) => e.link).map((e: any) => e.link.replace("foundry://item/", ""));
const tick = () => act(() => new Promise((r) => setTimeout(r, 30))); // lets a deferred bring-to-front run
const select = (...ids: string[]) => act(() => {
  h.app = { ...h.app, selectedElementIds: Object.fromEntries(ids.map((i) => ["item-" + i, true])) } as typeof h.app;
  h.props.onChange(h.els, h.app);
});
/** jsdom has no canvas Excalidraw: a bare one inside the board stands in for the drawing surface. */
const boardCanvas = () => document.querySelector(".bd-root")!.appendChild(document.createElement("canvas"));
/** jsdom has no PointerEvent: a MouseEvent of that name carries the button and position. */
const press = (target: Element, clientX = 0, clientY = 0) =>
  fireEvent(target, new MouseEvent("pointerdown", { bubbles: true, button: 0, clientX, clientY }));
const layer = async (id: string, name: string) => {
  fireEvent.click(card(id).querySelector(".bd-grip")!);
  fireEvent.click(await screen.findByRole("menuitem", { name }));
  await tick();
};

test("a selected card can be sent back and stays there until it is pressed or picked again", async () => {
  open = [note("low", 10, 0), note("high", 150, 1)];
  await mount();
  const canvas = boardCanvas();
  try {
    await select("low");
    await waitFor(() => expect(order()).toEqual(["high", "low"])); // picking a card brings it to the front
    for (const op of ["Send to back", "Send backward"]) {
      await layer("low", op);
      expect(order()).toEqual(["low", "high"]); // still selected, and it stays down
      await select("low"); // any further change with the same selection
      await tick();
      expect(order()).toEqual(["low", "high"]);
      press(canvas, 900, 500); // a press elsewhere is not on the card
      fireEvent.pointerUp(canvas);
      await tick();
      expect(order()).toEqual(["low", "high"]);
      press(canvas, 40, 30); // pressed again (to drag or resize it)
      fireEvent.pointerUp(canvas);
      await waitFor(() => expect(order()).toEqual(["high", "low"]));
    }
    await layer("low", "Send to back");
    await select();
    await select("low"); // newly picked
    await waitFor(() => expect(order()).toEqual(["high", "low"]));
  } finally {
    h.app = { scrollX: 0, scrollY: 0, zoom: { value: 1 }, width: 1000, height: 600 };
  }
});

test("while a press that began on the canvas is held, the board is marked so card iframes ignore the pointer", async () => {
  open = [note("low", 10, 0)];
  await mount();
  const canvas = boardCanvas();
  const root = document.querySelector(".bd-root") as HTMLElement;
  const held = () => root.hasAttribute("data-pressing");
  const ends = [
    () => fireEvent.pointerUp(document.body),
    () => fireEvent.pointerCancel(document.body),
    () => fireEvent(canvas, new Event("lostpointercapture", { bubbles: true })),
    () => fireEvent.blur(window),
  ];
  for (const end of ends) {
    press(canvas);
    expect(held()).toBe(true);
    end();
    expect(held()).toBe(false);
  }
  press(card("low").querySelector(".bd-body")!); // a press inside a card is the card's own
  expect(held()).toBe(false);
  expect(readFileSync("src/board/board.css", "utf8")).toContain(".bd-root[data-pressing] .bd-card iframe { pointer-events: none; }");
});

const pointer = (target: Element, type: string, pointerId: number) => {
  const event = new MouseEvent(type, { bubbles: true, button: 0 });
  Object.defineProperty(event, "pointerId", { value: pointerId });
  fireEvent(target, event);
};

test("only the pointer that started a canvas press releases it; a window blur always does", async () => {
  open = [note("low", 10, 0)];
  await mount();
  const canvas = boardCanvas();
  const root = document.querySelector(".bd-root") as HTMLElement;
  const held = () => root.hasAttribute("data-pressing");
  for (const type of ["pointerup", "pointercancel", "lostpointercapture"]) {
    pointer(canvas, "pointerdown", 1);
    pointer(document.body, type, 2);
    expect(held()).toBe(true);
    pointer(canvas, type, 1);
    expect(held()).toBe(false);
  }
  pointer(canvas, "pointerdown", 1);
  pointer(canvas, "pointerdown", 2); // a second finger does not take the press over
  pointer(document.body, "pointerup", 2);
  expect(held()).toBe(true);
  pointer(document.body, "pointerup", 1);
  expect(held()).toBe(false);
  pointer(canvas, "pointerdown", 1);
  fireEvent.blur(window);
  expect(held()).toBe(false);
  pointer(canvas, "pointerdown", 3); // after a release, any pointer can start the next press
  expect(held()).toBe(true);
  pointer(document.body, "pointerup", 3);
  expect(held()).toBe(false);
});

const drawing = () => screen.getByTestId("drawing");
const choose = async (name: string) => {
  const entry = await screen.findByRole("menuitem", { name });
  press(entry);
  await tick();
  fireEvent.click(entry);
  await tick();
};
const three = () => [note("a", 10, 0), note("b", 60, 1), note("c", 110, 2)];

test("the grip takes the pointer unless the whole card is covered", () => {
  const css = readFileSync("src/board/board.css", "utf8");
  expect(css).toMatch(/^\.bd-grip \{[^}]*pointer-events: auto;/m);
  expect(css).toContain(".bd-card[data-covered-whole] .bd-grip { pointer-events: none; }"); // more specific, so it still wins
});

test("using the grip and the layer menu does not bring the card forward first", async () => {
  open = three();
  await mount();
  press(card("b").querySelector(".bd-grip svg")!);
  await tick();
  expect(order()).toEqual(["a", "b", "c"]);
  fireEvent.click(card("b").querySelector(".bd-grip")!);
  await choose("Send backward");
  expect(order()).toEqual(["b", "a", "c"]); // one below where it was
  fireEvent(card("a").querySelector(".bd-titlebar")!, new MouseEvent("pointerdown", { bubbles: true, button: 2 }));
  await tick();
  expect(order()).toEqual(["b", "a", "c"]);
});

test("a right-click on a card opens that card's layer menu instead of the drawing surface's", async () => {
  open = three();
  await mount();
  h.nativeMenus = 0;
  expect(fireEvent.contextMenu(drawing(), { clientX: 900, clientY: 500 })).toBe(true); // empty board: Excalidraw's own
  expect(h.nativeMenus).toBe(1);
  expect(screen.queryByRole("menu")).toBeNull();
  expect(fireEvent.contextMenu(drawing(), { clientX: 80, clientY: 30 })).toBe(false); // a and b are here: b is on top
  expect(h.nativeMenus).toBe(1);
  const menu = await screen.findByRole("menu", { name: "Layer order of b title" });
  expect(menu.parentElement).toBe(document.body); // nothing on the board can clip or cover it
  expect(order()).toEqual(["a", "b", "c"]);
  await choose("Send backward");
  expect(order()).toEqual(["b", "a", "c"]);
  expect(screen.queryByRole("menu")).toBeNull();
  for (const close of [() => fireEvent.keyDown(window, { key: "Escape" }), () => press(drawing(), 900, 500)]) {
    fireEvent.contextMenu(drawing(), { clientX: 80, clientY: 30 });
    await screen.findByRole("menu");
    close();
    await waitFor(() => expect(screen.queryByRole("menu")).toBeNull());
  }
});

test("the layer menu is kept inside the window", async () => {
  open = [note("low", 800, 0)];
  await mount();
  const size = [vi.spyOn(HTMLElement.prototype, "offsetWidth", "get").mockReturnValue(160),
    vi.spyOn(HTMLElement.prototype, "offsetHeight", "get").mockReturnValue(120)];
  try {
    fireEvent.contextMenu(drawing(), { clientX: window.innerWidth - 4, clientY: 219 });
    const menu = await screen.findByRole("menu");
    expect(menu.style.left).toBe(window.innerWidth - 168 + "px");
    expect(menu.style.top).toBe("219px");
  } finally {
    size.forEach((s) => s.mockRestore());
  }
});

test("a window resize closes the layer menu, and the listener goes with the menu", () => {
  const onClose = vi.fn();
  const { unmount } = render(<LayerMenu at={{ x: 10, y: 10 }} title="a" onPick={() => {}} onClose={onClose} />);
  fireEvent(window, new Event("resize"));
  expect(onClose).toHaveBeenCalledTimes(1);
  unmount();
  fireEvent(window, new Event("resize"));
  expect(onClose).toHaveBeenCalledTimes(1);
});

test("Excalidraw's layer shortcuts move the selected card", async () => {
  open = three();
  await mount();
  try {
    await select("b");
    await waitFor(() => expect(order()).toEqual(["a", "c", "b"]));
    const keys: [string, boolean, string[]][] = [["BracketLeft", false, ["a", "b", "c"]], ["BracketRight", false, ["a", "c", "b"]],
      ["BracketLeft", true, ["b", "a", "c"]], ["BracketRight", true, ["a", "c", "b"]]];
    for (const [code, shiftKey, want] of keys) {
      expect(fireEvent.keyDown(drawing(), { code, shiftKey, ctrlKey: true })).toBe(false); // handled here, not by Excalidraw
      await tick();
      expect(order()).toEqual(want);
    }
    await select();
    expect(fireEvent.keyDown(drawing(), { code: "BracketLeft", ctrlKey: true })).toBe(true); // no card selected: Excalidraw's
  } finally {
    h.app = { scrollX: 0, scrollY: 0, zoom: { value: 1 }, width: 1000, height: 600 };
  }
});
