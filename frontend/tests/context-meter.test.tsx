import { cleanup, render, screen, within } from "@testing-library/react";
import { afterEach, expect, test, vi } from "vitest";
import Workbench from "../src/Workbench";
import { ContextMeter, contextState } from "../src/workbench/ContextMeter";

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
  sessionStorage.clear();
});

const usage = (data: Record<string, unknown>, at?: string) => ({ kind: "context.usage", data, at });
const codex = usage({
  tokens: 253707, window: 475000, input_tokens: 24021, cached_input_tokens: 23567, output_tokens: 120,
});

test("shows the Codex token count, window and rounded percentage", () => {
  expect(contextState([codex])).toEqual({ tokens: 253707, window: 475000, percent: 53, compactions: 0 });
  render(<ContextMeter events={[codex]} />);
  expect(screen.getByText("Context 253,707 / 475,000 (53%)")).toBeTruthy();
  const meter = screen.getByRole("meter", { name: "Context used" }) as HTMLMeterElement;
  expect([meter.min, meter.max, meter.low, meter.optimum, meter.value]).toEqual([0, 475000, 0, 0, 253707]);
  expect(meter.high).toBeCloseTo(380000);
  expect(meter.high).toBeLessThan(380000);
});

test("uses the latest token count and carries the latest window independently", () => {
  const events = [codex, usage({ tokens: 380000 })];
  expect(contextState(events)).toMatchObject({ tokens: 380000, window: 475000, percent: 80 });
  expect(contextState([...events, usage({ window: 400000 })]))
    .toMatchObject({ tokens: 380000, window: 400000, percent: 95 });
});

test("shows the Claude token count without a meter when the window is missing", () => {
  const events = [usage({ tokens: 253707, input_tokens: 24021 })];
  expect(contextState(events)).toEqual({ tokens: 253707, window: null, percent: null, compactions: 0 });
  render(<ContextMeter events={events} />);
  expect(screen.getByText("Context 253,707 tokens")).toBeTruthy();
  expect(screen.queryByRole("meter")).toBeNull();
});

test("counts compactions with or without token counts and records the latest timestamp", () => {
  const lastCompactedAt = "2026-12-16T12:05:00Z";
  const events = [codex, usage({ compacted: true, tokens: 47500 }, "2026-12-16T12:00:00Z"),
    usage({ compacted: true }, lastCompactedAt), usage({ tokens: 95000 })];
  expect(contextState(events)).toEqual({ tokens: 95000, window: 475000, percent: 20, compactions: 2, lastCompactedAt });
  render(<ContextMeter events={events} />);
  expect(screen.getByText(/compacted ×2/)).toBeTruthy();
});

test("ignores missing and non-numeric fields and accepts zero tokens", () => {
  const invalid = [usage({}), usage({ tokens: "100", window: "200", compacted: "true" }),
    usage({ tokens: null, window: false }), usage({ tokens: NaN, window: Infinity }), usage({ window: 0 })];
  expect(contextState(invalid)).toBeNull();
  expect(contextState([codex, ...invalid])).toEqual(contextState([codex]));
  expect(contextState([codex, usage({ tokens: 0 })])).toMatchObject({ tokens: 0, percent: 0 });
});

test("renders nothing when there are no context usage events", () => {
  const events = [{ kind: "usage", data: { tokens: 253707, window: 475000, compacted: true } }];
  expect(contextState(events)).toBeNull();
  const { container } = render(<ContextMeter events={events} />);
  expect(container.firstChild).toBeNull();
});

test("shows and updates the meter in the workbench session header as events arrive", async () => {
  sessionStorage.setItem("vf.workbench.session.synthetic", "session");
  const base = "/api/projects/synthetic/sessions";
  const path = base + "/session";
  const session = { id: "session", provider: "codex", model: "fixture", mode: "ask", state: "active",
    turns: 0, running: false, interruptible: false, branch: "vf/session", telemetry: {}, turn_telemetry: {} };
  const events = [{ sequence: 1, ...codex }];
  const ok = (data: unknown) => ({ ok: true, json: async () => data });
  vi.stubGlobal("fetch", async (url: string) => {
    if (url === base) return ok({ sessions: [session], enabled: true, providers: [] });
    if (url === path) return ok(session);
    const [target, query] = url.split("?");
    if (target === path + "/events") {
      const after = Number(new URLSearchParams(query).get("after"));
      return ok({ events: events.filter(event => event.sequence > after) });
    }
    throw new Error("Unexpected request");
  });

  render(<Workbench projectId="synthetic" onBack={() => {}} />);
  const heading = await screen.findByRole("heading", { name: "codex · fixture" });
  const header = within(heading.closest("header")!);
  await header.findByText("Context 253,707 / 475,000 (53%)");
  expect(header.getByRole("meter", { name: "Context used" })).toBeTruthy();

  events.push({ sequence: 2, ...usage({ tokens: 380000 }) });
  await header.findByText("Context 380,000 / 475,000 (80%)");
});
