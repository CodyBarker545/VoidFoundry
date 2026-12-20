import { afterAll, beforeAll, beforeEach, expect, test, vi } from "vitest";
import { cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import App from "../src/App";

// One fake server for the file. Each test sets `next` to what preview/register should answer.
type Call = { path: string; headers: Record<string, string>; body: any };
const calls: Call[] = [];
let projects = [{ id: "p", name: "Demo", path: "demo", default: true, execution_enabled: true, description: "", technologies: [], specialties: [] }];
let preview: any, registerReply: { status: number; body: any };
// When set, a preview answer is held back until this promise resolves (for the stale-response test).
let gate: Promise<void> | null = null;
const ok = (data: unknown) => ({ ok: true, status: 200, json: async () => data });
const gitPreview = (over = {}) => ({ path: "D:\\X\\game", exists: true, is_dir: true, git: { present: true, branch: "main", clean: true },
  files: 12, refused_files: [], marker: "README.md", overlaps: [], protected: false, problems: [], token: "tok-1", ...over });

beforeAll(() => {
  vi.stubGlobal("fetch", async (url: string, init?: RequestInit) => {
    const [path] = url.split("?");
    if (path === "/api/health") return ok({ status: "online", database: "ok" });
    if (path === "/api/providers") return ok([]);
    if (path === "/api/workspace") return ok({ agents: [], chat_available: false, projects });
    // The app opens on Projects without the chat backend, which reads the project readiness.
    if (path.endsWith("/readiness")) return ok({ state: "not_ready", level: 0, execution_enabled: false, can_activate: false, items: [], activations: [] });
    if (path === "/api/projects/templates") return ok([{ name: "python-library", description: "A Python package." }]);
    if (init?.method === "POST") {
      calls.push({ path, headers: init.headers as Record<string, string>, body: JSON.parse(String(init.body)) });
      if (path === "/api/projects/register/preview") {
        const answer = ok(preview);
        if (gate) await gate;
        return answer;
      }
      if (path === "/api/projects/register") {
        const r = registerReply;
        if (r.status === 200) projects = [...projects, { id: "new1", name: r.body.name, path: "x", default: false, execution_enabled: true, description: "", technologies: [], specialties: [] }];
        return { ok: r.status === 200, status: r.status, json: async () => r.body };
      }
    }
    throw new Error("Unexpected request " + url);
  });
});
beforeEach(() => { cleanup(); calls.length = 0; localStorage.clear(); projects = projects.slice(0, 1);
  registerReply = { status: 200, body: { id: "new1", name: "Game" } }; preview = gitPreview(); gate = null; });
afterAll(() => { cleanup(); vi.unstubAllGlobals(); });

async function open(tab: "Link folder" | "New project") {
  render(<QueryClientProvider client={new QueryClient()}><App /></QueryClientProvider>);
  // One header button only; it opens the dialog on the Link folder tab.
  const header = await screen.findByRole("button", { name: "New project" });
  expect(screen.queryByRole("button", { name: "Link folder" })).toBeNull();
  expect(screen.getAllByRole("button", { name: "New project" })).toHaveLength(1);
  fireEvent.click(header);
  const dlg = await screen.findByRole("dialog", { name: "Add a project" });
  expect(screen.getByRole("tab", { name: "Link folder" }).getAttribute("aria-selected")).toBe("true");
  expect(screen.getAllByRole("tab").map(t => t.textContent)).toEqual(["Link folder", "New project"]);
  if (tab === "New project") fireEvent.click(screen.getByRole("tab", { name: "New project" }));
  return dlg;
}
const type = (label: string, value: string) => fireEvent.change(screen.getByLabelText(label), { target: { value } });

test("link: defaults, exact preview and add bodies with the guard header, git facts, and the switcher selects the new project", async () => {
  const dlg = await open("Link folder");
  // The work switch is on and both providers are checked by default.
  expect((screen.getByLabelText("Let Claude / Codex work in this project") as HTMLInputElement).checked).toBe(true);
  expect((screen.getByLabelText("Claude") as HTMLInputElement).checked).toBe(true);
  expect((screen.getByLabelText("Codex") as HTMLInputElement).checked).toBe(true);
  expect((screen.getByRole("button", { name: "Preview" }) as HTMLButtonElement).disabled).toBe(true);
  type("Folder path", "D:\\X\\game");
  expect((screen.getByLabelText("Project name") as HTMLInputElement).value).toBe("game"); // defaults to the folder name
  type("Project name", "Game");
  await screen.findByRole("option", { name: "python-library" });
  type("Template (optional)", "python-library");
  fireEvent.click(screen.getByRole("button", { name: "Preview" }));
  await within(dlg).findByText("Git repository on branch main, clean");
  expect(within(dlg).getByText("12 files")).toBeTruthy();
  expect(calls[0].path).toBe("/api/projects/register/preview");
  expect(calls[0].headers["X-Void-Foundry"]).toBe("local");
  expect(calls[0].body).toEqual({ mode: "link", name: "Game", path: "D:\\X\\game", init_git: false, execution: true,
    providers: ["claude", "codex"], template: "python-library", confirmed: false });
  // Add needs the confirm checkbox.
  const add = screen.getByRole("button", { name: "Add project" }) as HTMLButtonElement;
  expect(add.disabled).toBe(true);
  fireEvent.click(screen.getByLabelText(/I confirm adding this project/));
  expect(add.disabled).toBe(false);
  fireEvent.click(add);
  await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
  expect(calls[1].path).toBe("/api/projects/register");
  expect(calls[1].headers["X-Void-Foundry"]).toBe("local");
  // Register carries the token of the preview the person confirmed.
  expect(calls[1].body).toEqual({ ...calls[0].body, confirmed: true, preview_token: "tok-1" });
  const picker = await screen.findByLabelText("Active project") as HTMLSelectElement;
  await waitFor(() => expect(picker.value).toBe("new1"));
  expect(localStorage.getItem("vf.project")).toBe("new1");
});

test("no Git: the Git checkbox gates Add and init_git follows it", async () => {
  preview = gitPreview({ git: null, marker: "README.md", problems: ["no_git"] });
  const dlg = await open("Link folder");
  type("Folder path", "D:\\X\\plain");
  fireEvent.click(screen.getByRole("button", { name: "Preview" }));
  await within(dlg).findByText("No Git yet");
  const add = screen.getByRole("button", { name: "Add project" }) as HTMLButtonElement;
  fireEvent.click(screen.getByLabelText(/I confirm adding this project/));
  expect(add.disabled).toBe(true); // confirm alone is not enough
  expect(add.disabled).toBe(true);
  // Ticking Git setup re-runs the preview with init_git true and clears the confirmation.
  fireEvent.click(screen.getByLabelText("Set up Git and save the current files as a first commit"));
  await waitFor(() => expect(calls.length).toBe(2));
  expect(calls[1].path).toBe("/api/projects/register/preview");
  expect(calls[1].body.init_git).toBe(true);
  await within(dlg).findByText("No Git yet");
  expect((screen.getByLabelText("Set up Git and save the current files as a first commit") as HTMLInputElement).checked).toBe(true);
  expect(add.disabled).toBe(true);
  fireEvent.click(screen.getByLabelText(/I confirm adding this project/));
  expect(add.disabled).toBe(false);
  fireEvent.click(add);
  await waitFor(() => expect(calls.length).toBe(3));
  expect(calls[2].path).toBe("/api/projects/register");
  expect(calls[2].body.init_git).toBe(true);
  expect(calls[0].body.init_git).toBe(false);
});

test("new project: body, folder defaults to the slug, and a changed field makes the preview stale", async () => {
  preview = gitPreview({ exists: false, git: null, files: 1, problems: [] });
  const dlg = await open("New project");
  type("Project name", "My Cool Game");
  type("Parent folder", "D:\\Projects");
  expect((screen.getByLabelText("Folder name") as HTMLInputElement).value).toBe("my-cool-game");
  fireEvent.click(screen.getByLabelText("Let Claude / Codex work in this project")); // off
  fireEvent.click(screen.getByLabelText("Codex")); // Claude only
  fireEvent.click(screen.getByRole("button", { name: "Preview" }));
  await within(dlg).findByText("A new folder with its own Git history will be created");
  expect(calls[0].body).toEqual({ mode: "new", name: "My Cool Game", parent: "D:\\Projects", folder: "my-cool-game",
    init_git: true, execution: false, providers: ["claude"], confirmed: false });
  type("Parent folder", "D:\\Other");
  expect(screen.queryByRole("button", { name: "Add project" })).toBeNull();
  expect(screen.getByRole("button", { name: "Preview" })).toBeTruthy();
});

test("new: an existing folder blocks, and an unknown error code shows the server text", async () => {
  preview = gitPreview({ exists: true, git: null, problems: ["exists"] });
  const dlg = await open("New project");
  type("Project name", "Taken"); type("Parent folder", "D:\\Projects");
  fireEvent.click(screen.getByRole("button", { name: "Preview" }));
  await within(dlg).findByText("A folder with that name already exists there.");
  expect((screen.getByRole("button", { name: "Add project" }) as HTMLButtonElement).disabled).toBe(true);
  preview = gitPreview({ exists: false, git: null, problems: [] });
  registerReply = { status: 422, body: { detail: { code: "brand_new", detail: "Server says no." } } };
  fireEvent.click(screen.getByRole("button", { name: "Preview again" }));
  await waitFor(() => expect(screen.queryByText("A folder with that name already exists there.")).toBeNull());
  fireEvent.click(await screen.findByLabelText(/I confirm adding this project/));
  fireEvent.click(screen.getByRole("button", { name: "Add project" }));
  expect((await screen.findByRole("alert")).textContent).toBe("Server says no.");
});

test("refused files and problems are shown in words and block Add", async () => {
  preview = gitPreview({ git: null, refused_files: ["secrets/.env", "big.bin"], overlaps: ["D:\\SoftwareEng\\VoidFoundry"],
    problems: ["no_git", "refused_files", "overlap", "foundry_checkout", "too_large", "weird_code"] });
  const dlg = await open("Link folder");
  type("Folder path", "D:\\X\\bad");
  fireEvent.click(screen.getByRole("button", { name: "Preview" }));
  const refused = await within(dlg).findByRole("list", { name: "Refused files" });
  expect(within(refused).getAllByRole("listitem").map(li => li.textContent)).toEqual(["secrets/.env", "big.bin"]);
  expect(within(dlg).getByText("That folder overlaps Void Foundry, its workspace folder, or another project.")).toBeTruthy();
  expect(within(dlg).getByText("The folder cannot be added (weird_code).")).toBeTruthy();
  expect(within(dlg).getByText("This folder is a copy of Void Foundry's own code (or a shallow clone of it) and cannot be added as a project. Use a full clone.")).toBeTruthy();
  expect(within(dlg).getByText("This folder has too much data to check (over 512 MB of files). Pick a smaller folder or add a .gitignore for large files.")).toBeTruthy();
  // The visible label names the input even though it has a placeholder.
  expect((screen.getByRole("textbox", { name: "Folder path" }) as HTMLInputElement).id).toBe("ap-path");
  expect(screen.queryByRole("button", { name: "Add project" })).toBeTruthy();
  expect((screen.getByRole("button", { name: "Add project" }) as HTMLButtonElement).disabled).toBe(true);
  expect(screen.queryByLabelText(/I confirm adding this project/)).toBeNull();
});

test("a register refusal is announced with its files; Esc closes the dialog and focus stays inside", async () => {
  registerReply = { status: 409, body: { detail: { code: "refused_files", detail: "refused", files: ["a.pem"] } } };
  await open("Link folder");
  type("Folder path", "D:\\X\\game");
  fireEvent.click(screen.getByRole("button", { name: "Preview" }));
  await screen.findByText("Git repository on branch main, clean");
  fireEvent.click(screen.getByLabelText(/I confirm adding this project/));
  fireEvent.click(screen.getByRole("button", { name: "Add project" }));
  const alert = await screen.findByText("Some files look like secrets or are too large to save in a first commit.");
  expect(alert.getAttribute("role")).toBe("alert");
  expect(within(screen.getByRole("dialog")).getByRole("list", { name: "Refused files" }).textContent).toBe("a.pem");
  expect(screen.getByRole("dialog").getAttribute("aria-modal")).toBe("true");
  // Tab from the last control wraps to the first.
  const cancel = screen.getByRole("button", { name: "Cancel" });
  cancel.focus();
  fireEvent.keyDown(cancel, { key: "Tab" });
  expect(screen.getByRole("dialog").contains(document.activeElement)).toBe(true);
  expect(document.activeElement).not.toBe(cancel);
  fireEvent.keyDown(screen.getByRole("dialog"), { key: "Escape" });
  expect(screen.queryByRole("dialog")).toBeNull();
});

test("a slow preview for an earlier folder is dropped, and Add sends the token of the preview it confirmed", async () => {
  let release: () => void = () => {};
  gate = new Promise<void>(r => { release = r; });
  preview = gitPreview({ path: "D:\\A", token: "tok-A" });
  const dlg = await open("Link folder");
  type("Folder path", "D:\\A");
  fireEvent.click(screen.getByRole("button", { name: "Preview" }));
  await waitFor(() => expect(calls.length).toBe(1));
  // The person edits the path to B while A's answer is still in flight; then A's answer arrives.
  type("Folder path", "D:\\B");
  gate = null;
  release();
  await new Promise(r => setTimeout(r, 20));
  expect(within(dlg).queryByRole("region", { name: "Preview" })).toBeNull();
  expect(screen.queryByRole("button", { name: "Add project" })).toBeNull();
  expect((screen.getByRole("button", { name: "Preview" }) as HTMLButtonElement).disabled).toBe(false);
  preview = gitPreview({ path: "D:\\B", token: "tok-B" });
  fireEvent.click(screen.getByRole("button", { name: "Preview" }));
  await within(dlg).findByText("D:\\B");
  fireEvent.click(screen.getByLabelText(/I confirm adding this project/));
  fireEvent.click(screen.getByRole("button", { name: "Add project" }));
  await waitFor(() => expect(calls.length).toBe(3));
  expect(calls[2].body).toMatchObject({ path: "D:\\B", confirmed: true, preview_token: "tok-B" });
});

test("Escape returns focus to the header button, and an unknown Git status reads as unknown", async () => {
  preview = gitPreview({ git: { present: true, branch: "main", clean: null } });
  render(<QueryClientProvider client={new QueryClient()}><App /></QueryClientProvider>);
  const header = await screen.findByRole("button", { name: "New project" });
  header.focus();
  fireEvent.click(header);
  const dlg = await screen.findByRole("dialog", { name: "Add a project" });
  expect(dlg.contains(document.activeElement)).toBe(true);
  type("Folder path", "D:\\X\\game");
  fireEvent.click(screen.getByRole("button", { name: "Preview" }));
  await within(dlg).findByText("Git repository on branch main, status unknown");
  expect(within(dlg).queryByText(/uncommitted/)).toBeNull();
  fireEvent.keyDown(dlg, { key: "Escape" });
  expect(screen.queryByRole("dialog")).toBeNull();
  expect(document.activeElement).toBe(header);
});
