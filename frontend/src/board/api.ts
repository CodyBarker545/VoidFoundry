// Client for the per-session board API (T-DIR-3 contract). Every call carries the local guard header.
export type ItemKind = "model" | "image" | "code" | "diff" | "document" | "note" | "compare";
export type Viewport = { x: number; y: number; zoom: number };
export type CompareSide = { path: string; revision: string };
export type ItemContent = {
  text?: string; language?: string; path?: string; revision?: string; previous?: string | null; deleted?: boolean;
  // Upload-backed items (a file the human dropped on the board; stored by Foundry, not in the project).
  upload?: string; media_type?: string; name?: string; bytes?: number;
  // Compare items (a before/after pair the agent posted).
  before?: CompareSide; after?: CompareSide; before_from?: "now" | "session_start";
};
export type BoardItem = {
  id: string; kind: ItemKind; title: string; origin: "human" | "agent" | "auto";
  source: { turn?: number | null; prompt?: string | null; path?: string | null; revision?: string | null };
  content: ItemContent;
  x: number; y: number; width: number; height: number; z: number; hidden: boolean;
  created_at: string; updated_at: string;
  /** Closed items are left out of the board response; the field is only a guard. */
  closed?: boolean;
};
export type BoardData = { scene: unknown[]; viewport: Viewport | null; revision: number; items: BoardItem[]; closed_count?: number };
export type ClosedRow = { id: string; kind: ItemKind; title: string; origin: BoardItem["origin"]; source: BoardItem["source"]; closed_at: string | null };
export type ItemPatch = Partial<Pick<BoardItem, "x" | "y" | "width" | "height" | "z" | "hidden" | "title" | "closed">> & {
  /** A note's new text (notes only; at most NOTE_MAX characters). */
  text?: string;
};
export const NOTE_MAX = 20000;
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

const sessionUrl = (projectId: string, sessionId: string) =>
  `/api/projects/${encodeURIComponent(projectId)}/sessions/${encodeURIComponent(sessionId)}`;

/** Where a file-backed item's bytes come from: an upload's own route, or the session's file route at a revision. */
export function itemFileUrl(item: BoardItem, projectId: string, sessionId: string) {
  if (typeof item.content.upload === "string") return `${boardUrl(projectId, sessionId)}/uploads/${encodeURIComponent(item.content.upload)}`;
  const base = `/api/projects/${encodeURIComponent(projectId)}/sessions/${encodeURIComponent(sessionId)}/files`;
  return `${base}?path=${encodeURIComponent(item.content.path ?? "")}&revision=${encodeURIComponent(item.content.revision ?? "")}`;
}
/** The unified diff of one file between two revisions the session recorded; no previous revision means the file was added (from= is sent empty). */
export function itemDiffUrl(item: BoardItem, projectId: string, sessionId: string) {
  const base = `/api/projects/${encodeURIComponent(projectId)}/sessions/${encodeURIComponent(sessionId)}/files/diff`;
  return `${base}?path=${encodeURIComponent(item.content.path ?? "")}&from=${encodeURIComponent(item.content.previous ?? "")}&to=${encodeURIComponent(item.content.revision ?? "")}`;
}
/** The two file URLs of a compare item (each side at its own revision). */
export function compareUrls(item: BoardItem, projectId: string, sessionId: string) {
  const { before, after } = item.content;
  if (!before || !after) return null;
  const side = (s: CompareSide) => `${sessionUrl(projectId, sessionId)}/files?path=${encodeURIComponent(s.path)}&revision=${encodeURIComponent(s.revision)}`;
  return { before: side(before), after: side(after) };
}
/** Made from a file: a project file at a revision, or an upload. */
export const isFileBacked = (item: BoardItem) => typeof item.content.path === "string" || typeof item.content.upload === "string";
export const isProjectFile = (item: BoardItem) => typeof item.content.path === "string";
/** The name a card is known by in chat and tooltips: the project path, the upload's file name, or the after side of a comparison. */
export const itemPath = (item: BoardItem) => item.content.path ?? item.content.name ?? item.content.after?.path;
/** "Posted by agent" and the turn badge apply to what the server or the agent made. */
export const isAgentPost = (item: BoardItem) => item.origin === "agent";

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

/** The session's closed cards (newest first, no content), for the Closed list. */
export async function loadClosed(projectId: string, sessionId: string): Promise<ClosedRow[]> {
  const r = await ok(await fetch(boardUrl(projectId, sessionId) + "/closed", { headers: HEADERS }));
  return ((await r.json()) as { items: ClosedRow[] }).items;
}

export async function createItem(projectId: string, sessionId: string, item: NewItem): Promise<BoardItem> {
  const r = await ok(await fetch(boardUrl(projectId, sessionId) + "/items",
    { method: "POST", headers: JSON_HEADERS, body: JSON.stringify(item) }));
  return (await r.json()) as BoardItem;
}

export class UploadRefused extends Error {
  constructor(public status: number, message: string) { super(message); }
}
const UPLOAD_MESSAGES: Record<number, string> = {
  413: "is too large (at most 25 MiB).",
  415: "is not a type the board can show (images, .glb models, PDF and .docx files, .md and .txt files, and common code files).",
  409: "was not added: this board already has the most uploads it can hold.",
};

/** Upload one dropped file as a board item at scene position x, y. The server decides the type from the bytes. */
export const OLD_DOC = "Old .doc files can't be shown; save it as .docx";

export async function uploadFile(projectId: string, sessionId: string, file: File, x: number, y: number): Promise<BoardItem> {
  if (/\.doc$/i.test(file.name)) throw new UploadRefused(415, `${file.name}: ${OLD_DOC}`);
  const form = new FormData();
  form.append("file", file, file.name);
  form.append("x", String(Math.round(x)));
  form.append("y", String(Math.round(y)));
  // No Content-Type: the browser adds the multipart boundary.
  const r = await fetch(boardUrl(projectId, sessionId) + "/uploads", { method: "POST", headers: HEADERS, body: form });
  if (!r.ok) {
    if (r.status === 415 && (await r.json().catch(() => null))?.detail === "old_doc") throw new UploadRefused(415, `${file.name}: ${OLD_DOC}`);
    throw new UploadRefused(r.status, `${file.name} ${UPLOAD_MESSAGES[r.status] ?? "could not be uploaded."}`);
  }
  return (await r.json()) as BoardItem;
}

// Item history (T-DIR-6 contract): the versions of a file across this session's turns, and the same path in other sessions.
export type HistoryStatus = "added" | "changed" | "deleted" | "start";
export type HistoryVersion = {
  revision: string; previous: string | null; status: HistoryStatus; turn: number | null; prompt: string | null; at: string | null; current: boolean;
};
export type HistoryOrigin = { by: "human" | "agent" | "auto"; turn: number | null; prompt: string | null; at: string | null };
export type OtherSession = {
  session_id: string; provider: string; model: string | null; started_at: string | null;
  changes: { turn: number; prompt: string | null; status: "added" | "changed" | "deleted" }[];
};
export type ItemHistory = {
  item_id: string; path: string | null; versions: HistoryVersion[]; origin: HistoryOrigin; other_sessions: OtherSession[]; truncated: boolean;
};

export const historyUrl = (projectId: string, sessionId: string, itemId: string) =>
  `${boardUrl(projectId, sessionId)}/items/${encodeURIComponent(itemId)}/history`;
/** The file at one revision the session recorded. */
export const revisionUrl = (projectId: string, sessionId: string, path: string, revision: string) =>
  `${sessionUrl(projectId, sessionId)}/files?path=${encodeURIComponent(path)}&revision=${encodeURIComponent(revision)}`;
/** The diff between two revisions; an empty `from` means the file was added. */
export const revisionDiffUrl = (projectId: string, sessionId: string, path: string, from: string | null, to: string) =>
  `${sessionUrl(projectId, sessionId)}/files/diff?path=${encodeURIComponent(path)}&from=${encodeURIComponent(from ?? "")}&to=${encodeURIComponent(to)}`;

export async function loadHistory(projectId: string, sessionId: string, itemId: string, signal?: AbortSignal): Promise<ItemHistory> {
  const r = await ok(await fetch(historyUrl(projectId, sessionId, itemId), { headers: HEADERS, signal }));
  return (await r.json()) as ItemHistory;
}
