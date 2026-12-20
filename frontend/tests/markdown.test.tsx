import { test, expect, afterEach } from "vitest";
import { render, screen, cleanup } from "@testing-library/react";
import Markdown from "../src/Markdown";

afterEach(cleanup);

test("markdown never injects HTML", () => {
  render(<Markdown text={"# Title\n\n<img src=x onerror=alert(1)>\n\n- **bold** `code` [S2]\n\n```js\nlet a = '<b>';\n```"} />);
  expect(document.querySelector("img")).toBeNull();
  expect(screen.getByText("<img src=x onerror=alert(1)>")).toBeTruthy();
  expect(screen.getByText("S2").className).toBe("cite");
  expect(screen.getByText("let a = '<b>';").tagName).toBe("CODE");
});
