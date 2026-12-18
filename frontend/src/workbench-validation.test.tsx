import { afterEach, expect, test, vi } from "vitest";
import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { ValidationStatus, type WorkbenchValidation } from "./workbench/ValidationOverride";

afterEach(() => { cleanup(); vi.unstubAllGlobals(); vi.restoreAllMocks(); });

const REV = "a".repeat(40);
const url = "/api/projects/p/sessions/s";
const view = (state: WorkbenchValidation["state"], extra: Partial<WorkbenchValidation> = {}): WorkbenchValidation =>
  ({ state, revision: REV, attempt: null, moved_from: null, override: null, ...extra });

function fake(status = 201, body: unknown = {}) {
  const calls: { path: string; data: any }[] = [];
  vi.stubGlobal("fetch", async (u: string, init?: RequestInit) => {
    calls.push({ path: u, data: JSON.parse(String(init?.body)) });
    return { ok: status < 300, status, json: async () => body };
  });
  return calls;
}

test("missing validation offers Validate and an override that shows the commit and its expiry", async () => {
  const calls = fake();
  const refresh = vi.fn(async () => {});
  render(<ValidationStatus url={url} validation={view("missing")} busy={false} refresh={refresh} />);
  fireEvent.click(screen.getByRole("button", { name: "Validate this branch" }));
  await waitFor(() => expect(calls[0]).toEqual({ path: url + "/validate", data: { revision: REV } }));
  fireEvent.click(screen.getByRole("button", { name: "Override (merge without validation)" }));
  expect(screen.getByText(/binds to commit/).textContent).toContain(REV);
  expect(screen.getByText(/expires if the branch changes/)).toBeTruthy();
  const record = screen.getByRole("button", { name: "Record override" }) as HTMLButtonElement;
  expect(record.disabled).toBe(true);
  fireEvent.change(screen.getByLabelText("Reason"), { target: { value: "checked by hand" } });
  fireEvent.click(record);
  await waitFor(() => expect(calls[1]).toEqual({ path: url + "/validation-override", data: { revision: REV, reason: "checked by hand" } }));
});

test.each(["failed", "running", "passed", "regression"] as const)("%s validation hides the override", state => {
  render(<ValidationStatus url={url} validation={view(state)} busy={false} refresh={async () => {}} />);
  expect(screen.queryByRole("button", { name: /Override/ })).toBeNull();
  expect((screen.getByRole("button", { name: "Validate this branch" }) as HTMLButtonElement).disabled).toBe(state === "running");
});

test("a refused request shows its message and a moved commit says why evidence is gone", async () => {
  fake(409, { detail: { code: "validation_failed", detail: "validation failed for x; an override cannot bypass a failed check" } });
  render(<ValidationStatus url={url} validation={view("missing", { moved_from: "b".repeat(40) })} busy={false} refresh={async () => {}} />);
  expect(screen.getByText(/the branch has changed/).textContent).toContain("b".repeat(40));
  fireEvent.click(screen.getByRole("button", { name: "Validate this branch" }));
  expect((await screen.findByRole("alert")).textContent).toContain("an override cannot bypass a failed check");
});
