import { test, expect, vi, afterEach } from "vitest";
import { render, screen, fireEvent, cleanup, waitFor } from "@testing-library/react";
import { QueryClientProvider, QueryClient } from "@tanstack/react-query";
import Chat from "../../src/archive/main-chat/Chat";
import WorkflowPicker, { fillText } from "../../src/archive/main-chat/WorkflowPicker";

// Keep the 3D viewer (and its `three` dependency) out of this test: it is unrelated to the picker.
vi.mock("../../src/changes/AssetPreview", () => ({ ChangeAssets: () => null }));

afterEach(() => { cleanup(); vi.unstubAllGlobals(); });

const workflows = [
  { name: "fix-with-test", description: "Reproduce, fix, verify.", task_count: 2, hash: "a".repeat(64),
    placeholders: [{ name: "goal", label: "Problem to fix", max_length: 300 }, { name: "area", label: "Area", max_length: 120 }],
    tasks: [{ key: "reproduce", role: "qa_engineer", title: "Reproduce with a failing test", description: "Test for {goal} in {area}." },
            { key: "fix", role: "engineering_lead", title: "Fix the problem", description: "Fix {goal}." }] },
  { name: "refactor-safe", description: "Refactor.", task_count: 1, hash: "b".repeat(64),
    placeholders: [{ name: "goal", label: "Refactoring", max_length: 300 }],
    tasks: [{ key: "baseline", role: "qa_engineer", title: "Baseline", description: "Baseline for {goal}." }] },
];

function stub(failure?: { status: number; detail: string }) {
  const calls: { url: string; method: string; body?: unknown }[] = [];
  vi.stubGlobal("fetch", async (url: string, init?: RequestInit) => {
    calls.push({ url, method: init?.method ?? "GET", body: init?.body ? JSON.parse(String(init.body)) : undefined });
    if (url === "/api/workflows") return { ok: true, status: 200, json: async () => workflows };
    if (failure) return { ok: false, status: failure.status, json: async () => ({ detail: failure.detail }) };
    return { ok: true, status: 200, json: async () => ({ version: 1 }) };
  });
  return calls;
}

async function open() {
  fireEvent.click(screen.getByText("Start from workflow"));
  await screen.findByLabelText("Workflow");
}

test("lists templates, fills placeholders, previews tasks and posts the values", async () => {
  const calls = stub();
  const created = vi.fn();
  render(<WorkflowPicker projectId="p1" conversationId="c1" onCreated={created} />);
  expect(calls).toHaveLength(0);  // nothing is fetched until the operator opens the picker
  await open();
  expect(screen.getByRole("option", { name: "fix-with-test" })).toBeTruthy();
  expect(screen.getByRole("option", { name: "refactor-safe" })).toBeTruthy();
  fireEvent.change(screen.getByLabelText("Workflow"), { target: { value: "fix-with-test" } });
  expect(screen.getByText(/Reproduce, fix, verify/)).toBeTruthy();
  expect(screen.getByText("Test for {goal} in {area}.")).toBeTruthy();
  const create = screen.getByText("Create plan") as HTMLButtonElement;
  expect(create.disabled).toBe(true);
  fireEvent.change(screen.getByLabelText("Problem to fix"), { target: { value: "Login fails" } });
  expect(create.disabled).toBe(true);
  fireEvent.change(screen.getByLabelText("Area"), { target: { value: "auth" } });
  expect(screen.getByText("Test for Login fails in auth.")).toBeTruthy();
  expect(screen.getByText("Fix Login fails.")).toBeTruthy();
  fireEvent.click(create);
  await waitFor(() => expect(created).toHaveBeenCalled());
  const post = calls.find(c => c.method === "POST")!;
  expect(post.url).toBe("/api/projects/p1/conversations/c1/plan/from-workflow");
  expect(post.body).toEqual({ workflow: "fix-with-test", values: { goal: "Login fails", area: "auth" } });
  expect(screen.queryByLabelText("Workflow")).toBeNull();
});

test("server errors are shown and the picker stays open", async () => {
  stub({ status: 409, detail: "This conversation already has a plan" });
  const created = vi.fn();
  render(<WorkflowPicker projectId="p1" conversationId="c1" onCreated={created} />);
  await open();
  fireEvent.change(screen.getByLabelText("Workflow"), { target: { value: "refactor-safe" } });
  fireEvent.change(screen.getByLabelText("Refactoring"), { target: { value: "Split parser" } });
  fireEvent.click(screen.getByText("Create plan"));
  expect((await screen.findByRole("alert")).textContent).toContain("already has a plan");
  expect(created).not.toHaveBeenCalled();
  expect(screen.getByLabelText("Workflow")).toBeTruthy();
});

test("a failing template list is reported", async () => {
  vi.stubGlobal("fetch", async () => ({ ok: false, status: 422, json: async () => ({ detail: "A workflow template file is invalid." }) }));
  render(<WorkflowPicker projectId="p1" conversationId="c1" onCreated={() => {}} />);
  fireEvent.click(screen.getByText("Start from workflow"));
  expect((await screen.findByRole("alert")).textContent).toContain("template file is invalid");
});

test("fillText replaces declared slots once and leaves unfilled slots visible", () => {
  expect(fillText("a {goal} b {area}", { goal: "{area}", area: "" })).toBe("a {area} b {area}");
});

const team = { orchestrator: { name: "Orchestrator", mission: "Coordinate", preferred_provider: "claude" } };
const plan = { id: "p", current_version: 1, approvals: { plan: "pending" }, mandatory_approvals: [], versions: [] };

function chat(withPlan: boolean) {
  vi.stubGlobal("fetch", async (url: string) => {
    const reply = (data: unknown) => ({ ok: true, status: 200, json: async () => data, text: async () => JSON.stringify(data) });
    if (url.endsWith("/chat")) return reply({ team, conversations: [{ id: "c1", title: "T", archived: false, revision: 1 }],
      permissions: { conversation: true, planning: true, agent_execution: false, apply_changes: false }, providers: [], budget: 0 });
    if (url.endsWith("/chat/c1")) return reply({ id: "c1", title: "T", archived: false, revision: 1, messages: [],
      plan: withPlan ? plan : null, active: null });
    return reply({});
  });
  render(<QueryClientProvider client={new QueryClient()}>
    <Chat project={{ id: "sample", name: "Synthetic", path: "x" }} />
  </QueryClientProvider>);
}

test("the picker is offered without a plan and hidden when a plan exists", async () => {
  chat(false);
  fireEvent.click(await screen.findByText("T"));
  await screen.findByText("Start from workflow");
  cleanup();
  chat(true);
  fireEvent.click(await screen.findByText("T"));
  await screen.findByLabelText("Message");
  expect(screen.queryByText("Start from workflow")).toBeNull();
});
