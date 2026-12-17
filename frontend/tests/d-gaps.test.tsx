import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act, cleanup, fireEvent, render, screen, within } from "@testing-library/react";
import { afterEach, expect, test, vi } from "vitest";
import { BranchActions, type Execution, type RunDetail } from "../src/Execution";
import { CandidateComparison } from "../src/validation/CandidateComparison";
import { Reexecute } from "../src/validation/Reexecute";
import { Regressions, type Regression } from "../src/validation/Regressions";
import type { Review } from "../src/workbench/approval";

afterEach(() => { cleanup(); vi.useRealTimers(); vi.restoreAllMocks(); vi.unstubAllGlobals(); });

const base = "/api/projects/p";
const stamp = "2026-12-17T12:00:00Z";
const revision = "a".repeat(40);

function mount(view: React.ReactNode) {
  return render(<QueryClientProvider client={new QueryClient()}>{view}</QueryClientProvider>);
}

function mock(handler: (path: string, method: string, body: unknown) => Response | Promise<Response>) {
  const fetch = vi.fn(async (path: string, init?: RequestInit) => {
    expect(new Headers(init?.headers).get("X-Void-Foundry")).toBe("local");
    return handler(path, init?.method ?? "GET", init?.body ? JSON.parse(String(init.body)) : undefined);
  });
  vi.stubGlobal("fetch", fetch);
  return fetch;
}

function button(name: string) {
  return screen.getByRole<HTMLButtonElement>("button", { name });
}

const regression: Regression = {
  baseline_id: "baseline", findings: [{ check: "unit", kind: "lost_tests", baseline: 6, actual: 4 }],
  accepted_by: null, accepted_at: null, accepted_note: null,
};
const acceptUrl = `${base}/validation-runs/v/accept-regressions`;

test("requires a trimmed regression note of at most 500 characters and sends it", async () => {
  const note = "a".repeat(500);
  const fetch = mock((path, method, body) => {
    expect({ path, method, body }).toEqual({ path: acceptUrl, method: "POST", body: { note } });
    return Response.json({ ...regression, accepted_by: "local-operator", accepted_at: stamp, accepted_note: note });
  });
  vi.spyOn(window, "confirm").mockReturnValue(true);
  mount(<Regressions regression={regression} endpoint={acceptUrl} />);
  const input = screen.getByLabelText("Acceptance note");
  const accept = button("Accept regression");
  expect(accept.disabled).toBe(true);
  fireEvent.change(input, { target: { value: " \n\t " } });
  expect(accept.disabled).toBe(true);
  fireEvent.change(input, { target: { value: "x".repeat(501) } });
  expect(screen.getByRole("status").textContent).toBe("501 / 500 characters");
  expect(accept.disabled).toBe(true);
  expect(fetch).not.toHaveBeenCalled();
  fireEvent.change(input, { target: { value: `  ${note}  ` } });
  expect(screen.getByRole("status").textContent).toBe("500 / 500 characters");
  expect(accept.disabled).toBe(false);
  fireEvent.click(accept);
  expect(await screen.findByText(note)).toBeTruthy();
});

test("shows the regression 422 validation detail", async () => {
  mock(() => Response.json({
    detail: [{ loc: ["body", "note"], msg: "The note contains a credential value.", input: "fixture" }],
  }, { status: 422 }));
  vi.spyOn(window, "confirm").mockReturnValue(true);
  mount(<Regressions regression={regression} endpoint={acceptUrl} />);
  fireEvent.change(screen.getByLabelText("Acceptance note"), { target: { value: "fixture" } });
  fireEvent.click(button("Accept regression"));
  expect((await screen.findByRole("alert")).textContent).toBe("The note contains a credential value.");
});

const run: RunDetail = {
  id: "source", plan_version: 1, state: "failed", tasks: ["unit", "dependent"], base_revision: revision,
  detail: null, created_at: stamp, source_run_id: null, concurrency: 1, mode: "isolated",
  entries: [{ task_key: "unit", execution: { state: "failed" } as Execution, session: null }],
};
const retryUrl = `${base}/runs/source/reexecute`;
const firstHash = "a".repeat(64);
const nextHash = "b".repeat(64);
const runPreview = {
  run_id: run.id, plan_version: run.plan_version, base_revision: revision, selection_hash: firstHash,
  tasks: [{ key: "unit", reason: "failed", because: [] },
    { key: "integration", reason: "path_overlap", because: ["unit"] },
    { key: "dependent", reason: "dependent", because: ["integration"] }],
  retained: ["docs"],
};

test("previews re-run reasons and retained tasks and requires confirmation of a refreshed hash", async () => {
  let previews = 0;
  const posts: unknown[] = [];
  const queued = vi.fn();
  const fetch = mock((path, method, body) => {
    if (method === "GET") {
      expect(path).toBe(`${retryUrl}-preview`);
      return Response.json(++previews === 1 ? runPreview : {
        ...runPreview, selection_hash: nextHash, tasks: [runPreview.tasks[0]],
        retained: ["docs", "integration"],
      });
    }
    expect(path).toBe(retryUrl);
    posts.push(body);
    return posts.length === 1
      ? Response.json({ detail: { code: "selection_stale", detail: "Selection changed." } }, { status: 409 })
      : Response.json({ ...run, id: "next", tasks: ["unit"] }, { status: 201 });
  });
  mount(<Reexecute base={base} run={run} onQueued={queued} onOpen={vi.fn()} />);
  expect(fetch).not.toHaveBeenCalled();
  fireEvent.click(button("Re-run failed/affected tasks"));
  const preview = within(await screen.findByRole("region", { name: "Re-run preview" }));
  expect(preview.getAllByRole("listitem").map(li => li.textContent)).toEqual([
    "unit · Failed, cancelled or held", "integration · Path overlap · Because unit", "dependent · Dependent · Because integration",
  ]);
  expect(preview.getByText("Retained tasks: docs.")).toBeTruthy();
  expect(posts).toEqual([]);
  fireEvent.click(button("Confirm re-run"));
  await screen.findByText("Retained tasks: docs, integration.");
  expect(screen.getByText(/The re-run selection changed/).getAttribute("role")).toBe("status");
  expect(screen.queryByText(/Because integration/)).toBeNull();
  expect(previews).toBe(2);
  expect(posts).toEqual([{ selection_hash: firstHash }]);
  fireEvent.click(button("Confirm re-run"));
  await screen.findByText("Queued tasks: unit.");
  expect(posts).toEqual([{ selection_hash: firstHash }, { selection_hash: nextHash }]);
  expect(queued).toHaveBeenCalledTimes(1);
});

test("shows re-run preview and submission conflict details", async () => {
  let reads = 0;
  mock((_, method) => {
    if (method === "POST") {
      return Response.json({ code: "run_active", detail: "Another run is active." }, { status: 409 });
    }
    return ++reads === 1
      ? Response.json({ detail: { code: "stale_run", detail: "The plan version changed." } }, { status: 409 })
      : Response.json(runPreview);
  });
  mount(<Reexecute base={base} run={run} onQueued={vi.fn()} onOpen={vi.fn()} />);
  fireEvent.click(button("Re-run failed/affected tasks"));
  expect((await screen.findByRole("alert")).textContent).toBe("The plan version changed.");
  fireEvent.click(button("Re-run failed/affected tasks"));
  fireEvent.click(await screen.findByRole("button", { name: "Confirm re-run" }));
  expect((await screen.findByRole("alert")).textContent).toBe("Another run is active.");
});

const first = { id: "first", provider: "codex", task_key: "unit", base_revision: revision } as Execution;
const second = { ...first, id: "second", provider: "claude", attempt: 2, state: "completed" };
const candidateUrl = `${base}/tasks/first/candidate-comparison?other_execution_id=second`;
const decisionUrl = `${base}/tasks/first/candidate-decision`;
const evidence = { patch_sha256: "c".repeat(64), validation: "passed", review: "passed" };
const candidateA = { ...evidence, execution_id: "first", provider: "codex", session_id: "s1", branch: "vf/s1", revision };
const candidateB = {
  ...evidence, execution_id: "second", provider: "claude", session_id: "s2", branch: "vf/s2", revision: "b".repeat(40),
};
const changedA = { ...candidateA, revision: "d".repeat(40) };
const changedB = { ...candidateB, revision: "e".repeat(40) };

function compareCandidates() {
  mount(<CandidateComparison projectId="p" execution={first} executions={[first, second]} />);
  fireEvent.change(screen.getByLabelText("Other attempt"), { target: { value: "second" } });
  fireEvent.click(button("Compare candidates"));
}

test("confirms branch deletion and re-compares changed candidates before sending both revisions again", async () => {
  let comparisons = 0;
  const posts: unknown[] = [];
  mock((path, method, body) => {
    if (method === "GET") {
      expect(path).toBe(candidateUrl);
      const candidates = ++comparisons === 1 ? [candidateA, candidateB] : [changedA, changedB];
      return Response.json({ candidates, decision: null });
    }
    expect(path).toBe(decisionUrl);
    posts.push(body);
    if (posts.length === 1) return Response.json({
      detail: { code: "stale_revision", detail: "Both tips moved.", changed: ["winner", "loser"] },
    }, { status: 409 });
    return Response.json({
      winner: changedB, loser: { execution_id: changedA.execution_id, session_id: changedA.session_id,
        branch: changedA.branch, revision: changedA.revision, outcome: "discarded" },
      decided_by: "local-operator", decided_at: stamp,
    });
  });
  const confirm = vi.spyOn(window, "confirm").mockReturnValueOnce(false).mockReturnValue(true);
  compareCandidates();
  const keep = await screen.findByRole("button", { name: "Keep this one (vf/s2)" });
  expect(button("Keep this one (vf/s1)")).toBeTruthy();
  fireEvent.click(keep);
  expect(confirm).toHaveBeenCalledWith("Keep vf/s2? This will delete branch vf/s1.");
  expect(posts).toEqual([]);
  fireEvent.click(keep);
  await screen.findByText(changedB.revision);
  expect(screen.getByText(/winner \(vf\/s2\), loser \(vf\/s1\)/).getAttribute("role")).toBe("status");
  expect(screen.getByRole("status").textContent).toContain("Both tips moved.");
  expect(comparisons).toBe(2);
  const firstPost = {
    other_execution_id: "second", winner_execution_id: "second",
    expected_winner_revision: candidateB.revision, expected_loser_revision: candidateA.revision,
  };
  expect(posts).toEqual([firstPost]);
  fireEvent.click(button("Keep this one (vf/s2)"));
  const decision = (await screen.findByText(stamp)).closest<HTMLElement>('[role="status"]')!;
  expect(decision.textContent).toContain("Winner: vf/s2");
  expect(decision.textContent).toContain("Discarded: vf/s1");
  expect(screen.queryByRole("button", { name: /Keep this one/ })).toBeNull();
  expect(confirm).toHaveBeenCalledTimes(3);
  expect(posts).toEqual([firstPost, { ...firstPost,
    expected_winner_revision: changedB.revision, expected_loser_revision: changedA.revision,
  }]);
});

test("shows a saved candidate decision and hides both keep actions", async () => {
  mock(() => Response.json({
    candidates: [candidateA, candidateB], decision: { winner_execution_id: "first", decided_at: stamp },
  }));
  compareCandidates();
  const decision = (await screen.findByText(stamp)).closest<HTMLElement>('[role="status"]')!;
  expect(decision.textContent).toContain("Winner: vf/s1");
  expect(decision.textContent).toContain("Discarded: vf/s2");
  expect(screen.queryByRole("button", { name: /Keep this one/ })).toBeNull();
});

test("shows a candidate decision conflict detail", async () => {
  mock((_, method) => method === "GET"
    ? Response.json({ decision: null, candidates: [candidateA, candidateB] })
    : Response.json({ code: "candidate_not_validated", detail: "Accept the regression first." }, { status: 409 }));
  vi.spyOn(window, "confirm").mockReturnValue(true);
  compareCandidates();
  fireEvent.click(await screen.findByRole("button", { name: "Keep this one (vf/s1)" }));
  expect((await screen.findByRole("alert")).textContent).toBe("Accept the regression first.");
});

const incompleteMessage = "The candidate decision is incomplete.";
function incompleteDecision(winner?: typeof candidateA, loser?: typeof candidateA) {
  const pending = winner && loser ? {
    winner_execution_id: winner.execution_id, loser_execution_id: loser.execution_id,
    expected_winner_revision: winner.revision, expected_loser_revision: loser.revision,
  } : undefined;
  return Response.json({
    detail: { code: "decision_incomplete", detail: incompleteMessage, pending },
  }, { status: 409 });
}

test.each([
  { winner: candidateA, loser: candidateB },
  { winner: candidateB, loser: candidateA },
])("finishes the pending decision for $winner.execution_id on click and reloads the comparison", async ({ winner, loser }) => {
  const requests: unknown[] = [];
  const fetch = mock((path, method, body) => {
    requests.push({ path, method, body });
    if (method === "POST") return Response.json({
      winner, loser: { ...loser, outcome: "discarded" }, decided_by: "local-operator", decided_at: stamp,
    });
    return requests.length === 1 ? incompleteDecision(winner, loser) : Response.json({
      candidates: [candidateA, candidateB],
      decision: { winner_execution_id: winner.execution_id, decided_at: stamp },
    });
  });
  compareCandidates();
  const finish = await screen.findByRole("button", {
    name: `Finish the decision (keep ${winner.execution_id} at ${winner.revision.slice(0, 10)})`,
  });
  expect(screen.getByRole("alert").textContent).toBe(incompleteMessage);
  expect(fetch).toHaveBeenCalledTimes(1);
  fireEvent.click(finish);
  const decision = (await screen.findByText(stamp)).closest<HTMLElement>('[role="status"]')!;
  expect(decision.textContent).toContain(`Winner: ${winner.branch}`);
  expect(decision.textContent).toContain(`Discarded: ${loser.branch}`);
  expect(screen.queryByRole("button", { name: /Finish the decision/ })).toBeNull();
  expect(requests).toEqual([
    { path: candidateUrl, method: "GET", body: undefined },
    { path: decisionUrl, method: "POST", body: {
      other_execution_id: "second", winner_execution_id: winner.execution_id,
      expected_winner_revision: winner.revision, expected_loser_revision: loser.revision,
    } },
    { path: candidateUrl, method: "GET", body: undefined },
  ]);
});

test.each([
  { code: "stale_revision", detail: "The kept revision changed.", status: 409 },
  { code: "decision_record_failed", detail: "Could not record the decision.", status: 500 },
])("shows a pending decision submission failure for $code without retrying", async ({ code, detail, status }) => {
  const fetch = mock((path, method) => {
    if (method === "GET") {
      expect(path).toBe(candidateUrl);
      return incompleteDecision(candidateB, candidateA);
    }
    expect(path).toBe(decisionUrl);
    return Response.json({ detail: { code, detail } }, { status });
  });
  compareCandidates();
  const finish = await screen.findByRole<HTMLButtonElement>("button", { name: /Finish the decision/ });
  expect(fetch).toHaveBeenCalledTimes(1);
  fireEvent.click(finish);
  expect((await screen.findByText(detail)).getAttribute("role")).toBe("alert");
  expect(fetch).toHaveBeenCalledTimes(2);
  expect(finish.disabled).toBe(false);
});

test("explains an incomplete decision without offering to finish when pending details are absent", async () => {
  const fetch = mock((path, method) => {
    expect({ path, method }).toEqual({ path: candidateUrl, method: "GET" });
    return incompleteDecision();
  });
  compareCandidates();
  const alert = await screen.findByRole("alert");
  expect(alert.textContent).toBe(`${incompleteMessage} The decision can be finished from the comparison page once the server reports which branch was kept.`);
  expect(screen.queryByRole("button", { name: /Finish the decision/ })).toBeNull();
  expect(fetch).toHaveBeenCalledTimes(1);
});

const sessionUrl = `${base}/sessions/s1`;
const review: Review = {
  outcome: "proposed", reviews: null, approval: {
    required: true, state: "missing", stale: false, patch_sha256: "c".repeat(64), revision, target: "main", approved: false,
  },
};
const queuedReview = {
  review_id: "manual-1", session_id: "s1", revision, validation_attempt: 1, trigger: "manual", state: "running",
};
const reviewUrl = `${sessionUrl}/reviews/${queuedReview.review_id}`;

function mountBranch() {
  return render(<BranchActions base={base} sessionId="s1" branch="vf/s1" findings={[]} onDone={vi.fn()} />);
}

test.each(["passed", "findings", "failed"])("polls the manual review until %s and refreshes approval once", async (state) => {
  let polls = 0;
  let approvalReads = 0;
  mock((path, method, body) => {
    if (path === `${sessionUrl}/review` && method === "GET") return Response.json(++approvalReads === 1 ? review : {
      ...review, reviews: [{ review_id: queuedReview.review_id, trigger: "manual", status: state }],
    });
    if (method === "POST") {
      expect(path).toBe(`${sessionUrl}/review`);
      expect(body).toEqual({ revision });
      return Response.json(queuedReview, { status: 202 });
    }
    expect(path).toBe(reviewUrl);
    const done = ++polls === 2;
    return Response.json({
      ...queuedReview, state: done ? state : "running",
      reason: done && state === "failed" ? "Reviewer session ended early." : null,
      findings: done && state === "findings" ? [
        { severity: "blocking", path: "a.ts", line: 3, rule: "R1", evidence: "Handle empty input." },
      ] : [],
      provider: "claude", started_at: stamp, finished_at: done ? stamp : null,
    });
  });
  mountBranch();
  const request = await screen.findByRole<HTMLButtonElement>("button", { name: "Request review" });
  expect(screen.getByText(revision)).toBeTruthy();
  vi.useFakeTimers();
  await act(async () => { fireEvent.click(request); });
  expect(request.disabled).toBe(true);
  expect(screen.getByRole("status").textContent).toBe("Manual review running…");
  expect(polls).toBe(1);
  expect(approvalReads).toBe(1);
  await act(async () => { await vi.advanceTimersByTimeAsync(1000); });
  const result = within(screen.getByRole("status"));
  expect(result.getByText(new RegExp(`Manual review ${state}`))).toBeTruthy();
  if (state === "failed") expect(result.getByText("Reviewer session ended early.")).toBeTruthy();
  if (state === "findings") expect(result.getByText(/Handle empty input/)).toBeTruthy();
  expect(screen.queryByRole("alert")).toBeNull();
  expect(screen.getByText(`Manual review: ${state}`)).toBeTruthy();
  expect(request.disabled).toBe(false);
  await act(async () => { await vi.advanceTimersByTimeAsync(2000); });
  expect(polls).toBe(2);
  expect(approvalReads).toBe(2);
});

test("stops polling the manual review id on unmount", async () => {
  const fetch = mock((path, method) => {
    if (method === "POST") return Response.json(queuedReview, { status: 202 });
    if (path === reviewUrl) return Response.json({
      ...queuedReview, reason: null, findings: [], provider: null, started_at: stamp, finished_at: null,
    });
    return Response.json(review);
  });
  const { unmount } = mountBranch();
  const request = await screen.findByRole("button", { name: "Request review" });
  vi.useFakeTimers();
  await act(async () => { fireEvent.click(request); });
  const polls = () => fetch.mock.calls.filter(([path]) => path === reviewUrl);
  expect(polls()).toHaveLength(1);
  unmount();
  expect(polls()[0][1]?.signal?.aborted).toBe(true);
  await vi.advanceTimersByTimeAsync(3000);
  expect(polls()).toHaveLength(1);
});

test("does not refresh approval when an in-flight manual review poll finishes after unmount", async () => {
  let finishPoll!: (response: Response) => void;
  const pendingPoll = new Promise<Response>(resolve => { finishPoll = resolve; });
  const fetch = mock((path, method) => {
    if (method === "POST") return Response.json(queuedReview, { status: 202 });
    if (path === reviewUrl) return pendingPoll;
    return Response.json(review);
  });
  const { unmount } = mountBranch();
  const request = await screen.findByRole("button", { name: "Request review" });
  await act(async () => { fireEvent.click(request); });
  expect(fetch.mock.calls.map(([path]) => path)).toEqual([`${sessionUrl}/review`, `${sessionUrl}/review`, reviewUrl]);
  unmount();
  await act(async () => {
    finishPoll(Response.json({
      ...queuedReview, state: "passed", reason: null, findings: [], provider: "claude",
      started_at: stamp, finished_at: stamp,
    }));
  });
  expect(fetch).toHaveBeenCalledTimes(3);
});

test.each([
  ["already_reviewed", "This revision has already been reviewed."],
  ["review_active", "A review is already running."],
  ["no_other_provider", "No other provider is available."],
  ["branch_changed", "The branch tip changed."],
  ["validation_missing", "This revision needs passing validation."],
  ["state", "This branch is no longer kept."],
])("shows manual review conflict detail for %s", async (code, detail) => {
  const fetch = mock((_, method) => method === "GET"
    ? Response.json(review)
    : Response.json({ detail: { code, detail } }, { status: 409 }));
  mountBranch();
  fireEvent.click(await screen.findByRole("button", { name: "Request review" }));
  expect((await screen.findByRole("alert")).textContent).toBe(detail);
  expect(fetch.mock.calls.some(([path]) => path === reviewUrl)).toBe(false);
});
