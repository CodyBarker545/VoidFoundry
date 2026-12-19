// Client for the per-session board API (T-DIR-3 contract). Every call carries the local guard header.
export type ItemKind = "model" | "image" | "code" | "diff" | "document" | "note";
export type Viewport = { x: number; y: number; zoom: number };
export type ItemContent = {
  text?: string; language?: string; path?: string; revision?: string; previous?: string | null; deleted?: boolean;
};
export type BoardItem = {
  id: string; kind: ItemKind; title: string; origin: "human" | "agent" | "auto";
  source: { turn?: number | null; prompt?: string | null; path?: string | null; revision?: string | null };
  content: ItemContent;
  x: number; y: number; width: number; height: number; z: number; hidden: boolean;
  created_at: string; updated_at: string;
};
export type BoardData = { scene: unknown[]; viewport: Viewport | null; revision: number; items: BoardItem[] };
export type ItemPatch = Partial<Pick<BoardItem, "x" | "y" | "width" | "height" | "z" | "hidden" | "title">>;
export type NewItem = {
  kind: ItemKind; title: string; content: ItemContent; x: number; y: number; width: number; height: number;
};

const HEADERS = { "X-Void-Foundry": "local" };
const JSON_HEADERS = { ...HEADERS, "Content-Type": "application/json" };

export class StaleBoard extends Error {
  constructor() { super("stale"); }
}

export class TooLarge extends Error {
  constructor() { super("too_large"); }
}

export const boardUrl = (projectId: string, sessionId: string) =>
  `/api/projects/${encodeURIComponent(projectId)}/sessions/${encodeURIComponent(sessionId)}/board`;

/** Where a file-backed item's bytes come from (served from T-DIR-4 onward). */
export function itemFileUrl(item: BoardItem, projectId: string, sessionId: string) {
  const base = `/api/projects/${encodeURIComponent(projectId)}/sessions/${encodeURIComponent(sessionId)}/files`;
  return `${base}?path=${encodeURIComponent(item.content.path ?? "")}&revision=${encodeURIComponent(item.content.revision ?? "")}`;
}
/** The unified diff of one file between two revisions the session recorded; no previous revision means the file was added. */
export const FROM_NOTHING = "empty";
export function itemDiffUrl(item: BoardItem, projectId: string, sessionId: string) {
  const base = `/api/projects/${encodeURIComponent(projectId)}/sessions/${encodeURIComponent(sessionId)}/files/diff`;
  return `${base}?path=${encodeURIComponent(item.content.path ?? "")}&from=${encodeURIComponent(item.content.previous ?? FROM_NOTHING)}&to=${encodeURIComponent(item.content.revision ?? "")}`;
}
export const isFileBacked = (item: BoardItem) => typeof item.content.path === "string";

async function ok(r: Response) {
  if (!r.ok) throw new Error(`Board request failed (${r.status})`);
  return r;
}

export async function loadBoard(projectId: string, sessionId: string): Promise<BoardData> {
  const r = await ok(await fetch(boardUrl(projectId, sessionId), { headers: HEADERS }));
  return (await r.json()) as BoardData;
}

// keepalive lets a request outlive the page, but browsers cap such bodies at 64 KiB: above 60 KiB it is best effort.
const KEEPALIVE_MAX = 60 * 1024;

export async function saveScene(projectId: string, sessionId: string,
  body: { scene: unknown[]; viewport: Viewport | null; revision: number }, keepalive = false): Promise<number> {
  const text = JSON.stringify(body);
  const r = await fetch(boardUrl(projectId, sessionId) + "/scene",
    { method: "PUT", headers: JSON_HEADERS, body: text,
      ...(keepalive && new TextEncoder().encode(text).length < KEEPALIVE_MAX ? { keepalive: true } : {}) });
  if (r.status === 409) throw new StaleBoard();
  if (r.status === 413) throw new TooLarge();
  await ok(r);
  return ((await r.json()) as { revision: number }).revision;
}

export async function patchItem(projectId: string, sessionId: string, id: string, patch: ItemPatch, keepalive = false): Promise<BoardItem> {
  const r = await ok(await fetch(boardUrl(projectId, sessionId) + "/items/" + encodeURIComponent(id),
    { method: "PATCH", headers: JSON_HEADERS, body: JSON.stringify(patch), ...(keepalive ? { keepalive: true } : {}) }));
  return (await r.json()) as BoardItem;
}

export async function createItem(projectId: string, sessionId: string, item: NewItem): Promise<BoardItem> {
  const r = await ok(await fetch(boardUrl(projectId, sessionId) + "/items",
    { method: "POST", headers: JSON_HEADERS, body: JSON.stringify(item) }));
  return (await r.json()) as BoardItem;
}
