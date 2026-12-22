import { afterEach, expect, test, vi } from "vitest";
import { cleanup, fireEvent, render, screen } from "@testing-library/react";
import { ApprovalCard } from "../src/session/Transcript";
import type { ApprovalItem } from "../src/session/timeline";

afterEach(cleanup);

const item = (details: Record<string, unknown>): ApprovalItem => ({
  kind: "approval", key: 1, id: "ap1", label: "mode change",
  details: { tool: "ExitPlanMode", to: "ask", plan: "# Plan\n\n- add tests\n- fix `taunt()`", ...details },
});

test("the plan card renders the plan as Markdown and Approve plan allows it", () => {
  const approve = vi.fn();
  render(<ApprovalCard item={item({})} approve={approve} busy={() => false} />);
  expect(screen.getByRole("heading", { name: "Approve this plan?" })).toBeTruthy();
  const plan = screen.getByRole("region", { name: "Proposed plan" });
  expect(plan.querySelectorAll("li").length).toBe(2);
  expect(plan.querySelector("code")?.textContent).toBe("taunt()");
  fireEvent.click(screen.getByRole("button", { name: "Approve plan" }));
  expect(approve).toHaveBeenCalledWith("ap1", "allow", undefined);
});

test("Keep planning denies and carries the optional note", () => {
  const approve = vi.fn();
  render(<ApprovalCard item={item({})} approve={approve} busy={() => false} />);
  fireEvent.click(screen.getByRole("button", { name: "Keep planning" }));
  expect(approve).toHaveBeenLastCalledWith("ap1", "deny", undefined);
  fireEvent.change(screen.getByLabelText("Note for Claude (optional)"), { target: { value: " cover edge cases " } });
  fireEvent.keyDown(screen.getByLabelText("Note for Claude (optional)"), { key: "a" }); // typing a letter in the note is not a shortcut
  expect(approve).toHaveBeenCalledTimes(1);
  fireEvent.click(screen.getByRole("button", { name: "Keep planning" }));
  expect(approve).toHaveBeenLastCalledWith("ap1", "deny", "cover edge cases");
});

test("a blocked plan shows the reason and cannot be approved", () => {
  const approve = vi.fn();
  render(<ApprovalCard item={item({ blocked: "mode is above the operator ceiling" })} approve={approve} busy={() => false} />);
  const button = screen.getByRole("button", { name: "Approve plan" }) as HTMLButtonElement;
  expect(button.disabled).toBe(true);
  expect(screen.getByRole("note").textContent).toContain("mode is above the operator ceiling");
  fireEvent.keyDown(screen.getByLabelText("Approval request"), { key: "a" });
  expect(approve).not.toHaveBeenCalled();
});

test("other approvals keep their three buttons", () => {
  const approve = vi.fn();
  render(<ApprovalCard item={{ kind: "approval", key: 2, id: "ap2", label: "command", details: { command: "pytest" } }} approve={approve} busy={() => false} />);
  fireEvent.click(screen.getByRole("button", { name: "Allow for session" }));
  expect(approve).toHaveBeenCalledWith("ap2", "allow_session");
});

test("a command approval names its environment on the card, and shows no such line without one", () => {
  const card = (details: Record<string, unknown>) => render(<ApprovalCard approve={() => {}} busy={() => false}
    item={{ kind: "approval", key: 3, id: "ap3", label: "command", details: { command: "pytest", ...details } }} />);
  const line = () => screen.queryByText(/^Environment:/, { selector: ".ss-text" });
  card({ environment: "remote-worker" });
  expect(line()?.textContent).toBe("Environment: remote-worker");
  expect(line()!.closest("details")).toBeNull();
  expect(line()!.previousElementSibling?.textContent).toBe("pytest");
  cleanup();
  card({});
  expect(line()).toBeNull();
});
