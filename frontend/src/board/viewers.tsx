// Item viewers: what a board card (and its enlarged view) shows for each kind of item.
import { ModelViewerElement } from "@google/model-viewer";
import { DiffModeEnum, DiffView } from "@git-diff-view/react";
import "@git-diff-view/react/styles/diff-view.css";
import { Component, useCallback, useEffect, useMemo, useRef, useState, type DetailedHTMLProps, type HTMLAttributes, type ReactNode, useLayoutEffect } from "react";
import { createPortal } from "react-dom";
import {
  Box, ChevronsDown, ChevronsUp, Code, Columns2, FileDiff, FileText, GripVertical, History as HistoryIcon, Image as ImageIcon,
  Maximize2, MessageSquarePlus, Minus, Plus, StickyNote, X,
} from "lucide-react";
import Markdown from "../Markdown";
import { isAgentPost, isFileBacked, itemPath, NOTE_MAX, type BoardItem, type ItemKind } from "./api";
import { unifiedDiff } from "./diff";
import { docxToHtml } from "./docx";
import { ITEM_DRAG_TYPE } from "../shell/reference";

declare module "react" {
  namespace JSX {
    interface IntrinsicElements {
      "model-viewer": DetailedHTMLProps<HTMLAttributes<HTMLElement>, HTMLElement> & {
        src?: string; alt?: string; "camera-controls"?: boolean | string; "shadow-intensity"?: string;
        "interaction-prompt"?: string; "touch-action"?: string;
      };
    }
  }
}

export const KIND_LABEL: Record<ItemKind, string> = {
  model: "3D model", image: "Image", code: "Code", diff: "Diff", document: "Document", note: "Note", compare: "Comparison",
};
export const KIND_ICON: Record<ItemKind, ReactNode> = {
  model: <Box size={13} />, image: <ImageIcon size={13} />, code: <Code size={13} />,
  diff: <FileDiff size={13} />, document: <FileText size={13} />, note: <StickyNote size={13} />, compare: <Columns2 size={13} />,
};
// Draco and KTX2 decoders are served from our own build, not the CDN model-viewer defaults to.
const modelDecoders = { dracoDecoderLocation: "/board-assets/draco/", ktx2TranscoderLocation: "/board-assets/basis/" };
// The installed element reads this configuration every time it constructs a viewer.
(self as typeof self & { ModelViewerElement?: typeof modelDecoders }).ModelViewerElement = modelDecoders;
Object.assign(ModelViewerElement, modelDecoders);
export const NOT_AVAILABLE = "File not available";

function modelHasExternalResources(bytes: ArrayBuffer) {
  const header = new DataView(bytes);
  let json = bytes;
  if (header.byteLength >= 4 && header.getUint32(0, true) === 0x46546c67) {
    if (header.byteLength < 20 || header.getUint32(4, true) !== 2 || header.getUint32(8, true) !== bytes.byteLength) {
      throw new Error("Invalid GLB header");
    }
    const length = header.getUint32(12, true);
    if (length % 4 || header.getUint32(16, true) !== 0x4e4f534a || length > header.byteLength - 20) {
      throw new Error("Invalid GLB JSON chunk");
    }
    json = bytes.slice(20, 20 + length);
  }
  const model: { buffers?: { uri?: unknown }[]; images?: { uri?: unknown }[] } =
    JSON.parse(new TextDecoder("utf-8", { fatal: true }).decode(json));
  const external = ({ uri }: { uri?: unknown }) =>
    uri !== undefined && (typeof uri !== "string" || !/^data:/i.test(uri));
  return model.buffers?.some(external) || model.images?.some(external);
}

/** The file bytes of a file-backed item, fetched with the guard header; `missing` while the route is absent. */
export function useFile(url: string | null, binary: boolean | "model" | "pdf" | "docx") {
  const [state, setState] = useState<{ text?: string; blobUrl?: string; missing?: boolean; externalModel?: boolean; bytes?: ArrayBuffer; notPdf?: boolean }>({});
  useEffect(() => {
    if (!url) return;
    const abort = new AbortController();
    let made: string | undefined;
    setState({});
    fetch(url, { headers: { "X-Void-Foundry": "local" }, signal: abort.signal })
      .then(async (r) => {
        if (!r.ok) throw new Error("missing");
        if (binary === "docx") {
          const bytes = await r.arrayBuffer();
          if (!abort.signal.aborted) setState({ bytes });
        } else if (binary) {
          let blob: Blob;
          if (binary === "model") {
            const bytes = await r.arrayBuffer();
            if (abort.signal.aborted) return;
            if (modelHasExternalResources(bytes)) { setState({ externalModel: true }); return; }
            blob = new Blob([bytes]);
          } else if (binary === "pdf") {
            const bytes = await r.arrayBuffer();
            if (abort.signal.aborted) return;
            // By content, like the server: a file called .pdf that is not one is never handed to the browser's viewer.
            if (new TextDecoder().decode(new Uint8Array(bytes, 0, Math.min(5, bytes.byteLength))) !== "%PDF-") { setState({ notPdf: true }); return; }
            blob = new Blob([bytes], { type: "application/pdf" });
          } else blob = await r.blob();
          // Never create a URL after cleanup: nothing would revoke it.
          if (abort.signal.aborted) return;
          made = URL.createObjectURL(blob);
          setState({ blobUrl: made });
        } else { const text = await r.text(); if (!abort.signal.aborted) setState({ text }); }
      })
      .catch(() => { if (!abort.signal.aborted) setState({ missing: true }); });
    return () => { abort.abort(); if (made) URL.revokeObjectURL(made); };
  }, [url, binary]);
  return state;
}

const WORDS = /(\/\/[^\n]*|#[^\n]*|\/\*[\s\S]{0,2000}?\*\/)|("(?:\\.|[^"\\\n])*"|'(?:\\.|[^'\\\n])*'|`(?:\\.|[^`\\]){0,2000}`)|\b(\d[\d_.]*)\b|\b(function|const|let|var|return|if|else|for|while|class|import|export|from|def|async|await|new|try|catch|raise|except|self|None|True|False|true|false|null|undefined|in|of|type|interface|public|private|static|void|int|string|fn|func|var|extends|match|case|switch|break|continue)\b/g;

/** Small generic highlighter: comments, strings, numbers and common keywords. No HTML is injected. */
export const HIGHLIGHT_MAX = 20_000;
export function highlight(text: string): ReactNode[] {
  // Long inputs stay plain: the patterns are bounded per token, this bounds the whole scan.
  if (text.length > HIGHLIGHT_MAX) return [text];
  const out: ReactNode[] = [];
  let last = 0;
  for (const m of text.matchAll(WORDS)) {
    if (m.index! > last) out.push(text.slice(last, m.index));
    const cls = m[1] ? "tok-c" : m[2] ? "tok-s" : m[3] ? "tok-n" : "tok-k";
    out.push(<span key={m.index} className={cls}>{m[0]}</span>);
    last = m.index! + m[0].length;
  }
  if (last < text.length) out.push(text.slice(last));
  return out;
}

function diffFileName(text: string, fallback: string) {
  return text.match(/^\+\+\+ b\/(.+)$/m)?.[1] ?? fallback;
}

/** Read-only source: line numbers beside the highlighted text. Nothing here runs or renders the file as markup. */
export function CodeLines({ text, plain = false }: { text: string; plain?: boolean }) {
  const count = useMemo(() => { let n = 1; for (let i = text.indexOf("\n"); i >= 0; i = text.indexOf("\n", i + 1)) n++; return n; }, [text]);
  const gutter = useMemo(() => Array.from({ length: count }, (_, i) => i + 1).join("\n"), [count]);
  return <div className="bd-codebox">
    <pre className="bd-gutter" aria-hidden="true" data-testid="line-numbers">{gutter}</pre>
    <pre className="bd-code" tabIndex={0}>{plain ? text : highlight(text)}</pre>
  </div>;
}

export function Missing() { return <p className="bd-missing muted">{NOT_AVAILABLE}</p>; }
export const Loading = () => <p className="bd-missing muted">Loading…</p>;

export const TEXT_MAX = 1024 * 1024;

export function DiffText({ text, fallback, enlarged }: { text: string; fallback: string; enlarged?: boolean }) {
  const fileName = diffFileName(text, fallback);
  return <div className="bd-diff"><DiffView
    data={{ oldFile: { fileName }, newFile: { fileName }, hunks: [text] }}
    diffViewMode={enlarged ? DiffModeEnum.Split : DiffModeEnum.Unified}
    diffViewTheme="dark" diffViewHighlight diffViewWrap={false} diffViewFontSize={12} /></div>;
}

const IMAGE_EXT = /\.(png|jpe?g|gif|webp)$/i;
const sideLabel = (side: string, sessionStart: boolean) => side + (side === "Before" && sessionStart ? " (session start)" : "");

/** Before/after images: one clipped over the other, a slider moves the edge between them. */
function ImageCompare({ before, after, sessionStart, title }: { before: string; after: string; sessionStart: boolean; title: string }) {
  const [pct, setPct] = useState(50);
  const a = useFile(before, true), b = useFile(after, true);
  if (a.missing || b.missing) return <Missing />;
  if (!a.blobUrl || !b.blobUrl) return <Loading />;
  return <div className="bd-compare">
    <div className="bd-cmp-stage">
      <img className="bd-image" src={b.blobUrl} alt={title + " after"} draggable={false} />
      <img className="bd-image bd-cmp-before" src={a.blobUrl} alt={title + " before"} draggable={false}
        style={{ clipPath: `inset(0 ${100 - pct}% 0 0)` }} />
      <div className="bd-cmp-edge" style={{ left: pct + "%" }} aria-hidden="true" />
      <span className="bd-cmp-label bd-cmp-left">{sideLabel("Before", sessionStart)}</span>
      <span className="bd-cmp-label bd-cmp-right">{sideLabel("After", sessionStart)}</span>
    </div>
    <input type="range" className="bd-cmp-slider" min={0} max={100} value={pct} aria-label="Before and after slider"
      onPointerDown={(e) => e.stopPropagation()} onChange={(e) => setPct(Number(e.target.value))} />
  </div>;
}

/** Before/after text or code: the two files are read, each side capped, and diffed here. */
function TextCompare({ before, after, name, sessionStart, enlarged }: {
  before: string; after: string; name: string; sessionStart: boolean; enlarged?: boolean;
}) {
  const a = useFile(before, false), b = useFile(after, false);
  const diff = useMemo(() => (a.text === undefined || b.text === undefined ? null
    : unifiedDiff(a.text.slice(0, TEXT_MAX), b.text.slice(0, TEXT_MAX), name)), [a.text, b.text, name]);
  if (a.missing || b.missing) return <Missing />;
  if (diff === null) return <Loading />;
  const capped = (a.text?.length ?? 0) > TEXT_MAX || (b.text?.length ?? 0) > TEXT_MAX;
  return <div className="bd-compare-text">
    <p className="bd-note-line muted"><strong>{sideLabel("Before", sessionStart)}</strong> → <strong>After</strong></p>
    {capped && <p className="bd-note-line muted">Comparing only the first 1 MiB of each file.</p>}
    {diff === "" ? <p className="bd-missing muted">No differences</p> : <DiffText text={diff} fallback={name} enlarged={enlarged} />}
  </div>;
}

function Compare({ item, urls, enlarged }: { item: BoardItem; urls: { before: string; after: string } | null; enlarged?: boolean }) {
  const { before, after } = item.content;
  if (!urls || !before || !after) return <Missing />;
  const sessionStart = item.content.before_from === "session_start";
  return IMAGE_EXT.test(after.path)
    ? <ImageCompare before={urls.before} after={urls.after} sessionStart={sessionStart} title={item.title} />
    : <TextCompare before={urls.before} after={urls.after} name={after.path} sessionStart={sessionStart} enlarged={enlarged} />;
}

/** The bytes of a 3D model; a .gltf that points at other files cannot load from one blob. */
function Model({ src, title, path }: { src: string; title: string; path?: string }) {
  const ref = useRef<HTMLElement>(null);
  const [failed, setFailed] = useState(false);
  useEffect(() => {
    setFailed(false);
    const el = ref.current;
    if (!el) return;
    const fail = () => setFailed(true);
    el.addEventListener("error", fail);
    return () => el.removeEventListener("error", fail);
  }, [src]);
  if (failed) return <p className="bd-missing muted">{/\.gltf$/i.test(path ?? "") ? "This glTF references other files" : "This model could not be shown"}</p>;
  // camera-controls = orbit and zoom by pointer inside the card; auto-rotate stays off.
  return <model-viewer ref={ref} className="bd-model" src={src} alt={title} camera-controls=""
    touch-action="none" interaction-prompt="none" shadow-intensity="1" />;
}

/** A source file, with the turn's changes to it one tab away. */
function CodeFile({ item, fileUrl, diffUrl, text, enlarged }: {
  item: BoardItem; fileUrl: string | null; diffUrl: string | null; text: string; enlarged?: boolean;
}) {
  const [tab, setTab] = useState<"file" | "changes">("file");
  const changes = useFile(tab === "changes" ? diffUrl : null, false);
  const long = text.length > TEXT_MAX;
  const tabs = diffUrl && fileUrl && <div className="bd-tabs" role="tablist" aria-label="View">
    {(["file", "changes"] as const).map((t) => <button key={t} type="button" role="tab" aria-selected={tab === t}
      className={"bd-tab" + (tab === t ? " on" : "")} onClick={() => setTab(t)}>{t === "file" ? "File" : "Changes"}</button>)}
  </div>;
  let body: ReactNode;
  if (tab === "changes") {
    body = changes.missing ? <Missing /> : changes.text === undefined ? <Loading />
      : changes.text.trim() === "" ? <p className="bd-missing muted">No changes</p>
      : <DiffText text={changes.text} fallback={item.title} enlarged={enlarged} />;
  } else {
    body = <>{long && <p className="bd-note-line muted">Showing only the first 1 MiB of this file.</p>}
      <CodeLines text={long ? text.slice(0, TEXT_MAX) : text} /></>;
  }
  return <div className="bd-withtabs">{tabs}<div className="bd-tabbody">{body}</div></div>;
}

export type CompareUrls = { before: string; after: string } | null;
export type BodyProps = {
  item: BoardItem; enlarged?: boolean; fileUrl: string | null; diffUrl?: string | null; compareUrls?: CompareUrls;
  /** Saves a note's new text; rejects when it could not be saved. Without it a note is read-only. */
  onEditNote?: (text: string) => Promise<void>;
};

/** A note: double-click edits it in place. Ctrl/Cmd+Enter or leaving the box saves, Esc cancels; keys never reach the whiteboard. */
function NoteBody({ text, onSave }: { text: string; onSave?: (text: string) => Promise<void> }) {
  const [draft, setDraft] = useState<string | null>(null);
  const [error, setError] = useState("");
  const busy = useRef(false);
  const cancelled = useRef(false);
  const box = useRef<HTMLTextAreaElement>(null);
  useEffect(() => { if (draft !== null) box.current?.focus(); }, [draft === null]); // eslint-disable-line react-hooks/exhaustive-deps
  if (draft === null) {
    return <div className="bd-note" title={onSave ? "Double-click to edit" : undefined}
      onDoubleClick={onSave ? (e) => { e.stopPropagation(); cancelled.current = false; setError(""); setDraft(text); } : undefined}>{text}</div>;
  }
  const save = async () => {
    if (busy.current || cancelled.current) return;
    if (draft === text) { setDraft(null); return; }
    if (!draft.trim()) { setError("A note cannot be empty."); return; }
    busy.current = true;
    try { await onSave!(draft); setDraft(null); setError(""); }
    catch { setError("The note could not be saved. Your text is kept here."); }
    finally { busy.current = false; }
  };
  return <div className="bd-note bd-note-edit">
    <textarea ref={box} aria-label="Edit note" value={draft} maxLength={NOTE_MAX}
      onChange={(e) => setDraft(e.target.value)}
      onPointerDown={(e) => e.stopPropagation()} onDoubleClick={(e) => e.stopPropagation()}
      onKeyUp={(e) => e.stopPropagation()} onKeyPress={(e) => e.stopPropagation()}
      onKeyDown={(e) => {
        e.stopPropagation(); // letters must not pick drawing tools, Delete must not remove the card
        if (e.key === "Escape") { e.preventDefault(); cancelled.current = true; setDraft(null); setError(""); }
        else if (e.key === "Enter" && (e.ctrlKey || e.metaKey)) { e.preventDefault(); void save(); }
      }}
      onBlur={() => void save()} />
    {error && <p className="bd-problem" role="alert">{error}</p>}
  </div>;
}

/** What a document card holds: a PDF or Word file (by its recorded type, else its name), or text. */
export function documentType(item: BoardItem): "pdf" | "docx" | "text" {
  if (item.content.media_type === "application/pdf" || /\.pdf$/i.test(itemPath(item) ?? "")) return "pdf";
  if (item.content.media_type?.includes("wordprocessingml") || /\.docx$/i.test(itemPath(item) ?? "")) return "docx";
  return "text";
}

/** A PDF in the browser's own viewer, from a same-origin blob: scrollable in the card and when enlarged. */
function PdfView({ src, title }: { src: string; title: string }) {
  return <iframe className="bd-pdf" src={src} title={title} />;
}

/** A Word document as formatted, sanitised HTML. */
function DocxView({ bytes }: { bytes: ArrayBuffer }) {
  const [state, setState] = useState<{ html?: string; failed?: boolean }>({});
  useEffect(() => {
    let live = true;
    setState({});
    docxToHtml(bytes).then((html) => { if (live) setState({ html }); }, () => { if (live) setState({ failed: true }); });
    return () => { live = false; };
  }, [bytes]);
  if (state.failed) return <p className="bd-missing muted">This Word file could not be shown</p>;
  if (state.html === undefined) return <Loading />;
  return <div className="bd-doc bd-docx" dangerouslySetInnerHTML={{ __html: state.html }} />;
}

function LiveBody({ item, enlarged, fileUrl, diffUrl = null, compareUrls = null, onEditNote }: BodyProps) {
  const backed = isFileBacked(item);
  const kind = item.kind === "document" ? documentType(item) : "text";
  const binary = item.kind === "model" ? "model" : item.kind === "image" ? true : kind === "pdf" ? "pdf" : kind === "docx" ? "docx" : false;
  const file = useFile(backed ? fileUrl : null, binary);
  if (backed && file.missing) return <Missing />;
  if (item.kind === "model") {
    if (!backed) return <Missing />;
    if (file.externalModel) return <p className="bd-missing muted">This model references other files</p>;
    if (!file.blobUrl) return <Loading />;
    return <Model src={file.blobUrl} title={item.title} path={item.content.path} />;
  }
  if (item.kind === "image") {
    if (!backed) return <Missing />;
    if (!file.blobUrl) return <Loading />;
    return <img className="bd-image" src={file.blobUrl} alt={item.title} draggable={false} />;
  }
  if (item.kind === "document" && backed && kind === "pdf") {
    if (file.notPdf) return <p className="bd-missing muted">This is not a PDF file</p>;
    return file.blobUrl ? <PdfView src={file.blobUrl} title={item.title} /> : <Loading />;
  }
  if (item.kind === "document" && backed && kind === "docx") return file.bytes ? <DocxView bytes={file.bytes} /> : <Loading />;
  const text = backed ? file.text : item.content.text ?? "";
  if (text === undefined) return <Loading />;
  if (item.kind === "code") return backed
    ? <CodeFile item={item} fileUrl={fileUrl} diffUrl={diffUrl} text={text} enlarged={enlarged} />
    : <CodeLines text={text} />;
  if (item.kind === "diff") return <DiffText text={text} fallback={item.title} enlarged={enlarged} />;
  if (item.kind === "document") {
    const plain = backed && /\.txt$/i.test(itemPath(item) ?? "");
    return plain ? <pre className="bd-code bd-plain" tabIndex={0}>{text.length > TEXT_MAX ? text.slice(0, TEXT_MAX) : text}</pre>
      : <div className="bd-doc"><Markdown text={text.length > TEXT_MAX ? text.slice(0, TEXT_MAX) : text} /></div>;
  }
  return <NoteBody text={text} onSave={item.kind === "note" && !backed ? onEditNote : undefined} />;
}

/** The item's own content, used on the board card and in the enlarged view. */
export function ItemBody(props: BodyProps) {
  if (props.item.content.deleted) {
    return <p className="bd-missing muted">Deleted in turn {props.item.source.turn ?? "?"}</p>;
  }
  if (props.item.kind === "compare") return <Compare item={props.item} urls={props.compareUrls ?? null} enlarged={props.enlarged} />;
  return <LiveBody {...props} />;
}

/** A body that keeps wheel and drag input to itself so scrolling or orbiting never pans the board. */
/** One broken viewer must not blank the board. */
class Safe extends Component<{ children: ReactNode }, { failed: boolean }> {
  state = { failed: false };
  static getDerivedStateFromError() { return { failed: true }; }
  render() { return this.state.failed ? <p className="bd-missing muted">Can't show this item</p> : this.props.children; }
}

export function Body({ children }: { children: ReactNode }) {
  const ref = useRef<HTMLDivElement>(null);
  useEffect(() => {
    const el = ref.current;
    if (!el) return;
    const stop = (e: Event) => e.stopPropagation();
    el.addEventListener("wheel", stop, { passive: true });
    return () => el.removeEventListener("wheel", stop);
  }, []);
  return <div className="bd-body" ref={ref}><Safe>{children}</Safe></div>;
}

/** Title bar (drag handle) plus viewer; this is what the embeddable renders. */
/** "Turn 3" for items the server made after a turn (automatic or posted by the agent). */
const turnLabel = (item: BoardItem) => ((item.origin === "auto" || item.origin === "agent") && item.source.turn != null ? `Turn ${item.source.turn}` : null);
const AgentBadge = ({ item }: { item: BoardItem }) => (isAgentPost(item) ? <span className="bd-agent" title="The agent put this on the board">Posted by agent</span> : null);

export type LayerOp = "front" | "forward" | "backward" | "back";
const LAYER_OPS: [LayerOp, string][] = [["front", "Bring to front"], ["forward", "Bring forward"], ["backward", "Send backward"], ["back", "Send to back"]];

/** The layer menu: fixed to the page (the card clips its own overflow) and kept inside the window. Closes on a pick, Esc, a press elsewhere or a window resize (its place would be stale). */
export function LayerMenu({ at, title, onPick, onClose }: { at: { x: number; y: number }; title: string; onPick: (op: LayerOp) => void; onClose: () => void }) {
  const box = useRef<HTMLDivElement>(null);
  const [place, setPlace] = useState(at);
  useLayoutEffect(() => {
    const inside = (from: number, size: number, room: number) => Math.max(8, Math.min(from, room - size - 8));
    const menu = box.current!;
    setPlace({ x: inside(at.x, menu.offsetWidth, window.innerWidth), y: inside(at.y, menu.offsetHeight, window.innerHeight) });
  }, [at.x, at.y]);
  useEffect(() => {
    const away = (e: Event) => { if (!(e.target as HTMLElement | null)?.closest?.(".bd-layer-menu")) onClose(); };
    const key = (e: KeyboardEvent) => { if (e.key === "Escape") { e.stopPropagation(); onClose(); } };
    document.addEventListener("pointerdown", away, true);
    window.addEventListener("keydown", key, true);
    window.addEventListener("resize", onClose);
    return () => { document.removeEventListener("pointerdown", away, true); window.removeEventListener("keydown", key, true); window.removeEventListener("resize", onClose); };
  }, [onClose]);
  return createPortal(
    <div className="bd-layer-menu" ref={box} role="menu" aria-label={`Layer order of ${title}`} style={{ left: place.x, top: place.y }}
      onPointerDown={(e) => e.stopPropagation()} onContextMenu={(e) => e.preventDefault()}>
      {LAYER_OPS.map(([op, label]) => <button key={op} type="button" role="menuitem"
        onClick={() => { onPick(op); onClose(); }}>{op === "front" || op === "forward" ? <ChevronsUp size={12} /> : <ChevronsDown size={12} />}{label}</button>)}
    </div>, document.body);
}

export function ItemCard({ item, fileUrl, diffUrl = null, compareUrls = null, fresh, minimized = false, onEditNote, onEnlarge, onMinimize, onClose, onSend, onHistory, onLayer, onFront }: {
  item: BoardItem; fileUrl: string | null; diffUrl?: string | null; compareUrls?: CompareUrls; fresh?: boolean;
  /** Collapsed to its header bar (the card stays where it is). */
  minimized?: boolean;
  onEditNote?: (text: string) => Promise<void>;
  onEnlarge: () => void; onMinimize: () => void; onClose?: () => void; onSend?: () => void; onHistory?: () => void;
  /** Change this card's place in the stack; `onFront` is a press on the card (it comes to the front), other than on its layer controls. */
  onLayer?: (op: LayerOp) => void; onFront?: () => void;
}) {
  const turn = turnLabel(item);
  const [menu, setMenu] = useState<{ x: number; y: number } | null>(null);
  const closeMenu = useCallback(() => setMenu(null), []);
  const minLabel = (minimized ? "Expand " : "Minimize ") + item.title;
  return (
    <div className={"bd-card" + (fresh ? " bd-fresh" : "") + (minimized ? " bd-minimized" : "")} data-item-id={item.id}
      onPointerDownCapture={onFront && ((e) => {
        // A right or middle press, the grip and the layer menu (a portal, but its events pass through here) leave the order alone.
        if (e.button > 0 || (e.target as Element).closest(".bd-grip, .bd-layer-menu")) return;
        onFront();
      })}>
      <div className="bd-titlebar" title={itemPath(item)}
        onContextMenu={onLayer ? (e) => { e.preventDefault(); setMenu({ x: e.clientX, y: e.clientY }); } : undefined}>
        <span className="bd-kind-icon" aria-hidden="true">{KIND_ICON[item.kind]}</span>
        <span className="bd-title" title={item.title}>{item.title}</span>
        {turn && <span className="bd-turn">{turn}</span>}
        <AgentBadge item={item} />
        <span className="bd-kind">{KIND_LABEL[item.kind]}</span>
        {onSend && <span className="bd-grip bd-first" draggable role="img" aria-label={`Drag ${item.title} to the chat`} title="Drag to the chat; click for layer order"
          onPointerDown={(e) => e.stopPropagation()}
          onClick={onLayer ? (e) => { const r = e.currentTarget.getBoundingClientRect(); setMenu({ x: r.left, y: r.bottom + 2 }); } : undefined}
          onDragStart={(e) => { e.dataTransfer.setData(ITEM_DRAG_TYPE, item.id); e.dataTransfer.effectAllowed = "copy"; }}><GripVertical size={12} /></span>}
        {onSend && <button type="button" className="bd-btn" aria-label={`Send ${item.title} to chat`} title="Send to chat"
          onPointerDown={(e) => e.stopPropagation()} onClick={onSend}><MessageSquarePlus size={12} /></button>}
        {onHistory && <button type="button" className={"bd-btn" + (onSend ? "" : " bd-first")} aria-label={`History of ${item.title}`} title="History"
          onPointerDown={(e) => e.stopPropagation()} onClick={onHistory}><HistoryIcon size={12} /></button>}
        <button type="button" className={"bd-btn" + (onSend || onHistory ? "" : " bd-first")} aria-label={`Enlarge ${item.title}`} title="Enlarge"
          onPointerDown={(e) => e.stopPropagation()} onClick={onEnlarge}><Maximize2 size={12} /></button>
        <button type="button" className="bd-btn" aria-label={minLabel} title={minimized ? "Expand" : "Minimize"} aria-pressed={minimized}
          onPointerDown={(e) => e.stopPropagation()} onClick={onMinimize}>{minimized ? <Plus size={12} /> : <Minus size={12} />}</button>
        {onClose && <button type="button" className="bd-btn" aria-label={`Close ${item.title}`} title="Close"
          onPointerDown={(e) => e.stopPropagation()} onClick={onClose}><X size={12} /></button>}
      </div>
      {!minimized && <Body><ItemBody item={item} fileUrl={fileUrl} diffUrl={diffUrl} compareUrls={compareUrls} onEditNote={onEditNote} /></Body>}
      {menu && onLayer && <LayerMenu at={menu} title={item.title} onPick={onLayer} onClose={closeMenu} />}
    </div>
  );
}

/** Full-screen viewer over everything. Esc (handled by the board), the one ✕ and the backdrop only shrink the card back to normal size; the card itself is closed from its title bar on the board. */
export function EnlargedItem({ item, fileUrl, diffUrl = null, compareUrls = null, onClose, onHistory, wrap }: {
  item: BoardItem; fileUrl: string | null; diffUrl?: string | null; compareUrls?: CompareUrls; onClose: () => void;
  /** Toggles the history panel; `wrap` puts that panel (when open) around the item body. */
  onHistory?: () => void; wrap?: (body: ReactNode) => ReactNode;
}) {
  const turn = turnLabel(item);
  return createPortal(
    <div className="bd-overlay" role="dialog" aria-label={`${item.title} enlarged`}
      onPointerDown={(e) => { if (e.target === e.currentTarget) onClose(); }}>
      <div className="bd-overlay-card">
        <div className="bd-titlebar bd-titlebar-large" title={itemPath(item)}>
          <span className="bd-kind-icon" aria-hidden="true">{KIND_ICON[item.kind]}</span>
          <span className="bd-title">{item.title}</span>
          {turn && <span className="bd-turn">{turn}</span>}
          <AgentBadge item={item} />
          <span className="bd-kind">{KIND_LABEL[item.kind]}</span>
          <span className="bd-hint">Esc to close</span>
          {onHistory && <button type="button" className="bd-btn" aria-label={`History of ${item.title}`} title="History" onClick={onHistory}><HistoryIcon size={14} /></button>}
          <button type="button" className="bd-btn" aria-label="Close" title="Back to the board" onClick={onClose}><X size={14} /></button>
        </div>
        {(wrap ?? ((body: ReactNode) => body))(<Body><ItemBody item={item} fileUrl={fileUrl} diffUrl={diffUrl} compareUrls={compareUrls} enlarged /></Body>)}
      </div>
    </div>, document.body);
}
