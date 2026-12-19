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
export const NOT_AVAILABLE = "File not available yet";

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

export type BodyProps = { item: BoardItem; enlarged?: boolean; fileUrl: string | null };

/** The item's own content, used on the board card and in the enlarged view. */
export function ItemBody({ item, enlarged, fileUrl }: BodyProps) {
  const backed = isFileBacked(item);
  const binary = item.kind === "image" || item.kind === "model";
  const file = useFile(backed ? fileUrl : null, binary);
  if (backed && file.missing) return <Missing />;
  if (item.kind === "model") {
    if (!backed) return <Missing />;
    if (!file.blobUrl) return <p className="bd-missing muted">Loading…</p>;
    // camera-controls = orbit and zoom by pointer inside the card; auto-rotate stays off.
    return <model-viewer className="bd-model" src={file.blobUrl} alt={item.title} camera-controls=""
      touch-action="none" interaction-prompt="none" shadow-intensity="1" />;
  }
  if (item.kind === "image") {
    if (!backed) return <Missing />;
    if (!file.blobUrl) return <p className="bd-missing muted">Loading…</p>;
    return <img className="bd-image" src={file.blobUrl} alt={item.title} draggable={false} />;
  }
  const text = backed ? file.text : item.content.text ?? "";
  if (text === undefined) return <p className="bd-missing muted">Loading…</p>;
  if (item.kind === "code") return <pre className="bd-code" tabIndex={0}>{highlight(text)}</pre>;
  if (item.kind === "diff") {
    const fileName = diffFileName(text, item.title);
    return <div className="bd-diff"><DiffView
      data={{ oldFile: { fileName }, newFile: { fileName }, hunks: [text] }}
      diffViewMode={enlarged ? DiffModeEnum.Split : DiffModeEnum.Unified}
      diffViewTheme="dark" diffViewHighlight diffViewWrap={false} diffViewFontSize={12} /></div>;
  }
  if (item.kind === "document") return <div className="bd-doc"><Markdown text={text} /></div>;
  return <div className="bd-note">{text}</div>;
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
export function ItemCard({ item, fileUrl, onEnlarge, onHide }: {
  item: BoardItem; fileUrl: string | null; onEnlarge: () => void; onHide: () => void;
}) {
  return (
    <div className="bd-card" data-item-id={item.id}>
      <div className="bd-titlebar">
        <span className="bd-kind-icon" aria-hidden="true">{KIND_ICON[item.kind]}</span>
        <span className="bd-title">{item.title}</span>
        <span className="bd-kind">{KIND_LABEL[item.kind]}</span>
        <button type="button" className="bd-btn bd-first" aria-label={`Enlarge ${item.title}`} title="Enlarge"
          onPointerDown={(e) => e.stopPropagation()} onClick={onEnlarge}><Maximize2 size={12} /></button>
        <button type="button" className="bd-btn" aria-label={`Hide ${item.title}`} title="Hide"
          onPointerDown={(e) => e.stopPropagation()} onClick={onHide}><EyeOff size={12} /></button>
      </div>
      <Body><ItemBody item={item} fileUrl={fileUrl} /></Body>
    </div>
  );
}

/** Full-screen viewer over everything. Esc (handled by the board) or the close button closes it. */
export function EnlargedItem({ item, fileUrl, onClose }: { item: BoardItem; fileUrl: string | null; onClose: () => void }) {
  return createPortal(
    <div className="bd-overlay" role="dialog" aria-label={`${item.title} enlarged`}
      onPointerDown={(e) => { if (e.target === e.currentTarget) onClose(); }}>
      <div className="bd-overlay-card">
        <div className="bd-titlebar bd-titlebar-large">
          <span className="bd-kind-icon" aria-hidden="true">{KIND_ICON[item.kind]}</span>
          <span className="bd-title">{item.title}</span>
          <span className="bd-kind">{KIND_LABEL[item.kind]}</span>
          <span className="bd-hint">Esc to close</span>
          <button type="button" className="bd-btn" aria-label="Close" onClick={onClose}><X size={14} /></button>
        </div>
        <Body><ItemBody item={item} fileUrl={fileUrl} enlarged /></Body>
      </div>
    </div>, document.body);
}


