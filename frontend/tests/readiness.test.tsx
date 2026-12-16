import { afterEach, expect, test, vi } from "vitest";
import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { ReadinessPanel } from "../src/projects/ReadinessPanel";

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
});

const record = {
  id: "activation-1", project_id: "sample", level: 1, settings_hash: "settings",
  approved_by: "local-operator", note: "<b>Operator note</b>", created_at: "2026-12-16T15:00:00Z",
};

function mount({
  name = "Synthetic",
  executionEnabled = true,
  status = "warning",
  failure,
}: { name?: string; executionEnabled?: boolean; status?: string; failure?: unknown } = {}) {
  const writes: unknown[] = [];
  const confirm = vi.fn(() => true);
  vi.stubGlobal("confirm", confirm);
  let state = executionEnabled ? "ready" : "not_ready";
  const reads = vi.fn();
  vi.stubGlobal("fetch", async (url: string, request: RequestInit) => {
    expect(request.headers).toMatchObject({ "X-Void-Foundry": "local" });
    if (request.method === "POST") {
      expect(url).toBe("/api/projects/sample/activation");
      writes.push(JSON.parse(String(request.body)));
      if (failure) return { ok: false, status: 409, json: async () => failure };
      state = "activated";
      return { ok: true, json: async () => record };
    }
    expect(url).toBe("/api/projects/sample/readiness");
    reads();
    return { ok: true, json: async () => ({
      project_id: "sample", name, state, level: writes.length ? 1 : 0, next_level: writes.length ? 2 : 1,
      execution_enabled: executionEnabled, can_activate: executionEnabled, settings_hash: "settings",
      items: [{ id: "repository", label: "Repository", auto: true, status,
        detail: "Example file warning", files: ["<img src=x>"] }],
      activations: writes.length ? [record] : [],
    }) };
  });
  render(<QueryClientProvider client={new QueryClient()}>
    <ReadinessPanel project={{ id: "sample", name, execution_enabled: executionEnabled }} />
  </QueryClientProvider>);
  return { confirm, reads, writes, markActive: () => { state = "active"; } };
}

const recordButton = () => screen.findByRole<HTMLButtonElement>("button", { name: "Record level 1 activation" });

test("reads readiness on open, then records only after confirmation and refreshes history", async () => {
  const { confirm, reads, writes, markActive } = mount();
  const button = await recordButton();
  expect(screen.getByText("Repository · Warning")).toBeTruthy();
  expect(screen.getByText("<img src=x>").tagName).toBe("CODE");
  expect(screen.getByText(/does not protect files outside the repository or git-ignored assets in link mode/)).toBeTruthy();
  expect(screen.getByText("Level 4 · Isolated")).toBeTruthy();
  expect(writes).toEqual([]);
  confirm.mockReturnValueOnce(false);
  fireEvent.click(button);
  expect(writes).toEqual([]);
  fireEvent.change(screen.getByLabelText("Activation note (optional)"), { target: { value: record.note } });
  fireEvent.click(button);
  expect(await screen.findByText("Activated · first supervised task pending")).toBeTruthy();
  expect(writes).toEqual([{ level: 1, note: record.note }]);
  expect(screen.getByText(record.note).tagName).toBe("P");
  expect(reads).toHaveBeenCalledTimes(2);
  markActive();
  fireEvent.click(screen.getByRole("button", { name: "Refresh readiness" }));
  expect(await screen.findByText("Active")).toBeTruthy();
  expect(screen.getByRole("status", { name: "Readiness status" }).textContent).toContain("Active");
  expect(writes).toHaveLength(1);
});

test.each(["Pawns of Divinity", "ChampionsInsight"])("shows execution disabled for %s", async name => {
  const { writes } = mount({ name, executionEnabled: false, status: "missing" });
  const button = await recordButton();
  expect(screen.getByText("Execution disabled")).toBeTruthy();
  expect(button.disabled).toBe(true);
  fireEvent.click(button);
  expect(writes).toEqual([]);
});

test.each(["missing", "blocked"])("a %s item prevents activation", async status => {
  const { confirm } = mount({ status });
  const button = await recordButton();
  expect(button.disabled).toBe(true);
  fireEvent.click(button);
  expect(confirm).not.toHaveBeenCalled();
});

test.each([{ detail: { code: "not_ready", detail: "<b>Checklist changed</b>" } },
  { detail: "<b>Checklist changed</b>" }])("displays refused activation detail as text", async failure => {
  const { writes } = mount({ failure });
  fireEvent.click(await recordButton());
  await waitFor(() => expect(screen.getByRole("alert").textContent).toBe("<b>Checklist changed</b>"));
  expect(writes).toEqual([{ level: 1 }]);
});
