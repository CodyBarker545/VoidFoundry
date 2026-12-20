import { afterEach, expect, test, vi } from "vitest";
import { cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import Chat from "../../src/archive/main-chat/Chat";
import type { AssignmentChoice, TaskAssignment } from "../../src/archive/main-chat/Assignment";

afterEach(() => { cleanup(); vi.unstubAllGlobals(); });

const thread = { id: "c1", title: "Assignment review", archived: false, revision: 1 };
const task = (key: string, title: string, assignment?: TaskAssignment) => ({
  key, title, assignment, role: "developer", description: title + " details", dependencies: [],
  deliverables: [], acceptance: [], validation: [],
});
const tasks = [
  task("api", "API task", { provider: "codex", model: "codex-test", source: "preference", editable: true }),
  task("ui", "UI task", { provider: "claude", model: null, source: "default", editable: true }),
  task("design", "Design task", { provider: "claude", model: "bound-model", source: "binding", editable: false }),
];

type ApprovalBody = {
  version: number; target?: string; assignment?: AssignmentChoice;
  run?: boolean; assignments?: Record<string, AssignmentChoice>;
};

async function openPlan({ legacy = false, rejection }: {
  legacy?: boolean; rejection?: { status: number; detail: unknown };
} = {}) {
  const calls: ApprovalBody[] = [];
  const messages = [{ id: "m1", role: "assistant", content: "Review the plan.", status: "complete",
    meta: { plan: { version: 1, changes: null } } }];
  function planView(approvals: Record<string, string> = {}, overrides: Record<string, AssignmentChoice> = {}) {
    return {
      id: "p1", current_version: 1, approvals, mandatory_approvals: [],
      ...(legacy ? {} : { allowed_providers: ["claude", "codex"] }),
      versions: [{ version: 1, message_id: "m1", changes: null, body: {
        objective: "Assignment fixture", unresolved_decisions: [], required_approvals: [],
        tasks: tasks.map(t => {
          if (legacy) return task(t.key, t.title);
          const chosen = overrides[t.key];
          return chosen ? task(t.key, t.title, { ...chosen, source: "approved", editable: true }) : t;
        }),
      } }],
    };
  }
  const approvals: Record<string, string> = {};
  const overrides: Record<string, AssignmentChoice> = {};
  const historyPlan = planView();
  vi.stubGlobal("fetch", async (url: string, init?: RequestInit) => {
    if (url.endsWith("/chat")) return Response.json({
      conversations: [thread], team: {}, permissions: { planning: true },
      providers: [{ name: "directory-only", real: false, default: true }],
    });
    // Keep GET at the initial state so the assertions depend on the approval response.
    if (url.endsWith("/chat/c1")) return Response.json({ ...thread, messages, plan: historyPlan, active: null });
    if (url.endsWith("/plan/approve") || url.endsWith("/plan/approve-all")) {
      const body: ApprovalBody = JSON.parse(String(init?.body));
      calls.push(body);
      if (rejection) return Response.json({ detail: rejection.detail }, { status: rejection.status });
      if (body.target !== undefined) {
        approvals[body.target] = "approved";
        if (body.assignment) overrides[body.target] = body.assignment;
        return Response.json(planView(approvals, overrides));
      }
      for (const key of ["plan", ...tasks.map(t => t.key)]) approvals[key] = "approved";
      Object.assign(overrides, body.assignments);
      return Response.json({ plan: planView(approvals, overrides), run_id: null, problems: [] });
    }
    throw new Error("Unexpected fixture request");
  });
  render(<QueryClientProvider client={new QueryClient()}>
    <Chat project={{ id: "demo", name: "Demo", path: "unused" }} />
  </QueryClientProvider>);
  fireEvent.click(await screen.findByRole("button", { name: thread.title }));
  await screen.findByLabelText("Development plan version 1");
  return calls;
}

function row(title: string) {
  return within(screen.getByText(title).closest("details")!);
}

function edit(title: string) {
  fireEvent.click(row(title).getByRole("button", { name: "Edit" }));
}

function approve(title: string) {
  fireEvent.click(row(title).getByRole("button", { name: "Approve task" }));
}

function approveAll() {
  fireEvent.click(screen.getByRole("button", { name: "Approve plan and all tasks" }));
}

test("shows effective providers, models, source labels and the binding lock", async () => {
  await openPlan();
  expect(row("API task").getByText("codex / codex-test")).toBeTruthy();
  expect(row("API task").getByText("preference")).toBeTruthy();
  expect(row("UI task").getByText("claude / provider default")).toBeTruthy();
  expect(row("UI task").getByText("default")).toBeTruthy();
  expect(row("Design task").getByText("claude / bound-model")).toBeTruthy();
  expect(row("Design task").getByText("binding")).toBeTruthy();
  expect(row("Design task").getByText("Locked by operator binding")).toBeTruthy();
  expect(row("Design task").queryByRole("button", { name: "Edit" })).toBeNull();
});

test("Edit exposes native labelled inputs and only allowed providers in order", async () => {
  await openPlan();
  edit("API task");
  const provider = row("API task").getByRole<HTMLSelectElement>("combobox", { name: "Provider for API task" });
  const model = row("API task").getByRole<HTMLInputElement>("textbox", { name: "Model for API task" });
  expect([...provider.options].map(option => option.value)).toEqual(["claude", "codex"]);
  expect(provider.value).toBe("codex");
  expect(model.value).toBe("codex-test");
});

test("an unchanged or reverted task edit sends no assignment", async () => {
  const calls = await openPlan();
  edit("API task");
  const model = row("API task").getByLabelText("Model for API task");
  fireEvent.change(model, { target: { value: "temporary" } });
  fireEvent.change(model, { target: { value: "codex-test" } });
  approve("API task");
  await row("API task").findByText("approved");
  expect(calls).toEqual([{ version: 1, target: "api" }]);
});

test("a changed approval sends exactly provider and model and renders the returned assignment", async () => {
  const calls = await openPlan();
  edit("API task");
  fireEvent.change(row("API task").getByLabelText("Provider for API task"), { target: { value: "claude" } });
  fireEvent.change(row("API task").getByLabelText("Model for API task"), { target: { value: "test:model-2.1" } });
  expect(row("API task").getByText("codex / codex-test")).toBeTruthy();
  approve("API task");
  await row("API task").findByText("claude / test:model-2.1");
  expect(row("API task").getAllByText("approved")).toHaveLength(2);
  expect(calls).toEqual([{ version: 1, target: "api", assignment: { provider: "claude", model: "test:model-2.1" } }]);
  expect(screen.getByRole("status").textContent).toBe("Assignment changes approved for API task.");
  expect(row("API task").queryByLabelText("Model for API task")).toBeNull();

  edit("API task");
  fireEvent.change(row("API task").getByLabelText("Model for API task"), { target: { value: "" } });
  approve("API task");
  await row("API task").findByText("claude / provider default");
  expect(calls[1]).toEqual({ version: 1, target: "api", assignment: { provider: "claude", model: null } });
});

test("approve-all includes only changed tasks", async () => {
  const calls = await openPlan();
  edit("API task");
  edit("UI task");
  fireEvent.change(row("UI task").getByLabelText("Model for UI task"), { target: { value: "ui-model" } });
  approveAll();
  await row("UI task").findByText("claude / ui-model");
  expect(calls).toEqual([{ version: 1, run: false, assignments: { ui: { provider: "claude", model: "ui-model" } } }]);
  expect(screen.getByRole("status").textContent).toBe("Assignment changes approved for UI task.");
});

test("approve-all without edits omits assignments", async () => {
  const calls = await openPlan();
  approveAll();
  await screen.findByText("Plan approved");
  expect(calls).toEqual([{ version: 1, run: false }]);
});

test("an invalid model is announced inline and blocks task and batch approval", async () => {
  const calls = await openPlan();
  edit("UI task");
  const model = row("UI task").getByLabelText("Model for UI task");
  fireEvent.change(model, { target: { value: "bad model" } });
  expect(model.getAttribute("aria-invalid")).toBe("true");
  expect(row("UI task").getByRole("alert").textContent).toMatch(/Use 1–64 characters/);
  approve("UI task");
  approveAll();
  expect(calls).toEqual([]);
});

test.each([
  { status: 422, detail: "Provider not allowed" },
  { status: 409, detail: "Assignment fixed by operator binding" },
])("shows a $status detail next to the rejected task", async rejection => {
  await openPlan({ rejection });
  edit("UI task");
  fireEvent.change(row("UI task").getByLabelText("Model for UI task"), { target: { value: "ui-model" } });
  approve("UI task");
  expect((await row("UI task").findByRole("alert")).textContent).toBe(rejection.detail);
  expect(row("API task").queryByRole("alert")).toBeNull();
  expect(row("UI task").getByLabelText<HTMLInputElement>("Model for UI task").value).toBe("ui-model");
});

test("shows a batch rejection by the submitted task even when detail has no task key", async () => {
  await openPlan({ rejection: { status: 422, detail: [{ msg: "Invalid model for the provider" }] } });
  edit("UI task");
  fireEvent.change(row("UI task").getByLabelText("Model for UI task"), { target: { value: "ui-model" } });
  approveAll();
  expect((await row("UI task").findByRole("alert")).textContent).toBe("Invalid model for the provider");
  expect(row("API task").queryByRole("alert")).toBeNull();
});

test("an older response shows no assignment UI and keeps both approval payloads unchanged", async () => {
  const calls = await openPlan({ legacy: true });
  expect(screen.queryByRole("button", { name: "Edit" })).toBeNull();
  expect(screen.queryByText("codex / codex-test")).toBeNull();
  expect(screen.queryByText("Locked by operator binding")).toBeNull();
  expect(screen.queryByRole("status")).toBeNull();
  approve("API task");
  await row("API task").findByText("approved");
  approveAll();
  await waitFor(() => expect(screen.getByText("Plan approved")).toBeTruthy());
  expect(calls).toEqual([{ version: 1, target: "api" }, { version: 1, run: false }]);
});
