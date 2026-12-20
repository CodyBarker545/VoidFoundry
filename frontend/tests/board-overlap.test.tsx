import { afterAll, afterEach, beforeAll, beforeEach, expect, test, vi } from "vitest";
import { act, cleanup, configure, fireEvent, render, screen, waitFor } from "@testing-library/react";

// Overlapping cards (T-BOARD-FILES): a card's body and buttons take the pointer themselves, so where a card lies under another
// one they would swallow the press meant for the top card. Board marks the covered card (data-covered; board.css turns its
// pointer events off there) so the press reaches the canvas and Excalidraw drags the card on top. Same thin Excalidraw fake as
// board-close.test.tsx; jsdom does no hit-testing, so what is checked is the marking, not the browser's own pointer routing.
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
vi.mock("@git-diff-view/react", () => ({ DiffModeEnum: { Split: 1, Unified: 4 }, DiffView: () => null }));
vi.mock("@git-diff-view/react/styles/diff-view.css", () => ({}));
vi.mock("@google/model-viewer", () => ({ ModelViewerElement: {} }));

configure({ asyncUtilTimeout: 5000 });
vi.setConfig({ testTimeout: 20_000 });

import Board from "../src/board/Board";
import { ReferenceProvider } from "../src/shell/reference";

const B = "/api/projects/p/sessions/s/board";
const note = (id: string, x: number, z: number) => ({
  id, kind: "note", title: id + " title", origin: "human", source: {}, content: { text: id + " text" },
  x, y: 20, width: 300, height: 200, z, hidden: false, created_at: "2026-12-19T10:00:0" + z, updated_at: "",
});
let open: any[] = [];
const res = (status: number, data: unknown = {}) => ({ ok: status < 300, status, json: async () => data, text: async () => "", blob: async () => new Blob() });

beforeAll(() => {
  vi.stubGlobal("fetch", async (url: string, init: any = {}) => {
    const method = init.method ?? "GET";
    if (url === B && method === "GET") return res(200, { scene: [], viewport: null, revision: 1, items: [...open], closed_count: 0 });
    if (url === B + "/scene" && method === "PUT") return res(200, { revision: 2 });
    if (url.startsWith(B + "/items/") && method === "PATCH") return res(200, { ...open.find((i) => url.endsWith("/" + i.id)), ...JSON.parse(init.body) });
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
const root = () => document.querySelector(".bd-root") as HTMLElement;
// jsdom has no PointerEvent: a MouseEvent with the pointer event name carries the coordinates.
const fire = (type: string, x: number, y: number) => act(() => { root().dispatchEvent(new MouseEvent(type, { clientX: x, clientY: y, bubbles: true })); });
const over = (x: number, y: number) => fire("pointermove", x, y);

test("where two cards overlap, only the card underneath is marked covered, so the top card gets the press", async () => {
  open = [note("low", 10, 0), note("high", 150, 1)]; // low spans x 10..310, high x 150..450: they overlap at x 150..310
  await mount();
  expect(card("low")).toBeTruthy();
  expect(card("high")).toBeTruthy();
  expect(h.els.filter((e: any) => e.link).map((e: any) => e.link.replace("foundry://item/", ""))).toEqual(["low", "high"]); // high is on top
  over(200, 100);                                   // inside both
  expect(card("low").hasAttribute("data-covered")).toBe(true);
  expect(card("high").hasAttribute("data-covered")).toBe(false);
  over(50, 100);                                    // only the lower card is here: it takes the press itself
  expect(card("low").hasAttribute("data-covered")).toBe(false);
  expect(card("high").hasAttribute("data-covered")).toBe(false);
  over(400, 100);                                   // only the upper card
  expect(card("low").hasAttribute("data-covered")).toBe(false);
  expect(card("high").hasAttribute("data-covered")).toBe(false);
  over(50, 100);
  expect(card("low").hasAttribute("data-covered")).toBe(false);
  fire("pointerdown", 200, 100); // a press marks it too (no move first, e.g. touch)
  expect(card("low").hasAttribute("data-covered")).toBe(true);
});

test("sending a card to the front swaps which card is covered", async () => {
  open = [note("low", 10, 0), note("high", 150, 1)];
  await mount();
  over(200, 100);
  expect(card("low").hasAttribute("data-covered")).toBe(true);
  // the layer menu's "Bring to front" on the lower card
  act(() => { fireEvent.contextMenu(card("low").querySelector(".bd-titlebar")!, { clientX: 20, clientY: 30 }); });
  fireEvent.click(await screen.findByRole("menuitem", { name: "Bring to front" }));
  await waitFor(() => expect(h.els.filter((e: any) => e.link).map((e: any) => e.link.replace("foundry://item/", ""))).toEqual(["high", "low"]));
  over(50, 100); over(200, 100);
  await waitFor(() => {
    expect(card("high").hasAttribute("data-covered")).toBe(true);
    expect(card("low").hasAttribute("data-covered")).toBe(false);
  });
});
