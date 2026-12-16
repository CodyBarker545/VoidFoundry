import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, expect, test, vi } from "vitest";
import { PlanActivity } from "../src/Execution";
import { ValidationPage } from "../src/Validation";

afterEach(() => { cleanup(); vi.unstubAllGlobals(); });

const wrap = (ui: React.ReactNode) => render(<QueryClientProvider client={new QueryClient()}>{ui}</QueryClientProvider>);
const ok = (data: unknown, status = 200) => ({ ok: status < 400, status, json: async () => data });
const policy = { agent_execution: true, roles: ["r"], role_write: {}, path_classes: {}, concurrency: 1, max_attempts: 3,
  mode: "local", allow_full_access: false };
const session = { id: "s3", state: "ended", outcome: "blocked", live: false, provider: "claude", model: null, mode: "ask",
  turns: 2, tool_calls: 3, denials: 0, waiting_approvals: 0, branch: "vf/s3", error: null, last_event: null,
  telemetry: { uncached_input: null, cache_write: null, cache_read: null, output: null, requests: null, cli_cost_usd: null, unavailable: [] } };
const attempt = { attempt: 1, passed: false, revision: "abc", seconds: 1, patch_lines: 1, gate: 0, integrity: [], checks: [], failures: [] };
const escalation = (resolution: string | null) => ({ id: "esc1", trigger: "limits", reason: "Round limit reached",
  options: ["abandon"], resolution, note: null, resolved_by: null, resolved_at: null });
const integration = { id: "int1", kind: "merge", state: "validated", reason: null, session_id: "s3", run_id: "r1", target: "main",
  target_before: "b".repeat(40), merge_commit: "c".repeat(40), patch_sha256: null, approval_id: null, members: [],
  revert_commit: null, reverted_by: null, reverted_at: null, validated_at: null, can_revert: false,
  validation: { required: true, revert_on_failure: false, runs: [] }, created_at: "t", updated_at: "t" };

test("run view resolves an escalation and refetches the run; a merge links to its integration", async () => {
  let resolution: string | null = null;
  const calls: { url: string; method: string; headers: string | null }[] = [];
  vi.stubGlobal("fetch", async (url: string, init?: RequestInit) => {
    const method = init?.method ?? "GET";
    calls.push({ url, method, headers: new Headers(init?.headers).get("X-Void-Foundry") });
    if (url.endsWith("/escalations/esc1/resolve")) { resolution = "accept_and_hold"; return ok({ escalation: escalation(resolution) }); }
    if (url.endsWith("/s3/merge")) return ok({ merged: true, commit: "0123456789abcdef", conflicts: [], integration_id: "int1" });
    if (url.endsWith("/integrations/int1")) return ok(integration);
    if (url.endsWith("/approval") || url.endsWith("/review")) return ok({ approval: null, reviews: [], outcome: null });
    if (url.endsWith("/branches")) return ok({ current: "main", branches: ["main"] });
    if (url.includes("/runs/r1")) return ok({ id: "r1", plan_version: 1, state: "completed", tasks: ["fix"], base_revision: "b",
      detail: null, created_at: "", concurrency: 1, mode: "local", entries: [{ task_key: "fix",
        execution: { id: "e3", task_key: "fix", state: "completed", provider: "claude", attempt: 1, output: { status: "blocked", findings: [] } },
        session, validation: { attempts: [attempt], corrections: [], escalation: escalation(resolution) } }] });
    return ok({ executions: [], runs: [{ id: "r1", plan_version: 1, state: "completed", tasks: [], base_revision: "b", detail: null, created_at: "" }], policy });
  });
  wrap(<PlanActivity projectId="p" conversationId="c" version={1} approved enabled onChange={() => {}} />);
  await screen.findByText("Awaiting resolution");
  fireEvent.click(screen.getByRole("button", { name: "Accept and hold" }));
  await screen.findByText("Resolution: accept_and_hold");
  expect(calls.filter(c => c.url.includes("/runs/r1") && c.method === "GET").length).toBeGreaterThan(1);
  expect(calls.every(c => c.headers === "local")).toBe(true);
  fireEvent.click(screen.getByLabelText("I reviewed the escalation and want to merge anyway", { exact: false }));
  fireEvent.click(await screen.findByText("Merge into main"));
  fireEvent.click(await screen.findByRole("button", { name: "View integration int1" }));
  await screen.findByLabelText("Integration int1");
});

test("Validation page has an Integrations tab that lists integrations", async () => {
  const urls: string[] = [];
  vi.stubGlobal("fetch", async (url: string) => {
    urls.push(url);
    if (url.endsWith("/tasks")) return ok({ runs: [] });
    if (url.endsWith("/integrations")) return ok({ integrations: [integration] });
    return ok({}, 404);
  });
  wrap(<ValidationPage projectId="p" />);
  await screen.findByText("No runs yet.");
  expect(urls).not.toContain("/api/projects/p/integrations");
  fireEvent.click(screen.getByRole("button", { name: "Integrations" }));
  await waitFor(() => expect(screen.getByText("validated")).toBeTruthy());
  expect(screen.getByText("c".repeat(10))).toBeTruthy();
});
