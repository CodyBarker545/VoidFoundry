import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, expect, test, vi } from "vitest";
import { SettingsPage } from "../src/Settings";

afterEach(() => { cleanup(); vi.unstubAllGlobals(); });

const data = {
  workspaces: { root: "worktrees, workspaces", total_bytes: 3 * 1024 * 1024, truncated: true, items: [
    { kind: "worktree", project_id: "p", session_id: "s1", path_label: "worktrees/p/s1", bytes: 1024 * 1024, files: 12, modified_at: "2026-12-16T10:00:00+00:00", state: "active" },
    { kind: "worktree", project_id: "p", session_id: null, path_label: "worktrees/p/s2", bytes: 2 * 1024 * 1024, files: 7, modified_at: null, state: "orphaned" },
  ] },
  disk: { free_bytes: 5 * 1024 ** 3, total_bytes: 10 * 1024 ** 3 },
  processes: [{ kind: "task_session", session_id: "s1", pid: null, started_at: null, alive: true },
    { kind: "scheduler", session_id: null, pid: null, started_at: null, alive: false }],
  measured_at: "2026-12-16T10:00:00+00:00", seconds: 0.42,
};

function mount() {
  const fetch = vi.fn(async (url: string, init?: RequestInit) => {
    expect(init?.method ?? "GET").toBe("GET");
    if (url.endsWith("/api/resources")) return { ok: true, json: async () => data };
    return { ok: false, status: 404, json: async () => ({}) };
  });
  vi.stubGlobal("fetch", fetch);
  render(<QueryClientProvider client={new QueryClient()}><SettingsPage /></QueryClientProvider>);
  return fetch;
}
const calls = (f: ReturnType<typeof vi.fn>) => f.mock.calls.filter(c => String(c[0]).endsWith("/api/resources")).length;

test("renders disk, folders, orphaned note and processes without delete controls", async () => {
  mount();
  expect(await screen.findByText(/5.0 GB free of 10.0 GB/)).toBeTruthy();
  expect(screen.getByText("worktrees/p/s2")).toBeTruthy();
  expect(screen.getByText(/Orphaned: 2.0 MB in 1 folders. Cleanup is manual for now/)).toBeTruthy();
  expect(screen.getByText(/partial: limits reached/)).toBeTruthy();
  expect(screen.getByText(/task_session s1: running/)).toBeTruthy();
  expect(screen.getByText(/scheduler: stopped/)).toBeTruthy();
  expect(screen.getByText("measured in 0.42 s")).toBeTruthy();
  expect(screen.queryByRole("button", { name: /delete|remove|clean/i })).toBeNull();
});

test("refresh refetches", async () => {
  const fetch = mount();
  await screen.findByText(/measured in/);
  expect(calls(fetch)).toBe(1);
  fireEvent.click(screen.getByRole("button", { name: "Refresh" }));
  await waitFor(() => expect(calls(fetch)).toBe(2));
});
