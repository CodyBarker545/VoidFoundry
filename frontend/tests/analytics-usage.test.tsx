import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { afterEach, expect, test, vi } from "vitest";
import { AnalyticsPage } from "../src/Analytics";

afterEach(() => { cleanup(); vi.unstubAllGlobals(); });

const row = (key: string, calls: number, extra: object = {}) => ({ key, calls, uncached_input: null, cache_write: null,
  cache_read: null, output: null, reasoning_output: null, cli_cost_usd: null, unavailable: [], ...extra });
const report = (group_by: string, rows: object[], totals: object) => ({ group_by, since: null, until: null, rows, totals });
const session = { id: "s", provider: "claude", model: "opus", state: "active", turns: 1, created_at: "2026-12-03T10:00:00", telemetry: {
  uncached_input: 1, output: 1, unavailable: [] } };

function mount(usage: (url: string) => unknown) {
  const fetch = vi.fn(async (url: string) => ({ ok: true, json: async () => url.endsWith("/sessions") ? { sessions: [session] } : usage(url) }));
  vi.stubGlobal("fetch", fetch);
  render(<QueryClientProvider client={new QueryClient()}><AnalyticsPage projectId="p" /></QueryClientProvider>);
  return fetch;
}

test("renders usage rows, totals, not reported and the unavailable note", async () => {
  mount(() => report("provider", [
    row("claude", 3, { uncached_input: 300, output: 150, cli_cost_usd: 1.5, unavailable: ["cache_write"] }),
    row("mock", 1, { unavailable: ["output"] })],
  row("", 4, { uncached_input: 300, output: 150, cli_cost_usd: 1.5, unavailable: ["cache_write", "output"] })));
  fireEvent.click(await screen.findByRole("button", { name: "Show token usage" }));
  const table = await screen.findByRole("table", { name: "Token usage" });
  const claude = within(within(table).getByRole("row", { name: /^claude/ }));
  expect(claude.getByText("300")).toBeTruthy();
  expect(claude.getByText("$1.5000")).toBeTruthy();
  expect(within(within(table).getByRole("row", { name: /^mock/ })).getAllByText("not reported").length).toBe(6);
  expect(within(within(table).getByRole("row", { name: /^Total/ })).getByText("150")).toBeTruthy();
  expect(screen.getByText(/Not every call reported: cache_write, output/)).toBeTruthy();
});

test("switching group by refetches with that grouping", async () => {
  const fetch = mount(url => url.includes("group_by=model")
    ? report("model", [row("opus", 2, { output: 5 })], row("", 2, { output: 5 }))
    : report("provider", [row("claude", 1, { output: 1 })], row("", 1, { output: 1 })));
  fireEvent.click(await screen.findByRole("button", { name: "Show token usage" }));
  await within(await screen.findByRole("table", { name: "Token usage" })).findByText("claude");
  fireEvent.change(screen.getByLabelText("Group by"), { target: { value: "model" } });
  await within(await screen.findByRole("table", { name: "Token usage" })).findByText("opus");
  const urls = fetch.mock.calls.map(([u]) => u);
  expect(urls).toContain("/api/projects/p/analytics/usage?group_by=provider");
  expect(urls).toContain("/api/projects/p/analytics/usage?group_by=model");
  expect(screen.getByRole("table", { name: "Sessions" })).toBeTruthy();
});

test("a malformed or failed response shows unavailable", async () => {
  mount(() => ({ sessions: [] }));
  fireEvent.click(await screen.findByRole("button", { name: "Show token usage" }));
  await waitFor(() => expect(screen.getByText(/Token usage unavailable/)).toBeTruthy());
});

test("the loading text uses a real ellipsis", async () => {
  vi.stubGlobal("fetch", vi.fn((url: string) => url.endsWith("/sessions")
    ? Promise.resolve({ ok: true, json: async () => ({ sessions: [session] }) }) : new Promise(() => {})));
  render(<QueryClientProvider client={new QueryClient()}><AnalyticsPage projectId="p" /></QueryClientProvider>);
  fireEvent.click(await screen.findByRole("button", { name: "Show token usage" }));
  expect((await screen.findByText(/Loading token usage/)).textContent).toBe("Loading token usage…");
});
