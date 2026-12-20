import { afterEach, beforeEach, expect, test, vi } from "vitest";
import { cleanup, fireEvent, render, screen } from "@testing-library/react";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { SessionScreen } from "../src/shell/SessionScreen";

vi.mock("../src/board/Board", () => ({ default: () => <p>Board</p> }));
vi.mock("../src/Workbench", () => ({ default: () => <p>Workbench</p> }));

// jsdom has no PointerEvent: a MouseEvent carries the coordinates and the button, which is all the handle reads.
class FakePointerEvent extends MouseEvent {
  pointerId: number;
  constructor(type: string, init: MouseEventInit & { pointerId?: number } = {}) { super(type, init); this.pointerId = init.pointerId ?? 1; }
}


const KEY = "vf.chatWidth";
function mount() {
  return render(<QueryClientProvider client={new QueryClient()}><SessionScreen projectId="p" /></QueryClientProvider>);
}
const handle = () => screen.getByRole("separator", { name: "Resize chat" });
const chat = () => screen.getByRole("region", { name: "Session" });
const screenEl = () => document.querySelector(".sh-screen") as HTMLElement;
const dock = () => screenEl().style.getPropertyValue("--dock");
const now = () => Number(handle().getAttribute("aria-valuenow"));
function size(width: number) { window.innerWidth = width; fireEvent(window, new Event("resize")); }
function drag(from: number, to: number) {
  fireEvent.pointerDown(handle(), { clientX: from, pointerId: 1, button: 0 });
  fireEvent.pointerMove(handle(), { clientX: to, pointerId: 1 });
  fireEvent.pointerUp(handle(), { clientX: to, pointerId: 1 });
}

beforeEach(() => {
  vi.stubGlobal("PointerEvent", FakePointerEvent);
  vi.stubGlobal("fetch", async () => ({ ok: true, json: async () => ({ sessions: [] }) }));
  localStorage.clear();
  localStorage.setItem("vf.sessions.hidden", "1"); // dock = chat + 24
  window.innerWidth = 1600; // max = min(900, 1120) = 900
  window.location.hash = "";
});
afterEach(() => { cleanup(); vi.unstubAllGlobals(); });

test("the handle is an accessible separator with limits and the default width", () => {
  mount();
  expect(handle().getAttribute("aria-orientation")).toBe("vertical");
  expect(handle().tabIndex).toBe(0);
  expect([now(), handle().getAttribute("aria-valuemin"), handle().getAttribute("aria-valuemax")]).toEqual([440, "320", "900"]);
  expect(chat().style.width).toBe(""); // the stylesheet default is untouched until the user resizes
  expect(dock()).toBe("");
});

test("dragging changes the width live and keeps --dock in sync", () => {
  mount();
  fireEvent.pointerDown(handle(), { clientX: 500, pointerId: 1, button: 0 });
  fireEvent.pointerMove(handle(), { clientX: 560, pointerId: 1 });
  expect(chat().style.width).toBe("500px");
  expect(dock()).toBe("524px");
  fireEvent.pointerUp(handle(), { clientX: 560, pointerId: 1 });
  fireEvent.pointerMove(handle(), { clientX: 900, pointerId: 1 }); // after release it no longer follows
  expect(chat().style.width).toBe("500px");
  expect(localStorage.getItem(KEY)).toBe("500");
});

test("the width is saved on release, not on every move", () => {
  mount();
  fireEvent.pointerDown(handle(), { clientX: 500, pointerId: 1, button: 0 });
  fireEvent.pointerMove(handle(), { clientX: 520, pointerId: 1 });
  fireEvent.pointerMove(handle(), { clientX: 540, pointerId: 1 });
  expect(chat().style.width).toBe("480px");
  expect(localStorage.getItem(KEY)).toBeNull();
  fireEvent.pointerUp(handle(), { clientX: 540, pointerId: 1 });
  expect(localStorage.getItem(KEY)).toBe("480");
});

test("with the sessions list shown the dock also clears the list", () => {
  localStorage.setItem("vf.sessions.hidden", "0");
  localStorage.setItem(KEY, "500");
  mount();
  expect(dock()).toBe("796px");
  expect(handle().getAttribute("aria-valuemax")).toBe("824"); // 70% of 1600 less the 296 px of list and gaps
});

test("showing the sessions list re-clamps the chat so the dock never overflows", () => {
  localStorage.setItem(KEY, "900");
  mount();
  expect(chat().style.width).toBe("900px");
  fireEvent.click(screen.getByRole("button", { name: "Show sessions" }));
  expect(chat().style.width).toBe("824px");
  expect(dock()).toBe("1120px");
  fireEvent.click(screen.getByRole("button", { name: "Hide sessions" }));
  expect(chat().style.width).toBe("900px");
});

test("dragging is clamped to 320 px and to the maximum", () => {
  mount();
  drag(500, -2000);
  expect(chat().style.width).toBe("320px");
  drag(500, 5000);
  expect(chat().style.width).toBe("900px");
  expect(dock()).toBe("924px");
});

test("keyboard: arrows move 16 px, Home and End jump to the limits, Enter resets", () => {
  mount();
  fireEvent.keyDown(handle(), { key: "ArrowRight" });
  expect(now()).toBe(456);
  fireEvent.keyDown(handle(), { key: "ArrowLeft" });
  fireEvent.keyDown(handle(), { key: "ArrowLeft" });
  expect(now()).toBe(424);
  fireEvent.keyDown(handle(), { key: "Home" });
  expect(now()).toBe(320);
  fireEvent.keyDown(handle(), { key: "ArrowLeft" });
  expect(now()).toBe(320);
  fireEvent.keyDown(handle(), { key: "End" });
  expect(now()).toBe(900);
  fireEvent.keyDown(handle(), { key: "Enter" });
  expect(now()).toBe(440);
  expect(chat().style.width).toBe("");
  expect(localStorage.getItem(KEY)).toBeNull();
});

test("double-click resets to the default", () => {
  mount();
  fireEvent.keyDown(handle(), { key: "End" });
  fireEvent.doubleClick(handle());
  expect(now()).toBe(440);
  expect(dock()).toBe("");
});

test("the width persists across a remount", () => {
  const first = mount();
  fireEvent.keyDown(handle(), { key: "End" });
  first.unmount();
  mount();
  expect(chat().style.width).toBe("900px");
  expect(now()).toBe(900);
});

test("a smaller window clamps the width again, and growing back restores it", () => {
  localStorage.setItem(KEY, "800");
  mount();
  expect(chat().style.width).toBe("800px");
  size(1000); // max = 700 - 24
  expect(chat().style.width).toBe("676px"); // 70% of 1000 less 24
  expect(handle().getAttribute("aria-valuemax")).toBe("676");
  expect(dock()).toBe("700px");
  size(1600);
  expect(chat().style.width).toBe("800px");
});
