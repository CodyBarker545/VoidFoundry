// ARCHIVED 2026-12-20 (T-DIR-9a): snapshot of tests/app.test.tsx before the retired pages were archived. Not run. See README.md.
import { test, expect, vi, afterEach } from "vitest";
import { render, screen, fireEvent, cleanup } from "@testing-library/react";
import { QueryClientProvider, QueryClient } from "@tanstack/react-query";
import App from "../../src/App";
afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
});
function mount() {
  render(
    <QueryClientProvider client={new QueryClient()}>
      <App />
    </QueryClientProvider>,
  );
}
test("renders server data, expands registry and disables future pages", async () => {
  vi.stubGlobal("fetch", async (url: string) => ({
    ok: true,
    json: async () =>
      url.endsWith("health")
        ? { status: "online" }
        : url.endsWith("providers")
          ? [
              {
                name: "claude",
                available: true,
                auth: "signed out",
                version: "1.2.3",
              },
            ]
          : url.endsWith("/readiness") ? {
            state: "not_ready", level: 0, execution_enabled: false, can_activate: false,
            items: [], activations: [],
          } : {
              projects: [
                {
                  id: "a",
                  name: "Demo",
                  path: "sample",
                  default: true,
                  execution_enabled: false,
                  technologies: [],
                  specialties: [],
                },
                {
                  id: "b",
                  name: "Second",
                  path: "two",
                  default: false,
                  execution_enabled: false,
                  technologies: [],
                  specialties: [],
                },
              ],
              agents: [
                { name: "Reviewer", role: "reviewer", tools: [], timeout: 23 },
              ],
            },
  }));
  mount();
  await screen.findByText("Backend online");
  await screen.findByRole("heading", { name: "Demo" });
  const picker = screen.getByRole("combobox", { name: "Active project" });
  fireEvent.change(picker, { target: { value: "b" } });
  expect(screen.getByRole("heading", { name: "Second" })).toBeTruthy();
  expect(screen.getByText("Execution disabled")).toBeTruthy();
  fireEvent.click(screen.getByText("Projects"));
  expect(screen.getAllByText("Execution disabled")).toHaveLength(2);
  await screen.findByText("Not ready");
  fireEvent.click(screen.getByRole("button", { name: "Older pages" }));
  fireEvent.click(screen.getByText("Overview"));
  expect(screen.getByRole("heading", { name: "Second" })).toBeTruthy();
  await screen.findByText("Signed out");
  expect(screen.getByText("v1.2.3")).toBeTruthy();
  fireEvent.click(screen.getByText("Reviewer"));
  expect(screen.getByText(/Timeout 23s/)).toBeTruthy();
  expect(
    screen.getByRole("button", { name: /Main Chat/ }).hasAttribute("disabled"),
  ).toBe(true);
  fireEvent.click(screen.getByText("Agents"));
  expect(screen.queryByRole("heading", { name: "Demo" })).toBeNull();
});
test("does not imply connectivity when offline", async () => {
  vi.stubGlobal("fetch", async () => ({ ok: false }));
  mount();
  await screen.findByText("Backend offline");
  expect(screen.getByRole("alert")).toBeTruthy();
});
test("project switching clears history and changes team", async () => {
  localStorage.clear();
  const projects = ["Alpha", "Beta"].map((name, i) => ({
    id: name, name, path: name, default: !i, technologies: [], specialties: [],
  }));
  vi.stubGlobal("fetch", async (url: string) => ({
    ok: true,
    json: async () => {
      if (url.endsWith("workspace")) return { projects, agents: [], chat_available: true };
      if (url.endsWith("providers")) return [];
      if (url.endsWith("health")) return { status: "online" };
      if (url.endsWith("/sessions")) return { sessions: [], providers: [], enabled: false };
      if (url.endsWith("chat")) return url.includes("Alpha")
        ? { team: { qa: { name: "QA" } }, conversations: [{ id: "a", title: "First", archived: false }] }
        : { team: {}, conversations: [] };
      return { title: "First", messages: [{ id: "m", role: "user", content: "Private draft", status: "complete", meta: {} }], plan: null, active: null };
    },
  }));
  mount();
  await screen.findByText("Backend online");
  fireEvent.click(screen.getByRole("button", { name: "Older pages" }));
  fireEvent.click(screen.getByRole("button", { name: "Main Chat" }));
  fireEvent.click(await screen.findByText("First"));
  await screen.findByText("Private draft");
  await screen.findByText("Project team · 1");
  fireEvent.change(screen.getByLabelText("Active project"), { target: { value: "Beta" } });
  expect(screen.queryByText("Private draft")).toBeNull();
  expect(screen.queryByText("First")).toBeNull();
  await screen.findByText("Beta", { selector: "strong" });
  localStorage.clear();
});
