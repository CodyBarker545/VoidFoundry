import { afterEach, expect, test, vi } from "vitest";
import { cleanup, fireEvent, render, screen } from "@testing-library/react";
import Workbench from "./Workbench";

afterEach(() => {
  cleanup();
  vi.useRealTimers();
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
const REV = "a".repeat(40);
type Call = { path: string; method: string; data: any };
type Handlers = { start?: (data: any) => Response | { status: number; body: unknown }; states?: any[]; approval?: unknown };
const reply = (status: number, body: unknown) => ({ ok: status < 300, status, json: async () => body });

function fake(h: Handlers = {}) {
  const calls: Call[] = [];
  const states = [...(h.states ?? [])];
  const row = { id: "session", state: "active", outcome: null, branch: "vf/session", provider: "mock", model: "fixture",
    effort: "high", mode: "ask", turns: 0, running: false, interruptible: false, telemetry: { output: 1, cache_read: null }, turn_telemetry: {} };
  vi.stubGlobal("fetch", async (url: string, init?: RequestInit) => {
    const [target] = url.split("?");
    const method = init?.method ?? "GET";
    const data = init?.body ? JSON.parse(String(init.body)) : undefined;
    calls.push({ path: target, method, data });
    if (target === base) return reply(200, { sessions: [row], enabled: true, providers: [] });
    if (target === path) return reply(200, row);
    if (target === path + "/events") return reply(200, { events: [] });
    if (target === path + "/tree") return reply(200, { entries: [] });
    if (target === path + "/diff") return reply(200, { diff: "+x" });
    if (target === path + "/review" && method === "GET") return reply(200, {
      approval: h.approval === undefined ? { required: false, state: "none", stale: false, patch_sha256: "", revision: REV, target: "main", approved: false } : h.approval,
      findings: [], outcome: "proposed", escalation: null,
      reviews: [{ review_id: "r1", same_provider: false, provider: "codex", status: "running", findings: [] }] });
    if (target === path + "/review") {
      const out = h.start ? h.start(data) : { status: 202, body: { review_id: "r1", revision: REV, state: "running" } };
      return reply((out as any).status, (out as any).body);
    }
    if (target === path + "/reviews/r1") return reply(200, states.length > 1 ? states.shift() : states[0]);
    throw new Error("Unexpected request " + target);
  });
  return calls;
}

async function command(text: string) {
  sessionStorage.setItem("vf.workbench.session.synthetic", "session");
  render(<Workbench projectId="synthetic" onBack={() => {}} />);
  const composer = await screen.findByRole("textbox", { name: "Message" });
  fireEvent.change(composer, { target: { value: text } });
  fireEvent.keyDown(composer, { key: "Enter" });
}
const posts = (calls: Call[]) => calls.filter(c => c.path === path + "/review" && c.method === "POST");
const running = { state: "running", reason: null, findings: [], provider: "codex", revision: REV };
const passed = { ...running, state: "passed" };
const failing = { ...running, state: "findings", findings: [{ severity: "blocking", path: "src/a.py", line: 3, rule: "VF-CORRECTNESS", evidence: "bad" }] };

test("/review posts the current revision with no provider, and shows queued then passed with an approval link", async () => {
  const calls = fake({ states: [running, passed] });
  await command("/review");
  await screen.findByText(/State: queued/);
  expect(posts(calls).map(c => c.data)).toEqual([{ revision: REV }]);
  expect(await screen.findByText(/State: passed/, {}, { timeout: 4000 })).toBeTruthy();
  expect(screen.getByText(/reviewer codex · same provider: no/)).toBeTruthy();
  fireEvent.click(screen.getByRole("button", { name: "Open change approval" }));
  await screen.findByRole("region", { name: "Session diff" });
});

test.each(["claude", "codex"])("/review %s sends that provider", async provider => {
  const calls = fake({ states: [passed] });
  await command("/review " + provider);
  await screen.findByText(/State: passed/, {}, { timeout: 4000 });
  expect(posts(calls).map(c => c.data)).toEqual([{ revision: REV, provider }]);
});

test("a bad argument shows the help text and posts nothing", async () => {
  const calls = fake();
  await command("/review gemini");
  expect((await screen.findByText(/Enter sends, Shift\+Enter adds a new line/)).textContent).toContain("/review [claude|codex]");
  expect(posts(calls)).toHaveLength(0);
});

test("findings are listed when the review fails", async () => {
  fake({ states: [failing] });
  await command("/review");
  await screen.findByText(/State: failed/, {}, { timeout: 4000 });
  expect(screen.getByText(/blocking · src\/a.py:3 · VF-CORRECTNESS · bad/)).toBeTruthy();
  expect(screen.queryByRole("button", { name: "Open change approval" })).toBeNull();
});

test("a reviewer that could not run is shown as an error with its reason", async () => {
  fake({ states: [{ ...running, state: "failed", reason: "the reviewer session ended failed" }] });
  await command("/review");
  await screen.findByText(/State: error/, {}, { timeout: 4000 });
  expect(screen.getByText("the reviewer session ended failed")).toBeTruthy();
});

test("a failed mock review explains that the mock reviewer only returns scripted replies", async () => {
  fake({ states: [{ ...running, provider: "mock", state: "failed", reason: "malformed reviewer output: the reply must end with exactly one vf-review block" }] });
  await command("/review");
  await screen.findByText(/State: error/, {}, { timeout: 4000 });
  expect(screen.getByText(/malformed reviewer output/)).toBeTruthy();
  expect(screen.getByText(/mock reviewer only returns scripted replies; use Claude or Codex/)).toBeTruthy();
});

test("backend refusals are shown verbatim", async () => {
  fake({ start: () => ({ status: 409, body: { detail: { code: "review_active", detail: "a review of this branch is already running" } } }) });
  await command("/review");
  expect((await screen.findByRole("alert")).textContent).toBe("a review of this branch is already running");
});

test("a 422 from the backend shows its message", async () => {
  fake({ start: () => ({ status: 422, body: { detail: [{ msg: "Input should be 'claude' or 'codex'" }] } }) });
  await command("/review");
  expect((await screen.findByRole("alert")).textContent).toBe("Input should be 'claude' or 'codex'");
});

test("no committed diff yet is stated plainly and nothing is posted", async () => {
  const calls = fake({ approval: null });
  await command("/review");
  expect((await screen.findByRole("alert")).textContent).toContain("No committed diff yet");
  expect(posts(calls)).toHaveLength(0);
});

test("an active session whose review read has no approval shows the no-diff guidance and posts nothing", async () => {
  const calls = fake({ approval: null });
  await command("/review codex");
  expect((await screen.findByRole("alert")).textContent).toBe("No committed diff yet. Keep the branch first, then run /review.");
  expect(posts(calls)).toHaveLength(0);
  await openMenu();
  expect((screen.getByRole("menuitem", { name: "Review branch" }) as HTMLButtonElement).disabled).toBe(true);
});

test("polling stops on a terminal state", async () => {
  vi.useFakeTimers({ shouldAdvanceTime: true });
  const calls = fake({ states: [running, passed] });
  await command("/review");
  await screen.findByText(/State: queued/);
  await vi.advanceTimersByTimeAsync(1100);
  await screen.findByText(/State: passed/, {}, { timeout: 4000 });
  const seen = calls.filter(c => c.path === path + "/reviews/r1").length;
  await vi.advanceTimersByTimeAsync(10_000);
  expect(calls.filter(c => c.path === path + "/reviews/r1")).toHaveLength(seen);
});

test("polling stops on unmount", async () => {
  vi.useFakeTimers({ shouldAdvanceTime: true });
  const calls = fake({ states: [running] });
  await command("/review");
  await screen.findByText(/State: running/, {}, { timeout: 4000 });
  const seen = calls.filter(c => c.path === path + "/reviews/r1").length;
  cleanup();
  await vi.advanceTimersByTimeAsync(10_000);
  expect(calls.filter(c => c.path === path + "/reviews/r1")).toHaveLength(seen);
});
