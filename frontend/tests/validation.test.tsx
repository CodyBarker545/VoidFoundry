import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { afterEach, expect, test, vi } from "vitest";
import App from "../src/App";
import { ChangesPage } from "../src/Execution";
import { ValidationPage } from "../src/Validation";

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
  localStorage.clear();
});

function mount(view: React.ReactNode) {
  return render(<QueryClientProvider client={new QueryClient()}>{view}</QueryClientProvider>);
}

function deferred<T>() {
  let resolve!: (value: T) => void;
  const promise = new Promise<T>(done => { resolve = done; });
  return { promise, resolve };
}

const project = "/api/projects/p";
const ok = (data: unknown) => ({ ok: true, json: async () => data });
const unavailable = { ok: false, status: 404, json: async () => ({}) };

function mockReads(route: (url: string) => unknown) {
  const fetch = vi.fn(async (url: string, init?: RequestInit) => {
    expect(init?.method ?? "GET").toBe("GET");
    expect(new Headers(init?.headers).get("X-Void-Foundry")).toBe("local");
    return route(url);
  });
  vi.stubGlobal("fetch", fetch);
  return fetch;
}

const run = (id: string, day = 1) => ({
  id, created_at: `2026-12-${String(day).padStart(2, "0")}T12:00:00`, state: "completed", plan_version: 2,
});
const evidence = "<img src=x onerror=alert(1)>";
const check = { name: "unit tests", kind: "test", exit_code: 0, total: 4, timed_out: false, missing: false, evidence: null };
const attempt = (number: number, passed: boolean) => ({
  attempt: number, passed, revision: `revision-${number}`, seconds: 2, patch_lines: 5, gate: 0, integrity: [],
  checks: [passed ? check : { ...check, exit_code: 1, evidence }],
  failures: passed ? [] : [{ check: check.name, cls: "test", detail: "test_regression", test: "test_sum", route: "agent" }],
});
const failed = { attempts: [attempt(1, false)], corrections: [], escalation: null };
const passed = { ...failed, attempts: [attempt(1, false), attempt(2, true)],
  corrections: [{ round: 1, items: 1, reason: "Fix the regression" }] };
const escalated = (resolution: string | null) => ({ ...failed,
  escalation: { trigger: "limits", reason: "Round limit reached", options: ["abandon"], resolution } });

test("lists runs newest first and fetches checks, corrections and resolutions only on expansion", async () => {
  const listing = deferred<unknown>();
  const detail = deferred<unknown>();
  const reads = mockReads(url => url.endsWith("/tasks") ? listing.promise : detail.promise);
  mount(<ValidationPage projectId="p" />);
  expect(screen.getByRole("status").textContent).toBe("Loading validation runs…");
  listing.resolve(ok({ runs: [run("older", 1), run("newer", 16)] }));
  const rows = await screen.findAllByRole("button", { name: /^Run / });
  expect(rows.map(row => row.textContent)).toEqual(["Run newer", "Run older"]);
  expect(reads.mock.calls.map(([url]) => url)).toEqual([`${project}/tasks`]);
  fireEvent.click(rows[0]);
  expect(screen.getByRole("status").textContent).toBe("Loading run validation…");
  detail.resolve(ok({ ...run("newer"), entries: [
    { task_key: "corrected", validation: passed }, { task_key: "held", validation: escalated(null) },
    { task_key: "closed", validation: escalated("abandoned") }, { task_key: "waiting", execution: null },
  ] }));
  const corrected = within((await screen.findByText("corrected")).closest("li")!);
  expect(corrected.getByText("passed")).toBeTruthy();
  expect(corrected.getByRole("status", { name: "Validation status" }).textContent).toBe("passed");
  expect(corrected.getByLabelText("Attempt 1 checks").textContent).toContain("unit tests · test · exit 1");
  expect(corrected.getByLabelText("Attempt 2 checks").textContent).toContain("exit 0 · 4 tests");
  expect(corrected.getByLabelText("Attempt 1 failures").textContent).toContain("test · test regression");
  expect(corrected.getByLabelText("Correction rounds").textContent).toContain("Fix the regression");
  fireEvent.click(corrected.getByText("Evidence from unit tests"));
  expect(corrected.getByText(evidence).children).toHaveLength(0);
  expect(screen.getByText("Awaiting resolution")).toBeTruthy();
  expect(screen.getByText("Resolution: abandoned")).toBeTruthy();
  expect(screen.getAllByText(/Round limit reached/)).toHaveLength(2);
  expect(screen.getByText("not validated")).toBeTruthy();
  fireEvent.click(rows[0]);
  expect(screen.queryByText("corrected")).toBeNull();
  expect(reads.mock.calls.map(([url]) => url)).toEqual([`${project}/tasks`, `${project}/runs/newer`]);
});

test("shows an empty project and recovers from a run-list error", async () => {
  const reads = mockReads(() => reads.mock.calls.length === 1 ? unavailable : ok({ runs: [] }));
  mount(<ValidationPage projectId="p" />);
  expect((await screen.findByRole("alert")).textContent).toContain("Validation runs unavailable");
  fireEvent.click(screen.getByRole("button", { name: "Retry" }));
  expect(await screen.findByText("No runs yet.")).toBeTruthy();
});

test("keeps the run list available after a detail error and handles a run with no entries", async () => {
  let tries = 0;
  mockReads(url => url.endsWith("/tasks") ? ok({ runs: [run("r")] })
    : ++tries === 1 ? unavailable : ok({ ...run("r"), entries: [] }));
  mount(<ValidationPage projectId="p" />);
  fireEvent.click(await screen.findByRole("button", { name: "Run r" }));
  expect((await screen.findByRole("alert")).textContent).toContain("Run validation unavailable");
  fireEvent.click(screen.getByRole("button", { name: "Retry" }));
  expect(await screen.findByText("No task entries for this run.")).toBeTruthy();
});

test("limits concurrent reads and skips a queued run collapsed before its turn", async () => {
  const runs = ["a", "b", "c", "d", "e"].map(id => run(id));
  const gates = runs.map(() => deferred<unknown>());
  const started: string[] = [];
  mockReads(url => {
    if (url.endsWith("/tasks")) return ok({ runs });
    const index = runs.findIndex(r => url.endsWith("/" + r.id));
    started.push(runs[index].id);
    return gates[index].promise;
  });
  mount(<ValidationPage projectId="p" />);
  const rows = await screen.findAllByRole("button", { name: /^Run / });
  rows.forEach(row => fireEvent.click(row));
  expect(started).toEqual(["a", "b", "c"]);
  fireEvent.click(rows[3]);
  gates[0].resolve(ok({ entries: [] }));
  await waitFor(() => expect(started).toEqual(["a", "b", "c", "e"]));
  gates.forEach(gate => gate.resolve(ok({ entries: [] })));
  await waitFor(() => expect(screen.getAllByText("No task entries for this run.")).toHaveLength(4));
});

test("Changes matches exact execution IDs, shares run reads and opens the source run", async () => {
  const patch = (id: string, runId: string) => ({ id, sha256: "abcd", base_revision: "base", status: "proposed",
    files: [], unclaimed: [], claimed_unchanged: [], execution: { id, task_key: "same-task", run_id: runId } });
  const changes = ["pass", "fail", "held", "legacy", "older"].map(id => patch(id, "r1")).concat(patch("missing-run", "r2"));
  const entries = [
    { execution: { id: "held" }, task_key: "held task", validation: escalated("abandoned") },
    { execution: { id: "legacy" }, task_key: "legacy task" },
    { execution: { id: "fail" }, task_key: "failed task", validation: failed },
    { execution: { id: "pass" }, task_key: "same-task", validation: passed },
    { execution: null, task_key: "pending task", validation: null },
  ];
  const reads = mockReads(url => url.endsWith("/changes") ? ok({ changes })
    : url.endsWith("/r1") ? ok({ ...run("r1"), entries }) : unavailable);
  mount(<ChangesPage projectId="p" />);
  const buttons = await screen.findAllByRole("button", { name: "View run r1" });
  const statuses = ["passed", "failed", "escalated", "not validated", "not validated", "not validated"];
  const missingButton = screen.getByRole("button", { name: "View run r2" });
  for (const [i, button] of [...buttons, missingButton].entries()) {
    expect(await within(button.closest("section")!).findByText(statuses[i])).toBeTruthy();
  }
  expect(screen.queryByRole("alert")).toBeNull();
  fireEvent.click(missingButton);
  expect(within(screen.getByRole("region", { name: "Run r2" })).getByText("not validated")).toBeTruthy();
  fireEvent.click(buttons[0]);
  const detail = within(screen.getByRole("region", { name: "Run r1" }));
  expect(detail.getByRole("heading", { name: "Run r1" })).toBeTruthy();
  expect(detail.getByText("Resolution: abandoned")).toBeTruthy();
  expect(reads.mock.calls.map(([url]) => url).sort()).toEqual([
    `${project}/changes`, `${project}/runs/r1`, `${project}/runs/r2`,
  ]);
});

test("the Validation view in Settings requires an active project and follows the selected project", async () => {
  const workspace = deferred<unknown>();
  mockReads(url => {
    if (url.endsWith("/workspace")) return workspace.promise;
    if (url.endsWith("/health")) return ok({ status: "online" });
    if (url.endsWith("/providers")) return ok([]);
    if (url.endsWith("/tasks")) return ok({ runs: [run(url.includes("/p/") ? "first" : "second")] });
    throw new Error("Unexpected request " + url);
  });
  mount(<App />);
  fireEvent.click(screen.getByRole("button", { name: "Settings" }));
  const nav = within(screen.getByRole("group", { name: "Settings views" }))
    .getByRole("button", { name: "Validation" }) as HTMLButtonElement;
  expect(nav.disabled).toBe(true);
  workspace.resolve(ok({ agents: [], chat_available: true, projects: [
    { id: "p", name: "One", path: "one", default: true }, { id: "q", name: "Two", path: "two" },
  ] }));
  await waitFor(() => expect(nav.disabled).toBe(false));
  fireEvent.click(nav);
  expect(screen.getByRole("heading", { level: 1, name: "Settings" })).toBeTruthy();
  expect(screen.getByRole("group", { name: "Validation views" })).toBeTruthy();
  expect(await screen.findByRole("button", { name: "Run first" })).toBeTruthy();
  fireEvent.change(screen.getByRole("combobox", { name: "Active project" }), { target: { value: "q" } });
  expect(await screen.findByRole("button", { name: "Run second" })).toBeTruthy();
  expect(screen.queryByRole("button", { name: "Run first" })).toBeNull();
  expect(nav.getAttribute("aria-pressed")).toBe("true");
});
