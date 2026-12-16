import { act, cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, expect, it, vi } from "vitest";
import { ChangeApproval, approvalReason, conflictMessage, useChangeApproval } from "../src/workbench/approval";
import type { Review } from "../src/workbench/approval";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { BranchActions, RunPanel } from "../src/Execution";

const makeReview = (): Review => ({ outcome: "reviewed", reviews: [{ attempt: 1, status: "passed", reason: null, provider: "codex", model: "model", same_provider: true, revision: "abc", seconds: 1, telemetry: null, findings: [{ severity: "high", path: "a.ts", line: 3, rule: "R1", evidence: "evidence" }] }], approval: { required: true, state: "missing", stale: false, patch_sha256: "a".repeat(64), revision: "abc", target: "main", approved: false } });
afterEach(() => { cleanup(); vi.restoreAllMocks(); });
it("renders attempts, findings and all approval states", () => {
 const review = makeReview(); const props = { onApprove: vi.fn(), onRevoke: vi.fn(), busy: false };
 const view = render(<ChangeApproval review={review} {...props} />);
 expect(screen.getByText(/Attempt 1: passed/)).toBeTruthy(); expect(screen.getByText(/high.*a.ts:3.*R1.*evidence/)).toBeTruthy(); expect(screen.getByText("Same provider")).toBeTruthy();
 for (const [state, label] of [["missing", "Required and missing"], ["approved", "Approved"], ["stale", "Stale"], ["revoked", "Revoked"]]) { review.approval!.state = state; view.rerender(<ChangeApproval review={review} {...props} />); expect(screen.getByText(`Approval: ${label}`)).toBeTruthy(); expect(Boolean(approvalReason(review))).toBe(state !== "approved"); }
 review.approval!.required = false; view.rerender(<ChangeApproval review={review} {...props} />); expect(screen.getByText("Approval: Not required")).toBeTruthy();
});
it.each([
  ["approval_missing", "Approval is required before merging."],
  ["approval_stale", "Approval is stale. Review the updated change and approve it again. revision"],
  ["approval_revoked", "Approval was revoked. Approve the change again."],
  ["changed", "The change has changed. Refresh the review."],
  ["target", "The target branch is invalid or has changed."],
  ["state", "The session is not ready for this action."],
  ["findings", "Confirm the review findings first."],
  ["empty", "There are no changes to integrate."],
  ["dirty_target", "The target branch has uncommitted changes."],
  ["exists", "The integration branch already exists."],
  ["git", "Git refused the operation."],
])("explains conflict %s", (code, message) => {
  expect(conflictMessage({ detail: { code, detail: "revision" } })).toBe(message);
});
it("approves the displayed hash, refreshes, and revokes", async () => {
 const review = makeReview(); const fetcher = vi.spyOn(globalThis, "fetch").mockImplementation(async (_url, init) => ({ ok: true, json: async () => init?.method === "GET" ? review : {} }) as Response);
 function Panel() { const a = useChangeApproval("/session"); return a.review && <ChangeApproval review={a.review} onApprove={a.approve} onRevoke={a.revoke} busy={a.busy} />; }
 render(<Panel />); fireEvent.click(await screen.findByText("Approve change")); await waitFor(() => expect(fetcher).toHaveBeenCalledWith("/session/approval", expect.objectContaining({ body: JSON.stringify({ patch_sha256: "a".repeat(64), target: "main" }) })));
 await waitFor(() => expect(screen.getByText("Revoke").hasAttribute("disabled")).toBe(false)); fireEvent.click(screen.getByText("Revoke")); await waitFor(() => expect(fetcher).toHaveBeenCalledWith("/session/approval/revoke", expect.anything()));
});

it("refreshes a stale conflict and re-approves the new displayed hash", async () => {
 const old = makeReview(); const newer = makeReview(); newer.approval!.patch_sha256 = "b".repeat(64); newer.approval!.state = "stale";
 let gets = 0; let posts = 0;
 const fetcher = vi.spyOn(globalThis, "fetch").mockImplementation(async (_url, init) => {
   if (init?.method === "GET") return { ok: true, json: async () => ++gets === 1 ? old : newer } as Response;
   if (++posts === 1) return { ok: false, json: async () => ({ detail: { code: "approval_stale", detail: ["target_revision"] } }) } as Response;
   return { ok: true, json: async () => ({}) } as Response;
 });
 function Panel() { const a = useChangeApproval("/session"); return a.review && <ChangeApproval review={a.review} onApprove={a.approve} onRevoke={a.revoke} busy={a.busy} detail={a.error} />; }
 render(<Panel />); fireEvent.click(await screen.findByText("Approve change")); expect(await screen.findByText(/target_revision/)).toBeTruthy(); await screen.findByText("b".repeat(64));
 fireEvent.click(screen.getByText("Approve change")); await waitFor(() => expect(fetcher).toHaveBeenCalledWith("/session/approval", expect.objectContaining({ body: JSON.stringify({ patch_sha256: "b".repeat(64), target: "main" }) })));
});

it("blocks branch merge with a visible approval reason", async () => {
 vi.spyOn(globalThis, "fetch").mockResolvedValue({ ok: true, json: async () => makeReview() } as Response);
 render(<BranchActions base="/project" sessionId="s" branch="vf/s" findings={[]} onDone={() => {}} />);
 expect(await screen.findByText("Approval is required before merging.")).toBeTruthy();
 expect((screen.getByText("Merge into current branch") as HTMLButtonElement).disabled).toBe(true);
});

it("also accepts a flat conflict", () => {
  expect(conflictMessage({ code: "empty" })).toBe("There are no changes to integrate.");
});

function response(body: unknown, status = 200) {
  return { ok: status === 200, status, json: async () => body } as Response;
}
function branch() {
  return render(<BranchActions base="/project" sessionId="s" branch="vf/s" findings={[]}
    targets={{ current: "main", branches: ["main", "release"] }} onDone={() => {}} />);
}

it("approves the selected branch using the displayed hash and merges into it", async () => {
  const review = makeReview();
  const hash = review.approval!.patch_sha256;
  const fetcher = vi.spyOn(globalThis, "fetch").mockImplementation(async url => {
    if (String(url).endsWith("/review")) return response(review);
    if (String(url).endsWith("/approval")) return response({ state: "approved", patch_sha256: hash, target: "release" });
    return response({ merged: true, commit: "abcdef", conflicts: [] });
  });
  branch();
  await screen.findByText(hash);
  fireEvent.change(screen.getByRole("combobox"), { target: { value: "release" } });
  const merge = screen.getByRole("button", { name: "Merge into release" }) as HTMLButtonElement;
  expect(merge.disabled).toBe(true);
  fireEvent.click(screen.getByText("Approve for release"));
  await waitFor(() => expect(merge.disabled).toBe(false));
  expect(fetcher).toHaveBeenCalledWith("/project/sessions/s/approval", expect.objectContaining({
    method: "POST", body: JSON.stringify({ patch_sha256: hash, target: "release" }) }));
  fireEvent.click(merge);
  await screen.findByText("abcdef");
  expect(fetcher).toHaveBeenCalledWith("/project/sessions/s/merge", expect.objectContaining({
    method: "POST", body: JSON.stringify({ target: "release", confirm: false }) }));
});

it.each([true, false])("discards only after the operator confirms (%s)", async accepted => {
  const fetcher = vi.spyOn(globalThis, "fetch").mockResolvedValue(response(makeReview()));
  const confirm = vi.spyOn(window, "confirm").mockReturnValue(accepted);
  branch();
  fireEvent.click(await screen.findByText("Discard"));
  expect(confirm).toHaveBeenCalledWith(expect.stringContaining("vf/s"));
  expect(fetcher.mock.calls.filter(([url, init]) => url === "/project/sessions/s/discard" && init?.method === "POST")).toHaveLength(accepted ? 1 : 0);
  await screen.findByText("Approval: Required and missing");
});

it("shows the server's nested merge refusal in BranchActions", async () => {
  const fetcher = vi.spyOn(globalThis, "fetch").mockImplementation(async url =>
    String(url).endsWith("/review") ? response({ ...makeReview(), approval: null })
      : response({ detail: { code: "dirty_target", detail: null } }, 409));
  branch();
  await screen.findByText("Approval: Not required");
  fireEvent.click(screen.getByText("Merge into main"));
  expect((await screen.findByRole("alert")).textContent).toBe("The target branch has uncommitted changes.");
  expect(fetcher).toHaveBeenCalledWith("/project/sessions/s/merge", expect.objectContaining({ method: "POST" }));
});

it("gates integration on a branch review and shows an integration refusal after approval", async () => {
  const review = makeReview();
  const entries = ["one", "two"].map(id => ({ task_key: id, session: { id, outcome: "proposed", live: false, branch: "vf/" + id } }));
  const fetcher = vi.spyOn(globalThis, "fetch").mockImplementation(async url => {
    switch (String(url).split("/").at(-1)) {
      case "run": return response({ id: "run", mode: "local", state: "completed", entries });
      case "branches": return response({ current: "main", branches: ["main"] });
      case "review": return response(String(url).includes("/one/") ? structuredClone(review) : { approval: null });
      case "approval": review.approval!.state = "approved"; return response({});
      case "integrate": return response({ detail: { code: "approval_revoked", detail: null } }, 409);
      default: throw new Error("Unexpected request");
    }
  });
  render(<QueryClientProvider client={new QueryClient()}><RunPanel projectId="p" runId="run" onChange={() => {}} /></QueryClientProvider>);
  const integrate = await screen.findByText("Build integration branch") as HTMLButtonElement;
  await screen.findByText("vf/one: Approval is required before merging.");
  expect(integrate.disabled).toBe(true);
  fireEvent.click(screen.getByText("Approve change"));
  await waitFor(() => expect(integrate.disabled).toBe(false));
  fireEvent.click(integrate);
  expect((await screen.findByRole("alert")).textContent).toBe("Approval was revoked. Approve the change again.");
  expect(fetcher).toHaveBeenCalledWith("/api/projects/p/runs/run/integrate", expect.objectContaining({
    method: "POST", body: JSON.stringify({ confirm: false }) }));
});

it("keeps a review during refresh and ignores a late response from a previous URL", async () => {
  let finish!: (value: Response) => void;
  vi.spyOn(globalThis, "fetch").mockResolvedValueOnce(response({ ...makeReview(), outcome: "first" }))
    .mockImplementationOnce(() => new Promise(resolve => { finish = resolve; }))
    .mockResolvedValueOnce(response({ ...makeReview(), outcome: "second" }));
  function Panel({ url }: { url: string }) {
    const approval = useChangeApproval(url);
    return <button onClick={() => void approval.refresh()}>{approval.review?.outcome || "Loading"}</button>;
  }
  const view = render(<Panel url="/first" />);
  fireEvent.click(await screen.findByText("first"));
  expect(screen.getByText("first")).toBeTruthy();
  view.rerender(<Panel url="/second" />);
  await screen.findByText("second");
  await act(async () => finish(response({ ...makeReview(), outcome: "obsolete" })));
  expect(screen.getByText("second")).toBeTruthy();
});

const recordFailed = { detail: { code: "integration_record_failed", detail: "main moved to abc1234; no record saved" } };

it("a merge whose integration record was not saved is an operator-action alert and refreshes", async () => {
  vi.spyOn(globalThis, "fetch").mockImplementation(async url =>
    String(url).endsWith("/review") ? response({ ...makeReview(), approval: null }) : response(recordFailed, 409));
  const onDone = vi.fn();
  render(<BranchActions base="/project" sessionId="s" branch="vf/s" findings={[]} targets={{ current: "main", branches: ["main"] }} onDone={onDone} />);
  await screen.findByText("Approval: Not required");
  fireEvent.click(screen.getByText("Merge into main"));
  const alert = await screen.findByRole("alert");
  expect(alert.querySelector("strong")?.textContent).toBe("Operator action needed.");
  expect(alert.textContent).toContain("main moved to abc1234; no record saved");
  await waitFor(() => expect(onDone).toHaveBeenCalledTimes(1));
});

it("an integrate whose integration record was not saved is an operator-action alert and refetches the run", async () => {
  const review = makeReview(); review.approval!.state = "approved"; review.approval!.approved = true;
  const entries = ["one", "two"].map(id => ({ task_key: id, session: { id, outcome: "proposed", live: false, branch: "vf/" + id } }));
  const fetcher = vi.spyOn(globalThis, "fetch").mockImplementation(async url => {
    switch (String(url).split("/").at(-1)) {
      case "run": return response({ id: "run", mode: "local", state: "completed", entries });
      case "branches": return response({ current: "main", branches: ["main"] });
      case "review": return response(structuredClone(review));
      case "integrate": return response(recordFailed, 409);
      default: throw new Error("Unexpected request");
    }
  });
  const onChange = vi.fn();
  render(<QueryClientProvider client={new QueryClient()}><RunPanel projectId="p" runId="run" onChange={onChange} /></QueryClientProvider>);
  const integrate = await screen.findByText("Build integration branch") as HTMLButtonElement;
  await waitFor(() => expect(integrate.disabled).toBe(false));
  const runReads = () => fetcher.mock.calls.filter(([url]) => String(url).endsWith("/run")).length;
  const before = runReads();
  fireEvent.click(integrate);
  const alert = await screen.findByRole("alert");
  expect(alert.querySelector("strong")?.textContent).toBe("Operator action needed.");
  expect(alert.textContent).toContain("no record saved");
  await waitFor(() => expect(runReads()).toBeGreaterThan(before));
  expect(onChange).toHaveBeenCalled();
});

it("conflictMessage (used by the Workbench merge via ApprovalError) carries the integration_record_failed detail", () => {
  const text = conflictMessage(recordFailed);
  expect(text.startsWith("Operator action needed.")).toBe(true);
  expect(text).toContain("main moved to abc1234; no record saved");
});
