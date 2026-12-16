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

test("finished task branches show findings, merge, discard and an integration branch", async () => {
  const done = (id: string, outcome: string) => ({ id, state: "ended", outcome, live: false, provider: "claude", model: null,
    mode: "ask", turns: 2, tool_calls: 4, denials: 0, waiting_approvals: 0, branch: `vf/${id}`, error: null, last_event: null,
    telemetry: { uncached_input: null, cache_write: null, cache_read: null, output: null, requests: null, cli_cost_usd: null,
      unavailable: [] } });
  const entries = [
    { task_key: "cooldown", execution: { ...execution, id: "e1", output: { status: "proposed", summary: "", branch: "vf/s1" } },
      session: done("s1", "proposed") },
    { task_key: "checks", execution: { ...execution, id: "e2", task_key: "checks", output: { status: "blocked", summary: "",
      branch: "vf/s2", findings: [{ rule: "protected", path: "project.godot" }] } }, session: done("s2", "blocked") },
  ];
  const posts: { url: string; body: unknown }[] = [];
  vi.stubGlobal("confirm", () => true);
  vi.stubGlobal("fetch", async (url: string, init?: RequestInit) => {
    const ok = (data: unknown, status = 200) => ({ ok: status < 400, status, json: async () => data });
    if (init?.method === "POST") {
      posts.push({ url, body: init.body ? JSON.parse(String(init.body)) : undefined });
      if (url.endsWith("/s1/merge")) return ok({ detail: { code: "dirty_target" } }, 409);
      if (url.endsWith("/s2/merge")) return ok({ merged: false, commit: null, conflicts: ["src/a.py"] });
      if (url.endsWith("/integrate")) return ok({ branch: "vf/run-r1", merged: ["vf/s1", "vf/s2"], failed: null, conflicts: [],
        commit: "0123456789abcdef" });
      return ok({ outcome: "discarded" });
    }
    if (url.endsWith("/branches")) return ok({ current: "main", branches: ["main", "release"] });
    if (url.includes("/runs/r1")) return ok({ id: "r1", plan_version: 1, state: "completed", tasks: ["cooldown", "checks"],
      base_revision: "b", detail: null, created_at: "", entries, concurrency: 2, mode: "local" });
    return ok({ executions: [], runs: [{ id: "r1", plan_version: 1, state: "completed", tasks: [], base_revision: "b",
      detail: null, created_at: "" }], policy: { ...policy, mode: "local", allow_full_access: true } });
  });
  wrap(<PlanActivity projectId="p" conversationId="c" version={1} approved enabled onChange={() => {}} />);
  expect(await screen.findByText(/Task runs never use it/)).toBeTruthy();
  expect(await screen.findByText("project.godot")).toBeTruthy();
  expect(screen.getByText(/review gate: 1 finding/)).toBeTruthy();
  const merges = await screen.findAllByText("Merge into main") as HTMLButtonElement[];
  expect(merges[1].disabled).toBe(true);  // findings must be confirmed first
  fireEvent.click(merges[0]);
  expect(await screen.findByText(/uncommitted changes/)).toBeTruthy();  // Git output is never echoed
  fireEvent.click(screen.getByText("I reviewed these findings and want to merge anyway"));
  fireEvent.change(screen.getByLabelText("Merge vf/s2 into"), { target: { value: "release" } });
  fireEvent.click(screen.getByText("Merge into release"));
  expect(await screen.findByText(/stopped on conflicts, nothing was changed: src\/a.py/)).toBeTruthy();
  expect(posts.find(p => p.url.endsWith("/s2/merge"))?.body).toEqual({ target: "release", confirm: true });
  expect(posts.find(p => p.url.endsWith("/s1/merge"))?.body).toEqual({ confirm: false });  // checked-out branch: no target
  fireEvent.click(screen.getAllByText("Discard")[0]);
  await waitFor(() => expect(posts.some(p => p.url === "/api/projects/p/sessions/s1/discard")).toBe(true));
  const build = screen.getByText("Build integration branch") as HTMLButtonElement;
  expect(build.disabled).toBe(true);
  fireEvent.click(screen.getByText("Include branches with review findings"));
  fireEvent.click(build);
  expect(await screen.findByText(/from 2 branch\(es\) at/)).toBeTruthy();
  expect(posts.find(p => p.url.endsWith("/runs/r1/integrate"))?.body).toEqual({ confirm: true });
});

test("run view shows parallel sessions live, opens a timeline and cancels one or all", async () => {
  const telemetry = { uncached_input: 6, cache_write: 1000, cache_read: 2000, output: 40, requests: 2, cli_cost_usd: 0.05,
    unavailable: [] };
  const live = (id: string, branch: string) => ({ id, state: "active", outcome: null, live: true, provider: "claude",
    model: null, mode: "ask", turns: 1, tool_calls: 3, denials: 0, waiting_approvals: id === "s2" ? 1 : 0, branch,
    error: null, last_event: null, telemetry });
  const entries = [
    { task_key: "cooldown", execution: { ...execution, id: "e1", state: "running", patch: null, output: null, provider: "claude" },
      session: live("s1", "vf/s1") },
    { task_key: "checks", execution: { ...execution, id: "e2", task_key: "checks", state: "running", patch: null, output: null,
      provider: "codex" }, session: live("s2", "vf/s2") },
  ];
  const calls = stub((url, method) => method === "POST" ? { cancelling: true }
    : url.includes("/runs/r1") ? { id: "r1", plan_version: 1, state: "active", tasks: ["cooldown", "checks"], base_revision: "b",
      detail: null, created_at: "", entries, concurrency: 2, mode: "local" }
    : url.includes("/sessions/s1/events") ? { session: { ...live("s1", "vf/s1"), live: false }, events: [
      { sequence: 1, kind: "session.started", data: {}, at: "" },
      { sequence: 2, kind: "tool.started", data: { tool: "edit", summary: "src/taunt.py" }, at: "" },
      { sequence: 3, kind: "message.delta", data: { text: "hidden" }, at: "" }] }
    : url.includes("/tasks") ? { executions: [], runs: [{ id: "r1", plan_version: 1, state: "active", tasks: ["cooldown", "checks"],
      base_revision: "b", detail: null, created_at: "" }], policy: { ...policy, mode: "local", concurrency: 2 } }
    : undefined);
  wrap(<PlanActivity projectId="p" conversationId="c" version={1} approved enabled onChange={() => {}} />);
  expect(await screen.findByText(/2 of 2 running in parallel · own worktree and branch per task/)).toBeTruthy();
  expect(screen.getByText("vf/s1")).toBeTruthy();
  expect(screen.getByText("waiting for approval")).toBeTruthy();
  expect(screen.getAllByText(/3,046 tokens · ~\$0.05/)).toHaveLength(2);
  fireEvent.click(screen.getAllByText("Open")[0]);
  expect(await screen.findByText("edit: src/taunt.py")).toBeTruthy();
  expect(screen.queryByText("hidden")).toBeNull();  // streaming deltas stay out of the timeline
  fireEvent.click(screen.getAllByText("Cancel")[1]);
  await waitFor(() => expect(calls.some(c => c.url === "/api/projects/p/tasks/e2/cancel" && c.method === "POST")).toBe(true));
  fireEvent.click(screen.getByText("Cancel all"));
  await waitFor(() => expect(calls.some(c => c.url === "/api/projects/p/runs/r1/cancel" && c.method === "POST")).toBe(true));
});

test("run view shows validation attempts, corrections and an escalation that must be confirmed", async () => {
  const session = { id: "s3", state: "ended", outcome: "blocked", live: false, provider: "claude", model: null, mode: "ask",
    turns: 2, tool_calls: 3, denials: 0, waiting_approvals: 0, branch: "vf/s3", error: null, last_event: null,
    telemetry: { uncached_input: null, cache_write: null, cache_read: null, output: null, requests: null, cli_cost_usd: null,
      unavailable: [] } };
  const failure = { check: "tests", cls: "test", detail: "test_regression", test: "tests/test_calc.py::test_add", route: "agent" };
  const attempt = (n: number) => ({ attempt: n, passed: false, revision: `abc${n}`, seconds: 3, patch_lines: 4, gate: 0,
    checks: [{ name: "tests", kind: "test", exit_code: 1, total: 2, timed_out: false, missing: false,
      evidence: "E   assert -1 == 5" }], failures: [failure], integrity: [] });
  const validation = { attempts: [attempt(1), attempt(2)],
    corrections: [{ round: 1, reason: "correction round 1 of 2", items: 1 }],
    escalation: { trigger: "ineffective_correction", reason: "the same failures are still open after a correction",
      options: ["extend corrections (operator)", "abandon"], resolution: null } };
  const entries = [{ task_key: "fix", execution: { ...execution, id: "e3", task_key: "fix", output: { status: "blocked",
    summary: "", branch: "vf/s3", findings: [], validation: { status: "escalated" } } }, session, validation }];
  const posts: { url: string; body: unknown }[] = [];
  vi.stubGlobal("fetch", async (url: string, init?: RequestInit) => {
    const ok = (data: unknown, status = 200) => ({ ok: status < 400, status, json: async () => data });
    if (init?.method === "POST") {
      posts.push({ url, body: init.body ? JSON.parse(String(init.body)) : undefined });
      return ok({ merged: true, commit: "0123456789abcdef", conflicts: [] });
    }
    if (url.endsWith("/branches")) return ok({ current: "main", branches: ["main"] });
    if (url.includes("/runs/r1")) return ok({ id: "r1", plan_version: 1, state: "completed", tasks: ["fix"],
      base_revision: "b", detail: null, created_at: "", entries, concurrency: 2, mode: "local" });
    return ok({ executions: [], runs: [{ id: "r1", plan_version: 1, state: "completed", tasks: [], base_revision: "b",
      detail: null, created_at: "" }], policy: { ...policy, mode: "local", allow_full_access: false } });
  });
  wrap(<PlanActivity projectId="p" conversationId="c" version={1} approved enabled onChange={() => {}} />);
  expect(await screen.findByLabelText("Validation")).toBeTruthy();
  expect(screen.getByText("validation escalated")).toBeTruthy();
  expect(screen.getAllByText(/test regression/)).toHaveLength(2);
  expect(screen.getAllByText(/sent to the agent/)).toHaveLength(2);
  expect(screen.getByText(/Round 1: 1 item\(s\) sent back to the same session/)).toBeTruthy();
  expect(screen.getByText(/the same failures are still open after a correction/)).toBeTruthy();
  expect(screen.queryByText(/review gate:/)).toBeNull();  // held by the escalation, not by gate findings
  const merge = await screen.findByText("Merge into main") as HTMLButtonElement;
  expect(merge.disabled).toBe(true);
  fireEvent.click(screen.getByText("I reviewed the escalation and want to merge anyway"));
  fireEvent.click(merge);
  await waitFor(() => expect(posts.find(p => p.url.endsWith("/s3/merge"))?.body).toEqual({ confirm: true }));
});
