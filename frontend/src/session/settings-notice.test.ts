import { expect, test } from "vitest";
import { timeline } from "./timeline";

test("a settings change reads as a notice in the chat", () => {
  const turns = timeline([{ sequence: 1, kind: "settings.changed", data: { model: "sonnet", effort: "high", mode: "ask" } }]);
  expect(turns[0].items[0]).toMatchObject({ kind: "notice", text: "Switched to Sonnet · high effort · Ask mode" });
  const cleared = timeline([{ sequence: 2, kind: "settings.changed", data: { model: null, effort: null, mode: "plan" } }]);
  expect(cleared[0].items[0]).toMatchObject({ text: "Switched to the default model · Plan mode" });
});
