import { afterAll, beforeAll, expect, test, vi } from "vitest";
import { cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import App from "../src/App";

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
  // Right: the board placeholder.
  const board = screen.getByRole("region", { name: "Board" });
  expect(within(board).getByRole("heading", { name: "Board" })).toBeTruthy();
  expect(within(board).getByText("Items this session produces will appear here.")).toBeTruthy();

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
  await screen.findByRole("heading", { name: "claude · sonnet" });
  expect(within(list).getByRole("button", { name: /claude/ }).getAttribute("aria-current")).toBe("true");
  expect(calls).toContain(base + "/mid");

  // New session returns to the form and clears the hash.
  fireEvent.click(screen.getByRole("button", { name: "New session" }));
  expect(window.location.hash).toBe("");
  await screen.findByRole("heading", { name: "New session" });
  expect(screen.getByRole("button", { name: "Start session" })).toBeTruthy();

  // The board collapses and expands.
  fireEvent.click(screen.getByRole("button", { name: "Collapse board" }));
  expect(screen.queryByText("Items this session produces will appear here.")).toBeNull();
  fireEvent.click(screen.getByRole("button", { name: "Expand board" }));
  expect(screen.getByText("Items this session produces will appear here.")).toBeTruthy();
});

test("the menu has seven entries in order and the retired pages sit under Older pages", async () => {
  const nav = screen.getByRole("navigation");
  expect(names(nav)).toEqual(["Sessions", "Projects", "Changes", "Validation", "Knowledge", "Analytics", "Settings"]);
  expect(screen.getByRole("button", { name: "Sessions", current: "page" })).toBeTruthy();
  const toggle = screen.getByRole("button", { name: "Older pages" });
  expect(toggle.getAttribute("aria-expanded")).toBe("false");
  fireEvent.click(toggle);
  expect(names(nav).slice(7)).toEqual(["Overview", "Main Chat", "Agents", "Tasks", "AssetsPlanned"]);
  fireEvent.click(within(nav).getByRole("button", { name: "Agents" }));
  expect(screen.getByRole("heading", { name: "Agents" })).toBeTruthy();
  fireEvent.click(within(nav).getByRole("button", { name: "Overview" }));
  expect(screen.getByRole("heading", { name: "Overview" })).toBeTruthy();
  fireEvent.click(within(nav).getByRole("button", { name: "Sessions" }));
  await screen.findByRole("list", { name: "Sessions" });
});

test("reloading with a session in the URL hash reopens it", async () => {
  cleanup();
  window.location.hash = "#/session/new";
  mount();
  await screen.findByRole("heading", { name: "codex · gpt-x" });
  expect(screen.getByRole("button", { name: /codex/ }).getAttribute("aria-current")).toBe("true");
});
