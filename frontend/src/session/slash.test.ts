import { expect, test } from "vitest";
import { parseSlash } from "./slash";

const options = { models: [{ id: null, label: "Provider default" }, { id: "opus", label: "Opus" }, { id: "sonnet", label: "Sonnet" }], efforts: ["low", "high"], modes: ["plan", "ask"] };

test("plain text and unknown commands are messages", () => {
  expect(parseSlash("hello")).toEqual({ kind: "message" });
  expect(parseSlash("/compact")).toEqual({ kind: "message" });
  expect(parseSlash("/models opus")).toEqual({ kind: "message" });
});

test("/model takes an id or a label, case-insensitively, and default clears it", () => {
  expect(parseSlash("/model sonnet", options)).toEqual({ kind: "change", change: { model: "sonnet" } });
  expect(parseSlash("  /MODEL Opus ", options)).toEqual({ kind: "change", change: { model: "opus" } });
  expect(parseSlash("/model default", options)).toEqual({ kind: "change", change: { model: null } });
  expect(parseSlash("/model gpt", options).kind).toBe("error");
  expect(parseSlash("/model", options)).toEqual({ kind: "error", message: "/model needs a value" });
  expect(parseSlash("/model anything")).toEqual({ kind: "change", change: { model: "anything" } });
});

test("/effort and /mode accept only the offered values", () => {
  expect(parseSlash("/effort high", options)).toEqual({ kind: "change", change: { effort: "high" } });
  expect(parseSlash("/effort default", options)).toEqual({ kind: "change", change: { effort: null } });
  expect(parseSlash("/effort extreme", options).kind).toBe("error");
  expect(parseSlash("/mode ask", options)).toEqual({ kind: "change", change: { mode: "ask" } });
  expect(parseSlash("/mode auto", options).kind).toBe("error");
  expect(parseSlash("/mode auto")).toEqual({ kind: "change", change: { mode: "auto" } });
});
