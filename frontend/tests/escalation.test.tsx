import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, expect, test, vi } from "vitest";
import { EscalationPanel, type Escalation } from "../src/escalation/EscalationPanel";

afterEach(() => { cleanup(); vi.unstubAllGlobals(); vi.restoreAllMocks(); });

const base = "/api/projects/p";
const open: Escalation = { id: "esc1", trigger: "ineffective_correction", reason: "still failing",
  options: ["abandon", "extend"], resolution: null, note: null, branch: "held" };

function mockPost(status = 200, body: unknown = { escalation: { ...open, resolution: "accept_and_hold" } }) {
  const fetch = vi.fn(async (_url: string, init?: RequestInit) => ({ ok: status < 400, status, json: async () => body }));
  vi.stubGlobal("fetch", fetch);
  return fetch;
}
const sent = (fetch: ReturnType<typeof mockPost>) => fetch.mock.calls.map(([url, init]) =>
  ({ url, method: init?.method, header: new Headers(init?.headers).get("X-Void-Foundry"), body: JSON.parse(String(init?.body)) }));

test("shows trigger, reason, options and awaiting resolution with three explicit buttons", () => {
  render(<EscalationPanel base={base} escalation={open} />);
  expect(screen.getByText(/ineffective correction/)).toBeTruthy();
  expect(screen.getByText(/still failing/)).toBeTruthy();
  expect(screen.getByText(/abandon · extend/)).toBeTruthy();
  expect(screen.getByText("Awaiting resolution")).toBeTruthy();
  expect(screen.getByRole("status", { name: "Escalation status" }).textContent).toBe("Awaiting resolution");
  expect(screen.getByRole("alert").textContent).toContain("still failing");
  expect(screen.getByRole("textbox", { name: "Resolution note" })).toBeTruthy();
  expect(screen.getByText(/Branch state: branch held/)).toBeTruthy();
  for (const name of ["Accept and hold", "Discard branch", "Resume with note"]) expect(screen.getByRole("button", { name })).toBeTruthy();
});

test("accept and hold posts the decision with the local header, then refetches", async () => {
  const fetch = mockPost();
  const onResolved = vi.fn();
  render(<EscalationPanel base={base} escalation={open} onResolved={onResolved} />);
  fireEvent.click(screen.getByRole("button", { name: "Accept and hold" }));
  await waitFor(() => expect(onResolved).toHaveBeenCalledTimes(1));
  expect(sent(fetch)).toEqual([{ url: `${base}/escalations/esc1/resolve`, method: "POST", header: "local",
    body: { decision: "accept_and_hold" } }]);
});

test("discard asks for confirmation: cancel sends nothing, accept discards", async () => {
  const fetch = mockPost();
  const confirm = vi.spyOn(window, "confirm").mockReturnValueOnce(false).mockReturnValueOnce(true);
  const onResolved = vi.fn();
  render(<EscalationPanel base={base} escalation={open} onResolved={onResolved} />);
  fireEvent.click(screen.getByRole("button", { name: "Discard branch" }));
  expect(fetch).not.toHaveBeenCalled();
  fireEvent.click(screen.getByRole("button", { name: "Discard branch" }));
  await waitFor(() => expect(onResolved).toHaveBeenCalled());
  expect(confirm).toHaveBeenCalledTimes(2);
  expect(sent(fetch)[0].body).toEqual({ decision: "discard" });
});

test("resume with note requires a note, then sends the trimmed note", async () => {
  const fetch = mockPost();
  const onResolved = vi.fn();
  render(<EscalationPanel base={base} escalation={open} onResolved={onResolved} />);
  fireEvent.click(screen.getByRole("button", { name: "Resume with note" }));
  expect(screen.getByText("Resume with note needs a note.")).toBeTruthy();
  expect(fetch).not.toHaveBeenCalled();
  fireEvent.change(screen.getByLabelText("Resolution note"), { target: { value: "  try the other approach  " } });
  fireEvent.click(screen.getByRole("button", { name: "Resume with note" }));
  await waitFor(() => expect(onResolved).toHaveBeenCalled());
  expect(sent(fetch)[0].body).toEqual({ decision: "resume_with_note", note: "try the other approach" });
});

test.each([
  ["resolved", "already resolved"],
  ["note", "needs a note"],
  ["secret", "the note looks like it contains a credential; remove it"],
])("409 %s shows a human message from the nested body and does not refetch", async (code, text) => {
  mockPost(409, { detail: { code, detail: "x" } });
  const onResolved = vi.fn();
  render(<EscalationPanel base={base} escalation={open} onResolved={onResolved} />);
  fireEvent.click(screen.getByRole("button", { name: "Accept and hold" }));
  expect((await screen.findAllByText(new RegExp(text, "i"))).length).toBeGreaterThan(0);
  expect(onResolved).not.toHaveBeenCalled();
});

test("404 reads as not found", async () => {
  mockPost(404, { detail: "Not Found" });
  render(<EscalationPanel base={base} escalation={open} />);
  fireEvent.click(screen.getByRole("button", { name: "Accept and hold" }));
  await screen.findByText("Not found.");
});

test("a resolved escalation shows resolution, note, resolver and no buttons", () => {
  render(<EscalationPanel base={base} escalation={{ ...open, resolution: "resume_with_note", note: "go on",
    resolved_by: "operator", resolved_at: "2026-12-16T10:00:00", branch: "resume_pending" }} />);
  expect(screen.getByText("Resolution: resume_with_note")).toBeTruthy();
  expect(screen.getByText("Note: go on")).toBeTruthy();
  expect(screen.getByText(/Resolved by operator/)).toBeTruthy();
  expect(screen.queryByRole("button")).toBeNull();
});

test("text is rendered as text, never as markup", () => {
  render(<EscalationPanel base={base} escalation={{ ...open, reason: "<img src=x onerror=alert(1)>" }} />);
  expect(document.querySelector("img")).toBeNull();
  expect(screen.getByText(/<img src=x/)).toBeTruthy();
});

test("double-click on Discard and on Accept sends one request each; a typed note is sent with any decision", async () => {
  const fetch = mockPost();
  vi.spyOn(window, "confirm").mockReturnValue(true);
  const { unmount } = render(<EscalationPanel base={base} escalation={open} />);
  const discard = screen.getByRole("button", { name: "Discard branch" });
  fireEvent.click(discard); fireEvent.click(discard);
  await waitFor(() => expect(fetch).toHaveBeenCalled());
  await new Promise(done => setTimeout(done, 20));
  expect(fetch).toHaveBeenCalledTimes(1);
  unmount();
  const second = mockPost();
  render(<EscalationPanel base={base} escalation={open} />);
  fireEvent.change(screen.getByLabelText("Resolution note"), { target: { value: "keep for later" } });
  fireEvent.click(screen.getByRole("button", { name: "Accept and hold" }));
  await waitFor(() => expect(second).toHaveBeenCalledTimes(1));
  expect(sent(second)[0].body).toEqual({ decision: "accept_and_hold", note: "keep for later" });
});
