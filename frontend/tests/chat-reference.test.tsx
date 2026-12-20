import { afterAll, afterEach, beforeAll, beforeEach, expect, test, vi } from "vitest";
import { cleanup, configure, fireEvent, render, screen, waitFor } from "@testing-library/react";
import Workbench from "../src/Workbench";
import { ITEM_DRAG_TYPE, ReferenceProvider, useReferenceBridge, type BoardReference, type ReferenceBridge } from "../src/shell/reference";

// A board card dropped on the chat composer (or sent from its button) puts a reference in the message and,
// for an image card, attaches the picture through the composer's own attachment path. The board side is in board-drop.test.tsx.
// Under a loaded whole-suite run the default 1 s wait is too tight.
configure({ asyncUtilTimeout: 5000 });
vi.setConfig({ testTimeout: 20_000 });

const base = "/api/projects/synthetic/sessions";
const path = base + "/session";
const uploads: { media_type: string; name?: string }[] = [];
let bridge: ReferenceBridge | null = null;
const Probe = () => { bridge = useReferenceBridge(); return null; };

const row = { id: "session", state: "active", outcome: null, error: null, branch: "vf/session", provider: "mock", model: "fixture", effort: "high",
  mode: "ask", turns: 0, images: true, running: false, interruptible: false, telemetry: {}, turn_telemetry: {} };
const result = (data: unknown) => ({ ok: true, status: 200, json: async () => data });

beforeAll(() => {
  let n = 0;
  URL.createObjectURL = () => "blob:thumb-" + ++n;
  URL.revokeObjectURL = () => {};
  vi.stubGlobal("fetch", async (url: string, init?: RequestInit) => {
    const [target] = url.split("?");
    const method = init?.method ?? "GET";
    if (target === base && method === "GET") return result({ sessions: [row], enabled: true,
      providers: [{ id: "mock", name: "Mock", efforts: ["high"], models: [{ id: "fixture", modes: ["ask"] }] }] });
    if (target === path) return result(row);
    if (target === path + "/events") return result({ events: [] });
    if (target === path + "/tree") return result({ entries: [] });
    if (target === path + "/attachments" && method === "POST") {
      const body = JSON.parse(String(init!.body));
      uploads.push(body);
      return { ok: true, status: 201, json: async () => ({ attachment_id: "att-" + uploads.length, sha256: "f".repeat(64), media_type: body.media_type, width: 1, height: 1, bytes: 4 }) };
    }
    if (target.startsWith(path + "/attachments/")) return { ok: true, status: 200, blob: async () => new Blob([new Uint8Array([1])], { type: "image/png" }) };
    throw new Error("Unexpected request " + method + " " + url);
  });
});
afterAll(() => vi.unstubAllGlobals());
beforeEach(() => { uploads.length = 0; sessionStorage.setItem("vf.workbench.session.synthetic", "session"); });
afterEach(() => cleanup());

const picture = (name: string) => new File([new Uint8Array([137, 80, 78, 71])], name, { type: "image/png" });
const text = (value: string): BoardReference => ({ text: value });
const withImage = (value: string, name: string): BoardReference => ({ text: value, image: async () => picture(name) });

async function mount() {
  render(<ReferenceProvider><Probe /><Workbench projectId="synthetic" onBack={() => {}} /></ReferenceProvider>);
  const box = await screen.findByRole("textbox", { name: "Message" }) as HTMLTextAreaElement;
  await waitFor(() => expect(bridge?.addReference).toBeTruthy());
  return box;
}
const dropCard = (box: HTMLElement, id: string) => {
  const target = box.closest("form")!;
  // The composer takes the drag only when it is a card (the default drop would otherwise be refused).
  const accepted = !fireEvent.dragOver(target, { dataTransfer: { types: [ITEM_DRAG_TYPE] } });
  fireEvent.drop(target, { dataTransfer: { types: [ITEM_DRAG_TYPE], getData: (k: string) => (k === ITEM_DRAG_TYPE ? id : ""), files: [] } });
  return accepted;
};

test("dropping a card on the composer inserts its reference at the cursor, with spacing", async () => {
  const box = await mount();
  const cards: Record<string, BoardReference> = { a: text("[Board: Plan — note]"), b: text("[Board: Main — src/main.ts, turn 4]") };
  bridge!.resolve = (id) => cards[id] ?? null;
  fireEvent.change(box, { target: { value: "Please check and fix" } });
  box.focus();
  box.setSelectionRange(12, 12); // after "check"
  expect(dropCard(box, "a")).toBe(true);
  await waitFor(() => expect(box.value).toBe("Please check [Board: Plan — note] and fix"));
  // Not focused: the reference goes at the end.
  box.blur();
  dropCard(box, "b");
  await waitFor(() => expect(box.value).toBe("Please check [Board: Plan — note] and fix [Board: Main — src/main.ts, turn 4] "));
  // A card the board no longer knows changes nothing.
  dropCard(box, "gone");
  await new Promise((r) => setTimeout(r, 100));
  expect(box.value).toContain("fix [Board: Main");
  expect(uploads).toHaveLength(0);
});

test("an image card also attaches its picture through the composer's upload path", async () => {
  const box = await mount();
  bridge!.resolve = () => withImage("[Board: Shot — out/shot.png, turn 5]", "shot.png");
  dropCard(box, "img");
  await waitFor(() => expect(box.value).toBe("[Board: Shot — out/shot.png, turn 5] "));
  await screen.findByAltText("shot.png");
  expect(uploads).toEqual([expect.objectContaining({ media_type: "image/png", name: "shot.png" })]);
});

test("at the 4-image limit the text goes in, the picture does not, and a notice says why", async () => {
  const box = await mount();
  for (const name of ["1.png", "2.png", "3.png", "4.png"]) {
    bridge!.addReference!("", picture(name));
    await screen.findByAltText(name);
  }
  bridge!.addReference!("[Board: Fifth — five.png, turn 1]", picture("5.png"));
  await waitFor(() => expect(box.value).toContain("[Board: Fifth — five.png, turn 1]"));
  expect((await screen.findByRole("alert")).textContent).toBe("At most 4 images can be attached to one message.");
  expect(uploads).toHaveLength(4);
  expect(screen.queryByAltText("5.png")).toBeNull();
});

test("a session that takes no images still gets the reference text, with a notice", async () => {
  vi.stubGlobal("fetch", async (url: string) => {
    const [target] = url.split("?");
    if (target === base) return result({ sessions: [{ ...row, images: false }], enabled: true, providers: [] });
    if (target === path) return result({ ...row, images: false });
    if (target === path + "/events") return result({ events: [] });
    if (target === path + "/tree") return result({ entries: [] });
    throw new Error("Unexpected request " + url);
  });
  const box = await mount();
  bridge!.addReference!("[Board: Shot — shot.png]", picture("shot.png"));
  await waitFor(() => expect(box.value).toBe("[Board: Shot — shot.png] "));
  expect((await screen.findByRole("alert")).textContent).toBe("This session's provider does not accept images, so only the reference was added.");
});
