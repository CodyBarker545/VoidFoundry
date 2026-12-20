import { expect, test } from "vitest";
import { formatMoney, formatNumber } from "../src/session/Usage";

test("money has two decimals, four below one cent; numbers get thousands separators", () => {
  expect(formatMoney(0.24116079999999998)).toBe("$0.24");
  expect(formatMoney(0.004)).toBe("$0.0040");
  expect(formatMoney(0)).toBe("$0.00");
  expect(formatNumber(26714)).toBe("26,714");
});
