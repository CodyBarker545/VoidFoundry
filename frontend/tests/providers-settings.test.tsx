import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { cleanup, render, screen, within } from "@testing-library/react";
import { afterEach, expect, test, vi } from "vitest";
import { SettingsPage } from "../src/Settings";

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
});

const failureAt = "2026-12-16T14:30:00Z";
const since = "2026-12-10T12:00:00Z";
const failureMessage = "Codex usage limit reached; try again later or assign another provider.";
const overview = {
  providers: [
    { name: "codex", available: true, cli_version: "0.178.0", verified_fixture_version: "0.130.0",
      verified: false, default_model: "fixture-model", projects_allowing: ["Alpha", "Zeta"],
      last_failure: { at: failureAt, category: "usage_limited", message: failureMessage },
      recent: { sessions: 3, failed: 2, usage_limited: 1, since } },
    { name: "claude", available: true, cli_version: "2.1.347", verified_fixture_version: "2.1.347",
      verified: true, default_model: null, projects_allowing: [], last_failure: null,
      recent: { sessions: 0, failed: 0, usage_limited: 0, since } },
  ],
  budget: { limit: 5, used: 2, remaining: 3 }, measured_at: "2026-12-17T12:00:00Z",
};

function mount() {
  const fetch = vi.fn(async (url: string, init?: RequestInit) => {
    expect(init?.method ?? "GET").toBe("GET");
    expect(new Headers(init?.headers).get("X-Void-Foundry")).toBe("local");
    if (url === "/api/providers/overview") return { ok: true, json: async () => overview };
    if (url === "/api/workspace") return { ok: true, json: async () => ({}) };
    return { ok: false, status: 404, json: async () => ({}) };
  });
  vi.stubGlobal("fetch", fetch);
  return {
    ...render(<QueryClientProvider client={new QueryClient()}><SettingsPage /></QueryClientProvider>),
    fetch,
  };
}

test("renders provider overview cards, verification, failure history, and the approved-call budget", async () => {
  const { fetch } = mount();
  const providers = within(screen.getByRole("region", { name: "Providers" }));
  const codex = within(await providers.findByRole("region", { name: "codex" }));
  const claude = within(providers.getByRole("region", { name: "claude" }));
  expect(codex.getByText("Available")).toBeTruthy();
  expect(codex.getByText("0.178.0")).toBeTruthy();
  expect(codex.getByText("Unverified").getAttribute("title")).toBe("Fixture version 0.130.0");
  expect(claude.getByText("Verified")).toBeTruthy();
  expect(codex.getByText("fixture-model")).toBeTruthy();
  expect(claude.getByText("Provider default")).toBeTruthy();
  expect(codex.getByText("Alpha, Zeta")).toBeTruthy();
  expect(codex.getByText(failureMessage, { exact: false }).querySelector("time")?.getAttribute("datetime")).toBe(failureAt);
  expect(codex.getByText("Sessions 3 · Failed turns 2 · Usage-limited turns 1")).toBeTruthy();
  expect(claude.getByText("No categorized failure in the last 7 days")).toBeTruthy();
  expect(providers.getByText("3 approved model calls left (2 used of 5)")).toBeTruthy();
  expect(fetch.mock.calls.some(([url]) => url === "/api/providers")).toBe(false);
});

test("provider overview keeps Settings read-only with only the Resources Refresh button", async () => {
  const { container } = mount();
  await screen.findByRole("region", { name: "codex" });
  const audit = screen.getByRole("region", { name: "Audit log" });
  expect(container.querySelector("input, textarea, form")).toBeNull();
  expect(container.querySelectorAll("select").length).toBe(1);
  expect(audit.querySelectorAll("select").length).toBe(1);
  const resources = within(screen.getByRole("region", { name: "Resources" }));
  const outside = screen.getAllByRole("button").filter(b => !audit.contains(b));
  expect(outside).toEqual([resources.getByRole("button", { name: "Refresh" })]);
  expect(Array.from(audit.querySelectorAll("button")).every(b => ["Verify chain", "Older"].includes(b.textContent ?? ""))).toBe(true);
});
