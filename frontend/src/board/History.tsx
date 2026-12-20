// Item history: the versions of a file across this session's turns (newest first), the prompt that made each,
// and the same path in other sessions. Read-only: nothing here ever writes to the board.
import { useEffect, useMemo, useState, type ReactNode } from "react";
import {
  itemFileUrl, loadHistory, revisionDiffUrl, type BoardItem, type HistoryOrigin, type HistoryStatus, type HistoryVersion,
  type ItemHistory, type ItemKind, type OtherSession,
} from "./api";
import { Body, DiffText, ItemBody, Loading, Missing, useFile } from "./viewers";

const PROMPT_PREVIEW = 200;
const STATUS_LABEL: Record<HistoryStatus, string> = { added: "Added", changed: "Changed", deleted: "Deleted", start: "Session start" };
const WHO: Record<HistoryOrigin["by"], string> = { human: "You", agent: "Posted by agent", auto: "Automatic" };

const when = (at: string | null) => {
  if (!at) return null;
  const d = new Date(at);
  return Number.isNaN(d.getTime()) ? at : d.toLocaleString();
};

/** The prompt as text (never HTML): the first 200 characters, the rest behind a toggle. */
function Prompt({ text }: { text: string | null }) {
  const [more, setMore] = useState(false);
  if (!text) return null;
  const long = text.length > PROMPT_PREVIEW;
  return <p className="bh-prompt">{long && !more ? text.slice(0, PROMPT_PREVIEW) + "…" : text}
    {long && <> <button type="button" className="bh-link" aria-expanded={more} onClick={() => setMore(!more)}>{more ? "less" : "more"}</button></>}</p>;
}

/** What the viewer should be for a file at an old revision: the item's own kind when it reads a file, else from the extension. */
function kindFor(item: BoardItem, path: string): ItemKind {
  if (item.kind === "model" || item.kind === "image" || item.kind === "code" || item.kind === "document") return item.kind;
  if (/\.(png|jpe?g|gif|webp)$/i.test(path)) return "image";
  if (/\.(glb|gltf)$/i.test(path)) return "model";
  if (/\.(md|txt)$/i.test(path)) return "document";
  return "code";
}

const versionKey = (v: HistoryVersion, i: number) => `${i}:${v.revision}`;

/** One chosen version: the file as it was (File), and what that turn changed (Changes). */
function VersionView({ item, path, version, projectId, sessionId }: {
  item: BoardItem; path: string; version: HistoryVersion; projectId: string; sessionId: string;
}) {
  const [tab, setTab] = useState<"file" | "changes">("file");
  const deleted = version.status === "deleted";
  const canDiff = version.status !== "start";
  const showing = deleted ? "changes" : tab;
  const diff = useFile(showing === "changes" && canDiff ? revisionDiffUrl(projectId, sessionId, path, version.previous, version.revision) : null, false);
  const revisionItem = useMemo<BoardItem>(() => ({
    ...item, kind: kindFor(item, path), content: { path, revision: version.revision }, source: {},
  }), [item, path, version.revision]);
  const fileUrl = itemFileUrl(revisionItem, projectId, sessionId);
  let body: ReactNode;
  if (showing === "changes") {
    body = <>{deleted && <p className="bd-note-line">Deleted in turn {version.turn ?? "?"}</p>}
      {diff.missing ? <Missing /> : diff.text === undefined ? <Loading />
        : diff.text.trim() === "" ? <p className="bd-missing muted">No changes</p> : <DiffText text={diff.text} fallback={path} enlarged />}</>;
  } else {
    body = <ItemBody item={revisionItem} fileUrl={fileUrl} enlarged />;
  }
  return <div className="bh-version">
    <p className="bd-note-line muted">{STATUS_LABEL[version.status]}{version.turn != null ? ` in turn ${version.turn}` : ""} · {path}</p>
    {!deleted && canDiff && <div className="bd-tabs" role="tablist" aria-label="Version view">
      {(["file", "changes"] as const).map((t) => <button key={t} type="button" role="tab" aria-selected={tab === t}
        className={"bd-tab" + (tab === t ? " on" : "")} onClick={() => setTab(t)}>{t === "file" ? "File" : "Changes"}</button>)}
    </div>}
    <Body>{body}</Body>
  </div>;
}

function VersionRow({ v, selected, onSelect }: { v: HistoryVersion; selected: boolean; onSelect: () => void }) {
  const at = when(v.at);
  return <li className={"bh-row" + (selected ? " on" : "")}>
    <button type="button" className="bh-pick" aria-pressed={selected} onClick={onSelect}>
      <span className="bh-head">
        <span className={"bh-status bh-" + v.status}>{STATUS_LABEL[v.status]}</span>
        {v.turn != null && <span className="bd-turn">Turn {v.turn}</span>}
        {v.current && <span className="bh-current">Current</span>}
        {at && <span className="bh-time muted">{at}</span>}
      </span>
    </button>
    <Prompt text={v.prompt} />
  </li>;
}

function OriginEntry({ origin }: { origin: HistoryOrigin }) {
  const at = when(origin.at);
  return <div className="bh-row" aria-label="Origin">
    <span className="bh-head"><span className="bh-status">{WHO[origin.by]}</span>
      {origin.turn != null && <span className="bd-turn">Turn {origin.turn}</span>}
      {at && <span className="bh-time muted">{at}</span>}</span>
    <Prompt text={origin.prompt} />
  </div>;
}

function Others({ list, onOpen }: { list: OtherSession[]; onOpen: () => void }) {
  if (!list.length) return null;
  return <section className="bh-others" aria-label="Also changed in other sessions">
    <h3>Also changed in other sessions</h3>
    <ul>{list.map((s) => <li key={s.session_id} className="bh-row">
      <span className="bh-head"><strong>{s.provider}{s.model ? ` ${s.model}` : ""}</strong>
        {when(s.started_at) && <span className="bh-time muted">{when(s.started_at)}</span>}
        <a className="bh-link" href={`#/session/${encodeURIComponent(s.session_id)}`} onClick={onOpen}>Open session</a></span>
      <ul className="bh-changes">{s.changes.map((c, i) => <li key={i}>
        <span className="bh-head"><span className={"bh-status bh-" + c.status}>{STATUS_LABEL[c.status]}</span><span className="bd-turn">Turn {c.turn}</span></span>
        <Prompt text={c.prompt} /></li>)}</ul>
    </li>)}</ul>
  </section>;
}

/** The enlarged item's body with the history panel beside it; choosing a version swaps the body for that revision. */
export function HistoryLayout({ item, projectId, sessionId, onClose, children }: {
  item: BoardItem; projectId: string; sessionId: string; onClose: () => void; children: ReactNode;
}) {
  const [state, setState] = useState<{ data?: ItemHistory; error?: boolean }>({});
  const [attempt, setAttempt] = useState(0);
  const [picked, setPicked] = useState<string | null>(null);
  useEffect(() => {
    const abort = new AbortController();
    setState({});
    loadHistory(projectId, sessionId, item.id, abort.signal)
      .then((data) => { if (!abort.signal.aborted) setState({ data }); },
        () => { if (!abort.signal.aborted) setState({ error: true }); });
    return () => abort.abort();
  }, [projectId, sessionId, item.id, attempt]);

  const { data } = state;
  const chosen = data && picked !== null ? data.versions.find((v, i) => versionKey(v, i) === picked) : undefined;
  return <div className="bh-layout">
    <div className="bh-main">
      {chosen && data?.path ? <>
        <p className="bd-note-line"><button type="button" className="bh-link" onClick={() => setPicked(null)}>Back to the card</button></p>
        <VersionView key={picked!} item={item} path={data.path} version={chosen} projectId={projectId} sessionId={sessionId} />
      </> : children}
    </div>
    <aside className="bh-panel" aria-label={`History of ${item.title}`}>
      <h2>History</h2>
      {state.error && <div role="alert"><p className="bd-problem">The history could not be loaded.</p>
        <button type="button" className="bd-control" onClick={() => setAttempt((n) => n + 1)}>Retry</button></div>}
      {!state.error && !data && <p className="muted" role="status">Loading history…</p>}
      {data && <>
        {data.versions.length > 0
          ? <ul className="bh-list" aria-label="Versions">{data.versions.map((v, i) => {
            const key = versionKey(v, i);
            return <VersionRow key={key} v={v} selected={picked === key} onSelect={() => setPicked(picked === key ? null : key)} />;
          })}</ul>
          : <OriginEntry origin={data.origin} />}
        {data.truncated && <p className="bd-note-line muted">History is limited to recent turns and sessions.</p>}
        <Others list={data.other_sessions} onOpen={onClose} />
      </>}
    </aside>
  </div>;
}
