import { expect, test } from "vitest";
import { diffCounts, timeline, type Entry, type Item, type TextItem } from "../src/session/timeline";

// One recorded session containing every event kind, folded once for the whole file (docs/TESTING.md rule 4).
const e = (sequence: number, kind: string, data: Record<string, unknown> = {}): Entry => ({ sequence, kind, data });
const DIFF = "--- a/a.py\n+++ b/a.py\n@@ -1 +1,2 @@\n-old\n+new\n+more";
const recorded: Entry[] = [
  e(1, "session.started", { provider: "mock" }),
  e(2, "message.sent", { text: "Fix it", attachments: ["a1", "a2"] }),
  e(2, "message.sent", { text: "Fix it", attachments: ["a1", "a2"] }), // the same event delivered twice
  e(3, "turn.started"),
  e(4, "reasoning.delta", { text: "think " }), e(5, "reasoning.delta", { text: "more" }),
  e(6, "message.delta", { text: "Hello " }), e(7, "message.delta", { text: "world" }), e(8, "message.completed", { text: "Hello world" }),
  e(9, "tool.started", { call_id: "c1", tool: "shell", summary: "pytest -q", input: { command: "pytest -q" } }),
  e(10, "tool.started", { call_id: "c2", tool: "read", summary: "a.py" }), // the real adapters send only a summary
  e(40, "attachment.uploaded", { attachment_id: "x", sha256: "f", name: "shot.png" }),
  e(11, "tool.output", { call_id: "c1", text: "line1" }), e(12, "tool.output", { call_id: "c2", text: "x" }), e(13, "tool.output", { call_id: "c1", text: "line2" }),
  e(14, "tool.completed", { call_id: "c1", status: "failed", exit_code: 1 }), e(15, "tool.completed", { call_id: "c2" }),
  e(16, "tool.started", { call_id: "c3", tool: "shell", summary: "big" }),
  e(17, "tool.output", { call_id: "c3", text: "z".repeat(9_000) }),
  e(18, "file.changed", { path: "a.py", change: "update", diff: DIFF }),
  e(19, "plan.updated", { items: [{ step: "Do it", status: "completed" }] }),
  e(20, "approval.requested", { request_id: "r1", kind: "command_exec", details: { command: "rm x" } }),
  e(21, "approval.requested", { request_id: "r2", kind: "other", details: {} }),
  e(22, "approval.resolved", { request_id: "r1", decision: "allow", reason: "operator" }),
  e(23, "context.usage", { compacted: true, tokens: 42 }),
  e(24, "turn.checkpoint", { checkpoint: 1, turn: 1, reason: "turn_end" }),
  e(25, "turn.completed"),
  e(26, "message.sent", { text: "Second" }), e(27, "turn.started"),
  e(28, "session.warning", { text: "careful" }),
  e(29, "provider.other", { a: 1 }), e(30, "session.cli", { b: 2 }),
  e(31, "unknown.future", { c: 3 }), e(32, "another.unknown"),
  e(33, "turn.failed", { error: "boom" }),
  e(34, "message.sent", { text: "Third" }), e(35, "turn.started"), e(36, "turn.interrupted"),
  e(37, "turn.checkpoint", { checkpoint: 2, turn: 3, reason: "before_rewind" }),
  e(38, "workspace.rewound", { checkpoint: 1, turn: 1, restored: 1, removed: 0, before: 2 }),
  e(39, "message.sent", { text: "Fourth" }),
];
const turns = timeline(recorded);
const items = (turn: number) => turns.find(t => t.number === turn)!.items;
const one = <K extends Item["kind"]>(turn: number, kind: K) => items(turn).find(i => i.kind === kind) as Extract<Item, { kind: K }>;

test("sent messages open the next turn, once, with their images; a pending message gets its own turn", () => {
  expect(turns.map(t => t.number)).toEqual([undefined, 1, 2, 3, undefined]);
  expect(items(1)[0]).toMatchObject({ kind: "sent", text: "Fix it", images: 2, attachments: ["a1", "a2"] });
  expect(items(1).filter(i => i.kind === "sent")).toHaveLength(1);
  expect(items(2)[0]).toMatchObject({ kind: "sent", text: "Second", images: 0 });
  expect(turns.at(-1)!.items).toMatchObject([{ kind: "sent", text: "Fourth" }]);
});

test("deltas join into one assistant message and one reasoning block", () => {
  expect((one(1, "message") as unknown as TextItem).text).toBe("Hello world");
  expect((one(1, "reasoning") as unknown as TextItem).text).toBe("think more");
});

test("tool start, output and completion pair up by call id", () => {
  const tools = items(1).filter(i => i.kind === "tool") as Extract<Item, { kind: "tool" }>[];
  expect(tools).toHaveLength(3);
  expect(tools[0]).toMatchObject({ label: "shell", summary: "pytest -q", output: "line1\nline2", status: "failed", exit: 1 });
  expect(tools[0].input).toContain("pytest -q");
  expect(tools[1]).toMatchObject({ label: "read", output: "x", status: "Completed", input: "a.py" });
  expect(items(1).find(i => i.kind === "notice" && i.text === "Image attached · shot.png")).toBeDefined();
  expect(tools[2].output.endsWith("[Output truncated]")).toBe(true);
  expect(tools[2].truncated).toBe(true);
});

test("file edits carry added and removed counts; plans, approvals and checkpoints land in their turn", () => {
  expect(one(1, "file")).toMatchObject({ path: "a.py", change: "update", added: 2, removed: 1 });
  expect(diffCounts("+++ b\n--- a\n+x\n-y\n-z")).toEqual({ added: 1, removed: 2 });
  // Codex sends a created or deleted file as bare text: every line counts; real unified diffs and empty files are unchanged.
  expect(diffCounts("# Note\n\nhello\n", "add")).toEqual({ added: 3, removed: 0 });
  expect(diffCounts("- a list\n- item\n", "add")).toEqual({ added: 2, removed: 0 });
  expect(diffCounts("one\ntwo", "delete")).toEqual({ added: 0, removed: 2 });
  expect(diffCounts("", "add")).toEqual({ added: 0, removed: 0 });
  expect(diffCounts("--- /dev/null\n+++ b/n.md\n@@ -0,0 +1,2 @@\n+a\n+b\n", "add")).toEqual({ added: 2, removed: 0 });
  expect(diffCounts(DIFF, "update")).toEqual({ added: 2, removed: 1 });
  expect(timeline([e(1, "file.changed", { path: "docs/n.md", change: "add", diff: "x\ny\n" })]).flatMap(t => t.items)[0]).toMatchObject({ added: 2, removed: 0 });
  expect(one(1, "plan").data.items).toHaveLength(1);
  const approvals = items(1).filter(i => i.kind === "approval") as Extract<Item, { kind: "approval" }>[];
  expect(approvals.map(a => [a.id, a.label, a.outcome])).toEqual([["r1", "command exec", "allow · operator"], ["r2", "other", undefined]]);
  expect(one(1, "checkpoint")).toMatchObject({ checkpoint: 1, turn: 1, reason: "turn_end" });
  expect(items(1).some(i => i.kind === "notice" && i.text === "Context compacted · tokens: 42")).toBe(true);
  expect(turns.find(t => t.number === 1)!.key).toBe(3);
});

test("outcomes, warnings, provider events and unknown kinds all have a place", () => {
  expect(turns.map(t => t.status)).toEqual([undefined, "completed", "failed", "interrupted", undefined]);
  expect(turns.find(t => t.number === 2)!.outcome).toBe("failed · boom");
  expect(items(2).find(i => i.kind === "notice")).toMatchObject({ text: "careful", tone: "warning" });
  expect(one(2, "collapsed").entries.map(x => x.label)).toEqual(["session.cli"]);
  expect(items(2).flatMap(i => i.kind === "other" ? i.entries.map(x => x.label) : [])).toEqual(["provider.other", "unknown.future", "another.unknown"]);
  expect(turns[0].items[0]).toMatchObject({ kind: "notice", text: "Session started", tone: "lifecycle", title: "provider: mock" });
});

test("rewinding again clears the marks an undone rewind left", () => {
  const rewound = (turn: number, sequence: number) => e(sequence, "workspace.rewound", { checkpoint: 1, turn, restored: 0, removed: 0 });
  const base = [e(1, "turn.started"), e(2, "turn.completed"), e(3, "turn.started"), e(4, "turn.completed"), e(5, "turn.started"), e(6, "turn.completed")];
  expect(timeline([...base, rewound(1, 7)]).filter(t => t.undone).map(t => t.number)).toEqual([2, 3]);
  expect(timeline([...base, rewound(1, 7), rewound(3, 8)]).filter(t => t.undone)).toEqual([]);
});

test("a rewind marks the turns after the one rewound to, and the before-rewind checkpoint as undoable", () => {
  expect(turns.filter(t => t.undone).map(t => t.number)).toEqual([2, 3]);
  expect(one(3, "checkpoint")).toMatchObject({ reason: "before_rewind", undoes: true });
  expect(items(3).find(i => i.kind === "notice" && i.text.startsWith("Files rewound to the end of turn 1"))).toBeDefined();
});

test("provider.other events that carry usage become the compact usage line; the rest fold into Other events", () => {
  const rows = timeline([e(1, "turn.started"),
    e(2, "provider.other", { usage: { input_tokens: 10, output_tokens: 3 } }),
    e(3, "provider.other", { message: "unknown_update" }),
    e(4, "provider.other", { message: "unknown_notification" }),
    e(5, "turn.completed")]);
  const list = rows.find(t => t.number === 1)!.items;
  // The merged Other events group comes first, the latest context line closes the turn.
  expect(list).toHaveLength(2);
  expect(list[0]).toMatchObject({ kind: "other" });
  expect((list[0] as { entries: unknown[] }).entries).toHaveLength(2); // one disclosure, not a heading per event
  expect(list[1]).toMatchObject({ kind: "context", text: "Context usage · input tokens: 10 · output tokens: 3" });
  expect(list.some(i => i.kind === "collapsed")).toBe(false);
});

test("provider stream bookkeeping is hidden while genuine other events stay in the group", () => {
  const names = ["content_block_start", "content_block_stop", "content_block_delta", "thinking_tokens", "signature_delta", "message_start", "message_delta", "message_stop", "ping", "rate_limit_event", "command_lifecycle", "status"];
  const turns = timeline([e(1, "turn.started", {}), ...names.map((method, i) => e(2 + i, "provider.other", { method })),
    e(20, "provider.other", { method: "future_thing" }), e(21, "turn.completed", {})]);
  const labels = turns.flatMap(t => t.items).flatMap(i => i.kind === "other" ? i.entries.map(x => x.data.method) : []);
  expect(labels).toEqual(["future_thing"]);
});

test("rate_limit_event and status hide while fine, and show one warning line for a rejection, warning or error", () => {
  const items = (...events: Entry[]) => timeline([e(1, "turn.started", {}), ...events]).flatMap(t => t.items);
  expect(items(e(2, "provider.other", { method: "rate_limit_event" }), e(3, "provider.other", { method: "rate_limit_event", rate_limit_info: { status: "allowed" } }),
    e(4, "provider.other", { method: "status", status: "ok" }))).toEqual([]);
  const rejected = items(e(2, "provider.other", { method: "rate_limit_event", rate_limit_info: { status: "rejected", resets_at: "2026-12-20T10:00:00Z" } }));
  expect(rejected).toHaveLength(1);
  expect(rejected[0]).toMatchObject({ kind: "notice", tone: "warning" });
  expect((rejected[0] as { text: string }).text).toMatch(/^Rate limit reached · resets /);
  expect(items(e(2, "provider.other", { method: "rate_limit_event", status: "allowed_warning" }))[0]).toMatchObject({ text: "Rate limit warning" });
  expect(items(e(2, "provider.other", { method: "status", error: "overloaded" }))[0]).toMatchObject({ kind: "notice", text: "Status: overloaded", tone: "warning" });
});

test("the full_access warning is sticky, other warnings are not", () => {
  const turns = timeline([e(1, "session.warning", { code: "full_access", text: "Full access." }), e(2, "session.warning", { code: "dirty_checkout", text: "Dirty." })]);
  expect(turns[0].items[0]).toMatchObject({ sticky: true });
  expect(turns[0].items[1]).not.toHaveProperty("sticky");
});

test("a turn that fails right after the message was sent still opens with that message; MCP startup bookkeeping is hidden", () => {
  const folded = timeline([
    e(1, "session.started", { provider: "codex" }),
    e(2, "provider.other", { method: "mcpServer/startupStatus/updated", status: "ready" }),
    e(3, "message.sent", { text: "Hello" }),
    e(4, "turn.failed", { error: "protocol" }),
  ]);
  const failed = folded.find(t => t.status === "failed")!;
  expect(failed.items[0]).toMatchObject({ kind: "sent", text: "Hello" });
  expect(failed.outcome).toBe("failed · protocol");
  expect(folded.filter(t => t.items.some(i => i.kind === "sent"))).toHaveLength(1);
  expect(folded.flatMap(t => t.items).some(i => i.kind === "other")).toBe(false);
});

test("an MCP tool row is named by its tool, not by the word mcp", () => {
  const folded = timeline([e(1, "turn.started"), e(2, "tool.started", { call_id: "c", tool: "mcp", summary: "show_on_board" }), e(3, "tool.completed", { call_id: "c" })]);
  expect(folded.flatMap(t => t.items).find(i => i.kind === "tool")).toMatchObject({ label: "show_on_board", summary: "" });
});
