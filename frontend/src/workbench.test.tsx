import { afterEach, expect, test, vi } from "vitest";
import { cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import Workbench from "./Workbench";
import { SessionTimeline } from "./Execution";

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
  sessionStorage.clear();
});

const base = "/api/projects/synthetic/sessions";
const path = base + "/session";
type EventData = { sequence: number; kind: string; data: Record<string, unknown> };

function fake(events: EventData[] = [], running = false) {
  const calls: { path: string; method: string; data: unknown }[] = [];
  const row = { id: "session", state: "active", outcome: null, branch: "vf/session",
    provider: "mock", model: "fixture", effort: "high", mode: "ask", turns: 0,
    running, interruptible: running, telemetry: { output: 4, cache_read: null }, turn_telemetry: { 1: { output: 4 } } };
  const result = (data: unknown) => ({ ok: true, json: async () => data });
  vi.stubGlobal("fetch", async (url: string, init?: RequestInit) => {
    const [target, query = ""] = url.split("?");
    const method = init?.method ?? "GET";
    const data = init?.body ? JSON.parse(String(init.body)) : undefined;
    calls.push({ path: target, method, data });
    if (target === base && method === "GET") return result({  sessions: [row, { ...row, id: "second", branch: "vf/second", model: "another" }], enabled: true,
      providers: [{ id: "mock", name: "Mock", efforts: ["high"], models: [{ id: "fixture", modes: ["ask"] }] }] });
    if (target === base + "/second") return result({ ...row, id: "second" });
    if (target === base + "/second/events") return result({ events: [] });
    if (target === base || target === path) return result(row);
    if (target === path + "/events") {
      const after = Number(new URLSearchParams(query).get("after"));
      return result({ events: events.filter(e => e.sequence > after) });
    }
    if (target === path + "/tree") return result({ entries: [{ path: "src/test.py", folder: false }] });
    if (target === path + "/review") return result({ findings: [] });
    if (target === path + "/diff") return result({ diff: "+synthetic committed diff" });
    if (target === path + "/messages") {
      row.turns = 1;
      events.push(
        { sequence: 1, kind: "turn.started", data: {} },
        { sequence: 2, kind: "message.delta", data: { text: "Synthetic " } },
        { sequence: 3, kind: "message.completed", data: { text: "Synthetic answer" } },
        { sequence: 4, kind: "reasoning.delta", data: { text: "Synthetic reasoning" } },
        { sequence: 5, kind: "tool.started", data: { call_id: "tool", tool: "shell", summary: "pytest" } },
        { sequence: 6, kind: "tool.output", data: { call_id: "tool", text: "bounded output" } },
        { sequence: 7, kind: "tool.completed", data: { call_id: "tool", exit_code: 0 } },
        { sequence: 8, kind: "file.changed", data: { path: "src/test.py", change: "update", diff: "+pass" } },
        { sequence: 9, kind: "plan.updated", data: { items: [{ step: "Verify fixture", status: "completed" }] } },
        { sequence: 10, kind: "turn.completed", data: {} },
      );
      return result({ outcome: "completed" });
    }
    if (target.includes("/approvals/")) {
      events.push({ sequence: events.length + 1, kind: "approval.resolved",
        data: { request_id: target.split("/").at(-1), decision: data.decision, reason: "operator" } });
      return result({ accepted: true });
    }
    if (target === path + "/interrupt") return result({ interrupted: true });
    if (target === path + "/end") return result({ ...row, state: "ended", outcome: "discarded", branch: null });
    throw new Error("Unexpected request");
  });
  return calls;
}

test("creates and sends, then renders streamed output, tools, diffs, plans and usage", async () => {
  const calls = fake();
  render(<Workbench projectId="synthetic" onBack={() => {}} />);
  await screen.findByRole("button", { name: "Start session" });
  fireEvent.change(screen.getByLabelText("Effort"), { target: { value: "high" } });
  fireEvent.click(screen.getByRole("button", { name: "Start session" }));
  const composer = await screen.findByRole("textbox", { name: "Message" });
  fireEvent.change(composer, { target: { value: "Synthetic prompt" } });
  fireEvent.click(screen.getByRole("button", { name: "Send" }));
  await screen.findByText("Synthetic answer");
  expect(calls.some(call => call.path === base && call.method === "POST" &&
    JSON.stringify(call.data) === JSON.stringify({ provider: "mock", model: "fixture", mode: "ask", effort: "high" }))).toBe(true);
  expect(calls.some(call => call.path === path + "/messages" && JSON.stringify(call.data) ===
    JSON.stringify({ text: "Synthetic prompt" }))).toBe(true);
  expect(screen.getByText("Reasoning").parentElement?.hasAttribute("open")).toBe(false);
  expect(screen.getByText(/pytest.*Exit 0/)).toBeTruthy();
  expect(screen.getByText("+pass")).toBeTruthy();
  expect(screen.getByText(/Verify fixture/)).toBeTruthy();
  expect(screen.getByText("Turn 1 usage")).toBeTruthy();
  expect(screen.getAllByText("Unavailable").length).toBeGreaterThan(0);
  await waitFor(() => expect((composer as HTMLTextAreaElement).disabled).toBe(false));
  fireEvent.change(composer, { target: { value: "Read @src" } });
  fireEvent.click(await screen.findByRole("button", { name: "src/test.py" }));
  expect((composer as HTMLTextAreaElement).value).toBe("Read @src/test.py ");
  for (const command of ["/diff", "/cost", "/help", "/clear"]) {
    fireEvent.change(composer, { target: { value: command } });
    fireEvent.keyDown(composer, { key: "Enter", ctrlKey: true });
    if (command === "/diff") await screen.findByText("+synthetic committed diff");
    if (command === "/cost") expect(screen.getByText("CLI cost (USD) Unavailable")).toBeTruthy();
    if (command === "/help") expect(screen.getByText(/Ctrl\+Enter sends/)).toBeTruthy();
  }
  expect(screen.queryByText("Synthetic answer")).toBeNull();
  expect(calls.filter(call => call.path === path + "/messages")).toHaveLength(1);
});

test("reattaches after refresh and submits approval scopes and both interrupt controls", async () => {
  sessionStorage.setItem("vf.workbench.session.synthetic", "session");
  const events: EventData[] = [{ sequence: 1, kind: "turn.started", data: {} },
    ...["first", "second", "third"].map((request_id, index) => ({ sequence: index + 2, kind: "approval.requested",
      data: { request_id, kind: "command", details: { command: request_id } } }))];
  const calls = fake(events, true);
  render(<Workbench projectId="synthetic" onBack={() => {}} />);
  const cards = await screen.findAllByRole("region", { name: "Approval request" });
  cards[0].focus();
  fireEvent.keyDown(cards[0], { key: "a" });
  fireEvent.click(within(cards[1]).getByRole("button", { name: "Allow for session" }));
  cards[2].focus();
  fireEvent.keyDown(cards[2], { key: "d" });
  await waitFor(() => expect(calls.filter(call => call.path.includes("/approvals/")).map(call => call.data))
    .toEqual([{ decision: "allow" }, { decision: "allow_session" }, { decision: "deny" }]));
  const interrupt = await screen.findByRole("button", { name: "Interrupt" });
  await waitFor(() => expect((interrupt as HTMLButtonElement).disabled).toBe(false));
  fireEvent.click(interrupt);
  await waitFor(() => expect(calls.filter(call => call.path === path + "/interrupt")).toHaveLength(1));
  await waitFor(() => expect((interrupt as HTMLButtonElement).disabled).toBe(false));
  fireEvent.keyDown(window, { key: "Escape" });
  await waitFor(() => expect(calls.filter(call => call.path === path + "/interrupt")).toHaveLength(2));
});


test("open sessions preserve separate drafts and hidden-tab notifications are opt-in", async () => {
  sessionStorage.setItem("vf.workbench.session.synthetic", "session");
  const events: EventData[] = [];
  fake(events);
  const notify = Object.assign(vi.fn(function () {}), { permission: "granted", requestPermission: async () => "granted" });
  vi.stubGlobal("Notification", notify);
  vi.spyOn(document, "hidden", "get").mockReturnValue(true);
  render(<Workbench projectId="synthetic" onBack={() => {}} />);
  const first = await screen.findByRole("textbox", { name: "Message" });
  fireEvent.change(first, { target: { value: "first draft" } });
  fireEvent.click(await screen.findByRole("button", { name: /mock.*another/ }));
  const second = await screen.findByRole("textbox", { name: "Message" });
  expect((second as HTMLTextAreaElement).value).toBe("");
  fireEvent.change(second, { target: { value: "second draft" } });
  fireEvent.click(screen.getByRole("button", { name: "Open session 1" }));
  await waitFor(() => expect((screen.getByRole("textbox", { name: "Message" }) as HTMLTextAreaElement).value)
    .toBe("first draft"));
  expect(notify).not.toHaveBeenCalled();
  fireEvent.click(screen.getByRole("button", { name: "Browser notifications" }));
  await waitFor(() => expect(screen.getByRole("button", { name: "Browser notifications" }).getAttribute("aria-pressed"))
    .toBe("true"));
  events.push({ sequence: 1, kind: "turn.completed", data: {} });
  await waitFor(() => expect(notify).toHaveBeenCalledWith("Agent turn completed"));
  vi.spyOn(document, "hidden", "get").mockReturnValue(false);
  events.push({ sequence: 2, kind: "approval.requested", data: { request_id: "visible", kind: "command" } });
  await screen.findByRole("region", { name: "Approval request" });
  expect(notify).toHaveBeenCalledTimes(1);
});

test("existing plan-card timeline reads task-session events without mutation controls", async () => {
  const fetchMock = vi.fn(async () => ({ ok: true, json: async () => ({
    session: { live: false }, events: [{ sequence: 1, kind: "message.completed", data: { text: "Task result" } }],
  }) }));
  vi.stubGlobal("fetch", fetchMock);
  render(<SessionTimeline projectId="synthetic" sessionId="task-session" />);
  await screen.findByText(/Task result/);
  expect(fetchMock.mock.calls).toHaveLength(1);
  expect(fetchMock).toHaveBeenCalledWith("/api/projects/synthetic/sessions/task-session/events?after=0", expect.anything());
  expect(screen.queryByRole("button")).toBeNull();
});
