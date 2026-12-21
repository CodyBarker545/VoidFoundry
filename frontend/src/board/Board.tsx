// The session board: an Excalidraw whiteboard whose item cards are our own viewers, saved per session.
import "./assets";
import { useCallback, useEffect, useMemo, useReducer, useRef, useState } from "react";
import {
  CaptureUpdateAction, convertToExcalidrawElements, Excalidraw, MainMenu, viewportCoordsToSceneCoords,
} from "@excalidraw/excalidraw";
import "@excalidraw/excalidraw/index.css";
import type { AppState, ExcalidrawImperativeAPI } from "@excalidraw/excalidraw/types";
import type { ExcalidrawElement, NonDeleted, ExcalidrawEmbeddableElement } from "@excalidraw/excalidraw/element/types";
import { Archive, Eye, PencilRuler, Plus, X } from "lucide-react";
import {
  compareUrls as itemCompareUrls, createItem, itemDiffUrl, itemFileUrl, isFileBacked, isProjectFile, itemPath, loadBoard, loadClosed, patchItem,
  saveScene, StaleBoard, TooLarge, UploadRefused, uploadFile,
  type BoardData, type BoardItem, type ClosedRow, type ItemPatch, type Viewport,
} from "./api";
import { deliver, referenceText, useReferenceBridge, type BoardReference } from "../shell/reference";
import { documentType, EnlargedItem, ItemCard, KIND_ICON, LayerMenu, type LayerOp } from "./viewers";
import { HistoryLayout } from "./History";
import "./board.css";

export const SCHEME = "foundry://item/";
const SAVE_ITEM_MS = 400;
const SAVE_SCENE_MS = 800;
const GEOMETRY = ["x", "y", "width", "height"] as const;

const itemIdOf = (link: string | null | undefined) => (link?.startsWith(SCHEME) ? link.slice(SCHEME.length) : null);
const isCard = (el: { link?: string | null }) => itemIdOf(el.link) !== null;
type Box = { x: number; y: number; width: number; height: number };
/** The parts of `card` (in its own coordinates, as [x, y, w, h]) that no box in `above` covers, as a clip-path; "path" pieces are disjoint. */
export function coveredBy(card: Box, above: Box[]): number[][] {
  return above.map((a) => {
    const x1 = Math.max(card.x, a.x) - card.x, y1 = Math.max(card.y, a.y) - card.y;
    const x2 = Math.min(card.x + card.width, a.x + a.width) - card.x, y2 = Math.min(card.y + card.height, a.y + a.height) - card.y;
    return x2 > x1 && y2 > y1 ? [x1, y1, x2 - x1, y2 - y1] : null;
  }).filter((r): r is number[] => r !== null);
}
export function clipPath(width: number, height: number, holes: number[][]): string {
  let pieces: number[][] = [[0, 0, width, height]];
  for (const [hx, hy, hw, hh] of holes) {
    pieces = pieces.flatMap(([x, y, w, h]) => {
      const ix1 = Math.max(x, hx), iy1 = Math.max(y, hy), ix2 = Math.min(x + w, hx + hw), iy2 = Math.min(y + h, hy + hh);
      if (ix2 <= ix1 || iy2 <= iy1) return [[x, y, w, h]];
      return [[x, y, w, iy1 - y], [x, iy2, w, y + h - iy2], [x, iy1, ix1 - x, iy2 - iy1], [ix2, iy1, x + w - ix2, iy2 - iy1]].filter((p) => p[2] > 0 && p[3] > 0);
    });
  }
  const d = pieces.map(([x, y, w, h]) => `M${x} ${y}h${w}v${h}h${-w}z`).join("") || "M0 0z";
  return `path("${d}")`;
}
const elementId = (itemId: string) => "item-" + itemId;
const POLL_MS = 4000;
const FRESH_MS = 3000;
export const MAX_DROP = 10; // files uploaded from one drop
const TOAST_MS = 8000;
const UNDO_MS = 6000; // how long "Closed <title>" offers Undo
const STAGGER = 24; // each further file of a drop sits this far down and right of the one before
export type Filter = "all" | "files" | "notes";
const FILTERS: [Filter, string][] = [["all", "All"], ["files", "Files"], ["notes", "Notes"]];
/** Local view filter (not saved): Files = items made from files, Notes = everything else. */
const passes = (item: BoardItem, filter: Filter) => filter === "all" || (filter === "files") === (isFileBacked(item) || item.kind === "compare");
const hasFiles = (e: { dataTransfer: DataTransfer | null }) => Array.from(e.dataTransfer?.types ?? []).includes("Files");

/** Excalidraw's skeleton API has no embeddable shortcut: build a rectangle and retype it. */
function cardElement(item: BoardItem): ExcalidrawElement {
  const [rect] = convertToExcalidrawElements([{
    type: "rectangle", id: elementId(item.id), x: item.x, y: item.y, width: item.width, height: item.height,
    strokeColor: "#3a3848", backgroundColor: "transparent", strokeWidth: 1, roughness: 0,
  }]);
  return { ...rect, type: "embeddable", link: SCHEME + item.id, roundness: null } as ExcalidrawElement;
}

const byOrder = (a: BoardItem, b: BoardItem) => a.z - b.z || a.created_at.localeCompare(b.created_at);

/** A minimized card is just its header bar: the smallest height the server accepts. */
export const MIN_HEIGHT = 40;
const RESTORE_HEIGHT = 240; // when the height from before minimizing is not known
const restoreKey = (sessionId: string) => "vf.board.restore." + sessionId;
function readRestore(sessionId: string): Record<string, number> {
  try { return JSON.parse(localStorage.getItem(restoreKey(sessionId)) ?? "{}") as Record<string, number>; } catch { return {}; }
}
function writeRestore(sessionId: string, map: Record<string, number>) {
  try { localStorage.setItem(restoreKey(sessionId), JSON.stringify(map)); } catch { /* a full or blocked store only loses the remembered height */ }
}
export const isMinimized = (item: Pick<BoardItem, "height">) => item.height <= MIN_HEIGHT;

/**
 * Card elements take the stack positions the cards already hold, in layer (z) order; drawings keep their own slots.
 * Returns the same array when nothing moves. Excalidraw paints, and lays out its card overlays, in array order.
 */
function orderByZ(list: readonly ExcalidrawElement[], items: ReadonlyMap<string, BoardItem>): readonly ExcalidrawElement[] {
  const slots: number[] = [];
  const cards: ExcalidrawElement[] = [];
  list.forEach((el, i) => { if (isCard(el)) { slots.push(i); cards.push(el); } });
  const itemOf = (el: ExcalidrawElement) => items.get(itemIdOf(el.link) ?? "");
  const sorted = [...cards].sort((a, b) => {
    const ia = itemOf(a), ib = itemOf(b);
    return ia && ib ? byOrder(ia, ib) : (ia ? 1 : 0) - (ib ? 1 : 0);
  });
  if (sorted.every((el, i) => el === cards[i])) return list;
  const out = [...list];
  slots.forEach((slot, i) => { out[slot] = sorted[i]; });
  return out;
}

/** The grid behind the board follows the board's scroll and zoom: CSS variables on one element, no React render. */
function paintGrid(el: HTMLElement | null, s: { scrollX: number; scrollY: number; zoom: { value: number } }, last: { current: string }) {
  if (!el) return;
  const z = s.zoom.value;
  const key = s.scrollX + "|" + s.scrollY + "|" + z;
  if (key === last.current) return;
  last.current = key;
  el.style.setProperty("--bd-z", String(z));
  el.style.setProperty("--bd-sx", s.scrollX * z + "px");
  el.style.setProperty("--bd-sy", s.scrollY * z + "px");
  el.style.setProperty("--bd-minor", String(Math.min(1, Math.max(0, (z - 0.3) / 0.5)))); // fine lines fade out when zoomed far out
}
const prefersStill = () => typeof window !== "undefined" && !!window.matchMedia?.("(prefers-reduced-motion: reduce)").matches;
const viewportOf = (s: Pick<AppState, "scrollX" | "scrollY" | "zoom">): Viewport => ({ x: s.scrollX, y: s.scrollY, zoom: s.zoom.value });

type Drawing = Pick<ExcalidrawElement, "id" | "version" | "versionNonce" | "index">;

/** Apply this tab's changes since its last save to the server's latest scene. */
function mergeDrawings<T extends Drawing>(base: readonly T[], local: readonly T[], remote: readonly T[]): readonly T[] {
  if (base === remote) return local;
  const previous = new Map(base.map((el) => [el.id, el]));
  const current = new Map(remote.map((el) => [el.id, el]));
  const localIds = new Set(local.map((el) => el.id));
  const additions = remote.filter((el) => !previous.has(el.id) && !localIds.has(el.id));
  const merged = local.flatMap((el) => {
    const old = previous.get(el.id);
    if (!old || old.version !== el.version || old.versionNonce !== el.versionNonce || old.index !== el.index) return [el];
    const updated = current.get(el.id);
    return updated ? [updated] : [];
  });
  return [...additions, ...merged];
}

function Scene({ projectId, sessionId, data, reload, live, refresh }: {
  projectId: string; sessionId: string; data: BoardData; reload: () => Promise<BoardData>; live: boolean; refresh: number;
}) {
  const [api, setApi] = useState<ExcalidrawImperativeAPI | null>(null);
  const [toolsOpen, setToolsOpen] = useState(false);
  const apiRef = useRef<ExcalidrawImperativeAPI | null>(null);
  const items = useRef(new Map<string, BoardItem>(data.items.filter((i) => !i.closed).map((i) => [i.id, i])));
  const localAdded = useRef(new Map<string, number>()); // protect cards created while a refresh was in flight
  const mutations = useRef({ active: 0, generation: 0 });
  const reopening = useRef(new Set<string>());
  const boardReads = useRef({ next: 0, applied: 0, scene: { revision: data.revision, elements: data.scene as ExcalidrawElement[] } });
  const [{ count: closedCount, open: closedOpen }, setClosedView] = useState({ count: data.closed_count ?? 0, open: false });
  const closedRequest = useRef(0);
  const [closedRefresh, refreshClosed] = useReducer((n: number) => n + 1, 0);
  const [closedRows, setClosedRows] = useState<ClosedRow[] | null>(null);
  const [closedFailed, setClosedFailed] = useState(false);
  useEffect(() => {
    if (!closedOpen) return;
    const request = ++closedRequest.current;
    const current = () => closedRequest.current === request;
    setClosedFailed(false);
    void loadClosed(projectId, sessionId).then(
      (rows) => { if (current()) setClosedRows(rows); },
      () => { if (current()) setClosedFailed(true); },
    );
    return () => { if (current()) closedRequest.current++; };
  }, [closedOpen, closedRefresh, projectId, sessionId]);
  const [tick, bump] = useReducer((n: number) => n + 1, 0);
  const [filter, setFilter] = useState<Filter>("all");
  const filterRef = useRef<Filter>("all");
  // The view: has the first fit shown a card, and where was the view when we last placed it (to tell if the user moved it).
  const fitted = useRef(!!data.viewport);
  const viewMark = useRef<string | null>(null);
  const placeRef = useRef<{ fit: () => void; reveal: (ids: string[]) => void }>({ fit: () => {}, reveal: () => {} });
  const [fresh, setFresh] = useState<ReadonlySet<string>>(new Set());
  const [enlargedId, setEnlargedId] = useState<string | null>(null);
  const [historyOpen, setHistoryOpen] = useState(false);
  const [note, setNote] = useState<string | null>(null);
  const [hiddenOpen, setHiddenOpen] = useState(false);
  const [problem, setProblem] = useState("");
  const [uploading, setUploading] = useState(0);
  const [toasts, setToasts] = useState<{ id: number; text: string; undo?: () => void }[]>([]);
  const toastId = useRef(0);
  const bridge = useReferenceBridge();

  // Pending saves.
  const patches = useRef(new Map<string, { patch: ItemPatch; timer: ReturnType<typeof setTimeout> }>());
  const itemWrites = useRef(new Map<string, Promise<BoardItem>>());
  const sceneTimer = useRef<ReturnType<typeof setTimeout> | null>(null);
  const latest = useRef<{ scene: readonly ExcalidrawElement[]; viewport: Viewport } | null>(null);
  const saved = useRef({ revision: data.revision, scene: structuredClone(data.scene) as readonly ExcalidrawElement[] });
  const localBase = useRef(saved.current.scene);
  const signature = useRef<string | null>(null);
  const chain = useRef<Promise<void>>(Promise.resolve());
  const leaving = useRef(false); // set by flush: the scene save may outlive the page (keepalive)

  const fail = useCallback((what: string) => setProblem(`${what} could not be saved. Your latest change may be lost.`), []);

  const writeItem = useCallback((id: string, patch: ItemPatch, keepalive = false, immediate = false) => {
    // On pagehide the in-flight write may never finish, so the latest patch goes out now (it may race that write).
    const previous = immediate ? undefined : itemWrites.current.get(id);
    const send = () => patchItem(projectId, sessionId, id, patch, keepalive);
    const write = previous ? previous.then(send, send) : send();
    itemWrites.current.set(id, write);
    const clear = () => { if (itemWrites.current.get(id) === write) itemWrites.current.delete(id); };
    void write.then(clear, clear);
    return write;
  }, [projectId, sessionId]);

  const sendPatch = useCallback((id: string, keepalive = false, immediate = false) => {
    const pending = patches.current.get(id);
    if (!pending) return;
    clearTimeout(pending.timer);
    patches.current.delete(id);
    writeItem(id, pending.patch, keepalive, immediate).catch(() => fail("The item"));
  }, [writeItem, fail]);

  const queuePatch = useCallback((id: string, patch: ItemPatch) => {
    const pending = patches.current.get(id);
    if (pending) clearTimeout(pending.timer);
    const timer = setTimeout(() => sendPatch(id), SAVE_ITEM_MS);
    patches.current.set(id, { patch: { ...pending?.patch, ...patch }, timer });
  }, [sendPatch]);

  /** Save local edits and rebase once if another tab saved first. */
  const writeScene = useCallback(async () => {
    if (!latest.current) return;
    // Excalidraw may update its element objects in place while a request is in flight.
    const mine = structuredClone(latest.current);
    latest.current = null;
    const keepalive = leaving.current;
    leaving.current = false;
    const put = async (edit: typeof mine, remote: typeof saved.current, keep = false) => {
      const scene = mergeDrawings(localBase.current, edit.scene, remote.scene);
      const revision = await saveScene(projectId, sessionId, { scene: [...scene], viewport: edit.viewport, revision: remote.revision }, keep);
      saved.current = { revision, scene };
      localBase.current = edit.scene;
    };
    try {
      await put(mine, saved.current, keepalive);
    } catch (error) {
      if (error instanceof TooLarge) return setProblem("Board too large to save; remove some drawings.");
      if (!(error instanceof StaleBoard)) return fail("The drawing");
      try {
        const { revision, elements } = await readBoard();
        // Take what we send out of the queue before waiting, so a change made during the save is not discarded.
        const again = latest.current ? structuredClone(latest.current) : mine;
        latest.current = null;
        await put(again, { revision, scene: elements });
      } catch (again) {
        if (again instanceof TooLarge) setProblem("Board too large to save; remove some drawings.");
        else fail("The drawing");
      }
    }
  }, [projectId, sessionId, reload, fail]); // eslint-disable-line react-hooks/exhaustive-deps

  const sendScene = useCallback(() => {
    if (sceneTimer.current) clearTimeout(sceneTimer.current);
    sceneTimer.current = null;
    chain.current = chain.current.then(writeScene);
  }, [writeScene]);

  const flush = useCallback((immediate = false) => {
    [...patches.current.keys()].forEach((id) => sendPatch(id, true, immediate));
    if (latest.current) { leaving.current = true; sendScene(); }
  }, [sendPatch, sendScene]);

  // Switching sessions (the panel remounts this board) and leaving the page both flush first.
  useEffect(() => {
    const leave = () => flush(true);
    window.addEventListener("pagehide", leave);
    return () => { window.removeEventListener("pagehide", leave); flush(); };
  }, [flush]);

  /** Make the scene's item cards match the items: add new ones, delete hidden ones, restore shown ones. */
  function applyItems(undoable = true) {
    const board = apiRef.current;
    if (!board) return;
    const current = board.getSceneElementsIncludingDeleted();
    const known = new Set<string>();
    let changed = false;
    const next = current.map((el) => {
      const id = itemIdOf(el.link);
      const item = id ? items.current.get(id) : undefined;
      if (!item) {
        // A card whose item is gone (closed) leaves the scene; nothing else removes it.
        if (!id || el.isDeleted) return el;
        changed = true;
        return { ...el, isDeleted: true, version: el.version + 1, versionNonce: Math.floor(Math.random() * 2 ** 31) } as ExcalidrawElement;
      }
      known.add(item.id);
      const gone = item.hidden || !passes(item, filterRef.current);
      const same = el.isDeleted === gone && GEOMETRY.every((k) => el[k] === item[k]);
      if (same) return el;
      changed = true;
      return { ...el, isDeleted: gone, x: item.x, y: item.y, width: item.width, height: item.height,
        version: el.version + 1, versionNonce: Math.floor(Math.random() * 2 ** 31) } as ExcalidrawElement;
    });
    const fresh = [...items.current.values()].filter((i) => !i.hidden && passes(i, filterRef.current) && !known.has(i.id)).sort(byOrder).map(cardElement);
    const merged = [...fresh, ...next];
    const ordered = orderByZ(merged, items.current);
    if (!changed && !fresh.length && ordered === merged) return;
    // A filter or a refresh is not the user's edit: keep it out of undo. Only the user's own hide/show stays undoable.
    board.updateScene({ elements: [...ordered], captureUpdate: undoable ? CaptureUpdateAction.IMMEDIATELY : CaptureUpdateAction.NEVER });
  }

  const mounted = useRef(true);
  const polling = useRef(false);
  const again = useRef(false);

  function setClosedCount(update: (count: number) => number) {
    setClosedView((view) => {
      const count = update(view.count);
      return { count, open: count > 0 && view.open };
    });
  }

  // Polls and scene-conflict reads share ordering. A read overlapping a card mutation may report its old state.
  async function readBoard() {
    const started = Date.now();
    const reads = boardReads.current;
    const request = ++reads.next;
    const { active, generation } = mutations.current;
    const snapshot = await reload();
    // Scene reads are monotonic by revision, independent of the card mutation guards.
    if (snapshot.revision > reads.scene.revision) reads.scene = { revision: snapshot.revision, elements: snapshot.scene as ExcalidrawElement[] };
    if (!mounted.current || request < reads.applied || active || generation !== mutations.current.generation) return reads.scene;
    reads.applied = request;

    if (typeof snapshot.closed_count === "number") {
      const count = snapshot.closed_count;
      setClosedCount(() => count);
    }
    const added: string[] = [];
    let changed = false;
    const open = snapshot.items.filter((i) => !i.closed);
    const listed = new Set(open.map((i) => i.id));
    for (const id of items.current.keys()) {
      if (listed.has(id) || (localAdded.current.get(id) ?? 0) >= started) continue;
      items.current.delete(id);
      changed = true;
    }
    for (const next of open) {
      const have = items.current.get(next.id);
      if (!have) { items.current.set(next.id, next); changed = true; if (next.origin !== "human") added.push(next.id); continue; }
      if (have.title !== next.title || JSON.stringify(have.content) !== JSON.stringify(next.content)
        || JSON.stringify(have.source) !== JSON.stringify(next.source)) {
        items.current.set(next.id, { ...have, title: next.title, content: next.content, source: next.source });
        changed = true;
      }
    }
    if (!changed) return reads.scene;
    applyItems(false);
    bump();
    // The first cards of a board that started empty get the first fit; later ones are brought into view unless the user moved the view.
    if (!fitted.current && [...items.current.values()].some((i) => !i.hidden)) setTimeout(() => placeRef.current.fit(), 50);
    else if (added.length) placeRef.current.reveal(added);
    if (added.length) {
      setFresh((s) => new Set([...s, ...added]));
      setTimeout(() => mounted.current && setFresh((s) => new Set([...s].filter((id) => !added.includes(id)))), FRESH_MS);
    }
    return reads.scene;
  }

  const pollOnce = useCallback(async () => {
    if (polling.current) { again.current = true; return; }
    polling.current = true;
    try {
      await readBoard();
    } catch { /* the next tick tries again */ } finally {
      polling.current = false;
      if (again.current && mounted.current) { again.current = false; void pollOnce(); }
    }
  }, [reload]); // eslint-disable-line react-hooks/exhaustive-deps

  useEffect(() => { mounted.current = true; return () => { mounted.current = false; }; }, []);
  useEffect(() => {
    if (!live) return;
    const visible = () => document.visibilityState === "visible";
    const timer = setInterval(() => { if (visible()) void pollOnce(); }, POLL_MS);
    const onVisible = () => { if (visible()) void pollOnce(); };
    document.addEventListener("visibilitychange", onVisible);
    return () => { clearInterval(timer); document.removeEventListener("visibilitychange", onVisible); };
  }, [live, pollOnce]);
  // The chat saw a board post, a checkpoint or the end of a turn (any provider): read now instead of waiting for the next tick.
  const refreshed = useRef(refresh);
  useEffect(() => {
    if (refreshed.current !== refresh) { refreshed.current = refresh; void pollOnce(); }
  }, [refresh, pollOnce]);
  // When the session ends, one last read picks up what its final turn produced.
  const wasLive = useRef(live);
  useEffect(() => {
    if (wasLive.current && !live) void pollOnce();
    wasLive.current = live;
  }, [live, pollOnce]);

  useEffect(() => { filterRef.current = filter; applyItems(false); bump(); }, [filter]); // eslint-disable-line react-hooks/exhaustive-deps

  /** Close a card: it leaves the board at once; "Closed <title>" offers Undo for a few seconds. */
  function closeItem(id: string) {
    const item = items.current.get(id);
    if (!item) return;
    const pending = patches.current.get(id);
    if (pending) { clearTimeout(pending.timer); patches.current.delete(id); } // its changes ride along with the close
    items.current.delete(id);
    setClosedCount((n) => n + 1);
    setEnlargedId((cur) => (cur === id ? null : cur));
    applyItems(false);
    bump();
    mutations.current.active++;
    mutations.current.generation++;
    const done = writeItem(id, { ...pending?.patch, closed: true }).then(() => true, () => false);
    const toastKey = ++toastId.current;
    const dismiss = () => setToasts((list) => list.filter((t) => t.id !== toastKey));
    setToasts((list) => [...list, { id: toastKey, text: `Closed ${item.title}`, undo: () => {
      dismiss();
      void reopen(item, done);
    } }]);
    setTimeout(() => mounted.current && dismiss(), UNDO_MS);
    void done.then((ok) => {
      mutations.current.active--;
      if (!mounted.current) return;
      reloadClosed();
      if (ok) return;
      dismiss();
      items.current.set(id, item);
      setClosedCount((n) => Math.max(0, n - 1));
      applyItems(false);
      bump();
      if (pending) queuePatch(id, pending.patch);
      toast(`${item.title} could not be closed.`);
    });
  }

  function reloadClosed() {
    closedRequest.current++;
    refreshClosed();
  }

  function toggleClosed() {
    closedRequest.current++;
    if (!closedOpen) {
      setClosedRows(null);
      setClosedFailed(false);
    }
    setClosedView((view) => ({ ...view, open: view.count > 0 && !view.open }));
  }

  async function reopen(row: Pick<ClosedRow, "id" | "title">, close?: Promise<boolean>) {
    const { id, title } = row;
    if (items.current.has(id) || reopening.current.has(id)) return;
    reopening.current.add(id);
    mutations.current.active++;
    mutations.current.generation++;
    bump();
    try {
      if (close && (!(await close) || !mounted.current)) return;
      const back = await writeItem(id, { closed: false });
      if (!mounted.current) return;
      items.current.set(id, { ...back, closed: false, hidden: false });
      setClosedRows((rows) => rows && rows.filter((r) => r.id !== id));
      setClosedCount((n) => Math.max(0, n - 1));
      reloadClosed();
      applyItems(false);
    } catch { if (mounted.current) toast(`${title} could not be reopened.`); }
    finally {
      mutations.current.active--;
      reopening.current.delete(id);
      if (mounted.current) bump();
    }
  }

  /** Move a card in the stack of cards. Forward and backward step past the next card you can see. */
  function moveLayer(id: string, op: LayerOp) {
    const list = [...items.current.values()].sort(byOrder);
    const from = list.findIndex((i) => i.id === id);
    if (from < 0) return;
    const shown = list.filter((i) => !i.hidden && passes(i, filterRef.current));
    const at = shown.findIndex((i) => i.id === id);
    let to: number;
    if (op === "front") to = list.length - 1;
    else if (op === "back") to = 0;
    else {
      const next = shown[at + (op === "forward" ? 1 : -1)];
      if (!next) return;
      to = list.findIndex((i) => i.id === next.id);
    }
    if (to === from) return;
    const [moving] = list.splice(from, 1);
    list.splice(to, 0, moving);
    list.forEach((i, z) => {
      const cur = items.current.get(i.id)!;
      if (cur.z === z) return;
      items.current.set(i.id, { ...cur, z });
      queuePatch(i.id, { z });
    });
    applyItems(false);
    bump();
  }

  const moveLayerRef = useRef(moveLayer);
  moveLayerRef.current = moveLayer;

  /** A press on a card (or its selection) brings it to the front; a press on the top card does nothing. Deferred so it never runs inside a pointer handler. */
  const frontPending = useRef(false);
  function bringToFront(id: string) {
    if (frontPending.current) return;
    const top = [...items.current.values()].filter((i) => !i.hidden && passes(i, filterRef.current)).sort(byOrder).pop();
    if (!top || top.id === id) return;
    frontPending.current = true;
    setTimeout(() => { frontPending.current = false; if (mounted.current) moveLayer(id, "front"); }, 0);
  }
  const pickedRef = useRef<string | null>(null); // the selected card as last seen
  const markCoveredRef = useRef<() => void>(() => {});
  const bringToFrontRef = useRef(bringToFront);
  bringToFrontRef.current = bringToFront;

  /** Collapse a card to its header bar, or give it back the height it had; saved as the card's height. */
  function toggleMinimized(id: string) {
    const item = items.current.get(id);
    if (!item) return;
    const restore = readRestore(sessionId);
    let height: number;
    if (isMinimized(item)) {
      height = restore[id] && restore[id] > MIN_HEIGHT ? restore[id] : RESTORE_HEIGHT;
      delete restore[id];
    } else {
      restore[id] = item.height;
      height = MIN_HEIGHT;
    }
    writeRestore(sessionId, restore);
    items.current.set(id, { ...item, height });
    queuePatch(id, { height });
    applyItems();
    bump();
  }

  /** Save a note's new text; throws when the server refuses, so the editor keeps the text. */
  async function saveNote(id: string, text: string) {
    mutations.current.active++;
    mutations.current.generation++;
    try {
      const back = await writeItem(id, { text });
      if (!mounted.current) return;
      const have = items.current.get(id);
      if (have) items.current.set(id, { ...have, title: back.title, content: back.content, updated_at: back.updated_at });
      bump();
    } finally {
      mutations.current.active--;
    }
  }

  function setHidden(id: string, hidden: boolean) {
    const item = items.current.get(id);
    if (!item || item.hidden === hidden) return;
    items.current.set(id, { ...item, hidden });
    queuePatch(id, { hidden });
    applyItems();
    bump();
  }

  const fxRef = useRef<HTMLDivElement>(null);
  const lastGrid = useRef("");
  const [still, setStill] = useState(prefersStill);
  useEffect(() => {
    const query = window.matchMedia?.("(prefers-reduced-motion: reduce)");
    if (!query?.addEventListener) return;
    const change = () => setStill(query.matches);
    query.addEventListener("change", change);
    return () => query.removeEventListener("change", change);
  }, []);
  // A soft spotlight follows the pointer over the board. One animation frame at most per move; nothing re-renders.
  useEffect(() => {
    const root = rootRef.current, fx = fxRef.current;
    if (!root || !fx || still) return;
    let frame = 0, px = 0, py = 0;
    const paint = () => {
      frame = 0;
      fx.style.setProperty("--bd-mx", px + "px");
      fx.style.setProperty("--bd-my", py + "px");
      fx.style.setProperty("--bd-glow", "1");
    };
    const move = (e: PointerEvent) => {
      const box = root.getBoundingClientRect();
      px = e.clientX - box.left; py = e.clientY - box.top;
      if (!frame) frame = requestAnimationFrame(paint);
    };
    const leave = () => { if (frame) cancelAnimationFrame(frame); frame = 0; fx.style.setProperty("--bd-glow", "0"); };
    root.addEventListener("pointermove", move, { passive: true });
    root.addEventListener("pointerleave", leave);
    return () => {
      root.removeEventListener("pointermove", move); root.removeEventListener("pointerleave", leave);
      if (frame) cancelAnimationFrame(frame);
    };
  }, [still]);

  // Overlapping cards: a card's body, buttons and any iframe (a PDF) take the pointer themselves, below Excalidraw's canvas, so where a
  // card lies under another they would swallow the press meant for the card on top. From the scene's geometry and order (not from where
  // the pointer is: an iframe never reports it) each card is clipped to the part no higher card covers; a clipped-away part cannot be hit,
  // so the press falls through to the canvas and Excalidraw drags the top card. The uncovered part of the lower card stays fully usable,
  // except for a card holding an iframe, which is inert as a whole while covered.
  const markCovered = useCallback(() => {
    const board = apiRef.current, root = rootRef.current;
    if (!board || !root) return;
    const cards = board.getSceneElements().filter(isCard);
    for (const [i, c] of cards.entries()) {
      const id = itemIdOf(c.link);
      if (!id) continue;
      const el = root.querySelector<HTMLElement>(`.bd-card[data-item-id="${id}"]`);
      if (!el) continue;
      const above = coveredBy(c, cards.slice(i + 1));
      // Chrome's PDF viewer stays blank under a clipped ancestor, so apply whole-card overlap even while the PDF loads.
      const item = items.current.get(id);
      const framed = item?.kind === "document" && isFileBacked(item) && documentType(item) === "pdf"
        && !item.content.deleted && !isMinimized(item);
      // The clip is built from the card's size too: a resize can leave the overlap itself unchanged.
      const key = above.map((r) => r.join(",")).join(";") + (above.length ? "@" + c.width + "x" + c.height : "") + (framed ? "|frame" : "");
      if (el.dataset.coveredKey === key) continue;
      el.dataset.coveredKey = key;
      el.removeAttribute("data-covered"); el.removeAttribute("data-covered-whole"); el.style.removeProperty("clip-path");
      if (!above.length) continue;
      if (framed) { el.setAttribute("data-covered-whole", ""); continue; }
      el.setAttribute("data-covered", "");
      el.style.setProperty("clip-path", clipPath(c.width, c.height, above));
    }
  }, []);
  markCoveredRef.current = markCovered;
  useEffect(() => { markCovered(); }); // after every render: new card elements appear here

  // At most one cover check waits, however fast the changes come; the last change always gets one after it.
  const coverTimer = useRef<ReturnType<typeof setTimeout> | null>(null);
  const dropCoverCheck = useCallback(() => { if (coverTimer.current !== null) clearTimeout(coverTimer.current); }, []);
  useEffect(() => dropCoverCheck, [dropCoverCheck]);

  const onChange = useCallback((elements: readonly ExcalidrawElement[], appState: AppState) => {
    dropCoverCheck();
    coverTimer.current = setTimeout(() => markCoveredRef.current(), 0); // after React has drawn the cards
    let membership = false;
    const own: string[] = [];
    for (const el of elements) {
      const id = itemIdOf(el.link);
      if (!id) { own.push(el.id + ":" + el.version); continue; }
      const item = items.current.get(id);
      if (!item || !passes(item, filterRef.current)) continue; // filtered out: the view hides it, nothing to save
      if (el.isDeleted !== item.hidden) {
        // Deleting a card in Excalidraw hides the item (rows are never removed); undo restores it.
        items.current.set(id, { ...item, hidden: el.isDeleted });
        queuePatch(id, { hidden: el.isDeleted });
        membership = true;
        continue;
      }
      if (el.isDeleted) continue;
      const moved: ItemPatch = {};
      for (const k of GEOMETRY) if (Math.abs(el[k] - item[k]) > 0.01) moved[k] = el[k];
      if (Object.keys(moved).length) {
        items.current.set(id, { ...item, ...moved });
        queuePatch(id, moved);
      }
    }
    if (membership) bump();
    paintGrid(fxRef.current, appState, lastGrid);
    const selected = appState.selectedElementIds ?? {};
    const picked = elements.find((el) => selected[el.id] && !el.isDeleted && isCard(el));
    // Only a newly picked card comes to the front: one that stays selected can still be sent back.
    const pickedId = picked ? itemIdOf(picked.link) : null;
    if (pickedId && pickedId !== pickedRef.current) bringToFrontRef.current(pickedId);
    pickedRef.current = pickedId;
    // Excalidraw's properties panel is for shapes: hide it while only Foundry cards are selected.
    const chosen = elements.filter((el) => selected[el.id] && !el.isDeleted);
    rootRef.current?.classList.toggle("bd-cards-only", chosen.length > 0 && chosen.every(isCard));
    const viewport = viewportOf(appState);
    const sig = own.join(",") + "|" + viewport.x + "," + viewport.y + "," + viewport.zoom;
    // Pasted images would carry base64 files past the size cap: images belong on the board as items, not in the scene.
    const scene = elements.filter((el) => !el.isDeleted && !isCard(el) && el.type !== "image");
    if (signature.current === null) {
      signature.current = sig;
      localBase.current = structuredClone(scene);
      if (viewMark.current === null) viewMark.current = [appState.scrollX, appState.scrollY, appState.zoom.value].join(",");
      return;
    }
    if (sig === signature.current) return;
    signature.current = sig;
    latest.current = { scene, viewport };
    if (sceneTimer.current) clearTimeout(sceneTimer.current);
    sceneTimer.current = setTimeout(sendScene, SAVE_SCENE_MS);
  }, [queuePatch, sendScene, dropCoverCheck]);

  const initialData = useMemo(() => {
    const vp = data.viewport;
    const visible = data.items.filter((i) => !i.hidden && !i.closed).sort(byOrder);
    return {
      elements: [...visible.map(cardElement), ...(data.scene as ExcalidrawElement[])],
      appState: {
        theme: "dark" as const, currentItemStrokeColor: "#c9adff",
        viewBackgroundColor: "transparent", // the board's grid shows through
        ...(vp ? { scrollX: vp.x, scrollY: vp.y, zoom: { value: vp.zoom as never } } : {}),
      },
    };
  }, [data]);

  // Without a saved viewport, fit what is there into the part of the board the docked panels do not cover.
  const rootRef = useRef<HTMLDivElement>(null);
  /** Width of the board covered by the docked panels, from the board's left edge (hidden panels measure 0). */
  function coveredWidth() {
    const box = rootRef.current?.getBoundingClientRect();
    const dock = rootRef.current?.closest(".sh-screen")?.querySelector(".sh-dock");
    return dock && box ? Math.max(0, ...[...dock.children].map((c) => c.getBoundingClientRect().right - box.left)) + 12 : 0;
  }
  const markView = (s: { scrollX: number; scrollY: number; zoom: { value: number } }) => {
    viewMark.current = [s.scrollX, s.scrollY, s.zoom.value].join(",");
  };
  const fitView = () => {
    const board = apiRef.current;
    if (!board) return;
    {
      const els = board.getSceneElements();
      if (!els.length) return;
      if (els.some(isCard)) fitted.current = true;
      const minX = Math.min(...els.map((e) => e.x)), minY = Math.min(...els.map((e) => e.y));
      const maxX = Math.max(...els.map((e) => e.x + e.width)), maxY = Math.max(...els.map((e) => e.y + e.height));
      const { width, height } = board.getAppState();
      const covered = coveredWidth();
      const free = Math.max(200, width - covered);
      const zoom = Math.min(1, (free * 0.92) / Math.max(1, maxX - minX), (height * 0.92) / Math.max(1, maxY - minY));
      // A scene x shows at (x + scrollX) * zoom: centre the content in the free area.
      const scrollX = (covered + (free - (maxX - minX) * zoom) / 2) / zoom - minX;
      const scrollY = ((height - (maxY - minY) * zoom) / 2) / zoom - minY;
      board.updateScene({ appState: { scrollX, scrollY, zoom: { value: zoom as never } } as never });
      markView({ scrollX, scrollY, zoom: { value: zoom } });
    }
  };
  /** New cards entirely off screen: scroll (never zoom) just enough to show the newest column, unless the user has moved the view since. */
  const revealNew = (ids: string[]) => {
    const board = apiRef.current;
    const fresh = ids.map((id) => items.current.get(id)).filter((i): i is BoardItem => !!i && !i.hidden && passes(i, filterRef.current));
    if (!board || !fresh.length) return;
    const view = board.getAppState();
    const mine = [view.scrollX, view.scrollY, view.zoom.value].join(",");
    if (viewMark.current !== null && viewMark.current !== mine) { markView(view); return; } // the user panned or zoomed: leave it
    const z = view.zoom.value, covered = coveredWidth();
    const left = covered / z - view.scrollX, right = view.width / z - view.scrollX;
    const top = -view.scrollY, bottom = view.height / z - view.scrollY;
    const outside = fresh.every((i) => i.x + i.width <= left || i.x >= right || i.y + i.height <= top || i.y >= bottom);
    if (!outside) { markView(view); return; }
    const newest = Math.max(...fresh.map((i) => i.x));
    const column = fresh.filter((i) => i.x === newest);
    const colLeft = newest, colRight = Math.max(...column.map((i) => i.x + i.width));
    const colTop = Math.min(...column.map((i) => i.y));
    const margin = 24 / z;
    let scrollX = view.scrollX, scrollY = view.scrollY;
    if (colRight > right - margin || colLeft < left) {
      scrollX = view.width / z - margin - colRight;
      if (colLeft + scrollX < covered / z + margin) scrollX = covered / z + margin - colLeft; // never under the panels
    }
    if (colTop < top || colTop > bottom - margin) scrollY = margin - colTop;
    board.updateScene({ appState: { scrollX, scrollY } as never });
    markView({ scrollX, scrollY, zoom: { value: z } });
  };
  placeRef.current = { fit: fitView, reveal: revealNew };
  useEffect(() => {
    if (!api || data.viewport || (!data.items.length && !data.scene.length)) return;
    const t = setTimeout(fitView, 200);
    return () => clearTimeout(t);
  }, [api, data]); // eslint-disable-line react-hooks/exhaustive-deps

  // Esc closes the enlarged view; capture phase so Excalidraw does not also act on it.
  useEffect(() => {
    if (!enlargedId) return;
    const onKey = (e: KeyboardEvent) => {
      if (e.key === "Escape") { e.stopPropagation(); e.preventDefault(); setEnlargedId(null); }
    };
    window.addEventListener("keydown", onKey, true);
    return () => window.removeEventListener("keydown", onKey, true);
  }, [enlargedId]);

  const fileUrl = useCallback((item: BoardItem) => (isFileBacked(item) ? itemFileUrl(item, projectId, sessionId) : null), [projectId, sessionId]);

  const diffUrl = useCallback((item: BoardItem) => (isProjectFile(item) && item.kind === "code" ? itemDiffUrl(item, projectId, sessionId) : null), [projectId, sessionId]);
  const compareUrls = useCallback((item: BoardItem) => (item.kind === "compare" ? itemCompareUrls(item, projectId, sessionId) : null), [projectId, sessionId]);

  const toast = useCallback((text: string) => {
    const id = ++toastId.current;
    setToasts((list) => [...list, { id, text }]);
    setTimeout(() => mounted.current && setToasts((list) => list.filter((t) => t.id !== id)), TOAST_MS);
  }, []);

  /** What a card puts in the chat: its reference text, plus the picture for an image card (fetched when it is used). */
  const referenceOf = useCallback((item: BoardItem): BoardReference => {
    const url = item.kind === "image" ? fileUrl(item) : null;
    return {
      text: referenceText(item.title, itemPath(item), item.source.turn),
      image: url ? async () => {
        const r = await fetch(url, { headers: { "X-Void-Foundry": "local" } });
        if (!r.ok) return null;
        const blob = await r.blob();
        const type = blob.type || item.content.media_type || "";
        return new File([blob], item.content.name ?? itemPath(item)?.split("/").pop() ?? "board-image", { type });
      } : undefined,
    };
  }, [fileUrl]);
  useEffect(() => {
    if (!bridge) return;
    const resolve = (id: string) => { const item = items.current.get(id); return item ? referenceOf(item) : null; };
    bridge.resolve = resolve;
    return () => { if (bridge.resolve === resolve) bridge.resolve = null; };
  }, [bridge, referenceOf]);
  const sendToChat = useCallback(async (item: BoardItem) => {
    if (!(await deliver(bridge, referenceOf(item)))) toast("Open a session in the chat to send this card.");
  }, [bridge, referenceOf, toast]);

  /** Files dropped on the board become cards at the drop point; one request per file, a few at a time is not needed. */
  async function dropFiles(dropped: File[], clientX: number, clientY: number) {
    const board = apiRef.current;
    if (!board || !dropped.length) return;
    const files = dropped.slice(0, MAX_DROP);
    if (dropped.length > MAX_DROP) toast(`Only the first ${MAX_DROP} of ${dropped.length} files were added.`);
    const at = viewportCoordsToSceneCoords({ clientX, clientY }, board.getAppState());
    setUploading((n) => n + files.length);
    for (const [i, file] of files.entries()) {
      try {
        const item = await uploadFile(projectId, sessionId, file, at.x + i * STAGGER, at.y + i * STAGGER);
        if (mounted.current) { items.current.set(item.id, item); localAdded.current.set(item.id, Date.now()); applyItems(); bump(); }
      } catch (error) {
        toast(error instanceof UploadRefused ? error.message : `${file.name} could not be uploaded.`);
      } finally { if (mounted.current) setUploading((n) => n - 1); }
    }
  }

  const renderEmbeddable = useCallback((element: NonDeleted<ExcalidrawEmbeddableElement>) => {
    const id = itemIdOf(element.link);
    const item = id ? items.current.get(id) : undefined;
    if (!item) return <div />;
    return <ItemCard item={item} fileUrl={fileUrl(item)} diffUrl={diffUrl(item)} compareUrls={compareUrls(item)} fresh={fresh.has(item.id)}
      onEnlarge={() => { setHistoryOpen(false); setEnlargedId(item.id); }} onHistory={() => { setHistoryOpen(true); setEnlargedId(item.id); }} minimized={isMinimized(item)} onEditNote={(text) => saveNote(item.id, text)} onMinimize={() => toggleMinimized(item.id)} onClose={() => closeItem(item.id)} onSend={() => void sendToChat(item)}
      onLayer={(op) => moveLayer(item.id, op)} onFront={() => bringToFrontRef.current(item.id)} />;
  }, [fileUrl, diffUrl, compareUrls, sendToChat, fresh, tick]); // eslint-disable-line react-hooks/exhaustive-deps

  // A press that starts on the canvas (a drag, a resize, a press on a selected card). While it is held, card iframes take no pointer
  // events, so a drag that jumps into a PDF is not swallowed by it. It also brings the selected card forward when the press is on it.
  const releasePress = useRef<() => void>(() => {});
  useEffect(() => () => releasePress.current(), []);
  const onPointerDownCapture = useCallback((e: React.PointerEvent) => {
    const root = rootRef.current;
    if (!root || !(e.target instanceof HTMLCanvasElement)) return;
    if (!root.hasAttribute("data-pressing")) { // a second pointer leaves the first one's press alone
      const { pointerId } = e;
      const ends = ["pointerup", "pointercancel", "lostpointercapture"];
      const end = (event: Event) => { if ((event as PointerEvent).pointerId === pointerId) release(); };
      const release = () => {
        root.removeAttribute("data-pressing");
        ends.forEach((type) => window.removeEventListener(type, end, true));
        window.removeEventListener("blur", release); // not in capture: only the window's own blur
      };
      releasePress.current = release;
      root.setAttribute("data-pressing", "");
      ends.forEach((type) => window.addEventListener(type, end, true));
      window.addEventListener("blur", release);
    }
    const { button, clientX, clientY } = e;
    if (button !== 0) return;
    setTimeout(() => { // after Excalidraw has applied the press to its selection
      const board = apiRef.current, id = pickedRef.current;
      if (!board || !id) return;
      const state = board.getAppState();
      const { x, y } = viewportCoordsToSceneCoords({ clientX, clientY }, state);
      const reach = 16 / state.zoom.value; // the resize handles sit just outside the card
      const el = board.getSceneElements().find((c) => itemIdOf(c.link) === id);
      if (el && x >= el.x - reach && x <= el.x + el.width + reach && y >= el.y - reach && y <= el.y + el.height + reach)
        bringToFrontRef.current(id);
    }, 0);
  }, []);

  /** The topmost card at a point of the window, from the scene (Excalidraw's canvas takes the pointer there, not the card). */
  const cardAt = useCallback((clientX: number, clientY: number) => {
    const board = apiRef.current;
    if (!board) return undefined;
    const { x, y } = viewportCoordsToSceneCoords({ clientX, clientY }, board.getAppState());
    const hit = [...board.getSceneElements()].reverse().find((el) =>
      isCard(el) && x >= el.x && x <= el.x + el.width && y >= el.y && y <= el.y + el.height);
    return hit && items.current.get(itemIdOf(hit.link)!);
  }, []);

  // A right-click on a card opens its layer menu: Excalidraw's own menu orders elements, but the board owns the order of cards.
  const [cardMenu, setCardMenu] = useState<{ id: string; x: number; y: number } | null>(null);
  const closeCardMenu = useCallback(() => setCardMenu(null), []);
  const onContextMenuCapture = useCallback((e: React.MouseEvent) => {
    if (!(e.target instanceof HTMLCanvasElement)) return;
    const found = cardAt(e.clientX, e.clientY);
    if (!found) return; // empty board or a drawing: Excalidraw's menu
    e.preventDefault(); e.stopPropagation();
    setCardMenu({ id: found.id, x: e.clientX, y: e.clientY });
  }, [cardAt]);

  // Excalidraw's layer shortcuts (ctrl or cmd with [ and ]; all the way with shift, or alt on a Mac) act on the one selected card.
  const onKeyDownCapture = useCallback((e: React.KeyboardEvent) => {
    const board = apiRef.current;
    const step = e.code === "BracketLeft" ? -1 : e.code === "BracketRight" ? 1 : 0;
    if (!board || !step || !(e.ctrlKey || e.metaKey) || (e.target as Element).closest("input, textarea, [contenteditable]")) return;
    const selected = board.getAppState().selectedElementIds ?? {};
    const chosen = board.getSceneElements().filter((el) => selected[el.id]);
    const id = chosen.length === 1 ? itemIdOf(chosen[0].link) : null; // drawings or several elements: left to Excalidraw
    if (!id) return;
    e.preventDefault(); e.stopPropagation();
    const far = e.shiftKey || (e.metaKey && e.altKey);
    moveLayerRef.current(id, step < 0 ? (far ? "back" : "backward") : (far ? "front" : "forward"));
  }, []);

  // Double-click on a card (canvas or title bar) enlarges it; hit-tested here so it works however Excalidraw has the card active.
  const onDoubleClickCapture = useCallback((e: React.MouseEvent) => {
    const target = e.target as HTMLElement;
    if (!(target instanceof HTMLCanvasElement) && !target.closest(".bd-titlebar")) return;
    const found = cardAt(e.clientX, e.clientY);
    const id = found?.id;
    if (id && found) {
      e.stopPropagation();
      if (isMinimized(found)) { toggleMinimized(id); return; } // a collapsed card opens back up
      setHistoryOpen(false); setEnlargedId(id);
    }
  }, []);

  async function addNote() {
    const board = apiRef.current;
    const text = (note ?? "").trim();
    if (!board || !text) return;
    const { scrollX, scrollY, zoom, width, height } = board.getAppState();
    const w = 280, h = 200;
    // Centre of the part of the board the panels do not cover, nudged off any card already sitting there.
    const covered = coveredWidth();
    const free = Math.max(200, width - covered);
    let x = -scrollX + (covered + free / 2) / zoom.value - w / 2;
    let y = -scrollY + height / zoom.value / 2 - h / 2;
    const cards = board.getSceneElements().filter(isCard);
    while (cards.some((c) => Math.abs(c.x - x) < 20 && Math.abs(c.y - y) < 20)) { x += 24; y += 24; }
    try {
      const item = await createItem(projectId, sessionId, {
        kind: "note", title: text.split("\n")[0].slice(0, 60) || "Note", content: { text },
        x, y, width: w, height: h,
      });
      items.current.set(item.id, item);
      localAdded.current.set(item.id, Date.now());
      applyItems();
      setNote(null);
      setProblem("");
      bump();
    } catch { setProblem("The note could not be added."); }
  }

  const all = [...items.current.values()];
  const hiddenItems = all.filter((i) => i.hidden);
  const enlarged = enlargedId ? items.current.get(enlargedId) : undefined;
  const menuItem = cardMenu ? items.current.get(cardMenu.id) : undefined;

  return (
    <div className={toolsOpen ? "bd-root bd-tools-open" : "bd-root"} ref={rootRef} onDoubleClickCapture={onDoubleClickCapture}
      onPointerDownCapture={onPointerDownCapture} onContextMenuCapture={onContextMenuCapture} onKeyDownCapture={onKeyDownCapture}
      onDragOverCapture={(e) => { if (hasFiles(e)) { e.preventDefault(); e.dataTransfer.dropEffect = "copy"; } }}
      onDropCapture={(e) => {
        if (!hasFiles(e)) return;
        // Excalidraw would also take a dropped image into the scene: the board makes cards instead.
        e.preventDefault(); e.stopPropagation();
        void dropFiles(Array.from(e.dataTransfer.files), e.clientX, e.clientY);
      }}>
      <div className={"bd-fx" + (still ? " bd-fx-static" : "")} ref={fxRef} aria-hidden="true" data-testid="board-fx" style={{ pointerEvents: "none" }}>
        <div className="bd-fx-glow" style={{ pointerEvents: "none" }} />
      </div>
      <Excalidraw
        excalidrawAPI={(a) => { apiRef.current = a; setApi(a); }}
        initialData={initialData}
        onChange={onChange as never}
        theme="dark"
        validateEmbeddable={(link) => link.startsWith(SCHEME)}
        renderEmbeddable={renderEmbeddable}
        onLinkOpen={(el, event) => { if (isCard(el)) event.preventDefault(); }}
        UIOptions={{
          canvasActions: { loadScene: false, saveToActiveFile: false, export: false, saveAsImage: false, toggleTheme: false, clearCanvas: false, changeViewBackgroundColor: false },
          tools: { image: false },
        }}
      >
        <MainMenu>
          <MainMenu.DefaultItems.Help />
        </MainMenu>
      </Excalidraw>
      <button type="button" className="bd-tools-toggle" aria-label="Drawing tools"
        aria-expanded={toolsOpen} title="Drawing tools" onClick={() => setToolsOpen(!toolsOpen)}>
        <PencilRuler size={16} aria-hidden="true" />
      </button>
      <div className="bd-controls">
        <div className="bd-filter" role="group" aria-label="Show">
          {FILTERS.map(([value, label]) => <button key={value} type="button" aria-pressed={filter === value}
            onClick={() => setFilter(value)}>{label}</button>)}
        </div>
        <button type="button" className="bd-control" onClick={() => setNote(note === null ? "" : null)}><Plus size={14} /> Note</button>
        {hiddenItems.length > 0 && <button type="button" className="bd-control" aria-expanded={hiddenOpen}
          onClick={() => setHiddenOpen(!hiddenOpen)}><Eye size={14} /> Show hidden ({hiddenItems.length})</button>}
        {hiddenOpen && hiddenItems.length > 0 && <ul className="bd-hidden-list" aria-label="Hidden items">
          {hiddenItems.map((i) => <li key={i.id} className="bd-hidden-row">
            <button type="button" onClick={() => { setHidden(i.id, false); setHiddenOpen(false); }}>Show {i.title}</button>
            <button type="button" className="bd-remove-hidden" aria-label={`Remove ${i.title} from board`}
              title="Remove from board" onClick={() => closeItem(i.id)}><X size={14} aria-hidden="true" /></button>
          </li>)}
        </ul>}
        {closedCount > 0 && <button type="button" className="bd-control" aria-expanded={closedOpen}
          onClick={toggleClosed}><Archive size={14} /> Closed ({closedCount})</button>}
        {closedOpen && <div className="bd-hidden-list bd-closed-list" role="region" aria-label="Closed items">
          {closedFailed ? <p className="muted">The closed cards could not be loaded.</p>
            : closedRows === null ? <p className="muted">Loading…</p>
            : closedRows.length === 0 ? <p className="muted">Nothing closed.</p>
            : <ul>{closedRows.map((r) => <li key={r.id}>
              <span className="bd-kind-icon" aria-hidden="true">{KIND_ICON[r.kind]}</span>
              <span className="bd-title" title={r.title}>{r.title}</span>
              {(r.origin === "auto" || r.origin === "agent") && r.source.turn != null && <span className="bd-turn">Turn {r.source.turn}</span>}
              <span className="bd-agent-by">{r.origin === "agent" ? "Posted by agent" : r.origin === "human" ? "You" : ""}</span>
              <button type="button" className="bd-control" aria-label={`Reopen ${r.title}`}
                disabled={reopening.current.has(r.id)} onClick={() => void reopen(r)}>Reopen</button>
            </li>)}</ul>}
        </div>}
        {note !== null && <form className="bd-note-form" onSubmit={(e) => { e.preventDefault(); void addNote(); }}>
          <textarea aria-label="Note text" value={note} autoFocus rows={5} maxLength={20000}
            onChange={(e) => setNote(e.target.value)} />
          <div><button type="submit" className="bd-control" disabled={!note.trim()}>Add note</button>
            <button type="button" className="bd-control" onClick={() => setNote(null)}>Cancel</button></div>
        </form>}
        {problem && <p className="bd-problem" role="alert">{problem}</p>}
        {uploading > 0 && <p className="bd-chip" role="status">Uploading {uploading} {uploading === 1 ? "file" : "files"}…</p>}
        {toasts.map((t) => t.undo
          ? <p key={t.id} className="bd-chip bd-toast" role="status">{t.text} <button type="button" className="bd-control" onClick={t.undo}>Undo</button></p>
          : <p key={t.id} className="bd-problem bd-toast" role="alert">{t.text}</p>)}
      </div>
      {cardMenu && menuItem && <LayerMenu at={cardMenu} title={menuItem.title} onPick={(op) => moveLayer(menuItem.id, op)} onClose={closeCardMenu} />}
      {enlarged && <EnlargedItem item={enlarged} fileUrl={fileUrl(enlarged)} diffUrl={diffUrl(enlarged)} compareUrls={compareUrls(enlarged)} onClose={() => setEnlargedId(null)}
        onHistory={() => setHistoryOpen((o) => !o)}
        wrap={historyOpen ? (body) => <HistoryLayout key={enlarged.id} item={enlarged} projectId={projectId} sessionId={sessionId}
          onClose={() => setEnlargedId(null)}>{body}</HistoryLayout> : undefined} />}
    </div>
  );
}

/** Loads the session's board, then shows it. Remounted (key) per session, which flushes the old one's saves. */
export default function Board({ projectId, sessionId, live = false, refresh = 0 }: { projectId: string; sessionId: string; live?: boolean; refresh?: number }) {
  const [state, setState] = useState<{ data?: BoardData; error?: boolean }>({});
  const load = useCallback(() => loadBoard(projectId, sessionId), [projectId, sessionId]);
  const start = useCallback(() => {
    setState({});
    let alive = true;
    load().then((data) => alive && setState({ data }), () => alive && setState({ error: true }));
    return () => { alive = false; };
  }, [load]);
  useEffect(start, [start]);
  if (state.error) return <div className="bd-status"><p className="muted">The board could not be loaded.</p>
    <button type="button" className="bd-control" onClick={start}>Retry</button></div>;
  if (!state.data) return <div className="bd-status"><p className="muted">Loading board…</p></div>;
  return <Scene projectId={projectId} sessionId={sessionId} data={state.data} reload={load} live={live} refresh={refresh} />;
}
