// Item viewers: what a board card (and its enlarged view) shows for each kind of item.
import { ModelViewerElement } from "@google/model-viewer";
import { DiffModeEnum, DiffView } from "@git-diff-view/react";
import "@git-diff-view/react/styles/diff-view.css";
import { Component, useEffect, useRef, useState, type DetailedHTMLProps, type HTMLAttributes, type ReactNode } from "react";
import { createPortal } from "react-dom";
import { Box, EyeOff, FileDiff, FileText, Image as ImageIcon, Maximize2, StickyNote, X, Code } from "lucide-react";
import Markdown from "../Markdown";
import { isFileBacked, type BoardItem, type ItemKind } from "./api";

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
  model: "3D model", image: "Image", code: "Code", diff: "Diff", document: "Document", note: "Note",
};
const KIND_ICON: Record<ItemKind, ReactNode> = {
  model: <Box size={13} />, image: <ImageIcon size={13} />, code: <Code size={13} />,
  diff: <FileDiff size={13} />, document: <FileText size={13} />, note: <StickyNote size={13} />,
};
// Draco and KTX2 decoders are served from our own build, not the CDN model-viewer defaults to.
ModelViewerElement.dracoDecoderLocation = "/board-assets/draco/";
ModelViewerElement.ktx2TranscoderLocation = "/board-assets/basis/";
export const NOT_AVAILABLE = "File not available";

/** The file bytes of a file-backed item, fetched with the guard header; `missing` while the route is absent. */
function useFile(url: string | null, binary: boolean) {
  const [state, setState] = useState<{ text?: string; blobUrl?: string; missing?: boolean }>({});
  useEffect(() => {
    if (!url) return;
    const abort = new AbortController();
    let made: string | undefined;
    setState({});
    fetch(url, { headers: { "X-Void-Foundry": "local" }, signal: abort.signal })
      .then(async (r) => {
        if (!r.ok) throw new Error("missing");
        if (binary) {
          const blob = await r.blob();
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

function Missing() { return <p className="bd-missing muted">{NOT_AVAILABLE}</p>; }
const Loading = () => <p className="bd-missing muted">Loading…</p>;

export const TEXT_MAX = 1024 * 1024;

function DiffText({ text, fallback, enlarged }: { text: string; fallback: string; enlarged?: boolean }) {
  const fileName = diffFileName(text, fallback);
  return <div className="bd-diff"><DiffView
    data={{ oldFile: { fileName }, newFile: { fileName }, hunks: [text] }}
    diffViewMode={enlarged ? DiffModeEnum.Split : DiffModeEnum.Unified}
    diffViewTheme="dark" diffViewHighlight diffViewWrap={false} diffViewFontSize={12} /></div>;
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
      <pre className="bd-code" tabIndex={0}>{highlight(long ? text.slice(0, TEXT_MAX) : text)}</pre></>;
  }
  return <div className="bd-withtabs">{tabs}<div className="bd-tabbody">{body}</div></div>;
}

export type BodyProps = { item: BoardItem; enlarged?: boolean; fileUrl: string | null; diffUrl?: string | null };

function LiveBody({ item, enlarged, fileUrl, diffUrl = null }: BodyProps) {
  const backed = isFileBacked(item);
  const binary = item.kind === "image" || item.kind === "model";
  const file = useFile(backed ? fileUrl : null, binary);
  if (backed && file.missing) return <Missing />;
  if (item.kind === "model") {
    if (!backed) return <Missing />;
    if (!file.blobUrl) return <Loading />;
    return <Model src={file.blobUrl} title={item.title} path={item.content.path} />;
  }
  if (item.kind === "image") {
    if (!backed) return <Missing />;
    if (!file.blobUrl) return <Loading />;
    return <img className="bd-image" src={file.blobUrl} alt={item.title} draggable={false} />;
  }
  const text = backed ? file.text : item.content.text ?? "";
  if (text === undefined) return <Loading />;
  if (item.kind === "code") return backed
    ? <CodeFile item={item} fileUrl={fileUrl} diffUrl={diffUrl} text={text} enlarged={enlarged} />
    : <pre className="bd-code" tabIndex={0}>{highlight(text)}</pre>;
  if (item.kind === "diff") return <DiffText text={text} fallback={item.title} enlarged={enlarged} />;
  if (item.kind === "document") {
    const plain = backed && /\.txt$/i.test(item.content.path ?? "");
    return plain ? <pre className="bd-code bd-plain" tabIndex={0}>{text.length > TEXT_MAX ? text.slice(0, TEXT_MAX) : text}</pre>
      : <div className="bd-doc"><Markdown text={text.length > TEXT_MAX ? text.slice(0, TEXT_MAX) : text} /></div>;
  }
  return <div className="bd-note">{text}</div>;
}

/** The item's own content, used on the board card and in the enlarged view. */
export function ItemBody(props: BodyProps) {
  if (props.item.content.deleted) {
    return <p className="bd-missing muted">Deleted in turn {props.item.source.turn ?? "?"}</p>;
  }
  return <LiveBody {...props} />;
}

/** A body that keeps wheel and drag input to itself so scrolling or orbiting never pans the board. */
/** One broken viewer must not blank the board. */
class Safe extends Component<{ children: ReactNode }, { failed: boolean }> {
  state = { failed: false };
  static getDerivedStateFromError() { return { failed: true }; }
  render() { return this.state.failed ? <p className="bd-missing muted">Can't show this item</p> : this.props.children; }
}

function Body({ children }: { children: ReactNode }) {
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
/** "Turn 3" for items the server made after a turn. */
const turnLabel = (item: BoardItem) => (item.origin === "auto" && item.source.turn != null ? `Turn ${item.source.turn}` : null);

export function ItemCard({ item, fileUrl, diffUrl = null, fresh, onEnlarge, onHide }: {
  item: BoardItem; fileUrl: string | null; diffUrl?: string | null; fresh?: boolean; onEnlarge: () => void; onHide: () => void;
}) {
  const turn = turnLabel(item);
  return (
    <div className={"bd-card" + (fresh ? " bd-fresh" : "")} data-item-id={item.id}>
      <div className="bd-titlebar" title={item.content.path}>
        <span className="bd-kind-icon" aria-hidden="true">{KIND_ICON[item.kind]}</span>
        <span className="bd-title">{item.title}</span>
        {turn && <span className="bd-turn">{turn}</span>}
        <span className="bd-kind">{KIND_LABEL[item.kind]}</span>
        <button type="button" className="bd-btn bd-first" aria-label={`Enlarge ${item.title}`} title="Enlarge"
          onPointerDown={(e) => e.stopPropagation()} onClick={onEnlarge}><Maximize2 size={12} /></button>
        <button type="button" className="bd-btn" aria-label={`Hide ${item.title}`} title="Hide"
          onPointerDown={(e) => e.stopPropagation()} onClick={onHide}><EyeOff size={12} /></button>
      </div>
      <Body><ItemBody item={item} fileUrl={fileUrl} diffUrl={diffUrl} /></Body>
    </div>
  );
}

/** Full-screen viewer over everything. Esc (handled by the board) or the close button closes it. */
export function EnlargedItem({ item, fileUrl, diffUrl = null, onClose }: {
  item: BoardItem; fileUrl: string | null; diffUrl?: string | null; onClose: () => void;
}) {
  const turn = turnLabel(item);
  return createPortal(
    <div className="bd-overlay" role="dialog" aria-label={`${item.title} enlarged`}
      onPointerDown={(e) => { if (e.target === e.currentTarget) onClose(); }}>
      <div className="bd-overlay-card">
        <div className="bd-titlebar bd-titlebar-large" title={item.content.path}>
          <span className="bd-kind-icon" aria-hidden="true">{KIND_ICON[item.kind]}</span>
          <span className="bd-title">{item.title}</span>
          {turn && <span className="bd-turn">{turn}</span>}
          <span className="bd-kind">{KIND_LABEL[item.kind]}</span>
          <span className="bd-hint">Esc to close</span>
          <button type="button" className="bd-btn" aria-label="Close" onClick={onClose}><X size={14} /></button>
        </div>
        <Body><ItemBody item={item} fileUrl={fileUrl} diffUrl={diffUrl} enlarged /></Body>
      </div>
    </div>, document.body);
}


