import { afterEach, beforeEach, expect, test, vi } from "vitest";
import { cleanup, render, screen } from "@testing-library/react";
import { Transcript } from "../src/session/Transcript";
import { timeline, type Entry } from "../src/session/timeline";

// Why a turn failed, in plain words: the stored reason (Codex) or a rejected rate_limit_event (Claude).
const NOW = new Date(2030, 0, 15, 9, 0, 0);
beforeEach(() => { vi.useFakeTimers({ toFake: ["Date"] }); vi.setSystemTime(NOW); });
afterEach(() => { cleanup(); vi.useRealTimers(); });

type Step = [string, Record<string, unknown>?];
const events = (...steps: Step[]): Entry[] => steps.map(([kind, data = {}], index) => ({ sequence: index + 1, kind, data }));
const rewind = { canRewind: false, busy: false, ask: () => {}, confirm: () => {} };
/** The outcome lines the transcript shows, in order. */
function lines(...steps: Step[]) {
  const { container } = render(<Transcript turns={timeline(events(...steps))} attachments="" canApprove={false}
    approve={() => {}} busy={() => false} rewind={rewind} />);
  const found = [...container.querySelectorAll(".ss-error, .ss-turn > .ss-warning:not(.ss-dismissible)")].map(p => p.textContent);
  cleanup();
  return found;
}
const failed = (data: Record<string, unknown>, provider = "codex") =>
  lines(["session.started", { provider }], ["turn.started"], ["turn.failed", data]);
const seconds = (date: Date) => date.getTime() / 1000;
const limit = (status: string, resets_at?: unknown): Step =>
  ["provider.other", { method: "rate_limit_event", status, limit_type: "five_hour", ...(resets_at === undefined ? {} : { resets_at }) }];
const claude = (...middle: Step[]) =>
  lines(["session.started", { provider: "claude" }], ["turn.started"], ...middle, ["turn.failed", { error: "provider" }]);

test.each([
  ["usageLimitExceeded", "Codex usage limit reached. Try again after it resets."],
  ["rateLimitExceeded", "Too many requests to Codex. Wait a moment, then try again."],
  ["serverOverloaded", "Codex is overloaded. Try again in a moment."],
  ["contextWindowExceeded", "This chat is too long for the model. Start a new session."],
  ["unauthorized", "Codex is not signed in. Sign in with the Codex CLI, then try again."],
  ["modelNotFound", "This model is not available to your account. Choose another model."],
  ["workspaceSpendLimitExceeded", "Codex spending limit reached."],
  ["sessionBudgetExceeded", "Codex spending limit reached."],
])("the reason %s is said in plain words", (reason, line) => {
  expect(failed({ error: "provider", reason, http_status: 429 })).toEqual([line]);
});

test("the provider is the session's, else the one the signal belongs to", () => {
  expect(failed({ error: "provider", reason: "usageLimitExceeded" }, "mock")).toEqual(["Mock usage limit reached. Try again after it resets."]);
  expect(failed({ error: "provider", reason: "usageLimitExceeded" }, "<b>x</b>")).toEqual(["Codex usage limit reached. Try again after it resets."]);
  expect(lines(["turn.started"], ["turn.failed", { error: "provider", reason: "serverOverloaded" }])).toEqual(["Codex is overloaded. Try again in a moment."]);
  expect(lines(["turn.started"], limit("rejected"), ["turn.failed", { error: "provider" }])).toEqual(["Claude usage limit reached."]);
});

test("an unknown short reason follows the category; no reason or an odd one reads as before", () => {
  expect(failed({ error: "provider", reason: "badRequest" })).toEqual(["Turn failed · provider · badRequest"]);
  expect(failed({ error: "provider", reason: "constructor" })).toEqual(["Turn failed · provider · constructor"]);
  expect(failed({ error: "provider" })).toEqual(["Turn failed · provider"]);
  for (const reason of ["two words", "<img src=x>", "a".repeat(41), "", 7, { a: 1 }])
    expect(failed({ error: "provider", reason })).toEqual(["Turn failed · provider"]);
});

test("a rejected Claude limit names the reset time, with the date only when it is not today", () => {
  const today = new Date(2030, 0, 15, 14, 30), later = new Date(2030, 0, 18, 14, 30);
  const time = today.toLocaleTimeString([], { hour: "numeric", minute: "2-digit" });
  expect(claude(limit("rejected", seconds(today)))).toEqual([`Claude usage limit reached. Resets at ${time}.`]);
  const dated = later.toLocaleString([], { month: "short", day: "numeric", hour: "numeric", minute: "2-digit" });
  expect(claude(limit("rejected", seconds(later)))).toEqual([`Claude usage limit reached. Resets at ${dated}.`]);
});

test("a missing or senseless reset time is left out", () => {
  for (const resets_at of [undefined, 0, -5, 42, 1e15, Number.NaN, "soon"])
    expect(claude(limit("rejected", resets_at))).toEqual(["Claude usage limit reached."]);
});

test("an allowed or warning event does not explain a failure", () => {
  for (const status of ["allowed", "allowed_warning"])
    expect(claude(limit(status))).toEqual(["Turn failed · provider"]);
});

test("a rejection from an earlier turn or before the message never shows on a later one", () => {
  expect(lines(["turn.started"], limit("rejected"), ["turn.completed"], ["turn.started"], ["turn.failed", { error: "provider" }]))
    .toEqual(["Turn failed · provider"]);
  expect(lines(["turn.started"], limit("rejected"), ["message.sent", { text: "again" }], ["turn.failed", { error: "provider" }]))
    .toEqual(["Turn failed · provider"]);
  expect(lines(limit("rejected"), ["turn.started"], ["turn.failed", { error: "provider" }])).toEqual(["Turn failed · provider"]);
});

test("a completed or interrupted turn never shows the limit", () => {
  expect(lines(["turn.started"], limit("rejected"), ["turn.completed"])).toEqual([]);
  expect(lines(["turn.started"], limit("rejected"), ["turn.interrupted"])).toEqual(["Turn interrupted"]);
  render(<Transcript turns={timeline(events(["turn.started"], limit("rejected"), ["turn.completed"]))} attachments="" canApprove={false}
    approve={() => {}} busy={() => false} rewind={rewind} />);
  expect(screen.queryByText(/usage limit/)).toBeNull();
});
