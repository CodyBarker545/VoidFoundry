import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { cleanup, fireEvent, render, screen, within } from "@testing-library/react";
import { afterEach, expect, test, vi } from "vitest";
import { RunPanel, type Execution, type RunDetail, type Validation } from "../src/Execution";

afterEach(() => { cleanup(); vi.unstubAllGlobals(); });

const base = "/api/projects/p";
const execution: Execution = {
  id: "e1", run_id: "r1", plan_version: 1, task_key: "cooldown", attempt: 1,
  state: "completed", role: "developer", title: "Taunt cooldown", provider: "recorded-provider",
  model: "recorded-model", error: null, error_text: null, usage: null, created_at: "",
  base_revision: "base", output: { status: "completed", summary: "" }, patch: null,
};

function entry(overrides: Partial<Execution> = {}, validation?: RunDetail["entries"][number]["validation"]) {
  return { task_key: overrides.task_key ?? execution.task_key, execution: { ...execution, ...overrides },
    session: null, validation };
}

function mount(entries: RunDetail["entries"], responses: Record<string, unknown> = {}) {
  const run: RunDetail = { id: "r1", plan_version: 1, state: "completed", tasks: entries.map(item => item.task_key),
    base_revision: "base", detail: null, created_at: "", mode: "isolated", concurrency: 1, entries };
  const fetch = vi.fn(async (url: string, _init?: RequestInit) => {
    if (url === `${base}/runs/r1`) return Response.json(run);
    if (Object.hasOwn(responses, url)) return Response.json(responses[url]);
    throw new Error(`Unexpected request to ${url}`);
  });
  vi.stubGlobal("fetch", fetch);
  render(<QueryClientProvider client={new QueryClient()}>
    <RunPanel projectId="p" runId="r1" onChange={() => {}} />
  </QueryClientProvider>);
  return fetch;
}

async function card() {
  return within(await screen.findByRole("region", { name: "Result for Taunt cooldown" }));
}

test.each(["binding", "approved", "preference", "default"])("uses the %s assignment event", async source => {
  const model = source === "default" ? null : "chosen-model";
  const events = [{ sequence: 1, kind: "queued", summary: null, at: "" },
    { sequence: 2, kind: "assignment", summary: null, at: "", data: { provider: "chosen-provider", model, source } }];
  const taskUrl = `${base}/tasks/e1`;
  // The run endpoint omits events, so the card reads the existing task endpoint.
  const fetch = mount([entry()], { [taskUrl]: { ...execution, events } });
  const result = await card();
  expect(await result.findByText(`chosen-provider · ${model ?? "default model"} · ${source}`)).toBeTruthy();
  expect(fetch.mock.calls.map(([url]) => url)).toContain(taskUrl);
});

test("uses the execution provider and model for an older run with no assignment", async () => {
  mount([entry({ events: [] })]);
  expect((await card()).getByText("recorded-provider · recorded-model · source not recorded")).toBeTruthy();
});

test("shows the patch count and short SHA and opens that patch with the shared diff handler", async () => {
  const patch = { id: "patch-2", sha256: "0123456789abcdef", files: 2, status: "proposed" };
  const diffUrl = `${base}/changes/${patch.id}`;
  const fetch = mount([entry({ patch, events: [] })], { [diffUrl]: { diff: "-old\n+new" } });
  const result = await card();
  expect(result.getByText(/2 files/)).toBeTruthy();
  expect(result.getByText("0123456789ab")).toBeTruthy();
  expect(fetch.mock.calls.map(([url]) => url)).not.toContain(diffUrl);
  fireEvent.click(result.getByRole("button", { name: "Open diff" }));
  expect((await screen.findByLabelText("Patch diff")).textContent).toContain("+new");
  expect(fetch.mock.calls.map(([url]) => url)).toContain(diffUrl);
  fireEvent.click(result.getByRole("button", { name: "Hide diff" }));
  expect(screen.queryByLabelText("Patch diff")).toBeNull();
});

test("shows No changes and no diff button without a patch", async () => {
  mount([entry({ events: [] })]);
  const result = await card();
  expect(result.getByText("No changes")).toBeTruthy();
  expect(result.queryByRole("button", { name: "Open diff" })).toBeNull();
});

function validation(passed: boolean, escalation: Validation["escalation"] = null): Validation {
  return { attempts: [{ attempt: 1, passed, revision: "abc", seconds: 1, patch_lines: 1, gate: 0,
    checks: [], failures: [], integrity: [] }], corrections: [], escalation };
}

test.each([
  ["passed", validation(true)],
  ["failed", validation(false)],
  ["escalated (round limit)", validation(false, { trigger: "round_limit", reason: "Limit reached", options: [], resolution: null })],
] as const)("links the %s verdict to the existing validation panel", async (verdict, value) => {
  mount([entry({ events: [] }, value)]);
  const link = (await card()).getByRole("link", { name: verdict });
  const target = document.getElementById(link.getAttribute("href")!.slice(1));
  expect(target?.contains(screen.getByLabelText("Validation"))).toBe(true);
});

test("shows independent review verdict and counts alongside validation", async () => {
  mount([entry({ events: [], output: { status: "blocked", summary: "",
    validation: { review: { status: "findings", blocking: 2, findings: 5 } } } }, validation(false))]);
  const result = await card();
  const link = result.getByRole("link", { name: "findings (2 blocking, 3 other)" });
  expect(link.getAttribute("href")).toBe(result.getByRole("link", { name: "failed" }).getAttribute("href"));
  expect(result.getByText("blocked")).toBeTruthy();
});

test("shows failure status and error text when output is absent", async () => {
  mount([entry({ state: "failed", output: null, error_text: "The task session failed.", events: [] })]);
  const result = await card();
  expect(result.getByText("failed")).toBeTruthy();
  expect(result.getByText("The task session failed.")).toBeTruthy();
});

test("puts one card first in each finished entry and skips active and waiting entries", async () => {
  const done = ["completed", "failed", "cancelled", "escalated", "blocked"];
  const states = [...done, "queued", "running"];
  mount([...states.map(state => entry({ id: state, title: state, task_key: state, state, events: [] })),
    { task_key: "waiting", execution: null, session: null }]);
  const cards = await screen.findAllByRole("region", { name: /^Result for / });
  expect(cards.map(result => result.getAttribute("aria-label"))).toEqual(done.map(state => `Result for ${state}`));
  for (const result of cards) expect(result.closest("li")?.firstElementChild).toBe(result);
});
