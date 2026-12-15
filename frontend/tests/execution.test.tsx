import { test, expect, vi, afterEach } from "vitest";
import { render, screen, fireEvent, cleanup, waitFor } from "@testing-library/react";
import { QueryClientProvider, QueryClient } from "@tanstack/react-query";
import { ChangesPage, PlanActivity, TasksPage } from "../src/Execution";

afterEach(() => { cleanup(); vi.unstubAllGlobals(); });

const execution = {
  id: "e1", run_id: "r1", plan_version: 1, task_key: "cooldown", attempt: 1, state: "completed",
  role: "gameplay_engineer", title: "Taunt cooldown", provider: "mock", model: "mock-specialist", error: null,
  error_text: null, usage: null, created_at: "", base_revision: "03d556a41662", output: { status: "implemented", summary: "Added cooldown" },
  patch: { id: "p1", sha256: "abcdef0123456789", files: 1, status: "proposed" },
};
const policy = { agent_execution: true, roles: ["gameplay_engineer"], role_write: { gameplay_engineer: ["source"] },
  path_classes: { source: { globs: ["src/**"], protection: "writable" } }, concurrency: 1, max_attempts: 3 };

function stub(extra: (url: string, method: string) => unknown = () => undefined) {
  const calls: { url: string; method: string }[] = [];
  vi.stubGlobal("fetch", async (url: string, init?: RequestInit) => {
    const method = init?.method ?? "GET";
    calls.push({ url, method });
    const custom = extra(url, method);
    const data = custom ?? (url.includes("/tasks/e1") ? { ...execution, events: [{ sequence: 1, kind: "queued", summary: "Attempt 1 queued", at: "" }],
      contract: { task_key: "cooldown" }, contract_sha: "c0ffee" }
      : url.includes("/tasks") ? { executions: [execution], runs: [{ id: "r1", plan_version: 1, state: "completed", tasks: ["cooldown"],
        base_revision: "03d556a4", detail: "All selected tasks completed", created_at: "" }], policy }
      : url.endsWith("/changes/p1") ? { id: "p1", sha256: "abcdef0123456789", diff: "--- a/x\n+++ b/x\n@@ -1 +1 @@\n-old\n+new\n",
        manifest: { files: [], start_tree: "t", unclaimed: [], claimed_unchanged: [] }, execution }
      : { apply_note: "Applying patches to a project is disabled until Milestone D.", changes: [{ id: "p1", sha256: "abcdef0123456789",
        status: "proposed", base_revision: "03d556a4", files: [{ path: "src/taunt.py", change: "modified", lines_added: 1, lines_removed: 0 }],
        unclaimed: ["src/extra.py"], claimed_unchanged: [], created_at: "", execution }] });
    return { ok: true, status: 200, json: async () => data };
  });
  return calls;
}

const wrap = (ui: React.ReactNode) => render(<QueryClientProvider client={new QueryClient()}>{ui}</QueryClientProvider>);

test("tasks page shows policy, runs, executions and events", async () => {
  stub();
  wrap(<TasksPage projectId="p" />);
  expect(await screen.findByText(/Enabled for gameplay_engineer/)).toBeTruthy();
  expect(screen.getByText(/All selected tasks completed/)).toBeTruthy();
  fireEvent.click(screen.getByText("Taunt cooldown"));
  expect(await screen.findByText("Attempt 1 queued")).toBeTruthy();
});

test("changes page shows manifest, diff and a disabled apply", async () => {
  stub();
  wrap(<ChangesPage projectId="p" />);
  expect(await screen.findByText(/disabled until Milestone D/)).toBeTruthy();
  expect(screen.getByText(/Changed but not claimed by the agent: src\/extra.py/)).toBeTruthy();
  expect((screen.getByText("Apply") as HTMLButtonElement).disabled).toBe(true);
  fireEvent.click(screen.getByText("View diff"));
  expect(await screen.findByLabelText("Patch diff")).toBeTruthy();
});

test("plan activity starts a run only when approved and shows refusals", async () => {
  const calls = stub((url, method) => method === "POST" ? undefined : url.includes("/tasks")
    ? { executions: [], runs: [], policy } : undefined);
  const { rerender } = wrap(<PlanActivity projectId="p" conversationId="c" version={1} approved={false} enabled onChange={() => {}} />);
  expect((await screen.findByText("Run approved tasks") as HTMLButtonElement).disabled).toBe(true);
  vi.stubGlobal("fetch", async (url: string, init?: RequestInit) => {
    calls.push({ url, method: init?.method ?? "GET" });
    if (init?.method === "POST") return { ok: false, status: 409, json: async () => ({ detail: { problems: ["cooldown: approval is stale"] } }) };
    return { ok: true, status: 200, json: async () => ({ executions: [], runs: [], policy }) };
  });
  rerender(<QueryClientProvider client={new QueryClient()}>
    <PlanActivity projectId="p" conversationId="c" version={1} approved enabled onChange={() => {}} /></QueryClientProvider>);
  fireEvent.click(await screen.findByText("Run approved tasks"));
  expect(await screen.findByRole("alert")).toHaveProperty("textContent", "cooldown: approval is stale");
  await waitFor(() => expect(calls.some(c => c.url === "/api/projects/p/runs" && c.method === "POST")).toBe(true));
});
