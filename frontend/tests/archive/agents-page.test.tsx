import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { cleanup, fireEvent, render, screen } from "@testing-library/react";
import { afterEach, expect, test, vi } from "vitest";
import { AgentsPage, type Agent } from "../../src/archive/agents/AgentsPage";
import App from "../../src/App";

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
  localStorage.clear();
});

const agent: Agent = { name: "Developer", role: "developer", description: "Implements", provider: "codex",
  enabled: true, access: "read-only", timeout: 30, instructions: "Assess it", approval: true, corrections: 0,
  scope: "scratch", model: null, tools: [] };
const ok = (data: unknown) => ({ ok: true, json: async () => data });
const routes: Record<string, unknown> = {
  "/api/agents": { agents: [{ role: "developer", profile: null, configuration: { id: "c", hash: "abcdef1234567890" },
    fields: [{ field: "provider", value: "codex", authority: true }, { field: "tools", value: [], authority: true }] }] },
  "/api/agents/developer/revisions": { revisions: [{ id: "r1", created_at: "2026-12-01", hash: "f".repeat(64),
    created_by: "operator seed", changes: [{ field: "instructions", change: "changed",
      before: { length: 10, sha256: "a".repeat(64) }, after: { length: 20, sha256: "b".repeat(64) } }] }] },
  "/api/projects/p1/team/versions": { versions: [
    { version: 2, created_at: "2026-12-03", status: "proposed", decided_by: null, members: [{ role: "orchestrator" }, { role: "qa" }] },
    { version: 1, created_at: "2026-12-02", status: "current", decided_by: "local-operator", members: [{ role: "orchestrator" }] }] },
};
function mock() {
  const fetch = vi.fn(async (url: string, init?: RequestInit) => {
    expect(init?.method ?? "GET").toBe("GET");
    return ok(routes[url]);
  });
  vi.stubGlobal("fetch", fetch);
  return fetch;
}
const mount = (ui: React.ReactNode) =>
  render(<QueryClientProvider client={new QueryClient()}>{ui}</QueryClientProvider>);

test("renders registry authority fields, revisions and team versions with no edit controls", async () => {
  mock();
  mount(<AgentsPage agents={[agent]} projectId="p1" full />);
  fireEvent.click(screen.getByText("Developer"));
  const authority = await screen.findByRole("list", { name: "Authority fields of developer" });
  expect(authority.textContent).toContain("provider: codex");
  expect(authority.textContent).toContain("(read-only)");
  expect(await screen.findByText(/instructions changed: 10 chars, sha256 aaaaaaaaaaaa to 20 chars/)).toBeTruthy();
  expect(await screen.findByText("Version 2")).toBeTruthy();
  expect(screen.getByText("proposed")).toBeTruthy();
  expect(screen.getByText(/decided by local-operator/)).toBeTruthy();
  expect(screen.getByText("orchestrator, qa")).toBeTruthy();
  const buttons = screen.getAllByRole("button").map((b) => b.textContent);
  expect(buttons.join(" ")).not.toMatch(/edit|save|delete|propose|activate|approve/i);
  expect(screen.queryByRole("textbox")).toBeNull();
});

test("compact mode makes no extra requests", () => {
  const fetch = mock();
  mount(<AgentsPage agents={[agent]} full={false} />);
  fireEvent.click(screen.getByText("Developer"));
  expect(screen.getByText(/Timeout 30s/)).toBeTruthy();
  expect(fetch).not.toHaveBeenCalled();
});

test("shows unavailable messages when reads fail", async () => {
  vi.stubGlobal("fetch", async () => ({ ok: false, status: 500, json: async () => ({}) }));
  mount(<AgentsPage agents={[agent]} projectId="p1" full />);
  fireEvent.click(screen.getByText("Developer"));
  expect(await screen.findByText("Revisions unavailable")).toBeTruthy();
  expect(await screen.findByText("Team versions unavailable")).toBeTruthy();
});

test("Overview still lists the registry and the Agents page adds panels", async () => {
  vi.stubGlobal("fetch", async (url: string) => {
    if (url.endsWith("workspace")) return ok({ agents: [agent], projects: [{ id: "p1", name: "Demo", path: "d",
      default: true, technologies: [], specialties: [] }] });
    if (url.endsWith("health")) return ok({ status: "online", database: "connected" });
    if (url.endsWith("providers")) return ok([]);
    return ok(routes[url]);
  });
  mount(<App />);
  fireEvent.click(await screen.findByRole("button", { name: "Older pages" }));
  fireEvent.click(await screen.findByRole("button", { name: "Overview" }));
  fireEvent.click(await screen.findByText("Developer"));
  expect(screen.getByText(/Timeout 30s/)).toBeTruthy();
  expect(screen.queryByText("Team versions")).toBeNull();
  fireEvent.click(screen.getByRole("button", { name: /Agents/ }));
  expect(await screen.findByText("Team versions")).toBeTruthy();
  expect(await screen.findByText("Version 1")).toBeTruthy();
});
