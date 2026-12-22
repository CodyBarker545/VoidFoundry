import { afterEach, beforeEach, expect, test, vi } from "vitest";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act, cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import Workbench from "./Workbench";
import { SessionTimeline } from "./Execution";

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
  sessionStorage.clear();
});

/** The session actions live behind the "⋯" button: open it and return the menu items. */
async function openMenu() {
  fireEvent.click(await screen.findByRole("button", { name: "Session actions" }));
  return screen.getByRole("menu");
}
async function chooseAction(name: string) {
  await openMenu();
  fireEvent.click(screen.getByRole("menuitem", { name }));
}

const base = "/api/projects/synthetic/sessions";
const path = base + "/session";
type EventData = { sequence: number; kind: string; data: Record<string, unknown> };

function fake(events: EventData[] = [], running = false, fixtures: { findings?: unknown[]; patch?: string; missingFindings?: boolean; approval?: import("./workbench/approval").Review["approval"]; ended?: boolean; failedKeep?: boolean; outcome?: string; end?: (row: Record<string, unknown>) => Promise<unknown>; merge?: () => Response; refuseSend?: boolean; images?: boolean; uploadRefusal?: { status: number; code: string }; escalation?: unknown; directoryProviders?: () => unknown; extra?: (target: string, method: string, data: unknown) => Response | undefined } = {}) {
  const calls: { path: string; method: string; data: unknown }[] = [];
  const uploads: { media_type: string; data: string; name?: string }[] = [];
  const thumbnails: string[] = [];
  const row = { id: "session", state: fixtures.failedKeep ? "failed" : fixtures.ended || fixtures.outcome ? "ended" : "active", outcome: fixtures.failedKeep ? "keep_failed" : fixtures.outcome ?? null, error: fixtures.failedKeep ? "keep_failed: git output limit" : null, branch: "vf/session",
    provider: "mock", model: "fixture", effort: "high", mode: "ask", turns: 0, images: fixtures.images ?? true,
    running, interruptible: running, telemetry: { output: 4, cache_read: null }, turn_telemetry: { 1: { output: 4 }, 2: { output: 4 } } };
  const result = (data: unknown) => ({ ok: true, json: async () => data });
  vi.stubGlobal("fetch", async (url: string, init?: RequestInit) => {
    const [target, query = ""] = url.split("?");
    const method = init?.method ?? "GET";
    const data = init?.body ? JSON.parse(String(init.body)) : undefined;
    calls.push({ path: target, method, data });
    if (target === base && method === "GET") return result({  sessions: [row, { ...row, id: "second", branch: "vf/second", model: "another", provider: "other", state: "ended" }], enabled: true,
      providers: fixtures.directoryProviders?.() ?? [{ id: "mock", name: "Mock", efforts: ["high"], models: [{ id: "fixture", modes: ["ask"] }] }] });
    if (target === base + "/second") return result({ ...row, id: "second" });
    if (target === base + "/second/events") return result({ events: [] });
    if (target === base || target === path) return result(row);
    if (target === path + "/events") {
      const after = Number(new URLSearchParams(query).get("after"));
      return result({ events: events.filter(e => e.sequence > after) });
    }
    if (target === path + "/tree") return result({ entries: [{ path: "src/test.py", folder: false }] });
    const extra = fixtures.extra?.(target, method, data);
    if (extra) return extra;
    if (target === path + "/merge" && fixtures.merge) return fixtures.merge();
    if (target === path + "/review") return result({ approval: fixtures.approval ?? null, ...(fixtures.missingFindings ? {} : { findings: fixtures.findings ?? [] }), outcome: "reviewed", extra: true, escalation: fixtures.escalation ?? null });
    if (target === path + "/diff") return result({ diff: fixtures.patch ?? "+synthetic committed diff" });
    // T-WB-2 contract: POST .../attachments -> 201 {attachment_id, sha256, media_type, width, height, bytes}; refusals {detail: {code, detail}}.
    if (target === path + "/attachments" && method === "POST") {
      if (fixtures.uploadRefusal) return { ok: false, status: fixtures.uploadRefusal.status, json: async () => ({ detail: { code: fixtures.uploadRefusal!.code, detail: "server wording" } }) };
      const upload = data as { media_type: string; data: string; name?: string };
      uploads.push(upload);
      return { ok: true, status: 201, json: async () => ({ attachment_id: "att-" + uploads.length, sha256: "f".repeat(64), media_type: upload.media_type, width: 10, height: 20, bytes: 5 }) };
    }
    if (target.startsWith(path + "/attachments/") && method === "GET") {
      const headers = (init?.headers ?? {}) as Record<string, string>;
      thumbnails.push(headers["X-Void-Foundry"] ?? "");
      if (headers["X-Void-Foundry"] !== "local") return { ok: false, status: 403, json: async () => ({ detail: "guard" }) };
      return { ok: true, status: 200, blob: async () => new Blob([new Uint8Array([137, 80, 78, 71])], { type: "image/png" }) };
    }
    if (target === path + "/messages" && fixtures.refuseSend) {
      return { ok: false, status: 409, json: async () => ({ detail: { code: "secret", detail: "The message contains a credential." } }) };
    }
    if (target === path + "/messages") {
      row.turns = 1;
      const recorded = events.length;
      events.push(
        { sequence: 1, kind: "message.sent", data: { text: (data as { text: string }).text, ...((data as { attachments?: string[] }).attachments ? { attachments: (data as { attachments: string[] }).attachments } : {}) } },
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
        { sequence: 11, kind: "turn.checkpoint", data: { checkpoint: 1, turn: 1, tree: "t1", files: 1, reason: "turn_end" } },
      );
      events.slice(recorded).forEach((e, index) => { e.sequence = recorded + index + 1; });
      return result({ outcome: "completed" });
    }
    if (target.includes("/approvals/")) {
      events.push({ sequence: events.length + 1, kind: "approval.resolved",
        data: { request_id: target.split("/").at(-1), decision: data.decision, reason: "operator" } });
      return result({ accepted: true });
    }
    if (target === path + "/interrupt") return result({ interrupted: true });
    if (target === path + "/end" && fixtures.end) return result(await fixtures.end(row));
    if (target === path + "/end") return result({ ...row, state: "ended", outcome: "discarded", branch: null });
    throw new Error("Unexpected request");
  });
  return Object.assign(calls, { uploads, thumbnails });
}

const revoked: string[] = [];
let blobs = 0;
beforeEach(() => {
  revoked.length = 0;
  blobs = 0;
  URL.createObjectURL = () => "blob:thumb-" + ++blobs;
  URL.revokeObjectURL = (url: string) => { revoked.push(url); };
});
const image = (name: string, type = "image/png") => new File([new Uint8Array([137, 80, 78, 71])], name, { type });

test("creates and sends, then renders streamed output, tools, diffs, plans and usage", async () => {
  const log: EventData[] = [];
  const calls = fake(log, false, { extra: (target, method, data) => {
    if (target !== path + "/rewind") return undefined;
    log.push({ sequence: log.length + 1, kind: "turn.checkpoint", data: { checkpoint: 2, turn: 1, reason: "before_rewind" } },
      { sequence: log.length + 2, kind: "workspace.rewound", data: { checkpoint: 1, turn: 1, restored: 1, removed: 2, before: 2 } });
    return { ok: true, json: async () => ({ restored: 1, removed: 2, before: 2 }) } as Response;
  } });
  render(<Workbench projectId="synthetic" onBack={() => {}} />);
  await screen.findByRole("button", { name: "Start session" });
  fireEvent.change(screen.getByLabelText("Effort"), { target: { value: "high" } });
  fireEvent.click(screen.getByRole("button", { name: "Start session" }));
  const composer = await screen.findByRole("textbox", { name: "Message" });
  fireEvent.change(composer, { target: { value: "Synthetic prompt" } });
  // Image input: picker, thumbnails served by the GET route, remove one, disclosure that images go to the provider's service.
  expect(screen.getByRole("button", { name: "Attach images" }).getAttribute("title")).toMatch(/sent to Mock's service/);
  fireEvent.change(screen.getByLabelText("Choose images"), { target: { files: [image("a.png"), image("b.png")] } });
  await screen.findByAltText("b.png");
  // The guarded GET is fetched with the header (the fake answers 403 without it) and shown from a blob URL, revoked on remove.
  await screen.findByAltText("a.png");
  expect(calls.some(call => call.path === path + "/attachments/att-1" && call.method === "GET")).toBe(true);
  expect(calls.thumbnails).toEqual(["local", "local"]);
  expect(screen.getByAltText("a.png").getAttribute("src")).toBe("blob:thumb-1");
  expect(calls.uploads[0]).toEqual({ media_type: "image/png", data: "iVBORw==", name: "a.png" });
  fireEvent.click(screen.getByRole("button", { name: "Remove a.png" }));
  expect(screen.queryByAltText("a.png")).toBeNull();
  expect(revoked).toEqual(["blob:thumb-1"]);
  fireEvent.keyDown(composer, { key: "Enter", shiftKey: true });
  fireEvent.keyDown(composer, { key: "Enter", isComposing: true });
  expect(calls.filter(call => call.path === path + "/messages")).toHaveLength(0);
  fireEvent.keyDown(composer, { key: "Enter" });
  await screen.findByText("Synthetic answer");
  // The sent message comes from the recorded event only: once, though the send reply also arrived.
  expect(screen.getAllByText("Synthetic prompt")).toHaveLength(1);
  expect(calls.some(call => call.path === base && call.method === "POST" &&
    JSON.stringify(call.data) === JSON.stringify({ provider: "mock", model: "fixture", mode: "ask", effort: "high" }))).toBe(true);
  expect(calls.some(call => call.path === path + "/messages" && JSON.stringify(call.data) ===
    JSON.stringify({ text: "Synthetic prompt", attachments: ["att-2"] }))).toBe(true);
  expect(screen.getByText("1 image attached", { exact: false })).toBeTruthy();
  expect(screen.queryByAltText("b.png")).toBeNull();
  expect(revoked).toContain("blob:thumb-2");
  expect(screen.getByText("Thinking").parentElement?.hasAttribute("open")).toBe(false);
  expect(screen.getAllByText("pytest").length).toBeGreaterThan(0); // the line and the expanded input
  expect(screen.getByText("Completed · Exit 0")).toBeTruthy();
  expect(screen.getByText("+pass")).toBeTruthy();
  expect(screen.getByText(/Verify fixture/)).toBeTruthy();
  // Usage lives behind the menu, shows only what was reported, and is not repeated inline after every turn.
  expect(screen.queryByText("Turn 1 usage")).toBeNull();
  const menu = await openMenu();
  expect(within(menu).getByText("Turn 1 usage")).toBeTruthy();
  expect(within(menu).getAllByText("Output")).toHaveLength(2);
  expect(within(menu).queryByText("Cache read")).toBeNull();
  expect(screen.queryByText("Unavailable")).toBeNull();
  fireEvent.keyDown(window, { key: "Escape" });
  await waitFor(() => expect((composer as HTMLTextAreaElement).disabled).toBe(false));
  // Files-only rewind: an inline confirm that says the agent still remembers, then a strict POST and a marker.
  fireEvent.click(await screen.findByRole("button", { name: "Rewind files to here" }));
  const confirm = screen.getByRole("group", { name: "Confirm rewind" });
  expect(within(confirm).getByText("Files will be restored to the end of turn 1. The agent still remembers the later turns.")).toBeTruthy();
  fireEvent.click(within(confirm).getByRole("button", { name: "Cancel" }));
  expect(screen.queryByRole("group", { name: "Confirm rewind" })).toBeNull();
  expect(calls.some(call => call.path === path + "/rewind")).toBe(false);
  fireEvent.click(screen.getByRole("button", { name: "Rewind files to here" }));
  fireEvent.click(within(screen.getByRole("group", { name: "Confirm rewind" })).getByRole("button", { name: "Rewind files" }));
  await screen.findByText("Files rewound to the end of turn 1 · 1 restored · 2 removed. The agent still remembers the later turns.");
  expect(calls.filter(call => call.path === path + "/rewind").map(call => call.data)).toEqual([{ checkpoint: 1 }]);
  expect(screen.getByRole("button", { name: "Undo that rewind" })).toBeTruthy();
  fireEvent.change(composer, { target: { value: "Read @src" } });
  fireEvent.click(await screen.findByRole("button", { name: "src/test.py" }));
  expect((composer as HTMLTextAreaElement).value).toBe("Read @src/test.py ");
  for (const command of ["/diff", "/cost", "/help", "/clear"]) {
    fireEvent.change(composer, { target: { value: command } });
    fireEvent.keyDown(composer, { key: "Enter" });
    if (command === "/diff") await screen.findByText("+synthetic committed diff");
    if (command === "/cost") expect(screen.getByText("CLI cost (USD) Unavailable")).toBeTruthy();
    if (command === "/help") expect(screen.getByText(/Enter sends, Shift\+Enter adds a new line/)).toBeTruthy();
  }
  expect(screen.queryByText("Synthetic answer")).toBeNull();
  expect(calls.filter(call => call.path === path + "/messages")).toHaveLength(1);
});

test("labels a before-rewind checkpoint as an undo only after the rewind happened", async () => {
  sessionStorage.setItem("vf.workbench.session.synthetic", "session");
  fake([{ sequence: 1, kind: "turn.started", data: {} },
    { sequence: 2, kind: "turn.checkpoint", data: { checkpoint: 1, turn: 1, reason: "before_rewind" } },
    { sequence: 3, kind: "turn.checkpoint", data: { checkpoint: 2, turn: 1, reason: "before_rewind" } },
    { sequence: 4, kind: "workspace.rewound", data: { checkpoint: 1, turn: 1, restored: 0, removed: 0, before: 2 } }]);
  render(<Workbench projectId="synthetic" onBack={() => {}} />);
  expect(await screen.findByRole("button", { name: "Files saved before a failed rewind" })).toBeTruthy();
  expect(screen.getAllByRole("button", { name: "Undo that rewind" })).toHaveLength(1);
  expect(screen.getByText(/Files rewound to just before the earlier rewind/)).toBeTruthy();
});

test("hides the rewind control while a turn runs", async () => {
  sessionStorage.setItem("vf.workbench.session.synthetic", "session");
  fake([{ sequence: 1, kind: "turn.started", data: {} },
    { sequence: 2, kind: "turn.checkpoint", data: { checkpoint: 1, turn: 1, reason: "turn_end" } }], true);
  render(<Workbench projectId="synthetic" onBack={() => {}} />);
  await screen.findByRole("heading", { name: "Turn 1" });
  expect(screen.queryByRole("button", { name: /Rewind files|Undo that rewind/ })).toBeNull();
});

test("reattaches after refresh and submits approval scopes and both interrupt controls", async () => {
  sessionStorage.setItem("vf.workbench.session.synthetic", "session");
  const events: EventData[] = [{ sequence: 1, kind: "turn.started", data: {} },
    ...["first", "second", "third"].map((request_id, index) => ({ sequence: index + 2, kind: "approval.requested",
      data: { request_id, kind: "command", details: { command: request_id } } })),
    { sequence: 5, kind: "approval.requested", data: { request_id: "fourth", kind: "other", details: { tool: "WebSearch", message: "Tool WebSearch is not supported for approval" } } }];
  const calls = fake(events, true);
  render(<Workbench projectId="synthetic" onBack={() => {}} />);
  const cards = await screen.findAllByRole("region", { name: "Approval request" });
  await waitFor(() => expect(screen.getAllByRole("region", { name: "Approval request" })).toHaveLength(4));
  expect(within(cards[3]).getByText("Allow WebSearch?")).toBeTruthy();
  expect(within(cards[3]).getByText("Tool WebSearch is not supported for approval")).toBeTruthy();
  expect(within(cards[0]).getByText("Allow command?")).toBeTruthy();
  expect(within(cards[0]).getByText("first", { selector: "code" })).toBeTruthy();
  expect(within(cards[3]).getByText(/"tool": "WebSearch"/)).toBeTruthy();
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
  fireEvent.click(await screen.findByText("other \u00b7 another", { exact: true }));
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


test("shows session markers and filters sessions", async () => {
  sessionStorage.setItem("vf.workbench.session.synthetic", "session");
  const kinds = ["session.started", "session.resumed", "session.ended", "context.usage", "attachment.added", "checkpoint.created", "provider.other", "provider.other", "unknown.future"];
  fake(kinds.map((kind, index) => ({ sequence: index + 1, kind, data: kind === "context.usage" ? { compacted: true, tokens: 42 } : kind === "attachment.added" ? { name: "fixture.png" } : kind === "checkpoint.created" ? { id: "cp1" } : kind === "provider.other" ? { text: "provider payload" } : {} })));
  render(<Workbench projectId="synthetic" onBack={() => {}} />);
  await screen.findByText("Context compacted · tokens: 42");
  for (const label of ["Session started", "Session resumed", "Session ended", "Attachment added · name: fixture.png", "Checkpoint created · id: cp1", "3 background events"]) expect(screen.getByText(label, { exact: true })).toBeTruthy();
  // Background events stay folded: one plain line each, inside the closed group.
  expect(screen.getByText("unknown.future").closest("details")!.hasAttribute("open")).toBe(false);
  expect(screen.queryByText("provider.other", { exact: true })).toBeNull();
  fireEvent.click(screen.getByText("3 background events"));
  expect(screen.getAllByText(/provider payload/)).toHaveLength(2);
  expect(screen.getByText("3 background events").parentElement?.hasAttribute("open")).toBe(true);
  fireEvent.change(screen.getByLabelText("Search sessions"), { target: { value: "another" } });
  expect(within(screen.getByRole("complementary", { name: "Workbench sessions" })).queryByText("mock \u00b7 fixture", { exact: true })).toBeNull();
  expect(screen.getByText("other \u00b7 another", { exact: true })).toBeTruthy();
  fireEvent.change(screen.getByLabelText("Filter state"), { target: { value: "ended" } });
  fireEvent.change(screen.getByLabelText("Filter provider"), { target: { value: "other" } });
  expect(screen.getByText("other \u00b7 another", { exact: true })).toBeTruthy();
});


test("review findings and per-file patches handle varied fields and file changes", async () => {
  sessionStorage.setItem("vf.workbench.session.synthetic", "session");
  const patch = [
    "diff --git a/one b/one\n--- a/one\n+++ b/one\n@@ -1 +1,2 @@\n-old\n+new\n+more",
    "diff --git a/old b/renamed\nsimilarity index 100%\nrename from old\nrename to renamed",
    "diff --git a/image b/image\nBinary files a/image and b/image differ",
    "diff --git a/new b/new\nnew file mode 100644\n--- /dev/null\n+++ b/new\n@@ -0,0 +1 @@\n+created",
    "diff --git a/gone b/gone\ndeleted file mode 100644\n--- a/gone\n+++ /dev/null\n@@ -1 +0,0 @@\n-removed"
  ].join("\n");
  fake([], false, { patch, findings: [
    { severity: "high", path: "one", line: 12, message: "problem", evidence: "proof" },
    { severity: "low", path: "new", message: "minimal" },
    { severity: "medium", path: "gone", future: { value: true } }
  ] });
  render(<Workbench projectId="synthetic" onBack={() => {}} />);
  await chooseAction("Session diff");
  const panel = await screen.findByRole("region", { name: "Session diff" });
  await within(panel).findByText("proof");
  for (const value of ["high", "low", "medium", "problem", "minimal"]) expect(within(panel).getByText(value)).toBeTruthy();
  expect(panel.textContent).toContain("one:12");
  for (const value of ["one +2 -1", "renamed +0 -0", "image +0 -0", "new +1 -0", "gone +0 -1"]) expect(within(panel).getByText(value)).toBeTruthy();
  expect(panel.textContent).toContain("Binary files a/image and b/image differ");
});

test("session filters work independently and together", async () => {
  fake();
  render(<Workbench projectId="synthetic" onBack={() => {}} />);
  await screen.findByText("other \u00b7 another", { exact: true });
  const state = screen.getByLabelText("Filter state");
  const provider = screen.getByLabelText("Filter provider");
  const search = screen.getByLabelText("Search sessions");
  fireEvent.change(state, { target: { value: "ended" } });
  expect(within(screen.getByRole("complementary", { name: "Workbench sessions" })).queryByText("mock \u00b7 fixture", { exact: true })).toBeNull();
  fireEvent.change(state, { target: { value: "" } });
  fireEvent.change(provider, { target: { value: "mock" } });
  expect(screen.queryByText("other \u00b7 another", { exact: true })).toBeNull();
  fireEvent.change(provider, { target: { value: "" } });
  fireEvent.change(search, { target: { value: "another" } });
  expect(within(screen.getByRole("complementary", { name: "Workbench sessions" })).queryByText("mock \u00b7 fixture", { exact: true })).toBeNull();
  fireEvent.change(state, { target: { value: "ended" } });
  fireEvent.change(provider, { target: { value: "other" } });
  expect(screen.getByText("other \u00b7 another", { exact: true })).toBeTruthy();
  fireEvent.change(provider, { target: { value: "mock" } });
  expect(screen.queryByText("other \u00b7 another", { exact: true })).toBeNull();
});

test("timeline handles uncompacted usage and collapses CLI events", async () => {
  sessionStorage.setItem("vf.workbench.session.synthetic", "session");
  fake([{ sequence: 1, kind: "context.usage", data: {} }, { sequence: 2, kind: "session.cli", data: {} }, { sequence: 3, kind: "session.started", data: {} },
    { sequence: 4, kind: "provider.other", data: {} }, { sequence: 5, kind: "provider.other", data: {} }, { sequence: 6, kind: "unknown.future", data: {} }]);
  render(<Workbench projectId="synthetic" onBack={() => {}} />);
  await screen.findByText("Context usage");
  expect(screen.getByText("session.cli").parentElement?.hasAttribute("open")).toBe(false);
  expect(screen.getByText("3 background events").parentElement?.hasAttribute("open")).toBe(false);
});

test("a turn keeps one Other events group and the latest context line at its end", async () => {
  sessionStorage.setItem("vf.workbench.session.synthetic", "session");
  const usage = (tokens: number) => ({ tokens, window: 258400, input_tokens: tokens });
  fake([{ sequence: 1, kind: "turn.started", data: {} },
    { sequence: 2, kind: "provider.other", data: { text: "first payload" } },
    { sequence: 3, kind: "message.completed", data: { text: "First reply" } },
    { sequence: 4, kind: "context.usage", data: usage(1000) },
    { sequence: 5, kind: "provider.other", data: { text: "second payload" } },
    { sequence: 6, kind: "tool.started", data: { call_id: "t", tool: "shell", summary: "ls" } },
    { sequence: 7, kind: "context.usage", data: usage(2000) },
    { sequence: 8, kind: "unknown.future", data: {} },
    { sequence: 9, kind: "message.completed", data: { text: "Last reply" } },
    { sequence: 10, kind: "context.usage", data: usage(48114) },
    { sequence: 11, kind: "turn.completed", data: {} },
    { sequence: 12, kind: "turn.started", data: {} },
    { sequence: 13, kind: "message.completed", data: { text: "Quiet turn" } }]);
  render(<Workbench projectId="synthetic" onBack={() => {}} />);
  const group = (await screen.findByText("5 background events")).closest("details")!;
  const turn = group.closest("section")!;
  expect(within(turn).queryByText("Context 1,000 / 258,400 (0%)")).toBeNull();
  expect(within(turn).getAllByText(/^Context \d/)).toHaveLength(1);
  expect(group.querySelectorAll("li")).toHaveLength(5);
  expect(group.querySelector("pre")).toBeNull();
  expect(group.textContent).toMatch(/first payload[\s\S]*context\.usage[\s\S]*second payload[\s\S]*context\.usage[\s\S]*unknown\.future/);
  expect(screen.getAllByText(/background events?$/)).toHaveLength(1);
  const order = [screen.getByText("First reply"), within(turn).getByText("shell"), screen.getByText("Last reply"), group, within(turn).getByText("Context 48,114 / 258,400 (19%)")];
  order.slice(1).forEach((node, index) => expect(order[index].compareDocumentPosition(node) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy());
  expect(within(turn).queryByText("Quiet turn")).toBeNull();
  expect(screen.getByText("Quiet turn").closest("section")!.querySelector("details.ss-other")).toBeNull();
});

test("help lists the supported commands only", async () => {
  sessionStorage.setItem("vf.workbench.session.synthetic", "session");
  fake();
  render(<Workbench projectId="synthetic" onBack={() => {}} />);
  const composer = await screen.findByRole("textbox", { name: "Message" });
  fireEvent.change(composer, { target: { value: "/help" } });
  fireEvent.keyDown(composer, { key: "Enter" });
  const help = screen.getByText(/Enter sends, Shift\+Enter adds a new line/).textContent ?? "";
  expect(help.match(/\/[a-z]+/g)).toEqual(["/help", "/diff", "/review", "/cost", "/clear"]);
});


test("withheld and truncated patches remain visible, and missing findings are safe", async () => {
  sessionStorage.setItem("vf.workbench.session.synthetic", "session");
  fake([], false, { patch: "[Diff withheld because it contains a credential]", missingFindings: true });
  render(<Workbench projectId="synthetic" onBack={() => {}} />);
  await chooseAction("Session diff");
  expect((await screen.findByText("[Diff withheld because it contains a credential]")).closest("details")).toBeNull();
  expect(screen.getByText("0 review findings")).toBeTruthy();
});

test("truncated patches preserve file names and hunk counts", async () => {
  sessionStorage.setItem("vf.workbench.session.synthetic", "session");
  fake([], false, { patch: 'Preamble\ndiff --git "a/x y.txt" "b/x y.txt"\n--- "a/x y.txt"\n+++ "b/x y.txt"\n@@ -1 +1 @@\n--old\n++new\n\\ No newline at end of file\n[Diff truncated]' });
  render(<Workbench projectId="synthetic" onBack={() => {}} />);
  await chooseAction("Session diff");
  expect(await screen.findByText("x y.txt +1 -1")).toBeTruthy();
  expect(screen.getByText("[Diff truncated]").closest("details")).toBeNull();
  expect(screen.getByText("Preamble")).toBeTruthy();
});

const binding = { required: true, state: "missing", stale: false, approved: false,
  patch_sha256: "a".repeat(64), target: "main", revision: "abc123" };
async function openSessionDiff() {
  sessionStorage.setItem("vf.workbench.session.synthetic", "session");
  render(<Workbench projectId="synthetic" onBack={() => {}} />);
  await chooseAction("Session diff");
  return within(await screen.findByRole("region", { name: "Session diff" }));
}

test.each([
  ["missing", binding, true],
  ["stale", { ...binding, state: "stale", stale: true }, true],
  ["revoked", { ...binding, state: "revoked" }, true],
  ["current", { ...binding, state: "approved", approved: true }, false],
  ["optional", { ...binding, required: false }, false],
  ["absent", null, false],
] as const)("session diff merge gate with %s approval", async (_label, approval, blocked) => {
  fake([], false, { approval });
  const panel = await openSessionDiff();
  await panel.findByText(/^Approval:/);
  expect((panel.getByRole("button", { name: "Merge" }) as HTMLButtonElement).disabled).toBe(blocked);
});

test.each([true, false])("session diff confirms findings and reports merge outcome (merged %s)", async merged => {
  let attempts = 0;
  const calls = fake([], false, {
    ended: true, approval: { ...binding, state: "approved", approved: true },
    merge: () => ++attempts === 1
      ? Response.json({ detail: { code: "findings", detail: [] } }, { status: 409 })
      : Response.json({ merged, commit: merged ? "abc123" : null, conflicts: merged ? [] : ["src/file.ts"] }),
  });
  const panel = await openSessionDiff();
  await panel.findByText("Approval: Approved");
  fireEvent.click(panel.getByRole("button", { name: "Merge" }));
  await panel.findByText("Confirm the review findings first.");
  const anyway = await panel.findByRole("button", { name: "Merge anyway" }) as HTMLButtonElement;
  await waitFor(() => expect(anyway.disabled).toBe(false));
  expect(attempts).toBe(1);
  const count = (route: string) => calls.filter(c => c.path === route && c.method === "GET").length;
  const beforeSession = count(path);
  const beforeReview = count(path + "/review");
  fireEvent.click(anyway);
  await panel.findByText(merged ? "abc123" : /Merge stopped on conflicts: src\/file.ts/);
  await waitFor(() => {
    expect(count(path)).toBeGreaterThan(beforeSession);
    expect(count(path + "/review")).toBeGreaterThan(beforeReview);
  });
  expect(calls.filter(c => c.path === path + "/merge")).toEqual([false, true].map(confirm => ({
    path: path + "/merge", method: "POST", data: { target: "main", confirm },
  })));
});

const escalation = { id: "esc1", execution_id: "e", session_id: "session", trigger: "ineffective_correction",
  reason: "still failing", options: ["abandon"], resolution: null, note: null, resolved_by: null, resolved_at: null, branch: "held" };

test("session diff shows the review escalation and resolves it with a refetch", async () => {
  let resolved = false;
  const calls = fake([], false, { escalation,
    extra: (target, method, data) => {
      if (target === "/api/projects/synthetic/escalations/esc1/resolve") {
        resolved = true;
        expect(data).toEqual({ decision: "accept_and_hold" });
        return Response.json({ escalation: { ...escalation, resolution: "accept_and_hold" } });
      }
    } });
  const panel = await openSessionDiff();
  await panel.findByText("Awaiting resolution");
  const reviews = () => calls.filter(c => c.path === path + "/review").length;
  const before = reviews();
  fireEvent.click(panel.getByRole("button", { name: "Accept and hold" }));
  await waitFor(() => expect(resolved).toBe(true));
  await waitFor(() => expect(reviews()).toBeGreaterThan(before));
});

test("session diff links the merge result to its integration", async () => {
  fake([], false, { ended: true, approval: { ...binding, state: "approved", approved: true },
    merge: () => Response.json({ merged: true, commit: "abc123", conflicts: [], integration_id: "int1" }),
    extra: target => target === "/api/projects/synthetic/integrations/int1" ? Response.json({
      id: "int1", kind: "merge", state: "validated", reason: null, session_id: "session", run_id: null, target: "main",
      target_before: "b".repeat(40), merge_commit: "c".repeat(40), patch_sha256: null, approval_id: null, members: [],
      revert_commit: null, reverted_by: null, reverted_at: null, validated_at: null, can_revert: false,
      validation: { required: true, revert_on_failure: false, runs: [] }, created_at: "t", updated_at: "t" }) : undefined });
  const panel = await openSessionDiff();
  await panel.findByText("Approval: Approved");
  fireEvent.click(panel.getByRole("button", { name: "Merge" }));
  fireEvent.click(await panel.findByRole("button", { name: "View integration int1" }));
  await panel.findByText(/State:/);
});

test.each([
  ["integration_record_failed", "The target ref advanced.", "Operator action needed."],
  ["cross_provider_review_required", "Protected migration files changed.", "Protected migration files changed."],
] as const)("renders the session merge refusal %s", async (code, detail, message) => {
  fake([], false, { ended: true, approval: { ...binding, state: "approved", approved: true },
    merge: () => Response.json({ detail: { code, detail } }, { status: 409 }) });
  const panel = await openSessionDiff();
  await panel.findByText("Approval: Approved");
  fireEvent.click(panel.getByRole("button", { name: "Merge" }));
  expect((await panel.findByRole("alert")).textContent).toContain(message);
  expect(panel.getByRole("alert").textContent).toContain(detail);
  expect(panel.queryByRole("button", { name: /view integration/i })).toBeNull();
});

test("a Keep that could not be checked says the work is kept and offers discard, not review", async () => {
  sessionStorage.setItem("vf.workbench.session.synthetic", "session");
  fake([], false, { failedKeep: true });
  render(<Workbench projectId="synthetic" onBack={() => {}} />);
  await screen.findByText(/The branch could not be checked \(git output limit\)/);
  expect(screen.getByText(/Your work is kept on vf\/session/)).toBeTruthy();
  await openMenu();
  expect((screen.getByRole("menuitem", { name: "Review branch" }) as HTMLButtonElement).disabled).toBe(true);
  expect(screen.getByRole("menuitem", { name: "Discard" })).toBeTruthy();
});

const glb = { path: "frog.glb", size: 5_300_000, sha256: "c".repeat(64), valid: true, too_large: false, reason: null };
const doc = { ...glb, path: "assets/other.glb", sha256: "d".repeat(64) };
function withAssets(fixtures: Parameters<typeof fake>[2] = {}) {
  const calls = fake([], false, { findings: [{ severity: "blocking", path: "frog.glb", line: null, rule: "GP-ASSET-1", evidence: "3D asset" }], approval: binding,
    ...fixtures,
    extra: (target, method) => target === "/api/projects/synthetic/changes/session/assets"
      ? { ok: true, json: async () => ({ read_only: true, branch_available: true, max_bytes: 52428800, assets: [glb, doc] }) } as Response : undefined });
  return calls;
}
function renderWithQuery() {
  sessionStorage.setItem("vf.workbench.session.synthetic", "session");
  render(<QueryClientProvider client={new QueryClient()}><Workbench projectId="synthetic" onBack={() => {}} /></QueryClientProvider>);
}

test("the session diff panel sits outside the header with reachable Approve and Merge buttons", async () => {
  withAssets({ outcome: "blocked", approval: { ...binding, state: "approved", approved: true } });
  renderWithQuery();
  await chooseAction("Session diff");
  const panel = await screen.findByRole("region", { name: "Session diff" });
  expect(panel.closest("header")).toBeNull();
  expect(panel.closest(".wb-panels")).toBeTruthy();
  await within(panel).findByText(/^Approval:/);
  expect(within(panel).getByRole("button", { name: "Merge" }).hasAttribute("disabled")).toBe(false);
  expect(within(panel).getAllByRole("button", { name: /Approve|Revoke/ }).length).toBeGreaterThan(0);
});

test("a blocked kept session mounts the 3D asset preview and flags only the GP-ASSET-1 path", async () => {
  withAssets({ outcome: "blocked" });
  renderWithQuery();
  await chooseAction("Session diff");
  const panel = await screen.findByRole("region", { name: "Session diff" });
  const frog = (await within(panel).findByRole("button", { name: "Preview frog.glb" })).closest("li");
  expect(within(panel).getByRole("button", { name: "Preview assets/other.glb" }).closest("li")?.textContent).not.toContain("GP-ASSET-1");
  expect(within(panel).getAllByText(/review before merging \(finding GP-ASSET-1\)/)).toHaveLength(1);
  expect(frog?.textContent).toContain("GP-ASSET-1");
});

test.each([["discarded"], ["keep_failed"]])("a %s session does not mount the asset preview", async outcome => {
  const calls = withAssets({ outcome });
  renderWithQuery();
  await chooseAction("Session diff");
  await screen.findByRole("region", { name: "Session diff" });
  await waitFor(() => expect(calls.some(c => c.path === path + "/review")).toBe(true));
  expect(calls.some(c => c.path.endsWith("/assets"))).toBe(false);
  expect(screen.queryByText("Assets")).toBeNull();
});

test("a keep_failed poll during an in-flight Keep shows Checking, then reason not recorded once settled", async () => {
  let release: () => void = () => {};
  const gate = new Promise<void>(resolve => { release = resolve; });
  fake([], false, { end: async row => {
    row.outcome = "keep_failed";
    await gate;
    Object.assign(row, { state: "ended", error: "" });
    return row;
  } });
  renderWithQuery();
  await chooseAction("Keep branch");
  fireEvent.click(within(screen.getByRole("group", { name: "Confirm end session" })).getByRole("button", { name: "Confirm" }));
  await screen.findByText("Checking the branch…", {}, { timeout: 4000 });
  expect(screen.queryByRole("alert")).toBeNull();
  release();
  const alert = await screen.findByRole("alert", {}, { timeout: 4000 });
  expect(alert.textContent).toContain("reason not recorded");
  expect(alert.textContent).not.toContain("()");
  expect(screen.queryByText("Checking the branch…")).toBeNull();
});

test("a refused send shows no sent message and keeps the composer text, and a reload shows a sent message once", async () => {
  sessionStorage.setItem("vf.workbench.session.synthetic", "session");
  const calls = fake([], false, { refuseSend: true });
  render(<Workbench projectId="synthetic" onBack={() => {}} />);
  const composer = await screen.findByRole("textbox", { name: "Message" }) as HTMLTextAreaElement;
  fireEvent.change(composer, { target: { value: "Synthetic refused" } });
  fireEvent.keyDown(composer, { key: "Enter" });
  expect((await screen.findByRole("alert")).textContent).toContain("The message contains a credential.");
  await waitFor(() => expect(composer.value).toBe("Synthetic refused"));
  expect(calls.filter(call => call.path === path + "/messages")).toHaveLength(1);
  expect(screen.queryByText("Synthetic refused", { selector: "p" })).toBeNull();
  cleanup();
  // Reload: the recorded event is re-fetched, duplicates by sequence are ignored, and it shows once.
  const sent = { sequence: 1, kind: "message.sent", data: { text: "Synthetic recorded" } };
  fake([sent, sent, { sequence: 2, kind: "turn.started", data: {} }, { sequence: 3, kind: "message.completed", data: { text: "Reply" } }]);
  render(<Workbench projectId="synthetic" onBack={() => {}} />);
  await screen.findByText("Reply");
  expect(screen.getAllByText("Synthetic recorded")).toHaveLength(1);
});

test("pastes and drops images, caps at four, shows refusal messages, and hides the picker when images are unsupported", async () => {
  sessionStorage.setItem("vf.workbench.session.synthetic", "session");
  const calls = fake([]);
  render(<Workbench projectId="synthetic" onBack={() => {}} />);
  const composer = await screen.findByRole("textbox", { name: "Message" });
  fireEvent.paste(composer, { clipboardData: { files: [image("pasted.png")] } });
  await screen.findByAltText("pasted.png");
  fireEvent.drop(composer, { dataTransfer: { files: [image("dropped.jpg", "image/jpeg")], types: ["Files"] } });
  await screen.findByAltText("dropped.jpg");
  expect(calls.uploads.map(u => [u.media_type, u.name])).toEqual([["image/png", "pasted.png"], ["image/jpeg", "dropped.jpg"]]);
  // A non-image paste is left to the textarea; images beyond four are not uploaded.
  fireEvent.paste(composer, { clipboardData: { files: [] } });
  fireEvent.change(screen.getByLabelText("Choose images"), { target: { files: [image("3.png"), image("4.png"), image("5.png")] } });
  await screen.findByAltText("4.png");
  expect(screen.getByRole("alert").textContent).toBe("At most 4 images can be attached to one message.");
  expect(calls.uploads).toHaveLength(4);
  expect((screen.getByRole("button", { name: "Attach images" }) as HTMLButtonElement).disabled).toBe(true);
  // Send refused as attachment_unknown: the message returns to the box and the stale images are dropped.
  cleanup();
  const refused = fake([], false, { extra: (target) => target === path + "/messages"
    ? { ok: false, status: 409, json: async () => ({ detail: { code: "attachment_unknown", detail: "x" } }) } as Response : undefined });
  render(<Workbench projectId="synthetic" onBack={() => {}} />);
  const box = await screen.findByRole("textbox", { name: "Message" });
  fireEvent.change(screen.getByLabelText("Choose images"), { target: { files: [image("c.png")] } });
  await screen.findByAltText("c.png");
  fireEvent.change(box, { target: { value: "look" } });
  fireEvent.keyDown(box, { key: "Enter" });
  await screen.findByText("An attached image is no longer available. Attach it again.");
  expect(refused.filter(call => call.path === path + "/messages").map(call => call.data)).toEqual([{ text: "look", attachments: ["att-1"] }]);
  expect(screen.queryByAltText("c.png")).toBeNull();
  expect((box as HTMLTextAreaElement).value).toBe("look");
  // A refused send of images shows the same message as the upload refusal.
  cleanup();
  fake([], false, { extra: (target) => target === path + "/messages"
    ? { ok: false, status: 409, json: async () => ({ detail: { code: "images_unsupported", detail: "x" } }) } as Response : undefined });
  render(<Workbench projectId="synthetic" onBack={() => {}} />);
  const again = await screen.findByRole("textbox", { name: "Message" });
  fireEvent.change(screen.getByLabelText("Choose images"), { target: { files: [image("d.png")] } });
  await screen.findByAltText("d.png");
  fireEvent.change(again, { target: { value: "look" } });
  fireEvent.keyDown(again, { key: "Enter" });
  expect((await screen.findByRole("alert")).textContent).toMatch(/does not accept images/);
  // Upload refusals show each code's message, not the server's wording.
  for (const [code, status, message] of [["unsupported_image", 422, /not a PNG, JPEG, WebP or GIF/], ["media_type_mismatch", 422, /do not match/], ["malformed", 422, /could not be read/],
    ["too_large", 413, /Resize it and try again/], ["images_unsupported", 409, /does not accept images/], ["busy", 409, /agent is busy/], ["state", 409, /not active/]] as const) {
    cleanup();
    fake([], false, { uploadRefusal: { status, code } });
    render(<Workbench projectId="synthetic" onBack={() => {}} />);
    await screen.findByRole("textbox", { name: "Message" });
    fireEvent.change(screen.getByLabelText("Choose images"), { target: { files: [image("x.png")] } });
    expect((await screen.findByRole("alert")).textContent).toMatch(message);
  }
  // Dropping or pasting while a turn runs is refused with a notice, not silently ignored.
  cleanup();
  const busy = fake([{ sequence: 1, kind: "turn.started", data: {} }], true);
  render(<Workbench projectId="synthetic" onBack={() => {}} />);
  const running = await screen.findByRole("textbox", { name: "Message" });
  fireEvent.drop(running, { dataTransfer: { files: [image("late.png")], types: ["Files"] } });
  expect((await screen.findByRole("alert")).textContent).toBe("Images can be attached when the session is active and idle.");
  fireEvent.paste(running, { clipboardData: { files: [image("late2.png")] } });
  expect(busy.uploads).toHaveLength(0);
  // A file the browser reports as another type is refused before upload.
  cleanup();
  const local = fake([]);
  render(<Workbench projectId="synthetic" onBack={() => {}} />);
  await screen.findByRole("textbox", { name: "Message" });
  fireEvent.change(screen.getByLabelText("Choose images"), { target: { files: [image("x.bmp", "image/bmp")] } });
  expect((await screen.findByRole("alert")).textContent).toMatch(/not a PNG, JPEG, WebP or GIF/);
  expect(local.uploads).toHaveLength(0);
  cleanup();
  fake([], false, { images: false });
  render(<Workbench projectId="synthetic" onBack={() => {}} />);
  await screen.findByRole("textbox", { name: "Message" });
  expect(screen.queryByRole("button", { name: "Attach images" })).toBeNull();
  expect(screen.queryByLabelText("Choose images")).toBeNull();
});

test("a Codex session shows Attach images, names Codex in the disclosure and follows the backend images flag", async () => {
  sessionStorage.setItem("vf.workbench.session.synthetic", "session");
  const codex = () => [{ id: "mock", name: "Codex", efforts: ["high"], models: [{ id: "fixture", modes: ["ask"] }] }];
  fake([], false, { directoryProviders: codex });
  render(<Workbench projectId="synthetic" onBack={() => {}} />);
  await screen.findByRole("textbox", { name: "Message" });
  expect(screen.getByRole("button", { name: "Attach images" }).getAttribute("title")).toMatch(/sent to Codex\u0027s service with your message. Up to 4/);
  expect(screen.getByLabelText("Choose images")).toBeTruthy();
  cleanup();
  fake([], false, { images: false, directoryProviders: codex });
  render(<Workbench projectId="synthetic" onBack={() => {}} />);
  await screen.findByRole("textbox", { name: "Message" });
  expect(screen.queryByRole("button", { name: "Attach images" })).toBeNull();
});

test("the header is one line and the actions sit in the ⋯ menu", async () => {
  sessionStorage.setItem("vf.workbench.session.synthetic", "session");
  fake();
  render(<Workbench projectId="synthetic" onBack={() => {}} />);
  const menuButton = await screen.findByRole("button", { name: "Session actions" });
  for (const name of ["Keep branch", "Discard", "Session diff", "Review branch", "Copy session id"]) {
    expect(screen.queryByRole("button", { name })).toBeNull();
    expect(screen.queryByRole("menuitem", { name })).toBeNull();
  }
  expect(screen.queryByText("Session usage")).toBeNull();
  const line = screen.getByRole("heading", { name: "mock" }).parentElement!;
  expect(line.textContent).toContain("active");
  expect(screen.getByRole("group", { name: "Session settings" }).textContent).toContain("fixture");
  expect(screen.getByRole("group", { name: "Session settings" }).textContent).toContain("high effort");
  fireEvent.click(menuButton);
  const menu = screen.getByRole("menu");
  for (const name of ["Keep branch", "Discard", "Session diff", "Review branch", "Copy session id"]) expect(within(menu).getByRole("menuitem", { name })).toBeTruthy();
  expect(within(menu).getByText("Session usage")).toBeTruthy();
  // Picking an item closes the menu and keeps its confirmation.
  fireEvent.click(within(menu).getByRole("menuitem", { name: "Discard" }));
  expect(screen.queryByRole("menu")).toBeNull();
  expect(within(screen.getByRole("group", { name: "Confirm end session" })).getByText("Discard this session’s workspace and branch?")).toBeTruthy();
});

test("the ⋯ menu keeps disabled states and Escape closes it without interrupting", async () => {
  sessionStorage.setItem("vf.workbench.session.synthetic", "session");
  const calls = fake([{ sequence: 1, kind: "turn.started", data: {} }], true);
  render(<Workbench projectId="synthetic" onBack={() => {}} />);
  await openMenu();
  expect((screen.getByRole("menuitem", { name: "Keep branch" }) as HTMLButtonElement).disabled).toBe(true);
  expect((screen.getByRole("menuitem", { name: "Review branch" }) as HTMLButtonElement).disabled).toBe(true);
  fireEvent.keyDown(window, { key: "Escape" });
  expect(screen.queryByRole("menu")).toBeNull();
  expect(calls.filter(call => call.path === path + "/interrupt")).toHaveLength(0);
});

test("the branch and provider session ids are hidden but on the header tooltip, and the menu copies the session id", async () => {
  sessionStorage.setItem("vf.workbench.session.synthetic", "session");
  fake([{ sequence: 1, kind: "session.started", data: { provider: "mock", provider_session: "prov-123", mode: "ask" } }]);
  const writeText = vi.fn(async () => {});
  vi.stubGlobal("navigator", { ...navigator, clipboard: { writeText } });
  render(<Workbench embedded projectId="synthetic" sessionId="session" />);
  await screen.findByText("Session started");
  expect(screen.queryByText(/vf\/session/)).toBeNull();
  expect(screen.queryByText(/prov-123/)).toBeNull();
  expect(screen.queryByText(/provider session/)).toBeNull();
  const tip = screen.getByRole("heading", { name: "mock" }).parentElement!.getAttribute("title") ?? "";
  expect(tip).toContain("Session session");
  expect(tip).toContain("Branch vf/session");
  expect(tip).toContain("Provider session prov-123");
  // The lifecycle line is one muted line; the details stay on hover.
  expect(screen.getByText("Session started").getAttribute("title")).toContain("provider session: prov-123");
  await chooseAction("Copy session id");
  expect(writeText).toHaveBeenCalledWith("session");
});

test("Interrupt is a visible button only while a turn is running", async () => {
  sessionStorage.setItem("vf.workbench.session.synthetic", "session");
  fake([{ sequence: 1, kind: "turn.started", data: {} }], true);
  render(<Workbench projectId="synthetic" onBack={() => {}} />);
  expect(await screen.findByRole("button", { name: "Interrupt" })).toBeTruthy();
  cleanup();
  fake();
  render(<Workbench projectId="synthetic" onBack={() => {}} />);
  await screen.findByRole("button", { name: "Session actions" });
  expect(screen.queryByRole("button", { name: "Interrupt" })).toBeNull();
  expect(screen.queryByRole("menuitem", { name: "Interrupt" })).toBeNull();
});

test("a warning is a compact line that can be dismissed, per session", async () => {
  sessionStorage.setItem("vf.workbench.session.synthetic", "session");
  fake([{ sequence: 1, kind: "session.warning", data: { text: "The main checkout has uncommitted changes." } }]);
  render(<Workbench projectId="synthetic" onBack={() => {}} />);
  await screen.findByText("The main checkout has uncommitted changes.");
  fireEvent.click(screen.getByRole("button", { name: "Dismiss warning" }));
  expect(screen.queryByText("The main checkout has uncommitted changes.")).toBeNull();
  // Another session keeps its own warnings; coming back does not bring this one back.
  fireEvent.click(screen.getByRole("button", { name: "Open session 1" }));
  expect(screen.queryByText("The main checkout has uncommitted changes.")).toBeNull();
});

test("an error sits above the composer, stays red, and can be dismissed", async () => {
  sessionStorage.setItem("vf.workbench.session.synthetic", "session");
  fake([], false, { refuseSend: true });
  render(<Workbench projectId="synthetic" onBack={() => {}} />);
  const composer = await screen.findByRole("textbox", { name: "Message" });
  fireEvent.change(composer, { target: { value: "hello" } });
  fireEvent.keyDown(composer, { key: "Enter" });
  const alert = await screen.findByRole("alert");
  expect(alert.textContent).toBe("The message contains a credential.");
  const form = composer.closest("form")!;
  expect(alert.compareDocumentPosition(form) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
  expect(alert.closest("header")).toBeNull();
  fireEvent.click(screen.getByRole("button", { name: "Dismiss error" }));
  expect(screen.queryByRole("alert")).toBeNull();
  expect((composer as HTMLTextAreaElement).value).toBe("hello");
});

test("Enter sends and Shift+Enter is a new line", async () => {
  sessionStorage.setItem("vf.workbench.session.synthetic", "session");
  const calls = fake();
  render(<Workbench projectId="synthetic" onBack={() => {}} />);
  const composer = await screen.findByRole("textbox", { name: "Message" });
  fireEvent.change(composer, { target: { value: "line one" } });
  expect(fireEvent.keyDown(composer, { key: "Enter", shiftKey: true })).toBe(true); // not prevented: the browser inserts the newline
  expect(calls.filter(call => call.path === path + "/messages")).toHaveLength(0);
  expect(fireEvent.keyDown(composer, { key: "Enter" })).toBe(false);
  await waitFor(() => expect(calls.filter(call => call.path === path + "/messages").map(call => call.data)).toEqual([{ text: "line one" }]));
});

test("Attach images is an icon button with the help as its tooltip", async () => {
  sessionStorage.setItem("vf.workbench.session.synthetic", "session");
  fake();
  render(<Workbench projectId="synthetic" onBack={() => {}} />);
  const attach = await screen.findByRole("button", { name: "Attach images" });
  expect(attach.textContent).toBe("");
  expect(attach.getAttribute("title")).toMatch(/Up to 4; paste or drop works too/);
  expect(screen.queryByText(/paste or drop works too/)).toBeNull();
});

test("a pending approval is pinned above the message box, then becomes a one-line record", async () => {
  sessionStorage.setItem("vf.workbench.session.synthetic", "session");
  const events: EventData[] = [{ sequence: 1, kind: "turn.started", data: {} },
    { sequence: 2, kind: "approval.requested", data: { request_id: "ap", kind: "command", details: { call_id: "c1", command: "echo synthetic-approval" } } }];
  const calls = fake(events, true);
  render(<Workbench projectId="synthetic" onBack={() => {}} />);
  const card = await screen.findByRole("region", { name: "Approval request" });
  const log = screen.getByLabelText("Session timeline");
  expect(log.contains(card)).toBe(false);
  expect(card.compareDocumentPosition(screen.getByRole("textbox", { name: "Message" })) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
  expect(within(card).getByText("Allow command?")).toBeTruthy();
  expect(within(card).getByText("echo synthetic-approval", { selector: "code" })).toBeTruthy();
  expect(within(card).getByText("Details").closest("details")!.hasAttribute("open")).toBe(false);
  const approvalPosts = () => calls.filter(call => call.method === "POST" && call.path.includes("/approvals/"));
  card.focus();
  fireEvent.keyDown(card, { key: "Enter" });
  expect(approvalPosts()).toEqual([]);

  fireEvent.click(within(card).getByRole("button", { name: "Allow once" }));
  await waitFor(() => expect(screen.queryByRole("region", { name: "Approval request" })).toBeNull());
  expect(approvalPosts()).toEqual([{ path: path + "/approvals/ap", method: "POST", data: { decision: "allow" } }]);
  expect(within(log).getByText("Allowed: echo synthetic-approval")).toBeTruthy();
});

test("a fenced code block is a code block with a copy button, and money and numbers are formatted", async () => {
  sessionStorage.setItem("vf.workbench.session.synthetic", "session");
  fake([{ sequence: 1, kind: "turn.started", data: {} },
    { sequence: 2, kind: "message.completed", data: { text: "Run this:\n```bash\nls -a\n```\ndone" } }]);
  render(<Workbench projectId="synthetic" onBack={() => {}} />);
  const code = await screen.findByText("ls -a");
  expect(code.closest("pre")).toBeTruthy();
  expect(screen.queryByText(/```/)).toBeNull();
  expect(screen.getByRole("button", { name: "Copy code" })).toBeTruthy();
});

test("the picker is mounted in the header, /model changes settings instead of sending, and refusals show inline", async () => {
  sessionStorage.setItem("vf.workbench.session.synthetic", "session");
  const patches: unknown[] = [];
  let refuse = false;
  let catalogReady = false;
  fake([], false, {
    directoryProviders: () => [{
      id: "mock", name: "Mock", efforts: ["high"], model_catalog_pending: !catalogReady,
      models: [{ id: null, modes: ["ask"] }, ...(catalogReady ? [{ id: "another", modes: ["ask"] }] : [])],
    }],
    extra: (target, method, data) => {
      if (target !== path + "/settings" || method !== "PATCH") return undefined;
      patches.push(data);
      return refuse ? Response.json({ detail: "Cannot change now." }, { status: 409 }) : Response.json({});
    },
  });
  render(<Workbench projectId="synthetic" onBack={() => {}} />);
  const settings = await screen.findByRole("group", { name: "Session settings" });
  const chip = within(settings).getByRole<HTMLButtonElement>("button", { name: "fixture" });
  await waitFor(() => expect(chip.disabled).toBe(false));
  fireEvent.click(chip);
  const models = within(settings).getByRole("listbox", { name: "model" });
  expect(within(models).getByRole("option").textContent).toBe("Provider default");
  catalogReady = true;
  await within(models).findByRole("option", { name: "another" }, { timeout: 6_000 });
  const box = screen.getByRole("textbox", { name: "Message" }) as HTMLTextAreaElement;
  fireEvent.change(box, { target: { value: "/effort high" } });
  fireEvent.keyDown(box, { key: "Enter" });
  await waitFor(() => expect(patches).toEqual([{ effort: "high" }]));
  await waitFor(() => expect(box.value).toBe(""));
  fireEvent.change(box, { target: { value: "/model nope" } });
  fireEvent.keyDown(box, { key: "Enter" });
  expect((await screen.findByRole("alert")).textContent).toMatch(/Unknown model/);
  expect(box.value).toBe("/model nope");
  fireEvent.click(screen.getByRole("button", { name: "Dismiss error" }));
  refuse = true;
  fireEvent.change(box, { target: { value: "/mode ask" } });
  fireEvent.keyDown(box, { key: "Enter" });
  expect((await screen.findByRole("alert")).textContent).toBe("Cannot change now.");
  expect(box.value).toBe("/mode ask");
});

test("a Switched-to line is one muted line, and an other-kind tool shows its own name", async () => {
  sessionStorage.setItem("vf.workbench.session.synthetic", "session");
  fake([{ sequence: 1, kind: "turn.started", data: {} },
    { sequence: 2, kind: "settings.changed", data: { model: "sonnet", effort: "high", mode: "ask" } },
    { sequence: 3, kind: "tool.started", data: { call_id: "t", tool: "other", summary: "ToolSearch" } },
    { sequence: 4, kind: "tool.completed", data: { call_id: "t", status: "Completed" } }]);
  render(<Workbench projectId="synthetic" onBack={() => {}} />);
  const line = await screen.findByText("Switched to Sonnet · high effort · Ask mode");
  expect(line.className).toContain("ss-lifecycle");
  expect(screen.getByText("ToolSearch", { selector: ".ss-tool-name" })).toBeTruthy();
  expect(screen.queryByText("other", { selector: ".ss-tool-name" })).toBeNull();
});

test("the full_access warning has no dismiss button, a dirty_checkout warning does", async () => {
  sessionStorage.setItem("vf.workbench.session.synthetic", "session");
  fake([{ sequence: 1, kind: "session.warning", data: { code: "full_access", text: "Full access is on." } },
    { sequence: 2, kind: "session.warning", data: { code: "dirty_checkout", text: "The main checkout has uncommitted changes." } }]);
  render(<Workbench projectId="synthetic" onBack={() => {}} />);
  await screen.findByText("Full access is on.");
  expect(screen.getAllByRole("button", { name: "Dismiss warning" })).toHaveLength(1);
});

test("a run of tool rows folds into one collapsed line; text, file edits, errors and a pending approval stay visible", async () => {
  sessionStorage.setItem("vf.workbench.session.synthetic", "session");
  const tool = (n: number, name: string, summary: string, exit = 0) => [
    { sequence: n, kind: "tool.started", data: { call_id: "c" + n, tool: name, summary } },
    { sequence: n + 1, kind: "tool.completed", data: { call_id: "c" + n, exit_code: exit } }];
  fake([{ sequence: 1, kind: "turn.started", data: {} },
    ...tool(2, "shell", "git ls-files"), ...tool(4, "shell", "ls -la"), ...tool(6, "read", "src/a.ts"), ...tool(8, "search", "TODO"),
    { sequence: 10, kind: "file.changed", data: { path: "src/a.ts", change: "update", diff: "+x" } },
    { sequence: 11, kind: "message.completed", data: { text: "All done here" } },
    ...tool(12, "shell", "false", 1),
    { sequence: 14, kind: "approval.requested", data: { request_id: "pend", kind: "command", details: { command: "rm -rf build" } } },
    { sequence: 15, kind: "turn.failed", data: { error: "provider exploded" } }]);
  render(<Workbench projectId="synthetic" onBack={() => {}} />);
  const fold = (await screen.findByText("Ran 2 commands, read 1 file, searched 1 time")).closest("details")!;
  expect(fold.hasAttribute("open")).toBe(false);
  expect(fold.querySelectorAll("details.ss-tool")).toHaveLength(4);
  // Visible without expanding: assistant text, the edited file, the failure, and the pinned approval.
  expect(screen.getByText("All done here").closest("details.ss-fold")).toBeNull();
  expect(screen.getByText("src/a.ts", { selector: "code.ss-path" }).closest("details.ss-fold")).toBeNull();
  expect(screen.getByText("Turn failed · provider exploded")).toBeTruthy();
  // Only the failed count is marked (amber); the line reads the same as a whole and a clean fold has no mark.
  const mixed = [...document.querySelectorAll("details.ss-fold > summary")].find(line => line.textContent === "Ran 1 command, 1 failed")!;
  expect(mixed).toBeTruthy();
  expect([...mixed.querySelectorAll(".ss-fold-count")].map(mark => mark.textContent)).toEqual(["1 failed"]);
  expect(mixed.parentElement!.className).toBe("ss-fold");
  expect(mixed.parentElement!.querySelector("details.ss-tool")!.classList.contains("ss-failed")).toBe(true);
  expect(fold.querySelector("summary .ss-fold-count")).toBeNull();
  expect(screen.getByRole("region", { name: "Approval request" })).toBeTruthy();
  expect(screen.getByText("rm -rf build", { selector: "code" })).toBeTruthy();
});

test("while a turn runs the fold shows the latest activity and stays collapsed", async () => {
  sessionStorage.setItem("vf.workbench.session.synthetic", "session");
  fake([{ sequence: 1, kind: "turn.started", data: {} },
    { sequence: 2, kind: "tool.started", data: { call_id: "c", tool: "shell", summary: "npm test" } }], true);
  render(<Workbench projectId="synthetic" onBack={() => {}} />);
  const line = await screen.findByText("Running: npm test");
  expect(line.closest("details")!.hasAttribute("open")).toBe(false);
});

test("a Codex board post (tool mcp, then serverRequest/resolved, then board.posted) tells the shell to refresh the board and reads as show_on_board", async () => {
  sessionStorage.setItem("vf.workbench.session.synthetic", "session");
  fake([
    { sequence: 1, kind: "message.sent", data: { text: "Post a note" } },
    { sequence: 2, kind: "turn.started", data: { turn_id: "t1" } },
    { sequence: 3, kind: "tool.started", data: { call_id: "c1", tool: "mcp", summary: "show_on_board" } },
    { sequence: 4, kind: "provider.other", data: { method: "serverRequest/resolved" } },
    { sequence: 5, kind: "board.posted", data: { tool: "show_on_board", title: "Codex board check", text: "hi", kind: "note" } },
    { sequence: 6, kind: "tool.completed", data: { call_id: "c1", status: "completed" } },
  ]);
  const changed = vi.fn();
  render(<Workbench embedded projectId="synthetic" sessionId="session" onBoardChange={changed} />);
  expect((await screen.findAllByText("show_on_board")).some(node => node.className === "ss-tool-name")).toBe(true);
  expect(screen.queryByText("mcp")).toBeNull();
  await waitFor(() => expect(changed).toHaveBeenCalled());
});

for (const code of ["message_too_large", "input"]) {
  test("a " + code + " refusal that arrives after switching sessions gives the draft back to its own session", async () => {
    let refuse = () => {};
    const calls = fake([], false, { extra: (target, method) => {
      if (target !== path + "/messages" || method !== "POST") return undefined;
      return new Promise<Response>(resolve => {
        refuse = () => resolve({ ok: false, status: 409, json: async () => ({ detail: { code, detail: "Refused: " + code } }) } as Response);
      }) as unknown as Response;
    } });
    const view = (sessionId: string) => <Workbench embedded projectId="synthetic" sessionId={sessionId} />;
    const { rerender } = render(view("session"));
    const box = async () => await screen.findByRole("textbox", { name: "Message" }) as HTMLTextAreaElement;
    fireEvent.change(await box(), { target: { value: "Draft for A" } });
    fireEvent.change(screen.getByLabelText("Choose images"), { target: { files: [image("a.png")] } });
    await screen.findByAltText("a.png");
    fireEvent.keyDown(await box(), { key: "Enter" });
    await waitFor(() => expect(calls.some(call => call.path === path + "/messages")).toBe(true));

    rerender(view("second"));
    await waitFor(() => expect(screen.getByTitle(/^Session second/)).toBeTruthy());
    fireEvent.change(await box(), { target: { value: "Draft for B" } });
    await act(async () => { refuse(); });
    expect(screen.queryByText("Refused: " + code)).toBeNull();
    expect((await box()).value).toBe("Draft for B");
    expect(screen.queryByAltText("a.png")).toBeNull();

    rerender(view("session"));
    await waitFor(() => expect(screen.getByTitle(/^Session session/)).toBeTruthy());
    expect((await box()).value).toBe("Draft for A");
    expect(await screen.findByAltText("a.png")).toBeTruthy();
    rerender(view("second"));
    await waitFor(() => expect(screen.getByTitle(/^Session second/)).toBeTruthy());
    expect((await box()).value).toBe("Draft for B");
  });
}

test("a refusal keeps newer text put in the sending session, and shows its error while that session is open", async () => {
  let refuse = () => {};
  const calls = fake([], false, { extra: (target, method) => {
    if (target !== path + "/messages" || method !== "POST") return undefined;
    return new Promise<Response>(resolve => {
      refuse = () => resolve({ ok: false, status: 409, json: async () => ({ detail: { code: "input", detail: "Refused input" } }) } as Response);
    }) as unknown as Response;
  } });
  render(<Workbench embedded projectId="synthetic" sessionId="session" />);
  const box = await screen.findByRole("textbox", { name: "Message" }) as HTMLTextAreaElement;
  fireEvent.change(box, { target: { value: "Sent text" } });
  fireEvent.keyDown(box, { key: "Enter" });
  await waitFor(() => expect(calls.some(call => call.path === path + "/messages")).toBe(true));
  fireEvent.change(box, { target: { value: "Newer text" } });
  await act(async () => { refuse(); });
  expect(box.value).toBe("Newer text");
  expect(screen.getByRole("alert").textContent).toContain("Refused input");
});
