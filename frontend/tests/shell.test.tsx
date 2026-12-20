import { afterAll, beforeAll, beforeEach, expect, test, vi } from "vitest";
import { cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import App from "../src/App";

// The board itself is tested in board-persistence.test.tsx; here it is a stub that shows which session it was given.
vi.mock("../src/board/Board", () => ({ default: (p: { projectId: string; sessionId: string }) => <p>Board of {p.projectId}/{p.sessionId}</p> }));

// One fake server for the whole file: loaded once, every test runs against it, then it is closed.
const base = "/api/projects/p/sessions";
const row = (id: string, provider: string, model: string, created_at: string) => ({
  id, provider, model, effort: null, mode: "ask", state: "active", outcome: null, branch: null, turns: 2,
  images: true, running: false, interruptible: false, telemetry: {}, turn_telemetry: {}, created_at,
});
// The server order is deliberately not newest-first.
const rows = [
  row("old", "mock", "fixture", "2026-12-01T10:00:00"),
  row("new", "codex", "gpt-x", "2026-12-03T10:00:00"),
  row("mid", "claude", "sonnet", "2026-12-02T10:00:00"),
];
const calls: string[] = [];
const json = (data: unknown) => ({ ok: true, json: async () => data });

function mount() {
  render(<QueryClientProvider client={new QueryClient()}><App /></QueryClientProvider>);
}
const names = (list: HTMLElement) => within(list).getAllByRole("button").map(b => b.textContent ?? "");

beforeAll(() => {
  vi.stubGlobal("fetch", async (url: string) => {
    const [path] = url.split("?");
    calls.push(path);
    if (path === "/api/health") return json({ status: "online", database: "ok" });
    if (path === "/api/providers") return json([]);
    if (path === "/api/workspace") return json({ agents: [], chat_available: true,
      projects: [{ id: "p", name: "Demo", path: "demo", default: true, execution_enabled: true, technologies: [], specialties: [] }] });
    if (path === base) return json({ sessions: rows, enabled: true,
      providers: [{ id: "mock", name: "Mock", efforts: [], models: [{ id: "fixture", modes: ["ask"] }] }] });
    const match = new RegExp("^" + base + "/([a-z]+)(/events)?$").exec(path);
    if (match) return json(match[2] ? { events: [] } : rows.find(r => r.id === match[1]));
    throw new Error("Unexpected request " + url);
  });
});
beforeEach(() => { window.innerWidth = 1280; localStorage.removeItem("vf.sessions.hidden"); });
afterAll(() => { cleanup(); vi.unstubAllGlobals(); window.location.hash = ""; });

test("the session screen: three columns, newest first, search, select, new session, board", async () => {
  window.location.hash = "";
  mount();
  // Left: sessions newest first, from the workbench listing.
  const list = await screen.findByRole("list", { name: "Sessions" });
  await waitFor(() => expect(within(list).getAllByRole("listitem")).toHaveLength(3));
  expect(names(list).map(text => text.split("·")[0].trim())).toEqual(["codex", "claude", "mock"]);
  expect(calls).toContain(base);
  // Middle: no session selected shows the new-session form; the workbench's own list is hidden.
  await screen.findByRole("heading", { name: "New session" });
  expect(screen.queryByLabelText("Workbench sessions")).toBeNull();
  expect(screen.queryByRole("button", { name: "Main Chat" })).toBeNull();
  // Underneath: the board layer fills the screen with its placeholder; both panels sit in front of it.
  const board = screen.getByRole("region", { name: "Board" });
  expect(within(board).getByText("Items this session produces will appear here.")).toBeTruthy();
  const screenRoot = board.parentElement!;
  expect(screenRoot.firstElementChild).toBe(board);
  const dock = screenRoot.querySelector(".sh-dock")!;
  expect(board.compareDocumentPosition(dock) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
  expect(dock.contains(screen.getByRole("complementary", { name: "Sessions" }))).toBe(true);
  expect(dock.contains(screen.getByRole("region", { name: "Session" }))).toBe(true);
  expect(screen.getAllByRole("separator")).toHaveLength(1);
  expect(screen.getByRole("separator", { name: "Resize chat" })).toBeTruthy();
  expect(screen.queryByRole("button", { name: /board/i })).toBeNull();

  // Search filters by provider and model.
  fireEvent.change(screen.getByLabelText("Search sessions"), { target: { value: "sonn" } });
  expect(names(list)).toHaveLength(1);
  expect(names(list)[0]).toContain("claude");
  fireEvent.change(screen.getByLabelText("Search sessions"), { target: { value: "nothing" } });
  expect(screen.getByText("No sessions match.")).toBeTruthy();
  fireEvent.change(screen.getByLabelText("Search sessions"), { target: { value: "" } });

  // Selecting opens it in the middle and writes the hash.
  fireEvent.click(within(list).getByRole("button", { name: /claude/ }));
  expect(window.location.hash).toBe("#/session/mid");
  await screen.findByRole("heading", { name: "claude" });
  expect(screen.getByRole("group", { name: "Session settings" }).textContent).toContain("sonnet");
  expect(within(list).getByRole("button", { name: /claude/ }).getAttribute("aria-current")).toBe("true");
  expect(calls).toContain(base + "/mid");
  // The board layer swaps to the opened session (and is only loaded once a session is open).
  expect(await within(screen.getByRole("region", { name: "Board" })).findByText("Board of p/mid")).toBeTruthy();

  // New session returns to the form and clears the hash.
  fireEvent.click(screen.getByRole("button", { name: "New session" }));
  expect(window.location.hash).toBe("");
  await screen.findByRole("heading", { name: "New session" });
  expect(screen.getByRole("button", { name: "Start session" })).toBeTruthy();

  // The sessions panel hides, a button at the edge brings it back, and the choice is remembered.
  fireEvent.click(screen.getByRole("button", { name: "Hide sessions" }));
  expect(screen.queryByRole("complementary", { name: "Sessions" })).toBeNull();
  expect(localStorage.getItem("vf.sessions.hidden")).toBe("1");
  expect(screen.getByRole("region", { name: "Session" })).toBeTruthy();
  cleanup();
  mount();
  await screen.findByRole("button", { name: "Show sessions" });
  expect(screen.queryByRole("complementary", { name: "Sessions" })).toBeNull();
  fireEvent.click(screen.getByRole("button", { name: "Show sessions" }));
  expect(await screen.findByRole("complementary", { name: "Sessions" })).toBeTruthy();
  expect(localStorage.getItem("vf.sessions.hidden")).toBe("0");
});

test("the menu has seven entries in order and the retired pages are gone", async () => {
  const nav = screen.getByRole("navigation");
  // On the Sessions screen the menu is an icon rail: icons with accessible names and tooltips.
  expect(document.querySelector(".shell")!.classList.contains("rail")).toBe(true);
  const sessionsButton = within(nav).getByRole("button", { name: "Sessions" });
  expect(sessionsButton.getAttribute("title")).toBe("Sessions");
  expect(names(nav).map(t => t.trim())).toEqual(["Sessions", "Projects", "Changes", "Validation", "Knowledge", "Analytics", "Settings"]);
  expect(screen.getByRole("button", { name: "Sessions", current: "page" })).toBeTruthy();
  // The retired pages are archived (src/archive): no "Older pages" toggle, no entry for any of them.
  expect(screen.queryByRole("button", { name: "Older pages" })).toBeNull();
  for (const name of ["Overview", "Main Chat", "Agents", "Tasks", "Assets"]) expect(within(nav).queryByRole("button", { name })).toBeNull();
  fireEvent.click(within(nav).getByRole("button", { name: "Projects" }));
  expect(screen.getByRole("heading", { name: "Projects" })).toBeTruthy();
  // Other pages keep the full menu, with the text labels.
  expect(document.querySelector(".shell")!.classList.contains("rail")).toBe(false);
  expect(screen.queryByRole("button", { name: "Expand menu" })).toBeNull();
  fireEvent.click(within(nav).getByRole("button", { name: "Sessions" }));
  await screen.findByRole("list", { name: "Sessions" });
  // The rail can be expanded to the full menu.
  fireEvent.click(screen.getByRole("button", { name: "Expand menu" }));
  expect(document.querySelector(".shell")!.classList.contains("rail")).toBe(false);
});

test("reloading with a session in the URL hash reopens it", async () => {
  cleanup();
  window.location.hash = "#/session/new";
  mount();
  await screen.findByRole("heading", { name: "codex" });
  expect(screen.getByRole("group", { name: "Session settings" }).textContent).toContain("gpt-x");
  expect(screen.getByRole("button", { name: /codex/ }).getAttribute("aria-current")).toBe("true");
});

test("narrow screens: the sessions panel starts hidden under 1100 px; under 760 px the chat is alone and the board is a button away", async () => {
  cleanup();
  window.location.hash = "";
  window.innerWidth = 1000;
  mount();
  await screen.findByRole("button", { name: "Show sessions" });
  expect(screen.queryByRole("complementary", { name: "Sessions" })).toBeNull();
  expect(screen.getByRole("region", { name: "Board" })).toBeTruthy();
  cleanup();
  window.innerWidth = 700;
  mount();
  await screen.findByRole("heading", { name: "New session" });
  expect(screen.queryByRole("region", { name: "Board" })).toBeNull();
  fireEvent.click(screen.getByRole("button", { name: "Board" }));
  expect(screen.getByRole("region", { name: "Board" })).toBeTruthy();
  fireEvent.click(screen.getByRole("button", { name: "Chat" }));
  expect(screen.queryByRole("region", { name: "Board" })).toBeNull();
});
