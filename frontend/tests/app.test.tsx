import { test, expect, vi, afterEach } from "vitest";
import { render, screen, fireEvent, cleanup } from "@testing-library/react";
import { QueryClientProvider, QueryClient } from "@tanstack/react-query";
import App from "../src/App";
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
test("renders server data, switches project and disables pages that need the chat backend", async () => {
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
  // Without the chat backend the app opens on Projects, with one card per project.
  await screen.findByRole("heading", { name: "Demo" });
  const picker = screen.getByRole("combobox", { name: "Active project" });
  fireEvent.change(picker, { target: { value: "b" } });
  expect(screen.getByRole("heading", { name: "Second" })).toBeTruthy();
  expect(screen.getAllByText("Execution disabled")).toHaveLength(2);
  await screen.findByText("Not ready");
  // The retired pages are archived: no "Older pages" toggle and no entries for them.
  expect(screen.queryByRole("button", { name: "Older pages" })).toBeNull();
  for (const name of ["Overview", "Main Chat", "Agents", "Tasks", "Assets"]) {
    expect(screen.queryByRole("button", { name })).toBeNull();
  }
  for (const name of [/Changes/, /Knowledge/, /Tasks/]) expect(screen.queryByRole("button", { name })).toBeNull();
  // Sessions still needs the chat backend; until then it is shown as planned.
  expect(screen.getByRole("button", { name: /Sessions/ }).hasAttribute("disabled")).toBe(true);
});
test("does not imply connectivity when offline", async () => {
  vi.stubGlobal("fetch", async () => ({ ok: false }));
  mount();
  await screen.findByText("Backend offline");
  expect(screen.getByRole("alert")).toBeTruthy();
});
