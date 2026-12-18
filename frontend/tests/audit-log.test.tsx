import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { afterEach, expect, test, vi } from "vitest";
import { AuditLog } from "../src/settings/AuditLog";

afterEach(() => { cleanup(); vi.unstubAllGlobals(); });

const mount = () => render(<QueryClientProvider client={new QueryClient()}><AuditLog /></QueryClientProvider>);
const ok = (data: unknown) => ({ ok: true, json: async () => data });
const entry = (seq: number, action = "branch.merge", data: Record<string, unknown> = { run_id: "r1" }) => ({
  seq, created_at: "2026-12-17T10:00:00+00:00", project_id: "p1", actor: "operator", action,
  subject_type: "branch", subject_id: `b${seq}`, data, hash: `abcdef${seq}`.padEnd(64, "0"), prev_hash: "0".repeat(64) });

function mockApi(handler: (url: URL) => unknown) {
  const fetch = vi.fn(async (url: string, init?: RequestInit) => {
    expect(init?.method ?? "GET").toBe("GET");
    return handler(new URL(url, "http://x")) ?? { ok: false, status: 404, json: async () => ({}) };
  });
  vi.stubGlobal("fetch", fetch);
  return fetch;
}

test("lists entries with labels, short hash and data pairs, truncating long values", async () => {
  mockApi(u => u.pathname === "/api/audit" ? ok([entry(2, "change.approve", { note: "x".repeat(500) }), entry(1)]) : undefined);
  const { container } = mount();
  const table = within(await screen.findByRole("table", { name: "Audit entries" }));
  expect(table.getByText("Change approved")).toBeTruthy();
  expect(table.getByText("Branch merged")).toBeTruthy();
  expect(table.getByText("run_id: r1")).toBeTruthy();
  expect(table.getByText("abcdef20")).toBeTruthy();
  expect(container.textContent).not.toContain("x".repeat(250));
  expect(container.textContent).toContain("x".repeat(200) + "…");
  expect(screen.queryByRole("button", { name: "Older" })).toBeNull();
});

test("Older pages with before_seq and the filter sends action", async () => {
  const full = Array.from({ length: 50 }, (_, n) => entry(100 - n));
  const fetch = mockApi(u => u.pathname === "/api/audit"
    ? ok(u.searchParams.get("before_seq") ? [entry(50)] : full) : undefined);
  mount();
  fireEvent.click(await screen.findByRole("button", { name: "Older" }));
  await waitFor(() => expect(fetch.mock.calls.some(([url]) => String(url).includes("before_seq=51"))).toBe(true));
  expect(await screen.findByText(/b50/)).toBeTruthy();
  fireEvent.change(screen.getByRole("combobox"), { target: { value: "branch.merge" } });
  await waitFor(() => expect(fetch.mock.calls.some(([url]) => String(url).includes("action=branch.merge"))).toBe(true));
});

test("Verify chain reports intact and broken", async () => {
  let result: unknown = { ok: true, rows: 7, first_bad_seq: null, reason: null };
  mockApi(u => u.pathname === "/api/audit" ? ok([entry(1)]) : u.pathname === "/api/audit/verify" ? ok(result) : undefined);
  mount();
  await screen.findByRole("table", { name: "Audit entries" });
  fireEvent.click(screen.getByRole("button", { name: "Verify chain" }));
  expect(await screen.findByText("Chain intact (7 entries)")).toBeTruthy();
  result = { ok: false, rows: 7, first_bad_seq: 3, reason: "hash_mismatch" };
  fireEvent.click(screen.getByRole("button", { name: "Verify chain" }));
  expect(await screen.findByText("Chain broken at entry 3: hash_mismatch")).toBeTruthy();
});

test("shows loading and error states", async () => {
  mockApi(() => ({ ok: false, status: 500, json: async () => ({}) }));
  mount();
  expect(screen.getByText("Loading audit log…")).toBeTruthy();
  expect(await screen.findByText("Audit log unavailable.")).toBeTruthy();
});
