import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { afterEach, expect, test, vi } from "vitest";
import { RunPanel, type Execution } from "../src/Execution";
import { Baselines } from "../src/validation/Baselines";
import { CandidateComparison } from "../src/validation/CandidateComparison";
import { Regressions, type Regression } from "../src/validation/Regressions";
import { Requirements } from "../src/validation/Requirements";

afterEach(() => { cleanup(); vi.restoreAllMocks(); vi.unstubAllGlobals(); });
const base = "/api/projects/p";
const stamp = "2026-12-16T12:00:00Z";

function mount(view: React.ReactNode) {
  return render(<QueryClientProvider client={new QueryClient()}>{view}</QueryClientProvider>);
}

function mock(handler: (path: string, method: string, body: unknown) => Response) {
  const fetch = vi.fn(async (path: string, init?: RequestInit) => {
    expect(new Headers(init?.headers).get("X-Void-Foundry")).toBe("local");
    return handler(path, init?.method ?? "GET", init?.body ? JSON.parse(String(init.body)) : undefined);
  });
  vi.stubGlobal("fetch", fetch);
  return fetch;
}

test("approves only the operator's command and rejects another proposal", async () => {
  const proposals = [
    { id: "p1", label: "<Unit tests>", kind: "test", state: "proposed", check_name: null as string | null },
    { id: "p2", label: "Build", kind: "build", state: "proposed", check_name: null as string | null },
  ];
  const fetch = mock((path, method, body) => {
    if (method === "GET") return Response.json({ proposals });
    const index = path.includes("/p1/") ? 0 : 1;
    expect(body).toEqual(index === 0 ? { decision: "approve", check: {
      name: "unit", kind: "test", program: "C:/tools/test.exe", args: ["--flag", "has spaces"],
      parser: "exit_code", timeout: 300,
    } } : { decision: "reject" });
    const proposal = proposals[index];
    proposal.state = index === 0 ? "approved" : "rejected";
    proposal.check_name = index === 0 ? "unit" : null;
    return Response.json(proposal);
  });
  const confirm = vi.spyOn(window, "confirm").mockReturnValueOnce(false).mockReturnValue(true);
  mount(<Requirements projectId="p" />);
  fireEvent.click(await screen.findByRole("button", { name: "Approve <Unit tests>" }));
  fireEvent.change(screen.getByLabelText("Check name"), { target: { value: "unit" } });
  fireEvent.change(screen.getByLabelText("Absolute path to executable"), { target: { value: "C:/tools/test.exe" } });
  fireEvent.change(screen.getByLabelText("Arguments (one per line)"), { target: { value: "--flag\nhas spaces" } });
  const approve = screen.getByRole("button", { name: "Record approval for <Unit tests>" });
  fireEvent.click(approve);
  expect(fetch.mock.calls.every(([, init]) => init?.method === "GET")).toBe(true);
  fireEvent.click(approve);
  expect(await screen.findByText("unit")).toBeTruthy();
  fireEvent.click(screen.getByRole("button", { name: "Reject Build" }));
  await screen.findByText("No pending proposals.");
  expect(confirm).toHaveBeenCalledTimes(3);
});

test("discovery records proposals only on confirmation and displays its response", async () => {
  const fetch = mock((path, method, body) => {
    if (method === "GET") return Response.json({ proposals: [] });
    expect(path).toBe(`${base}/validation-requirements/discover`);
    expect(body).toBeUndefined();
    return Response.json({ proposals: [{ id: "new", label: "Build", kind: "build", state: "proposed", check_name: null }] });
  });
  vi.spyOn(window, "confirm").mockReturnValue(true);
  mount(<Requirements projectId="p" />);
  const discover = await screen.findByRole("button", { name: "Discover requirements" });
  expect(fetch.mock.calls.filter(([, init]) => init?.method === "POST")).toHaveLength(0);
  fireEvent.click(discover);
  await screen.findByRole("button", { name: "Approve Build" });
});

test("queues a selective retry only after confirmation and opens the new attempts", async () => {
  const source = { id: "original", state: "failed", source_run_id: null, mode: "isolated", concurrency: 1,
    entries: [{ task_key: "unit", execution: { id: "e1", state: "failed", provider: "mock", attempt: 1 }, session: null }] };
  const next = { ...source, id: "next", source_run_id: source.id, state: "completed", tasks: ["unit", "dependent"],
    entries: [{ task_key: "dependent", execution: { id: "e2", state: "completed", provider: "mock", attempt: 2 }, session: null }] };
  const selectionHash = "a".repeat(64);
  const fetch = mock((path, method, body) => {
    if (method === "POST") {
      expect(path).toBe(`${base}/runs/original/reexecute`);
      expect(body).toEqual({ selection_hash: selectionHash });
      return Response.json(next, { status: 201 });
    }
    if (path.endsWith("/reexecute-preview")) return Response.json({
      run_id: source.id, plan_version: 1, base_revision: "base", selection_hash: selectionHash,
      tasks: [{ key: "unit", reason: "failed", because: [] },
        { key: "dependent", reason: "dependent", because: ["unit"] }], retained: [],
    });
    return Response.json(path.endsWith("/next") ? next : source);
  });
  mount(<RunPanel projectId="p" runId="original" onChange={() => {}} />);
  fireEvent.click(await screen.findByRole("button", { name: "Re-run failed/affected tasks" }));
  const confirm = await screen.findByRole("button", { name: "Confirm re-run" });
  expect(fetch.mock.calls.filter(([, init]) => init?.method === "POST")).toHaveLength(0);
  fireEvent.click(confirm);
  await screen.findByText("Queued tasks: unit, dependent.");
  fireEvent.click(screen.getByRole("button", { name: "View new attempts in run next" }));
  expect(await screen.findByText("Re-run of original")).toBeTruthy();
  expect(screen.getByText("dependent")).toBeTruthy();
});

test("measures a baseline and accepts only a task regression with confirmation", async () => {
  const regression: Regression = { baseline_id: "b", findings: [{ check: "unit", kind: "lost_tests", baseline: 6, actual: 4 }],
    accepted_by: null, accepted_at: null, accepted_note: null };
  let recorded = false;
  const note = "Reviewed the missing tests.";
  const baseline = { id: "b", revision: "revision-1", profile: "digest", checks: [], created_at: stamp };
  const fetch = mock((path, method, body) => {
    if (path.endsWith("/accept-regressions")) {
      expect(method).toBe("POST");
      expect(body).toEqual({ note });
      return Response.json({ ...regression, accepted_by: "local-operator", accepted_at: stamp, accepted_note: note });
    }
    expect(body).toBeUndefined();
    if (method === "POST") {
      recorded = true;
      return Response.json(baseline, { status: 201 });
    }
    return Response.json({ baselines: recorded ? [baseline] : [] });
  });
  vi.spyOn(window, "confirm").mockReturnValue(true);
  mount(<><Baselines projectId="p" /><Regressions regression={regression} />
    <Regressions regression={regression} endpoint={`${base}/validation-runs/v/accept-regressions`} /></>);
  expect(screen.getAllByText(/test count 6 → 4/)).toHaveLength(2);
  expect(screen.getAllByRole("button", { name: "Accept regression" })).toHaveLength(1);
  fireEvent.click(await screen.findByRole("button", { name: "Measure baseline" }));
  await screen.findByText("revision-1");
  fireEvent.change(screen.getByLabelText("Acceptance note"), { target: { value: note } });
  fireEvent.click(screen.getByRole("button", { name: "Accept regression" }));
  await screen.findByText(/Accepted by local-operator/);
  expect(screen.getByText(note)).toBeTruthy();
  expect(fetch.mock.calls.filter(([, init]) => init?.method === "POST")).toHaveLength(2);
});

test("compares evidence in requested order and shows a nested refusal as text", async () => {
  const first = { id: "first", provider: "mock", task_key: "unit", base_revision: "base" } as Execution;
  const second = { ...first, id: "second", provider: "other", attempt: 2, state: "completed" };
  const evidence = { session_id: "s", branch: "vf/s", revision: "r", patch_sha256: "sha", validation: "passed" };
  const fetch = mock((path, method) => {
    expect(method).toBe("GET");
    expect(path).toBe(`${base}/tasks/first/candidate-comparison?other_execution_id=second`);
    if (fetch.mock.calls.length > 1) return Response.json({
      detail: { code: "candidate_unavailable", detail: "<Branch moved>" },
    }, { status: 409 });
    return Response.json({ decision: null, candidates: [
      { ...evidence, provider: "mock", execution_id: "first", review: "passed" },
      { ...evidence, provider: "other", execution_id: "second", review: "findings" },
    ] });
  });
  mount(<CandidateComparison projectId="p" execution={first} executions={[first, second]} />);
  expect(fetch).not.toHaveBeenCalled();
  fireEvent.change(screen.getByLabelText("Other attempt"), { target: { value: "second" } });
  const compare = screen.getByRole("button", { name: "Compare candidates" });
  fireEvent.click(compare);
  const table = within(await screen.findByRole("table", { name: "Compared candidates" }));
  expect(table.getAllByRole("columnheader").map(cell => cell.textContent)).toEqual(["Candidate evidence", "mock", "other"]);
  expect(table.getByText("findings")).toBeTruthy();
  await waitFor(() => expect((compare as HTMLButtonElement).disabled).toBe(false));
  fireEvent.click(compare);
  expect((await screen.findByRole("alert")).textContent).toBe("<Branch moved>");
});
