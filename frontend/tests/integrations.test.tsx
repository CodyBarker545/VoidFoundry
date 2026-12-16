import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, expect, test, vi } from "vitest";
import { IntegrationDetail, IntegrationLink, IntegrationsList, type Integration } from "../src/integrations/Integrations";

afterEach(() => { cleanup(); vi.unstubAllGlobals(); vi.restoreAllMocks(); });

const base = "/api/projects/p";
const run = { id: "v1", attempt: 1, passed: true, revision: "r".repeat(40), base_revision: "b".repeat(40), seconds: 3,
  checks: [{ name: "unit", kind: "test", exit_code: 0, total: 5, timed_out: false, missing: false, evidence: null }],
  failures: [], created_at: "t" };
const integ = (over: Partial<Integration> = {}): Integration => ({
  id: "i1", kind: "merge", state: "validated", reason: null, session_id: "s1", run_id: null, target: "main",
  target_before: "b".repeat(40), merge_commit: "c".repeat(40), patch_sha256: null, approval_id: null,
  members: [{ session_id: "s1", branch: "vf/s1", revision: "d".repeat(40), patch_sha256: "e".repeat(64), approval_id: null }],
  revert_commit: null, reverted_by: null, reverted_at: null, validated_at: "t", can_revert: true,
  validation: { required: true, revert_on_failure: false, runs: [run] }, created_at: "t", updated_at: "t", ...over });

function route(handler: (url: string, method: string) => { status?: number; body: unknown } | undefined) {
  const fetch = vi.fn(async (url: string, init?: RequestInit) => {
    expect(new Headers(init?.headers).get("X-Void-Foundry")).toBe("local");
    const r = handler(url, init?.method ?? "GET") ?? { status: 404, body: {} };
    return { ok: (r.status ?? 200) < 400, status: r.status ?? 200, json: async () => r.body };
  });
  vi.stubGlobal("fetch", fetch);
  return fetch;
}

test("lists integrations with kind, target, short commit, state and reverted info, and opens detail", async () => {
  route(url => {
    if (url === `${base}/integrations`) return { body: { integrations: [
      integ(), integ({ id: "i2", kind: "integrate", state: "reverted", revert_commit: "f".repeat(40), can_revert: false })] } };
    if (url === `${base}/integrations/i1`) return { body: integ() };
  });
  render(<IntegrationsList base={base} />);
  expect((await screen.findAllByText("c".repeat(10))).length).toBe(2);
  expect(screen.getByText("validated")).toBeTruthy();
  expect(screen.getByText("reverted")).toBeTruthy();
  expect(screen.getByText("f".repeat(10))).toBeTruthy();
  fireEvent.click(screen.getByRole("button", { name: "View i1" }));
  await screen.findByText("Members");
  expect(screen.getByText("vf/s1")).toBeTruthy();
  expect(screen.getByLabelText("Integration validation runs").textContent).toContain("Attempt 1 · passed");
});

test("session filter goes in the query string; compact renders nothing when empty", async () => {
  const fetch = route(() => ({ body: { integrations: [] } }));
  const { container } = render(<IntegrationsList base={base} sessionId="s 1" compact />);
  await waitFor(() => expect(fetch).toHaveBeenCalled());
  expect(fetch.mock.calls[0][0]).toBe(`${base}/integrations?session_id=s+1`);
  expect(container.textContent).toBe("");
});

test("reverting from the expanded detail updates the list's announced status", async () => {
  const reverted = integ({ state: "reverted", revert_commit: "9".repeat(40), can_revert: false });
  route((url, method) => method === "POST" ? { body: { reverted: true, commit: reverted.revert_commit, integration: reverted } }
    : url === `${base}/integrations` ? { body: { integrations: [integ()] } } : { body: integ() });
  vi.spyOn(window, "confirm").mockReturnValue(true);
  render(<IntegrationsList base={base} />);
  const status = await screen.findByRole("status", { name: "Integration i1 status" });
  expect(status.textContent).toBe("validated");
  fireEvent.click(screen.getByRole("button", { name: "View i1" }));
  fireEvent.click(await screen.findByRole("button", { name: "Revert this merge" }));
  await waitFor(() => expect(status.textContent).toBe("reverted"));
});

test("polls the detail while merged with validation required and stops when the state changes", async () => {
  let reads = 0;
  const fetch = route(() => {
    reads++;
    return { body: reads < 3 ? integ({ state: "merged", validation: { required: true, revert_on_failure: false, runs: [] }, can_revert: false })
      : integ() };
  });
  render(<IntegrationDetail base={base} id="i1" pollMs={10} />);
  await screen.findByText("merged, validating…");
  await screen.findByText("validated");
  const settled = fetch.mock.calls.length;
  await new Promise(done => setTimeout(done, 80));
  expect(fetch.mock.calls.length).toBe(settled);
  expect(settled).toBe(3);
});

test("does not poll when validation is not required", async () => {
  const fetch = route(() => ({ body: integ({ state: "merged", can_revert: false, validation: { required: false, revert_on_failure: false, runs: [] } }) }));
  render(<IntegrationDetail base={base} id="i1" pollMs={10} />);
  await screen.findByText("merged");
  await new Promise(done => setTimeout(done, 60));
  expect(fetch).toHaveBeenCalledTimes(1);
});

test("revert confirms with target and commit, posts without a body and shows the result", async () => {
  const fetch = route((url, method) => {
    if (method === "POST") return { body: { reverted: true, commit: "9".repeat(40),
      integration: integ({ state: "reverted", revert_commit: "9".repeat(40), can_revert: false, reverted_by: "operator" }) } };
    if (url === `${base}/integrations/i1`) return { body: integ() };
  });
  const confirm = vi.spyOn(window, "confirm").mockReturnValueOnce(false).mockReturnValueOnce(true);
  render(<IntegrationDetail base={base} id="i1" />);
  const button = await screen.findByRole("button", { name: "Revert this merge" });
  fireEvent.click(button);
  expect(confirm.mock.calls[0][0]).toContain("main");
  expect(confirm.mock.calls[0][0]).toContain("c".repeat(10));
  expect(fetch.mock.calls.filter(([, init]) => init?.method === "POST")).toHaveLength(0);  // never auto-reverts
  fireEvent.click(button);
  await screen.findByText(`Reverted as commit ${"9".repeat(10)}.`);
  const post = fetch.mock.calls.find(([, init]) => init?.method === "POST")!;
  expect(post[0]).toBe(`${base}/integrations/i1/revert`);
  expect(post[1]?.body).toBeUndefined();
  expect(screen.queryByRole("button", { name: "Revert this merge" })).toBeNull();
});

test("no revert button when can_revert is false", async () => {
  route(() => ({ body: integ({ can_revert: false }) }));
  render(<IntegrationDetail base={base} id="i1" />);
  await screen.findByText("Members");
  expect(screen.queryByRole("button", { name: /Revert/ })).toBeNull();
});

test.each([
  ["state", "cannot be reverted"], ["conflict", "conflicts with later changes"], ["moved", "moved since"],
  ["not_on_target", "not on the target"], ["dirty_target", "uncommitted changes"],
  ["target_checked_out", "checked out elsewhere"], ["git", "Git refused"],
])("revert 409 %s shows a mapped message", async (code, text) => {
  route((url, method) => method === "POST" ? { status: 409, body: { detail: { code, detail: "x" } } }
    : { body: integ() });
  vi.spyOn(window, "confirm").mockReturnValue(true);
  render(<IntegrationDetail base={base} id="i1" />);
  fireEvent.click(await screen.findByRole("button", { name: "Revert this merge" }));
  const alert = await screen.findByRole("alert");
  expect(alert.textContent).toContain(text);
  expect(alert.textContent).not.toContain("Operator action needed");
});

test("revert 409 not_restored is shown prominently as operator action", async () => {
  route((url, method) => method === "POST" ? { status: 409, body: { detail: { code: "not_restored", detail: "" } } }
    : { body: integ() });
  vi.spyOn(window, "confirm").mockReturnValue(true);
  render(<IntegrationDetail base={base} id="i1" />);
  fireEvent.click(await screen.findByRole("button", { name: "Revert this merge" }));
  const alert = await screen.findByRole("alert");
  expect(alert.querySelector("strong")?.textContent).toBe("Operator action needed.");
  expect(alert.textContent).toContain("not restored");
});

test("a merge result links to its integration and opens the detail", async () => {
  route(url => url === `${base}/integrations/int9` ? { body: integ({ id: "int9" }) } : undefined);
  render(<IntegrationLink base={base} id="int9" />);
  fireEvent.click(screen.getByRole("button", { name: "View integration int9" }));
  await screen.findByLabelText("Integration int9");
});

test("no link without an integration id", () => {
  const { container } = render(<IntegrationLink base={base} id={undefined} />);
  expect(container.textContent).toBe("");
});

const running = () => integ({ state: "merged", validation: { required: true, revert_on_failure: false, runs: [] }, can_revert: false });

test("double-click on Revert sends one request", async () => {
  const fetch = route((url, method) => method === "POST"
    ? { body: { reverted: true, commit: "9".repeat(40), integration: integ({ state: "reverted", can_revert: false }) } }
    : { body: integ() });
  vi.spyOn(window, "confirm").mockReturnValue(true);
  render(<IntegrationDetail base={base} id="i1" />);
  const button = await screen.findByRole("button", { name: "Revert this merge" });
  fireEvent.click(button); fireEvent.click(button);
  await screen.findByText(/Reverted as commit/);
  expect(fetch.mock.calls.filter(([, init]) => init?.method === "POST")).toHaveLength(1);
});

test("polling stops at the cap and shows a still-running message with Refresh", async () => {
  const fetch = route(() => ({ body: running() }));
  render(<IntegrationDetail base={base} id="i1" pollMs={5} maxPolls={3} />);
  await screen.findByText(/Validation is still running/);
  await new Promise(done => setTimeout(done, 60));
  expect(fetch).toHaveBeenCalledTimes(3);
  fireEvent.click(screen.getByRole("button", { name: "Refresh" }));
  await waitFor(() => expect(fetch.mock.calls.length).toBeGreaterThan(3));
});

test("polling stops on unmount", async () => {
  const fetch = route(() => ({ body: running() }));
  const { unmount } = render(<IntegrationDetail base={base} id="i1" pollMs={10} />);
  await screen.findByText("merged, validating…");
  unmount();
  const seen = fetch.mock.calls.length;
  await new Promise(done => setTimeout(done, 80));
  expect(fetch.mock.calls.length).toBe(seen);
});

test("a failed revert refetches the integration so a stale merged view is replaced", async () => {
  let reads = 0;
  const fetch = route((url, method) => {
    if (method === "POST") return { status: 409, body: { detail: { code: "not_restored", detail: "" } } };
    return { body: ++reads === 1 ? integ({ state: "merged" }) : integ({ state: "revert_failed", can_revert: false }) };
  });
  vi.spyOn(window, "confirm").mockReturnValue(true);
  render(<IntegrationDetail base={base} id="i1" />);
  fireEvent.click(await screen.findByRole("button", { name: "Revert this merge" }));
  await screen.findByText("revert failed");
  expect(screen.getByText("Operator action needed.")).toBeTruthy();
  expect(screen.queryByRole("button", { name: "Revert this merge" })).toBeNull();
  expect(fetch.mock.calls.filter(([, init]) => (init?.method ?? "GET") === "GET")).toHaveLength(2);
});

test("a poll response in flight when a revert finishes does not overwrite the reverted record", async () => {
  let reads = 0, release: (() => void) | undefined;
  vi.stubGlobal("fetch", vi.fn(async (_url: string, init?: RequestInit) => {
    if (init?.method === "POST") return { ok: true, status: 200, json: async () => ({ reverted: true, commit: "9".repeat(40),
      integration: integ({ state: "reverted", can_revert: false }) }) };
    if (++reads === 1) return { ok: true, status: 200, json: async () => ({ ...running(), can_revert: true }) };
    await new Promise<void>(resolve => { release = resolve; });  // second poll stays in flight
    return { ok: true, status: 200, json: async () => running() };
  }));
  vi.spyOn(window, "confirm").mockReturnValue(true);
  render(<IntegrationDetail base={base} id="i1" pollMs={5} />);
  fireEvent.click(await screen.findByRole("button", { name: "Revert this merge" }));
  await screen.findByText(/Reverted as commit/);
  await waitFor(() => expect(release).toBeDefined());
  release!();
  await new Promise(done => setTimeout(done, 40));
  expect(screen.getByText("reverted")).toBeTruthy();
});

test("a 409 with a plain string detail shows that string", async () => {
  route((url, method) => method === "POST" ? { status: 409, body: { detail: "an agent execution is running" } } : { body: integ() });
  vi.spyOn(window, "confirm").mockReturnValue(true);
  render(<IntegrationDetail base={base} id="i1" />);
  fireEvent.click(await screen.findByRole("button", { name: "Revert this merge" }));
  expect((await screen.findByRole("alert")).textContent).toContain("an agent execution is running");
});

test("revert_reason shows the last refusal with the mapped message and keeps the Revert button", async () => {
  route(() => ({ body: integ({ state: "validation_failed", reason: "tests failed", revert_reason: "conflict", can_revert: true }) }));
  render(<IntegrationDetail base={base} id="i1" />);
  await screen.findByText(/Last revert refused: The revert conflicts with later changes/);
  expect(screen.getByRole("button", { name: "Revert this merge" })).toBeTruthy();
});
