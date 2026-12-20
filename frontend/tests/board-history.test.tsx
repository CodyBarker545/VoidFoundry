import { afterAll, afterEach, beforeAll, beforeEach, expect, test, vi } from "vitest";
import { cleanup, configure, fireEvent, render, screen, waitFor, within } from "@testing-library/react";

// The item history panel: versions, prompts, revision viewing, Changes, other sessions, origin-only items, errors.
// Excalidraw cannot draw in jsdom: a thin fake at the module boundary renders the cards (as in board-drop.test.tsx).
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
const F = "/api/projects/p/sessions/s/files";
let seq = 0;
const item = (id: string, kind: string, extra: Record<string, unknown> = {}) => ({
  id, kind, title: id + " title", origin: "human", source: {}, content: { text: id + " text" },
  x: 10, y: 20, width: 300, height: 200, z: 0, hidden: false, created_at: "2026-12-19T10:00:" + String(++seq).padStart(2, "0"), updated_at: "", ...extra,
});
type Call = { method: string; url: string; headers: any };
let calls: Call[] = [];
let items: any[] = [];
let histories: Record<string, any> = {};
let historyStatus = 200;
let historyGate: Promise<void> | null = null;
const filesBody: Record<string, string> = {};
const diffs: Record<string, string> = {}; // "from>to" -> unified diff text
const res = (status: number, data: unknown = {}, text = "") =>
  ({ ok: status < 300, status, json: async () => data, text: async () => text, blob: async () => new Blob() });

beforeAll(() => {
  vi.stubGlobal("URL", Object.assign(URL, { createObjectURL: () => "blob:fake/1", revokeObjectURL: () => {} }));
  vi.stubGlobal("fetch", async (url: string, init: any = {}) => {
    const method = init.method ?? "GET";
    calls.push({ method, url, headers: init.headers });
    const [path, query = ""] = url.split("?");
    const p = new URLSearchParams(query);
    if (path === B && method === "GET") return res(200, { scene: [], viewport: null, revision: 1, items });
    const m = path.match(/\/board\/items\/([^/]+)\/history$/);
    if (m && method === "GET") { if (historyGate) await historyGate; }
    if (m && method === "GET") return historyStatus === 200 ? res(200, histories[m[1]]) : res(historyStatus, { detail: "no" });
    if (path === F + "/diff") {
      const text = diffs[p.get("from") + ">" + p.get("to")];
      return text === undefined ? res(404) : res(200, {}, text);
    }
    if (path === F) {
      const text = filesBody[p.get("path") + "@" + p.get("revision")];
      return text === undefined ? res(404) : res(200, {}, text);
    }
    throw new Error("Unexpected request " + method + " " + url);
  });
});
afterAll(() => vi.unstubAllGlobals());
beforeEach(() => {
  calls = []; items = []; histories = {}; historyStatus = 200; historyGate = null;
  for (const k of Object.keys(filesBody)) delete filesBody[k];
  for (const k of Object.keys(diffs)) delete diffs[k];
});
afterEach(() => cleanup());

const ready = () => waitFor(() => expect(h.ready).toBe(true));
async function mount() {
  h.ready = false;
  render(<ReferenceProvider><Board projectId="p" sessionId="s" /></ReferenceProvider>);
  await screen.findByTestId("canvas");
  await ready();
}
const historyCalls = () => calls.filter((c) => c.url.includes("/history"));
const origin = { by: "auto", turn: 3, prompt: "make it", at: "2026-12-19T10:05:00Z" };
const ver = (extra: Record<string, unknown>) => ({ revision: "t1", previous: null, status: "changed", turn: 1, prompt: null, at: null, current: false, ...extra });

const fileItem = () => item("f1", "code", { title: "app.py", origin: "auto", source: { turn: 3 }, content: { path: "src/app.py", revision: "t3", previous: "t2" } });
const fileHistory = (extra: Record<string, unknown> = {}) => ({
  item_id: "f1", path: "src/app.py", origin, other_sessions: [], truncated: false,
  versions: [
    ver({ revision: "t4", previous: "t3", status: "deleted", turn: 4, prompt: "remove the app" }),
    ver({ revision: "t3", previous: "t2", status: "changed", turn: 3, prompt: "tweak it", current: true, at: "2026-12-19T10:05:00Z" }),
    ver({ revision: "t2", previous: "t1", status: "added", turn: 2, prompt: "x".repeat(300) }),
    ver({ revision: "t0", previous: null, status: "start", turn: null }),
  ],
  ...extra,
});
async function openHistory(id = "app.py") {
  await mount();
  fireEvent.click(await screen.findByRole("button", { name: `History of ${id}` }));
  return await screen.findByRole("complementary", { name: `History of ${id}` });
}

test("the History button on the card opens the enlarged view's panel and fetches the route with the guard header", async () => {
  items = [fileItem()]; histories.f1 = fileHistory();
  const panel = await openHistory();
  await within(panel).findByRole("list", { name: "Versions" });
  expect(historyCalls().map((c) => [c.method, c.url, c.headers])).toEqual([
    ["GET", "/api/projects/p/sessions/s/board/items/f1/history", { "X-Void-Foundry": "local" }]]);
  expect(screen.getByRole("dialog", { name: "app.py enlarged" })).toBeTruthy();
});

test("the enlarged view has its own History button that toggles the panel", async () => {
  items = [fileItem()]; histories.f1 = fileHistory();
  await mount();
  fireEvent.click(await screen.findByRole("button", { name: "Enlarge app.py" }));
  const dialog = await screen.findByRole("dialog", { name: "app.py enlarged" });
  expect(screen.queryByRole("complementary")).toBeNull();
  fireEvent.click(within(dialog).getByRole("button", { name: "History of app.py" }));
  await screen.findByRole("complementary", { name: "History of app.py" });
  fireEvent.click(within(dialog).getByRole("button", { name: "History of app.py" }));
  expect(screen.queryByRole("complementary")).toBeNull();
});

test("versions list newest first with status, turn, prompt, time and the Current marker", async () => {
  items = [fileItem()]; histories.f1 = fileHistory();
  const panel = await openHistory();
  const rows = within(await within(panel).findByRole("list", { name: "Versions" })).getAllByRole("listitem");
  expect(rows.map((r) => r.textContent)).toEqual([
    expect.stringMatching(/^Deleted.*Turn 4.*remove the app/),
    expect.stringMatching(/^Changed.*Turn 3.*Current.*tweak it/),
    expect.stringMatching(/^Added.*Turn 2/),
    "Session start",
  ]);
  expect(within(rows[1]).getByText(new Date("2026-12-19T10:05:00Z").toLocaleString())).toBeTruthy();
  expect(within(rows[0]).queryByText("Current")).toBeNull();
});

test("a long prompt collapses behind more and expands to the full text; it is text, not HTML", async () => {
  items = [fileItem()];
  histories.f1 = fileHistory({ versions: [ver({ revision: "t2", status: "added", turn: 2, prompt: "<b>bold</b>" + "y".repeat(300) })] });
  const panel = await openHistory();
  const row = (await within(panel).findAllByRole("listitem"))[0];
  expect(row.querySelector("b")).toBeNull();
  expect(row.textContent).toContain("<b>bold</b>");
  expect(row.textContent).not.toContain("y".repeat(300));
  fireEvent.click(within(row).getByRole("button", { name: "more" }));
  expect(row.textContent).toContain("y".repeat(300));
  fireEvent.click(within(row).getByRole("button", { name: "less" }));
  expect(row.textContent).not.toContain("y".repeat(300));
});

test("selecting a version requests that revision; the card's own item is unchanged and nothing is written to the board", async () => {
  items = [fileItem()]; histories.f1 = fileHistory();
  filesBody["src/app.py@t2"] = "OLD_CONTENT = 1";
  filesBody["src/app.py@t3"] = "NEW_CONTENT = 2";
  const panel = await openHistory();
  await within(panel).findByRole("list", { name: "Versions" });
  fireEvent.click(within(panel).getByRole("button", { name: /^Added/ }));
  await screen.findByText(/OLD_CONTENT/);
  expect(calls.some((c) => c.url === F + "?path=src%2Fapp.py&revision=t2" && c.headers["X-Void-Foundry"] === "local")).toBe(true);
  fireEvent.click(screen.getByRole("button", { name: "Back to the card" }));
  await screen.findByText(/NEW_CONTENT/);
  expect(calls.filter((c) => c.method !== "GET")).toEqual([]);
});

test("the Changes tab requests /files/diff with from and to; an added file sends an empty from", async () => {
  items = [fileItem()];
  histories.f1 = fileHistory({ versions: [
    ver({ revision: "t3", previous: "t2", status: "changed", turn: 3, current: true }),
    ver({ revision: "t2", previous: null, status: "added", turn: 2 }),
  ] });
  filesBody["src/app.py@t3"] = "x"; filesBody["src/app.py@t2"] = "y";
  diffs["t2>t3"] = "@@ changed hunk"; diffs[">t2"] = "@@ added hunk";
  const panel = await openHistory();
  await within(panel).findByRole("list", { name: "Versions" });
  fireEvent.click(within(panel).getByRole("button", { name: /^Changed/ }));
  fireEvent.click(await within(await screen.findByRole("tablist", { name: "Version view" })).findByRole("tab", { name: "Changes" }));
  expect((await screen.findByTestId("diff")).textContent).toBe("@@ changed hunk");
  expect(calls.some((c) => c.url === F + "/diff?path=src%2Fapp.py&from=t2&to=t3")).toBe(true);
  fireEvent.click(within(panel).getByRole("button", { name: /^Added/ }));
  fireEvent.click(await within(await screen.findByRole("tablist", { name: "Version view" })).findByRole("tab", { name: "Changes" }));
  await waitFor(() => expect(screen.getByTestId("diff").textContent).toBe("@@ added hunk"));
  expect(calls.some((c) => c.url === F + "/diff?path=src%2Fapp.py&from=&to=t2")).toBe(true);
});

test("a deleted version says Deleted in turn N and shows only the diff", async () => {
  items = [fileItem()]; histories.f1 = fileHistory();
  diffs["t3>t4"] = "@@ removed hunk";
  const panel = await openHistory();
  await within(panel).findByRole("list", { name: "Versions" });
  fireEvent.click(within(panel).getByRole("button", { name: /^Deleted/ }));
  await screen.findByText("Deleted in turn 4");
  expect((await screen.findByTestId("diff")).textContent).toBe("@@ removed hunk");
  expect(screen.queryByRole("tablist", { name: "Version view" })).toBeNull();
  expect(calls.some((c) => c.url.includes("revision=t4"))).toBe(false); // the deleted file itself is never fetched
});

test("other sessions list provider, model, turns and prompts with Open session links", async () => {
  items = [fileItem()];
  histories.f1 = fileHistory({ other_sessions: [{
    session_id: "s2", provider: "codex", model: "gpt-x", started_at: "2026-12-18T09:00:00Z",
    changes: [{ turn: 2, prompt: "other prompt", status: "changed" }, { turn: 1, prompt: null, status: "added" }],
  }] });
  const panel = await openHistory();
  const others = await within(panel).findByRole("region", { name: "Also changed in other sessions" });
  expect(others.textContent).toContain("codex gpt-x");
  expect(others.textContent).toContain("other prompt");
  expect(others.textContent).toContain("Turn 2");
  expect(within(others).getByRole("link", { name: "Open session" }).getAttribute("href")).toBe("#/session/s2");
});

test("a note shows a single origin entry, no versions and no other sessions", async () => {
  items = [item("n1", "note", { title: "my note" })];
  histories.n1 = { item_id: "n1", path: null, versions: [], other_sessions: [], truncated: false,
    origin: { by: "human", turn: null, prompt: null, at: "2026-12-19T09:00:00Z" } };
  const panel = await openHistory("my note");
  const entry = await within(panel).findByLabelText("Origin");
  expect(entry.textContent).toContain("You");
  expect(within(panel).queryByRole("list", { name: "Versions" })).toBeNull();
  expect(within(panel).queryByRole("region")).toBeNull();
});

test("an agent post shows who, turn and prompt", async () => {
  items = [item("a1", "note", { title: "agent note", origin: "agent" })];
  histories.a1 = { item_id: "a1", path: null, versions: [], other_sessions: [], truncated: false,
    origin: { by: "agent", turn: 5, prompt: "post a note", at: null } };
  const panel = await openHistory("agent note");
  const entry = await within(panel).findByLabelText("Origin");
  expect(entry.textContent).toMatch(/Posted by agent.*Turn 5.*post a note/);
});

test("a failed fetch shows an error with Retry, and Retry loads the history", async () => {
  items = [fileItem()]; histories.f1 = fileHistory(); historyStatus = 500;
  const panel = await openHistory();
  expect((await within(panel).findByRole("alert")).textContent).toContain("The history could not be loaded.");
  historyStatus = 200;
  fireEvent.click(within(panel).getByRole("button", { name: "Retry" }));
  await within(panel).findByRole("list", { name: "Versions" });
  expect(historyCalls()).toHaveLength(2);
});

test("while loading the panel says so", async () => {
  items = [fileItem()]; histories.f1 = fileHistory();
  let release!: () => void;
  historyGate = new Promise((r) => { release = r; });
  const panel = await openHistory();
  expect(within(panel).getByRole("status").textContent).toBe("Loading history…");
  release();
  await within(panel).findByRole("list", { name: "Versions" });
});

test("opening, browsing and closing history never sends a PATCH, PUT or POST", async () => {
  items = [fileItem()]; histories.f1 = fileHistory({ other_sessions: [] });
  filesBody["src/app.py@t2"] = "z"; diffs["t1>t2"] = "d";
  const panel = await openHistory();
  await within(panel).findByRole("list", { name: "Versions" });
  fireEvent.click(within(panel).getByRole("button", { name: /^Added/ }));
  fireEvent.click(await within(await screen.findByRole("tablist", { name: "Version view" })).findByRole("tab", { name: "Changes" }));
  await screen.findByTestId("diff");
  fireEvent.keyDown(window, { key: "Escape" });
  await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
  expect(calls.filter((c) => c.method !== "GET")).toEqual([]);
});

test("a truncated history says it is limited to recent turns and sessions", async () => {
  items = [fileItem()]; histories.f1 = fileHistory({ truncated: true });
  const panel = await openHistory();
  await within(panel).findByRole("list", { name: "Versions" });
  expect(within(panel).getByText("History is limited to recent turns and sessions.")).toBeTruthy();
});
