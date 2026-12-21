import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { afterEach, expect, test, vi } from "vitest";
import App from "../src/App";
import { AnalyticsPage } from "../src/Analytics";

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
  localStorage.clear();
});

const mount = (view: React.ReactNode) =>
  render(<QueryClientProvider client={new QueryClient()}>{view}</QueryClientProvider>);
const ok = (data: unknown) => ({ ok: true, json: async () => data });
const unavailable = { ok: false, status: 500, json: async () => ({}) };

function mockReads(route: (url: string) => unknown) {
  const fetch = vi.fn(async (url: string, init?: RequestInit) => {
    expect(init?.method ?? "GET").toBe("GET");
    expect(new Headers(init?.headers).get("X-Void-Foundry")).toBe("local");
    return route(url);
  });
  vi.stubGlobal("fetch", fetch);
  return fetch;
}

const usage = (extra: object = {}) => ({ uncached_input: null, cache_write: null, cache_read: null, output: null,
  requests: null, cli_cost_usd: null, unavailable: [], ...extra });
const session = (id: string, provider: string, model: string | null, day: number, turns: number, telemetry: object) => ({
  id, provider, model, state: "active", turns, created_at: `2026-12-${String(day).padStart(2, "0")}T10:00:00`, telemetry,
});
const sessions = [
  session("a", "claude", "opus", 3, 2, usage({ uncached_input: 100, output: 50, cache_read: 25, cli_cost_usd: 0.5 })),
  session("b", "claude", "opus", 5, 4, usage({ uncached_input: 10, output: 5 })),
  session("c", "claude", "sonnet", 4, 1, usage()),
  session("d", "codex", null, 2, 3, usage({ uncached_input: 1000, output: 500 })),
];

function cells(table: HTMLElement, row: string) {
  return within(within(table).getByText(row).closest("tr")!).getAllByRole("cell").map(c => c.textContent);
}

test("aggregates per provider and model and shows missing metrics as unavailable", async () => {
  const reads = mockReads(() => ok({ sessions }));
  mount(<AnalyticsPage projectId="p" />);
  const totals = await screen.findByLabelText("Totals");
  expect(reads.mock.calls.map(([url]) => url)).toEqual(["/api/projects/p/sessions"]);
  expect(totals.textContent).toContain("Sessions4");
  expect(totals.textContent).toContain("Turns10");
  expect(totals.textContent).toContain("Tokens1690 (3 of 4 sessions report)");
  expect(totals.textContent).toContain("Tool callsunavailable");
  expect(totals.textContent).toContain("Denialsunavailable");
  expect(totals.textContent).toContain("CLI cost (USD)$0.5000 (1 of 4 sessions report)");
  const byProvider = screen.getByRole("table", { name: "By provider" });
  expect(cells(byProvider, "claude")).toEqual(["3", "7", "unavailable", "unavailable", "190 (2 of 3 sessions report)", "$0.5000 (1 of 3 sessions report)"]);
  expect(cells(byProvider, "codex")).toEqual(["1", "3", "unavailable", "unavailable", "1500", "unavailable"]);
  const byModel = screen.getByRole("table", { name: "By provider and model" });
  expect(cells(byModel, "claude / opus")[4]).toBe("190");
  expect(cells(byModel, "claude / sonnet")[4]).toBe("unavailable");
  expect(cells(byModel, "codex / default")[0]).toBe("1");
  const list = screen.getByRole("table", { name: "Sessions" });
  expect(cells(list, "2026-12-04T10:00:00").slice(4)).toEqual(["1", "unavailable", "unavailable", "unavailable", "unavailable"]);
});

test("shows reported tool calls and denials, including zero and partial coverage", async () => {
  mockReads(() => ok({ sessions: [
    { ...sessions[0], tool_calls: 6, denials: 0 },
    { ...sessions[1], tool_calls: 2, denials: 1 },
    { ...sessions[2], tool_calls: null },
    sessions[3],
  ] }));
  mount(<AnalyticsPage projectId="p" />);
  const totals = await screen.findByLabelText("Totals");
  expect(totals.textContent).toContain("Tool calls8 (2 of 4 sessions report)");
  expect(totals.textContent).toContain("Denials1 (2 of 4 sessions report)");
  const byProvider = screen.getByRole("table", { name: "By provider" });
  expect(cells(byProvider, "claude").slice(2, 4)).toEqual(["8 (2 of 3 sessions report)", "1 (2 of 3 sessions report)"]);
  const byModel = screen.getByRole("table", { name: "By provider and model" });
  expect(cells(byModel, "claude / opus").slice(2, 4)).toEqual(["8", "1"]);
  const list = screen.getByRole("table", { name: "Sessions" });
  expect(cells(list, sessions[0].created_at).slice(5, 7)).toEqual(["6", "0"]);
  expect(cells(list, sessions[2].created_at).slice(5, 7)).toEqual(["unavailable", "unavailable"]);
});

test("sorts sessions by date, provider and tokens with unavailable tokens last", async () => {
  mockReads(() => ok({ sessions }));
  mount(<AnalyticsPage projectId="p" />);
  const order = () => within(screen.getByRole("table", { name: "Sessions" })).getAllByRole("row").slice(1)
    .map(row => within(row).getAllByRole("cell")[0].textContent!.slice(8, 10));
  await screen.findByLabelText("Totals");
  expect(order()).toEqual(["05", "04", "03", "02"]);
  const group = within(screen.getByRole("group", { name: "Sort sessions" }));
  fireEvent.click(group.getByRole("button", { name: /^Date/ }));
  expect(order()).toEqual(["02", "03", "04", "05"]);
  fireEvent.click(group.getByRole("button", { name: /^Provider/ }));
  expect(order()).toEqual(["03", "04", "05", "02"]);
  fireEvent.click(group.getByRole("button", { name: /^Tokens/ }));
  expect(order()).toEqual(["02", "03", "05", "04"]);
  fireEvent.click(group.getByRole("button", { name: /^Tokens/ }));
  expect(order()).toEqual(["05", "03", "02", "04"]);
});

test("shows empty and error states and retries", async () => {
  let calls = 0;
  mockReads(() => ++calls === 1 ? unavailable : ok({ sessions: [] }));
  mount(<AnalyticsPage projectId="p" />);
  expect((await screen.findByRole("alert")).textContent).toContain("Analytics unavailable");
  fireEvent.click(screen.getByRole("button", { name: "Retry" }));
  expect(await screen.findByText("No sessions yet.")).toBeTruthy();
});

const workspace = (projects: object[], chat = true) => ({
  agents: [], chat_available: chat, projects,
});
const proj = { id: "a", name: "Demo", path: "sample", default: true, execution_enabled: false, technologies: [], specialties: [] };

test("enables the Analytics view in Settings only with an active project and opens the page", async () => {
  mockReads(url => url.endsWith("health") ? ok({ status: "online" }) : url.endsWith("providers") ? ok([])
    : url.endsWith("workspace") ? ok(workspace([proj])) : ok({ sessions, providers: [], enabled: false }));
  mount(<App />);
  const nav = await screen.findByRole("button", { name: "Settings" });
  fireEvent.click(nav);
  const view = within(screen.getByRole("group", { name: "Settings views" })).getByRole("button", { name: "Analytics" });
  await waitFor(() => expect((view as HTMLButtonElement).disabled).toBe(false));
  fireEvent.click(view);
  expect(await screen.findByLabelText("Totals")).toBeTruthy();
});

test("keeps the Analytics view disabled without an active project", async () => {
  mockReads(url => url.endsWith("health") ? ok({ status: "online" }) : url.endsWith("providers") ? ok([])
    : ok(workspace([])));
  mount(<App />);
  await screen.findByText("Backend online");
  fireEvent.click(screen.getByRole("button", { name: "Settings" }));
  const views = within(screen.getByRole("group", { name: "Settings views" }));
  expect((views.getByRole("button", { name: "Analytics" }) as HTMLButtonElement).disabled).toBe(true);
});
