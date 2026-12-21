import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { cleanup, fireEvent, render, screen } from "@testing-library/react";
import { afterEach, expect, test, vi } from "vitest";
import { KnowledgePage } from "../src/Knowledge";

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
  localStorage.clear();
});

const mount = (view: React.ReactNode) =>
  render(<QueryClientProvider client={new QueryClient()}>{view}</QueryClientProvider>);
const ok = (data: unknown) => ({ ok: true, json: async () => data });

function mockSearch(reply: () => unknown) {
  const fetch = vi.fn(async (url: string, init?: RequestInit) => {
    expect(url).toBe("/api/projects/p/chat/knowledge/search");
    expect(init?.method).toBe("POST");
    expect(new Headers(init?.headers).get("X-Void-Foundry")).toBe("local");
    return reply();
  });
  vi.stubGlobal("fetch", fetch);
  return fetch;
}
const box = () => screen.getByLabelText("Search knowledge");

test("does not search until submit, then sends the query once", async () => {
  const fetch = mockSearch(() => ok({ results: [{ source: "docs/a.md", heading: "Intro", excerpt: "<b>hello</b> world", score: 1.5 }] }));
  const { container } = mount(<KnowledgePage projectId="p" />);
  fireEvent.change(box(), { target: { value: "h" } });
  fireEvent.change(box(), { target: { value: "hello" } });
  expect(fetch).not.toHaveBeenCalled();
  fireEvent.submit(box().closest("form")!);
  expect(await screen.findByText("docs/a.md")).toBeTruthy();
  expect(fetch).toHaveBeenCalledTimes(1);
  expect(JSON.parse(fetch.mock.calls[0][1]!.body as string)).toEqual({ title: "hello" });
  expect(screen.getByText("<b>hello</b> world")).toBeTruthy();
  expect(container.querySelector("b")).toBeNull();
  expect(screen.getByText(/score 1.5/)).toBeTruthy();
});

test("empty results and error state with retry", async () => {
  let calls = 0;
  mockSearch(() => ++calls === 1 ? { ok: false, status: 500, json: async () => ({}) } : ok({ results: [] }));
  mount(<KnowledgePage projectId="p" />);
  fireEvent.change(box(), { target: { value: "zzz" } });
  fireEvent.submit(box().closest("form")!);
  expect((await screen.findByRole("alert")).textContent).toContain("Search unavailable");
  fireEvent.click(screen.getByRole("button", { name: "Retry" }));
  expect(await screen.findByText(/No results for "zzz"/)).toBeTruthy();
});

test("shows loading while searching", async () => {
  mockSearch(() => new Promise(() => {}));
  mount(<KnowledgePage projectId="p" />);
  fireEvent.change(box(), { target: { value: "x" } });
  fireEvent.submit(box().closest("form")!);
  expect(await screen.findByRole("status")).toBeTruthy();
});
