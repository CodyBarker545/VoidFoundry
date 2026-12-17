import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { afterEach, expect, test, vi } from "vitest";
import App from "../src/App";
import type { Execution, RunDetail } from "../src/Execution";
import { Reexecute } from "../src/validation/Reexecute";
import type { Regression } from "../src/validation/Regressions";
import { RunValidation } from "../src/validation/RunValidation";

afterEach(() => { cleanup(); vi.unstubAllGlobals(); localStorage.clear(); });

const base = "/api/projects/p";
const revision = "a".repeat(40);
const stamp = "2026-12-17T12:00:00Z";

function mount(view: React.ReactNode) {
  return render(<QueryClientProvider client={new QueryClient()}>{view}</QueryClientProvider>);
}

function mock(handler: (path: string, method: string, body: unknown) => Response) {
  const fetch = vi.fn(async (path: string, init?: RequestInit) => {
    expect(new Headers(init?.headers).get("X-Void-Foundry")).toBe("local");
    return handler(path, init?.method ?? "GET", init?.body ? JSON.parse(String(init.body)) : undefined);
  });
  vi.stubGlobal("fetch", fetch);
  return fetch;
}

const execution: Execution = {
  id: "e1", run_id: "source", plan_version: 1, task_key: "fix_pricing", attempt: 1, state: "failed",
  role: "developer", title: "Fix pricing", provider: "mock", model: null, error: null, error_text: null,
  usage: null, created_at: stamp, base_revision: revision, output: null, patch: null,
};
const run: RunDetail = {
  id: execution.run_id, plan_version: 1, state: "failed", tasks: [execution.task_key], base_revision: revision,
  detail: null, created_at: stamp, source_run_id: null, concurrency: 1, mode: "isolated",
  entries: [{ task_key: execution.task_key, execution, session: null }],
};
const runUrl = `${base}/runs/${run.id}`;
const retryUrl = `${runUrl}/reexecute`;
const retryButton = "Re-run failed/affected tasks";
const staleMessage = "The original base or approval is no longer current";

test.each(["preview", "confirmation"])("shows at most 20 stale-run problems as text on %s", async stage => {
  const problems = ["fix_pricing: attempt limit reached for this plan version", "<b>Branch moved</b>",
    ...Array.from({ length: 21 }, (_, i) => `Problem ${i + 3}`)];
  const onQueued = vi.fn();
  const fetch = mock((path, method, body) => {
    const preview = method === "GET";
    expect(path).toBe(preview ? `${retryUrl}-preview` : retryUrl);
    expect(body).toEqual(preview ? undefined : { selection_hash: revision });
    if (preview && stage === "confirmation") return Response.json({
      run_id: run.id, plan_version: 1, base_revision: revision, selection_hash: revision,
      tasks: [{ key: execution.task_key, reason: "failed", because: [] }], retained: [],
    });
    return Response.json({ detail: { code: "stale_run", detail: staleMessage, problems } }, { status: 409 });
  });
  mount(<Reexecute base={base} run={run} onQueued={onQueued} onOpen={vi.fn()} />);
  fireEvent.click(screen.getByRole("button", { name: retryButton }));
  if (stage === "confirmation") fireEvent.click(await screen.findByRole("button", { name: "Confirm re-run" }));
  const alert = within(await screen.findByRole("alert"));
  expect(alert.getByText(staleMessage)).toBeTruthy();
  const items = alert.getAllByRole("listitem");
  expect(items.map(item => item.textContent)).toEqual(problems.slice(0, 20));
  expect(items[1].children).toHaveLength(0);
  expect(alert.getByText("and 3 more")).toBeTruthy();
  expect(fetch).toHaveBeenCalledTimes(stage === "preview" ? 1 : 2);
  expect(onQueued).not.toHaveBeenCalled();
});

test("keeps the existing message for a 409 without problems", async () => {
  const fetch = mock(() => Response.json({ detail: { code: "stale_run", detail: staleMessage } }, { status: 409 }));
  mount(<Reexecute base={base} run={run} onQueued={vi.fn()} onOpen={vi.fn()} />);
  fireEvent.click(screen.getByRole("button", { name: retryButton }));
  const alert = await screen.findByRole("alert");
  expect(alert.textContent).toBe(staleMessage);
  expect(within(alert).queryByRole("list")).toBeNull();
  expect(fetch).toHaveBeenCalledTimes(1);
});

test("shows problems for a different 409 code", async () => {
  mock(() => Response.json({ code: "run_active", detail: "Another run is active.", problems: ["Wait for run r2"] },
    { status: 409 }));
  mount(<Reexecute base={base} run={run} onQueued={vi.fn()} onOpen={vi.fn()} />);
  fireEvent.click(screen.getByRole("button", { name: retryButton }));
  const alert = within(await screen.findByRole("alert"));
  expect(alert.getByText("Another run is active.")).toBeTruthy();
  expect(alert.getByRole("listitem").textContent).toBe("Wait for run r2");
  expect(alert.queryByText(/and \d+ more/)).toBeNull();
});

test("shows the test ID and preserves check-level regression text", async () => {
  const regression: Regression = {
    baseline_id: "baseline", accepted_by: null, accepted_at: null, accepted_note: null,
    findings: [{ check: "tests", kind: "new_failure", baseline: 0, actual: 1, test: "tests/test_pricing.py::test_shipping" },
      { check: "integration", kind: "new_failure", baseline: 0, actual: 1, test: null },
      { check: "unit", kind: "lost_tests", baseline: 6, actual: 4 }],
  };
  mock((path, method) => {
    expect({ path, method }).toEqual({ path: runUrl, method: "GET" });
    return Response.json({ ...run, entries: [{ ...run.entries[0], validation: {
      attempts: [{ attempt: 1, passed: false, revision, seconds: 1, patch_lines: 4, gate: 0,
        checks: [], failures: [], integrity: [], regression }], corrections: [], escalation: null,
    } }] });
  });
  mount(<RunValidation projectId="p" runId={run.id} />);
  const findings = within(await screen.findByRole("region", { name: "Regressions" }));
  expect(findings.getAllByRole("listitem").map(item => item.textContent)).toEqual([
    "tests › tests/test_pricing.py::test_shipping — newly failing", "integration: new failure", "unit: test count 6 → 4",
  ]);
});

test.each(["listed", "unlisted"])("links only kept branches from Changes and opens their %s run on Tasks", async listing => {
  const patches = [
    { id: "held", status: "proposed", outcome: "blocked", branch: "vf/held" },
    { id: "kept", status: "proposed", outcome: "proposed", branch: "vf/kept" },
    { id: "discarded", status: "proposed", outcome: "discarded", branch: "vf/discarded" },
    { id: "applied", status: "applied", outcome: "proposed", branch: "vf/applied" },
    { id: "no-branch", status: "proposed", outcome: "blocked", branch: null },
  ].map(patch => ({ ...patch, execution: { ...execution, state: "completed", id: patch.id, task_key: `task-${patch.id}`, events: [] } }));
  const detail = { ...run, state: "completed", mode: "local", tasks: patches.map(patch => patch.id),
    entries: patches.map(patch => ({ task_key: patch.execution.task_key, execution: patch.execution,
      session: { id: patch.id, live: false, state: "ended", outcome: patch.outcome, branch: patch.branch } })) };
  const fetch = mock((path, method) => {
    expect(method).toBe("GET");
    if (path === "/api/health") return Response.json({ status: "online" });
    if (path === "/api/providers") return Response.json([]);
    if (path === "/api/workspace") return Response.json({ agents: [], chat_available: true,
      projects: [{ id: "p", path: "synthetic", name: "Fixture", default: true }] });
    if (path === `${base}/changes`) return Response.json({
      apply_note: "Applying patches to a project is disabled until Milestone D.",
      changes: patches.map(({ id, status, execution }) => ({ id, status, execution, sha256: revision,
        base_revision: revision, files: [], unclaimed: [], claimed_unchanged: [], created_at: stamp })),
    });
    if (path === `${base}/tasks`) return Response.json({ executions: [], runs: listing === "listed" ? [detail] : [] });
    if (path === runUrl) return Response.json(detail);
    if (path === `${base}/branches`) return Response.json({ current: "main", branches: ["main"] });
    if (path === `${base}/sessions/held/review` || path === `${base}/sessions/kept/review`
      || path === `${base}/sessions/applied/review`) return Response.json({ reviews: null, approval: null });
    throw new Error(`Unexpected request ${path}`);
  });
  mount(<App />);
  fireEvent.click(screen.getByRole("button", { name: "Overview" }));
  const changes = screen.getByRole<HTMLButtonElement>("button", { name: /Changes/ });
  await waitFor(() => expect(changes.disabled).toBe(false));
  fireEvent.click(changes);
  const name = "Review and merge on Tasks";
  await waitFor(() => expect(screen.getAllByRole("button", { name })).toHaveLength(2));
  for (const id of ["discarded", "applied", "no-branch"]) {
    const card = within(screen.getByText(`task-${id}`).closest("section")!);
    expect(card.queryByRole("button", { name })).toBeNull();
  }
  fireEvent.click(within(screen.getByText("task-held").closest("section")!).getByRole("button", { name }));
  expect(screen.getByRole("heading", { name: "Tasks" })).toBeTruthy();
  const runView = await screen.findByLabelText("Run view");
  expect(within(runView).getByLabelText("Branch vf/held")).toBeTruthy();
  expect(fetch.mock.calls.some(([path]) => path === `${base}/tasks`)).toBe(true);
});
