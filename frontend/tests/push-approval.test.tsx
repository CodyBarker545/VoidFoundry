import { cleanup, fireEvent, render, screen } from "@testing-library/react";
import { afterEach, expect, test, vi } from "vitest";
import { ApprovalCard } from "../src/session/Transcript";

afterEach(cleanup);

const card = (details: Record<string, unknown>, approve = vi.fn()) => {
  render(<ApprovalCard item={{ kind: "approval", key: 1, id: "ap1", label: "command", details }} approve={approve} busy={() => false} />);
  return approve;
};
const buttons = () => screen.getAllByRole("button").map(button => button.textContent);

test("a push card asks about the push and offers no session button", () => {
  const approve = card({ command: "git push origin main", push: true });
  expect(screen.getByRole("heading", { name: "Allow push?" })).toBeTruthy();
  expect(screen.getByText("git push origin main")).toBeTruthy();
  expect(buttons()).toEqual(["Allow once", "Deny"]);
  fireEvent.click(screen.getByRole("button", { name: "Allow once" }));
  expect(approve).toHaveBeenCalledWith("ap1", "allow");
});

test("an ordinary command card is unchanged", () => {
  card({ command: "pytest -q" });
  expect(screen.getByRole("heading", { name: "Allow command?" })).toBeTruthy();
  expect(buttons()).toEqual(["Allow once", "Allow for session", "Deny"]);
});
