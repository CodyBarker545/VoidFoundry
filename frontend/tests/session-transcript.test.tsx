import { afterAll, beforeAll, expect, test, vi } from "vitest";
import { cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import Workbench from "../src/Workbench";

// One embedded workbench renders one recorded session for the whole file; the tests read and use it in order.
const base = "/api/projects/synthetic/sessions";
const path = base + "/s1";
type Ev = { sequence: number; kind: string; data: Record<string, unknown> };
const events: Ev[] = [
  { kind: "message.sent", data: { text: "Fix the bug", attachments: ["img1"] } },
  { kind: "turn.started", data: {} },
  { kind: "reasoning.delta", data: { text: "Considering the options" } },
  { kind: "message.completed", data: { text: "I will **change** `a.py`.\n\n- first\n- second" } },
  { kind: "tool.started", data: { call_id: "t1", tool: "shell", summary: "pytest -q tests/very/long/path/to/a/test_file.py" } }, // the real shape: a summary only
  { kind: "tool.output", data: { call_id: "t1", text: "x".repeat(3_000) } },
  { kind: "tool.completed", data: { call_id: "t1", exit_code: 0 } },
  { kind: "file.changed", data: { path: "src/a.py", change: "update", diff: "--- a/src/a.py\n+++ b/src/a.py\n@@ -1 +1,2 @@\n-old\n+new\n+more" } },
  { kind: "plan.updated", data: { items: [{ step: "Run tests", status: "completed" }, { step: "Ship", status: "pending" }] } },
  { kind: "approval.requested", data: { request_id: "ap1", kind: "command", details: { command: "rm -rf build" } } },
  { kind: "some.future.kind", data: { hello: "world" } },
  { kind: "turn.failed", data: { error: "provider exploded" } },
].map((entry, index) => ({ ...entry, sequence: index + 1 }));
const calls: { path: string; method: string; data: unknown }[] = [];
let state = "active";

beforeAll(() => {
  vi.stubGlobal("fetch", async (url: string, init?: RequestInit) => {
    const [target, query = ""] = url.split("?");
    const method = init?.method ?? "GET";
    const data = init?.body ? JSON.parse(String(init.body)) : undefined;
    calls.push({ path: target, method, data });
    const ok = (body: unknown) => ({ ok: true, status: 200, json: async () => body });
    const row = { id: "s1", state, outcome: state === "ended" ? "discarded" : null, branch: null, provider: "mock", model: "fixture", effort: null,
      mode: "ask", turns: 1, running: false, interruptible: false, images: true, telemetry: {}, turn_telemetry: {} };
    if (target === base) return ok({ sessions: [row], enabled: true, providers: [] });
    if (target === path) return ok(row);
    if (target === path + "/events") return ok({ events: events.filter(e => e.sequence > Number(new URLSearchParams(query).get("after"))) });
    if (target === path + "/attachments/img1") return { ok: true, status: 200, blob: async () => new Blob([new Uint8Array([1])], { type: "image/png" }) };
    if (target === path + "/approvals/ap1") return ok({ accepted: true });
    throw new Error("Unexpected request " + target);
  });
  URL.createObjectURL = () => "blob:thumb";
  URL.revokeObjectURL = () => {};
  render(<Workbench embedded projectId="synthetic" sessionId="s1" />);
});
afterAll(() => { cleanup(); vi.unstubAllGlobals(); });

test("the user's message is a marked block with its image thumbnail; the assistant text is Markdown", async () => {
  const user = (await screen.findByText("Fix the bug")).closest(".ss-user")!;
  expect(await within(user as HTMLElement).findByAltText("Attached image")).toBeTruthy();
  expect(within(user as HTMLElement).getByText("1 image attached")).toBeTruthy();
  const reply = (await screen.findByText("change")).closest(".ss-assistant")!;
  expect(screen.getByText("change").tagName).toBe("STRONG");
  expect(within(reply as HTMLElement).getByText("a.py").tagName).toBe("CODE");
  expect(within(reply as HTMLElement).getAllByRole("listitem").map(li => li.textContent)).toEqual(["first", "second"]);
});

test("thinking is collapsed by default", () => {
  expect(screen.getByText("Thinking").closest("details")!.hasAttribute("open")).toBe(false);
});

test("a tool call is one line that expands to its input and output, long output behind Show all", () => {
  const line = screen.getByText("shell").closest("details")!;
  expect(line.hasAttribute("open")).toBe(false);
  expect(within(line).getByText("Completed · Exit 0")).toBeTruthy();
  expect(within(line).getAllByText(/pytest -q tests\/very/)[0].getAttribute("title")).toContain("test_file.py");
  expect(within(line).getByText("Input").nextElementSibling!.textContent).toBe("pytest -q tests/very/long/path/to/a/test_file.py");
  const shown = () => within(line).getByText("Output").nextElementSibling!.textContent!.length;
  expect(shown()).toBeLessThan(3_000);
  fireEvent.click(within(line).getByRole("button", { name: "Show all" }));
  expect(shown()).toBe(3_000);
  expect(within(line).queryByRole("button", { name: "Show all" })).toBeNull();
});

test("an edit is one line with counts that expands to the diff; the plan is a checklist", () => {
  const edit = screen.getByTitle("src/a.py").closest("details")!;
  expect(edit.textContent).toContain("Edited");
  expect(edit.querySelector("summary")!.textContent).toContain("(+2 −1)");
  expect(edit.querySelector("pre")!.textContent).toContain("-old\n+new\n+more");
  expect(screen.getByText("Run tests").closest("li")!.getAttribute("data-status")).toBe("completed");
  expect(screen.getByText("Ship").closest("li")!.getAttribute("data-status")).toBe("pending");
});

test("failures and unknown events are visible inline, nothing is dropped", () => {
  expect(screen.getByText("Turn failed · provider exploded")).toBeTruthy();
  const other = screen.getByText("1 background event").closest("details")!;
  expect(other.hasAttribute("open")).toBe(false);
  expect(other.textContent).toContain("some.future.kind");
});

test("approval buttons call the existing endpoint", async () => {
  const card = screen.getByRole("region", { name: "Approval request" });
  fireEvent.click(within(card).getByRole("button", { name: "Allow for session" }));
  await waitFor(() => expect(calls.filter(c => c.path === path + "/approvals/ap1").map(c => c.data)).toEqual([{ decision: "allow_session" }]));
});

test("an ended session keeps its transcript, with the composer disabled and a note why", async () => {
  cleanup();
  state = "ended";
  render(<Workbench embedded projectId="synthetic" sessionId="s1" />);
  await screen.findByText("Fix the bug");
  const box = await screen.findByRole("textbox", { name: "Message" }) as HTMLTextAreaElement;
  expect(box.disabled).toBe(true);
  expect((screen.getByRole("button", { name: "Send" }) as HTMLButtonElement).disabled).toBe(true);
  expect(screen.getByText(/ended \(discarded\), so the transcript is read-only/)).toBeTruthy();
  expect(screen.queryByRole("button", { name: "Allow once" })).toBeNull();
});
