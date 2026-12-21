import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { afterEach, expect, test, vi } from "vitest";
import App from "../src/App";
import { SettingsPage } from "../src/Settings";

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
  localStorage.clear();
});

const mount = (view: React.ReactNode) =>
  render(<QueryClientProvider client={new QueryClient()}>{view}</QueryClientProvider>);
const ok = (data: unknown) => ({ ok: true, json: async () => data });
const proj = { id: "a", name: "Demo", path: "sample", default: true, execution_enabled: false, technologies: [], specialties: [] };
const policy = { agent_execution: true, apply_changes: false, roles: ["developer", "reviewer"], mode: "worktree",
  concurrency: 1, max_attempts: 2, timeout: 600, allow_full_access: false, api_token: "sk-live-123",
  nested: { secret_value: "abc", plain: "visible" }, validation_profile: "default", correction_rounds: 2 };

function mockReads(extra: (url: string) => unknown = () => undefined) {
  const fetch = vi.fn(async (url: string, init?: RequestInit) => {
    expect(init?.method ?? "GET").toBe("GET");
    expect(new Headers(init?.headers).get("X-Void-Foundry")).toBe("local");
    const custom = extra(url);
    if (custom !== undefined) return custom;
    if (url.endsWith("/api/workspace")) return ok({ projects: [proj], agents: [{}, {}], chat_available: true });
    if (url.endsWith("/api/providers")) return ok([{ name: "claude", version: "2.1", auth: "signed in", available: true },
      { name: "codex", version: null, auth: "signed out", available: false }]);
    if (url.endsWith("/health")) return ok({ status: "online" });
    if (url.endsWith("/tasks")) return ok({ executions: [], runs: [], policy });
    return { ok: false, status: 404, json: async () => ({}) };
  });
  vi.stubGlobal("fetch", fetch);
  return fetch;
}

test("renders workspace, providers and policy fields", async () => {
  mockReads();
  mount(<SettingsPage projectId="a" />);
  expect(await screen.findByText("Execution mode")).toBeTruthy();
  expect(screen.getByText("worktree")).toBeTruthy();
  expect(screen.getByText("developer, reviewer")).toBeTruthy();
  expect(screen.getByText("Correction rounds").nextSibling?.textContent).toBe("2");
  expect(screen.getByText("Agent execution").nextSibling?.textContent).toBe("on");
  expect(await screen.findByText("2.1")).toBeTruthy();
  expect(screen.getByText("signed in")).toBeTruthy();
  expect(screen.getByText("Demo")).toBeTruthy();
});

test("hides secret-like fields and has no edit controls", async () => {
  mockReads();
  const { container } = mount(<SettingsPage projectId="a" />);
  await screen.findByText("Execution mode");
  expect(screen.getByText("api token").nextSibling?.textContent).toBe("hidden");
  expect(container.textContent).not.toContain("sk-live-123");
  expect(container.textContent).not.toContain("abc");
  expect(container.textContent).toContain("plain: visible");
  // The only select is the Audit log's action filter; there are no other inputs or forms.
  expect(container.querySelectorAll("input, textarea, form").length).toBe(0);
  const audit = screen.getByRole("region", { name: "Audit log" });
  expect(container.querySelectorAll("select").length).toBe(1);
  expect(audit.querySelectorAll("select").length).toBe(1);
  // Buttons are reads only: Resources' Refresh and the Audit log's Verify chain (and Older when paging).
  const buttons = Array.from(container.querySelectorAll("button"));
  expect(buttons.map(b => b.textContent)).toEqual(["Refresh", "Verify chain"]);
  expect(within(screen.getByRole("region", { name: "Resources" })).getByRole("button", { name: "Refresh" })).toBe(buttons[0]);
  expect(Array.from(audit.querySelectorAll("button")).every(b => ["Verify chain", "Older"].includes(b.textContent ?? ""))).toBe(true);
  expect(screen.getByText(/changes them in the catalog files/)).toBeTruthy();
});

test("shows error states", async () => {
  mockReads(url => url.endsWith("/tasks") || url.endsWith("providers") ? { ok: false, status: 500, json: async () => ({}) } : undefined);
  mount(<SettingsPage projectId="a" />);
  expect(await screen.findByText("Policy unavailable.")).toBeTruthy();
  expect(await screen.findByText("Provider information unavailable.")).toBeTruthy();
});

test("displays the reported effective cross-provider rules", async () => {
  mockReads(url => url.endsWith("/tasks") ? ok({ policy: { ...policy, review_policy: {
    mode: "on", require_cross_provider: ["**/migrations/**", "ci/**"],
    cross_provider_lines: 300, opt_out_reason: null, timeout: 600, rules: {}, review_all: true,
  } } }) : undefined);
  mount(<SettingsPage projectId="a" />);
  expect((await screen.findByText("Protected-path globs")).nextSibling?.textContent).toBe("**/migrations/**, ci/**");
  expect(screen.getByText("More than 300 added plus removed lines")).toBeTruthy();
});

test("Settings nav is enabled and opens the page", async () => {
  mockReads();
  mount(<App />);
  const nav = await screen.findByRole("button", { name: "Settings" });
  await waitFor(() => expect((nav as HTMLButtonElement).disabled).toBe(false));
  fireEvent.click(nav);
  expect(await screen.findByText("Execution and validation policy")).toBeTruthy();
});

test("Settings opens on General and switches to Validation and Analytics", async () => {
  mockReads(url => url.endsWith("/sessions") ? ok({ sessions: [], providers: [], enabled: false }) : undefined);
  mount(<App />);
  const menu = await screen.findByRole("button", { name: "Settings" });
  fireEvent.click(menu);
  const views = within(screen.getByRole("group", { name: "Settings views" }));
  const general = views.getByRole("button", { name: "General" });
  const validation = views.getByRole("button", { name: "Validation" }) as HTMLButtonElement;
  const analytics = views.getByRole("button", { name: "Analytics" }) as HTMLButtonElement;
  await waitFor(() => expect(validation.disabled).toBe(false));
  expect(general.getAttribute("aria-pressed")).toBe("true");
  expect(await screen.findByText("Execution and validation policy")).toBeTruthy();

  fireEvent.click(validation);
  expect(validation.getAttribute("aria-pressed")).toBe("true");
  expect(screen.getByRole("group", { name: "Validation views" })).toBeTruthy();
  expect(screen.queryByText("Execution and validation policy")).toBeNull();
  expect(screen.getByRole("heading", { level: 1, name: "Settings" })).toBeTruthy();

  fireEvent.click(analytics);
  expect(await screen.findByText("No sessions yet.")).toBeTruthy();
  expect(screen.queryByRole("group", { name: "Validation views" })).toBeNull();

  // Opening Settings from the menu lands on General again.
  fireEvent.click(menu);
  expect(general.getAttribute("aria-pressed")).toBe("true");
  expect(await screen.findByText("Execution and validation policy")).toBeTruthy();
});

test.each([
  ["the chat backend", { projects: [proj], agents: [], chat_available: false }],
  ["a project", { projects: [], agents: [], chat_available: true }],
])("without %s only General is available in Settings", async (_, workspace) => {
  mockReads(url => url.endsWith("/api/workspace") ? ok(workspace) : undefined);
  mount(<App />);
  await screen.findByText("Backend online");
  fireEvent.click(screen.getByRole("button", { name: "Settings" }));
  const views = within(screen.getByRole("group", { name: "Settings views" }));
  for (const name of ["Validation", "Analytics"]) {
    expect((views.getByRole("button", { name }) as HTMLButtonElement).disabled).toBe(true);
  }
  const general = views.getByRole("button", { name: "General" }) as HTMLButtonElement;
  expect(general.disabled).toBe(false);
  expect(general.getAttribute("aria-pressed")).toBe("true");
  expect(await screen.findByText("Execution and validation policy")).toBeTruthy();
});
