import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { cleanup, fireEvent, render, screen, within } from "@testing-library/react";
import { afterEach, expect, test, vi } from "vitest";
import { AnalyticsPage } from "../src/Analytics";

afterEach(() => { cleanup(); vi.unstubAllGlobals(); });

const session = { id: "s", provider: "claude", model: "opus", state: "active", turns: 1, created_at: "2026-12-03T10:00:00",
  telemetry: { uncached_input: 1, output: 1, unavailable: [] } };
const run = (id: string, extra: Record<string, unknown> = {}) => ({
  id, created_at: `2026-12-17T10:0${id.length}:00`, suite: "smoke", suite_hash: "hash-a", state: "completed", stop_reason: null,
  budget: { max_model_calls: 10, max_seconds: 600, repetitions: 2 }, used: { model_calls: 4, seconds: 12.5 },
  configuration: { provider: "mock", model: null, profile_revision: null, profile_injected: false, configuration_version: "cv1", strategy: "single-agent" },
  attempts: 4, verified_rate: 0.75, median_seconds: 1.5, usage: { totals: {}, reported_by: {} }, ...extra });
const result = (id: string, task: string, rep: number, extra: Record<string, unknown> = {}) => ({
  id, task_key: task, repetition: rep, outcome: "verified", checks: { passed: 2, failed: 0, failing: [], findings: 0, files_changed: 1 },
  seconds: 1.25, usage: {}, ...extra });

function mount(runs: unknown[], detail: unknown = null, total = runs.length) {
  const fetch = vi.fn(async (url: string) => ({ ok: true, json: async () =>
    url.endsWith("/sessions") ? { sessions: [session] }
      : url.startsWith("/api/evaluation/runs?") ? { total, runs }
      : detail }));
  vi.stubGlobal("fetch", fetch);
  render(<QueryClientProvider client={new QueryClient()}><AnalyticsPage projectId="p" /></QueryClientProvider>);
  return fetch;
}
const open = async () => { fireEvent.click(await screen.findByRole("button", { name: "Show benchmarks" })); return screen.findByRole("table", { name: "Benchmark runs" }); };

test("loads on click only and lists runs with stop reason, rate, repetitions and budget", async () => {
  const fetch = mount([run("r1"), run("r22", { state: "stopped", stop_reason: "budget", used: { model_calls: 10, seconds: 3, stopped_by: "model_calls" },
    configuration: { provider: "claude", model: "opus", profile_injected: false, strategy: "single-agent" } })]);
  await screen.findByRole("button", { name: "Show benchmarks" });
  expect(fetch.mock.calls.some(([u]) => String(u).includes("/api/evaluation"))).toBe(false);
  const table = await open();
  const stopped = within(within(table).getByRole("row", { name: /claude \/ opus/ }));
  expect(stopped.getByText("stopped: budget (model calls)")).toBeTruthy();
  expect(stopped.getByText("calls 10/10, seconds 3/600")).toBeTruthy();
  const first = within(within(table).getByRole("row", { name: /mock \/ default/ }));
  expect(first.getByText("75.0%")).toBeTruthy();
  expect(first.getByText("1.5s")).toBeTruthy();
  expect(first.getByText("2")).toBeTruthy();
});

test("empty state names the operator command and offers nothing that starts a run", async () => {
  mount([], null, 0);
  fireEvent.click(await screen.findByRole("button", { name: "Show benchmarks" }));
  expect(await screen.findByText(/python -m backend\.app\.evaluation run/)).toBeTruthy();
  const section = screen.getByRole("heading", { name: "Benchmarks" }).closest("section")!;
  expect(within(section).queryAllByRole("button").map(b => b.textContent)).toEqual([]);
});

test("no start, run or stop control in the populated section", async () => {
  mount([run("r1")]);
  await open();
  const section = screen.getByRole("heading", { name: "Benchmarks" }).closest("section")!;
  const names = within(section).getAllByRole("button").map(b => b.textContent ?? "");
  expect(names.filter(n => /start|run benchmark|launch|stop|cancel/i.test(n))).toEqual([]);
});

test("detail groups results by task, shows not reported usage and the profile label", async () => {
  mount([run("r1")], { ...run("r1"), results: [
    result("a", "fix-bug", 1, { usage: { output: 40 } }),
    result("b", "fix-bug", 2, { outcome: "failed", checks: { passed: 1, failed: 1, failing: ["tests: test_x"] }, usage: {} }),
    result("c", "add-feature", 1, { outcome: "skipped", checks: { reason: "budget" } })] });
  const table = await open();
  fireEvent.click(within(table).getByRole("button", { name: "Details" }));
  const detail = await screen.findByRole("region", { name: "Run detail" });
  expect(within(detail).getByText("profile not injected (label only)")).toBeTruthy();
  const fix = within(within(detail).getByRole("table", { name: "Results for fix-bug" }));
  expect(fix.getAllByRole("row").length).toBe(3);
  expect(fix.getByText("output 40")).toBeTruthy();
  expect(fix.getByText(/failing: tests: test_x/)).toBeTruthy();
  expect(fix.getAllByText("not reported").length).toBe(1);
  expect(within(within(detail).getByRole("table", { name: "Results for add-feature" })).getByText("skipped (budget)")).toBeTruthy();
  expect(within(detail).queryByText("0")).toBeNull();
});

test("compares runs of the same suite side by side without zero-filling missing usage", async () => {
  mount([run("r1", { usage: { totals: { output: 90 }, reported_by: { output: 3 } } }),
    run("r22", { verified_rate: 0.5, median_seconds: 2.25, configuration: { provider: "claude", model: "opus", strategy: "single-agent" } })]);
  const table = await open();
  fireEvent.click(within(table).getByLabelText("Compare r1"));
  fireEvent.click(within(table).getByLabelText("Compare r22"));
  fireEvent.click(screen.getByRole("button", { name: "Compare selected runs" }));
  const cmp = within(await screen.findByRole("table", { name: "Run comparison" }));
  expect(cmp.getByText("output 90 (3 attempts report)")).toBeTruthy();
  expect(cmp.getByText("not reported")).toBeTruthy();
  expect(cmp.getByText("50.0%")).toBeTruthy();
  expect(cmp.getByText("2.25s")).toBeTruthy();
});

test("refuses to compare runs of different suites", async () => {
  mount([run("r1"), run("r22", { suite_hash: "hash-b" })]);
  const table = await open();
  fireEvent.click(within(table).getByLabelText("Compare r1"));
  fireEvent.click(within(table).getByLabelText("Compare r22"));
  fireEvent.click(screen.getByRole("button", { name: "Compare selected runs" }));
  expect((await screen.findByRole("alert")).textContent).toMatch(/different suites/);
  expect(screen.queryByRole("table", { name: "Run comparison" })).toBeNull();
});

test("paging requests the next offset", async () => {
  const fetch = mount([run("r1")], null, 60);
  await open();
  fireEvent.click(screen.getByRole("button", { name: "Older runs" }));
  await screen.findByRole("table", { name: "Benchmark runs" });
  expect(fetch.mock.calls.map(([u]) => u)).toContain("/api/evaluation/runs?limit=25&offset=25");
});
