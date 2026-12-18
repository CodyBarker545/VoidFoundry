import { test, expect, vi, afterEach } from "vitest";
import { render, screen, fireEvent, cleanup, waitFor, within } from "@testing-library/react";
import { QueryClientProvider, QueryClient } from "@tanstack/react-query";
import Projects from "../src/Projects";

afterEach(() => { cleanup(); vi.unstubAllGlobals(); vi.restoreAllMocks(); });

const sha = (c: string) => c.repeat(64);
const requirement = { key: "R-one", summary: "Users sign in", category: "functional", status: "proposed",
  citation: "doc@abc", owner: "operator" };
const member = { key: "orchestrator", responsibilities: "Coordinate", addendum: "", preference: "reasoning" };
const item = { key: "m1", kind: "milestone", title: "Sign in", acceptance: ["Works"], requirements: ["R-one"], dependencies: [] };

function overview(extra: Record<string, unknown> = {}) {
  return {
    parts: {
      requirements: { version: 2, fingerprint: sha("a"), state: "pending", outdated: false,
        body: { items: [requirement], recommendation: "Keep scope small" },
        history: [{ version: 2, changes: ["R-one"], body: {} }, { version: 1, changes: [], body: {} }] },
      team: { version: 1, fingerprint: sha("b"), state: "approved", outdated: false,
        body: { items: [member] }, history: [{ version: 1, changes: [], body: {} }] },
      roadmap: { version: 3, fingerprint: sha("c"), state: "pending", outdated: false,
        body: { items: [item] }, history: [{ version: 3, changes: ["m1"], body: {} }] },
      configuration: { fingerprint: sha("d"), state: "pending", outdated: false },
    },
    affected: ["m1"], affected_tasks: [{ plan_version: "pv1", task: "build_login" }], links: [],
    uncovered: [], stale: [], providers: ["mock"], roles: { orchestrator: "Director" }, suggestion: ["orchestrator"],
    affected_roles: [], inventory: {}, sources: [], sections: [], jobs: [], plans: [], questions: [], kind: "web",
    ...extra,
  };
}

function mount(options: { fail?: { status: number; detail: unknown } } = {}) {
  const calls: { path: string; data: unknown }[] = [];
  let reads = 0;
  vi.stubGlobal("fetch", async (path: string, init: RequestInit) => {
    if (init.body) {
      calls.push({ path, data: JSON.parse(String(init.body)) });
      if (options.fail) return { ok: false, status: options.fail.status, json: async () => ({ detail: options.fail!.detail }) };
      return { ok: true, status: 200, json: async () => ({ saved: true }) };
    }
    reads += 1;
    return { ok: true, status: 200, json: async () => overview() };
  });
  render(<QueryClientProvider client={new QueryClient()}>
    <Projects project={{ id: "sample", name: "Synthetic" }} select={() => {}} />
  </QueryClientProvider>);
  return { calls, reads: () => reads };
}

const panel = async () => within(await screen.findByRole("region", { name: "Project configuration" }));

test("renders current configuration, history and pending changes with impact", async () => {
  mount();
  const p = await panel();
  expect(p.getByText("requirements · v2 · pending")).toBeTruthy();
  expect(p.getByText("roadmap · v3 · pending")).toBeTruthy();
  expect(p.getByText("team · v1 · approved")).toBeTruthy();
  expect(p.getByText("requirements version history")).toBeTruthy();
  expect(p.getAllByText("v1 · Metadata revision").length).toBe(2);
  expect(p.getByText("requirements v2 awaits a decision")).toBeTruthy();
  expect(p.getAllByText(/plan tasks to re-review: build_login/).length).toBeGreaterThan(0);
  expect(p.queryByText("team v1 awaits a decision")).toBeNull();
});

test("approve and reject post the exact decision after confirm, then refresh", async () => {
  const confirm = vi.spyOn(window, "confirm").mockReturnValue(true);
  const view = mount();
  const p = await panel();
  const before = view.reads();
  fireEvent.click(p.getByText("Review and approve requirements"));
  await waitFor(() => expect(view.calls).toEqual([{ path: "/api/projects/sample/decisions",
    data: { target: "requirements", fingerprint: sha("a"), decision: "approved" } }]));
  expect(confirm.mock.calls[0][0]).toContain("requirements v2");
  await waitFor(() => expect(view.reads()).toBeGreaterThan(before));
  fireEvent.click(p.getByText("Review and reject roadmap"));
  await waitFor(() => expect(view.calls[1]).toEqual({ path: "/api/projects/sample/decisions",
    data: { target: "roadmap", fingerprint: sha("c"), decision: "rejected" } }));
  expect(confirm.mock.calls[1][0]).toContain("build_login");
});

test("cancelling the confirm posts nothing", async () => {
  vi.spyOn(window, "confirm").mockReturnValue(false);
  const view = mount();
  const p = await panel();
  fireEvent.click(p.getByText("Review and approve requirements"));
  expect(view.calls).toEqual([]);
});

test("edit posts the exact edit body", async () => {
  const view = mount();
  const p = await panel();
  fireEvent.change(p.getByLabelText("requirements summary"), { target: { value: "Users sign in with email" } });
  fireEvent.click(p.getByText("Save requirements edit"));
  await waitFor(() => expect(view.calls).toEqual([{ path: "/api/projects/sample/edit", data: {
    part: "requirements", version: 2, remove: [], upsert: [{ ...requirement, summary: "Users sign in with email" }] } }]));
});

test("the provider allowlist is locked with no inputs", async () => {
  mount();
  const p = await panel();
  expect(p.getByText("Changed in the permissions workflow")).toBeTruthy();
  expect(p.getByText(/Allowed providers · mock/)).toBeTruthy();
  const lockedHeading = p.getByText(/Permissions and providers/).closest("h4")!;
  expect(lockedHeading.nextElementSibling!.querySelector("input,select,textarea")).toBeNull();
  expect(p.queryByText(/provider class reasoning · Locked/)).toBeNull();
});

test("a member's provider class stays editable and posts the team edit", async () => {
  const view = mount();
  const p = await panel();
  fireEvent.change(p.getByLabelText("Director provider class"), { target: { value: "coding" } });
  fireEvent.click(p.getByText("Save team revision"));
  await waitFor(() => expect(view.calls).toEqual([{ path: "/api/projects/sample/edit", data: {
    part: "team", version: 1, remove: [], upsert: [{ ...member, preference: "coding" }] } }]));
});

test("advanced JSON editing posts fields, upsert and remove as before", async () => {
  const view = mount();
  const p = await panel();
  const body = { items: [{ ...requirement, summary: "Changed" }], recommendation: "Ship small" };
  fireEvent.change(p.getByLabelText("requirements proposal JSON"), { target: { value: JSON.stringify(body) } });
  fireEvent.click(p.getByText("Save requirements JSON revision"));
  await waitFor(() => expect(view.calls).toEqual([{ path: "/api/projects/sample/edit", data: {
    recommendation: "Ship small", part: "requirements", version: 2, upsert: body.items, remove: [] } }]));
});

test("a backend conflict is shown verbatim and bounded", async () => {
  vi.spyOn(window, "confirm").mockReturnValue(true);
  mount({ fail: { status: 409, detail: "Stale proposal" } });
  const p = await panel();
  fireEvent.click(p.getByText("Review and approve requirements"));
  expect((await p.findByRole("alert")).textContent).toBe("409: Stale proposal");
});
