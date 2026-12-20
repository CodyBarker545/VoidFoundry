import { afterEach, expect, test, vi } from "vitest";
import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { ModelPicker } from "./ModelPicker";

afterEach(() => { cleanup(); vi.unstubAllGlobals(); });

const options = { efforts: ["low", "high"], models: [
  { id: null, label: "Provider default", modes: ["plan", "ask"] }, { id: "opus", label: "Opus", modes: ["plan", "ask"] }, { id: "sonnet", label: "Sonnet", modes: ["plan", "ask"] }] };
const session = { id: "s1", model: "opus", effort: null, mode: "plan", state: "active", running: false };

test("choosing a model sends the settings change and reports success", async () => {
  const calls: { url: string; init: RequestInit }[] = [];
  vi.stubGlobal("fetch", async (url: string, init: RequestInit) => { calls.push({ url, init }); return { ok: true, json: async () => ({}) }; });
  const changed = vi.fn();
  render(<ModelPicker projectId="p" session={session} options={options} onChanged={changed} />);
  fireEvent.click(screen.getByRole("button", { name: "Opus" }));
  fireEvent.click(screen.getByRole("button", { name: "Sonnet" }));
  await waitFor(() => expect(changed).toHaveBeenCalled());
  expect(calls[0].url).toBe("/api/projects/p/sessions/s1/settings");
  expect(calls[0].init.method).toBe("PATCH");
  expect(JSON.parse(String(calls[0].init.body))).toEqual({ model: "sonnet" });
});

test("a refusal is shown inline and nothing is reported changed", async () => {
  vi.stubGlobal("fetch", async () => ({ ok: false, status: 409, json: async () => ({ detail: { code: "mode", detail: "mode is above the operator ceiling" } }) }));
  const changed = vi.fn();
  render(<ModelPicker projectId="p" session={session} options={options} onChanged={changed} />);
  fireEvent.click(screen.getByRole("button", { name: "Plan" }));
  fireEvent.click(screen.getByRole("button", { name: "Ask" }));
  expect((await screen.findByRole("alert")).textContent).toBe("mode is above the operator ceiling");
  expect(changed).not.toHaveBeenCalled();
});

test("the chips are disabled while a turn runs and after the session ended", () => {
  const { rerender } = render(<ModelPicker projectId="p" session={{ ...session, running: true }} options={options} onChanged={() => {}} />);
  expect(screen.getAllByRole("button").every(b => (b as HTMLButtonElement).disabled)).toBe(true);
  rerender(<ModelPicker projectId="p" session={{ ...session, state: "ended" }} options={options} onChanged={() => {}} />);
  expect(screen.getAllByRole("button").every(b => (b as HTMLButtonElement).disabled)).toBe(true);
});
