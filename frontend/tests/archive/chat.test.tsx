import { test, expect, vi, afterEach } from "vitest";
import { render, screen, fireEvent, cleanup, waitFor, within } from "@testing-library/react";
import { QueryClientProvider, QueryClient } from "@tanstack/react-query";
import Chat from "../../src/archive/main-chat/Chat";
import Markdown from "../../src/Markdown";

afterEach(() => { cleanup(); vi.unstubAllGlobals(); });

const team = {
  orchestrator: { name: "Orchestrator", mission: "Coordinate", preferred_provider: "claude" },
  vfx_engineer: { name: "VFX Engineer", mission: "Effects", preferred_provider: "codex" },
  gameplay_engineer: { name: "Gameplay Engineer", mission: "Rules", preferred_provider: "codex" },
};
const task = (key: string, role: string, title: string, deps: string[] = []) => ({
  key, role, title, description: title + " details", dependencies: deps,
  deliverables: ["d"], acceptance: [title + " accepted"], validation: ["v"] });
const v1 = { objective: "Nigel taunt", tasks: [task("rules", "gameplay_engineer", "Taunt rules"),
  task("vfx", "vfx_engineer", "Shockwave", ["rules"])], unresolved_decisions: ["Radius"], required_approvals: [] };

function server() {
  const calls: { url: string; method: string; body?: unknown }[] = [];
  let messages: unknown[] = [];
  let plan: unknown = null;
  vi.stubGlobal("fetch", async (url: string, init?: RequestInit) => {
    const method = init?.method ?? "GET";
    const body = init?.body ? JSON.parse(String(init.body)) : undefined;
    calls.push({ url, method, body });
    const reply = (data: unknown, ok = true, status = 200) => ({ ok, status, json: async () => data,
      text: async () => (typeof data === "string" ? data : JSON.stringify(data)) });
    if (url.endsWith("/chat") && method === "GET") return reply({ team, conversations: [{ id: "c1", title: "New conversation", archived: false, revision: 1 }],
      permissions: { conversation: true, planning: true, agent_execution: false, apply_changes: false },
      providers: [{ name: "claude", real: true, default: true, model: null }, { name: "mock", real: false, default: false }], budget: 3 });
    if (url.endsWith("/chat/c1") && method === "GET") return reply({ id: "c1", title: messages.length ? "Plan Nigel" : "New conversation",
      archived: false, revision: 1 + messages.length, messages, plan, active: null });
    if (url.endsWith("/chat/c1/messages") && method === "POST") {
      messages = [{ id: "u1", role: "user", content: body.text, status: "complete", meta: { intent: body.intent } },
        { id: "a1", role: "assistant", content: "", status: "streaming", meta: { provider: "claude" } }];
      return reply({ id: "c1", revision: 3, active: "a1" });
    }
    if (url.endsWith("/messages/a1/stream")) {
      plan = { id: "p", current_version: 1, approvals: { rules: "pending", vfx: "pending", plan: "pending" },
        mandatory_approvals: ["Operator approval"], versions: [{ version: 1, body: v1, changes: null, message_id: "a1" }] };
      messages = [messages[0], { id: "a1", role: "assistant", content: "Here is a **plan** [S1].", status: "complete",
        meta: { provider: "claude", model: "claude-test", usage: { output_tokens: 9 },
          sources: [{ id: "S1", kind: "document", source: "docs/abilities.md", heading: "# Nigel", authority: "T1", digest: "abcdef123456" }],
          plan: { version: 1, changes: null } } }];
      return reply([
        JSON.stringify({ type: "status", status: "streaming", provider: "claude", model: "claude-test" }),
        JSON.stringify({ type: "delta", text: "Here is a " }),
        JSON.stringify({ type: "delta", text: "**plan** [S1]." }),
        JSON.stringify({ type: "done", message: messages[1] }),
      ].join("\n"));
    }
    if (url.endsWith("/plan/approve-all")) {
      plan = { ...(plan as object), approvals: { rules: "approved", vfx: "approved", plan: "approved" } };
      return reply({ plan, run_id: null, problems: [] });
    }
    if (url.endsWith("/plan/approve")) {
      plan = { ...(plan as object), approvals: { rules: "approved", vfx: "pending", plan: "pending" } };
      return reply(plan);
    }
    return reply({ detail: "Not permitted for this project" }, false, 403);
  });
  return calls;
}

test("sends, streams, renders grounded answer, plan and assignments", async () => {
  const calls = server();
  render(<QueryClientProvider client={new QueryClient()}><Chat project={{ id: "p1", name: "Demo", path: "x" }} /></QueryClientProvider>);
  fireEvent.click(await screen.findByText("New conversation", { selector: "button[title]" }));
  const box = await screen.findByLabelText("Message");
  expect(screen.getByText(/AI conversation on/)).toBeTruthy();
  expect(screen.getByText(/Agent execution off/)).toBeTruthy();
  fireEvent.change(screen.getByLabelText("Intent"), { target: { value: "plan" } });
  fireEvent.change(box, { target: { value: "Implement Nigel's taunt" } });
  fireEvent.keyDown(box, { key: "Enter" });
  await screen.findByLabelText("Development plan version 1");
  const post = calls.find(c => c.url.endsWith("/messages") && c.method === "POST")!;
  expect(post.body).toMatchObject({ text: "Implement Nigel's taunt", intent: "plan", provider: "claude", revision: 1 });
  expect(screen.getByText("plan", { selector: "strong" })).toBeTruthy();
  expect(screen.getByText(/docs\/abilities.md/)).toBeTruthy();
  expect(screen.getByText(/Orchestrator · claude · claude-test/)).toBeTruthy();
  const assignments = screen.getByLabelText("Agent assignments");
  expect(within(assignments).getByText("VFX Engineer")).toBeTruthy();
  expect(within(assignments).getByText("Gameplay Engineer")).toBeTruthy();
  expect(screen.getByText("Radius")).toBeTruthy();
  fireEvent.click(screen.getAllByText("Approve task")[0]);
  await waitFor(() => expect(screen.getAllByText("approved").length).toBe(1));
  expect(calls.some(c => c.url.endsWith("/plan/approve") && (c.body as { target: string }).target === "rules")).toBe(true);
  // One action approves the plan and every remaining task (execution is off here, so no run).
  expect(screen.queryByText("Approve all and run")).toBeNull();
  fireEvent.click(screen.getByText("Approve plan and all tasks"));
  await waitFor(() => expect(screen.getAllByText("approved").length).toBe(2));  // both tasks
  expect(screen.getByText("Plan approved")).toBeTruthy();
  expect(calls.find(c => c.url.endsWith("/plan/approve-all"))?.body).toEqual({ version: 1, run: false });
  expect(screen.queryByText("Approve plan and all tasks")).toBeNull();
});

test("renames inline without native prompts and opens panels", async () => {
  const prompt = vi.fn();
  vi.stubGlobal("prompt", prompt);
  server();
  render(<QueryClientProvider client={new QueryClient()}><Chat project={{ id: "p1", name: "Demo", path: "x" }} /></QueryClientProvider>);
  fireEvent.click(await screen.findByText("New conversation", { selector: "button[title]" }));
  fireEvent.click(await screen.findByText("Rename"));
  expect(screen.getByLabelText("Conversation title")).toBeTruthy();
  fireEvent.click(screen.getByText("Project team · 3"));
  expect(screen.getByRole("complementary", { name: "Project team" })).toBeTruthy();
  expect(prompt).not.toHaveBeenCalled();
});

test("markdown never injects HTML", () => {
  render(<Markdown text={"# Title\n\n<img src=x onerror=alert(1)>\n\n- **bold** `code` [S2]\n\n```js\nlet a = '<b>';\n```"} />);
  expect(document.querySelector("img")).toBeNull();
  expect(screen.getByText("<img src=x onerror=alert(1)>")).toBeTruthy();
  expect(screen.getByText("S2").className).toBe("cite");
  expect(screen.getByText("let a = '<b>';").tagName).toBe("CODE");
});
