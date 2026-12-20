import { useState } from "react";
import Markdown from "../Markdown";
import { Thumbnail } from "../workbench/Attachments";
import { Usage } from "./Usage";
import { object, rewindTarget, text, type Item, type Telemetry, type Turn } from "./timeline";
import "./session.css";

export type Decision = "allow" | "allow_session" | "deny";
const APPROVALS: [Decision, string][] = [["allow", "Allow once"], ["allow_session", "Allow for session"], ["deny", "Deny"]];
const PREVIEW = 2_000;

export type Rewinding = { canRewind: boolean; open?: number; busy: boolean; ask: (checkpoint?: number) => void; confirm: (checkpoint: number) => void };

function Output({ value }: { value: string }) {
  const [all, setAll] = useState(false);
  const long = value.length > PREVIEW;
  return <>
    <pre className="ss-pre">{all || !long ? value : value.slice(0, PREVIEW) + "\n…"}</pre>
    {long && !all && <button type="button" className="ss-link" onClick={() => setAll(true)}>Show all</button>}
  </>;
}

function Plan({ data }: { data: Record<string, unknown> }) {
  const items = Array.isArray(data.items) ? data.items : [];
  return <section className="ss-plan" aria-label="Plan"><h5>Plan</h5>
    {text(data.text) && <p className="ss-text">{text(data.text)}</p>}
    {!!items.length && <ul>{items.map((entry, index) => {
      const item = object(entry);
      const summary = text(entry) || text(item.step) || text(item.content);
      const status = text(item.status);
      return summary ? <li key={index} data-status={status || undefined}>
        <span className="ss-box" aria-hidden="true">{status === "completed" ? "✓" : status === "in_progress" ? "…" : ""}</span>
        <span>{summary}</span>{status && <small> · {status.replaceAll("_", " ")}</small>}</li> : null;
    })}</ul>}
    {!items.length && !text(data.text) && <p>No pending items</p>}
  </section>;
}

function TranscriptItem({ item, attachments, canApprove, approve, busy, rewind }: { item: Item; attachments: string;
  canApprove: boolean; approve: (id: string, decision: Decision) => void; busy: (id: string) => boolean; rewind: Rewinding }) {
  switch (item.kind) {
    case "checkpoint": return !rewind.canRewind ? null : rewind.open === item.checkpoint
      ? <div className="wb-actions ss-confirm" role="group" aria-label="Confirm rewind">
        <p>Files will be restored to {rewindTarget(item.turn, item.reason)}. The agent still remembers the later turns.</p>
        <button disabled={rewind.busy} onClick={() => rewind.confirm(item.checkpoint)}>Rewind files</button>
        <button onClick={() => rewind.ask(undefined)}>Cancel</button>
      </div>
      : <div className="wb-actions"><button className="ss-link" disabled={rewind.busy} onClick={() => rewind.ask(item.checkpoint)}>
        {item.reason !== "before_rewind" ? "Rewind files to here" : item.undoes ? "Undo that rewind" : "Files saved before a failed rewind"}</button></div>;
    case "message": return item.text ? <div className="ss-assistant"><Markdown text={item.text} /></div> : null;
    case "context": return <p className="ss-context">{item.text}</p>;
    case "notice": return <p className={"ss-notice" + (item.tone ? " ss-" + item.tone : "")}>{item.text}</p>;
    case "sent": return <div className="ss-user">
      <p className="ss-user-text">{item.text}</p>
      {item.images > 0 && <div className="ss-user-images">
        {item.attachments.map(id => <Thumbnail key={id} src={attachments + "/" + encodeURIComponent(id)} alt="Attached image" />)}
        <small>{item.images} image{item.images === 1 ? "" : "s"} attached</small>
      </div>}
    </div>;
    case "collapsed": return <details className="ss-other">
      <summary>{item.entries.length === 1 ? item.entries[0].label : item.entries.length + " provider events"}</summary>
      {item.entries.map((entry, index) => <pre className="ss-pre" key={index}>{JSON.stringify(entry.data, null, 2)}</pre>)}
    </details>;
    case "other": return <details className="ss-other">
      <summary>Other events{item.entries.length > 1 ? " · " + item.entries.length : ""}</summary>
      {item.entries.map((entry, index) => <pre className="ss-pre" key={index}>{entry.label + " " + JSON.stringify(entry.data, null, 2)}</pre>)}
    </details>;
    case "reasoning": return <details className="ss-think"><summary>Thinking</summary><p className="ss-text">{item.text}</p></details>;
    case "tool": {
      const status = item.status + (item.exit !== undefined ? " · Exit " + item.exit : "");
      const failed = item.exit !== undefined ? item.exit !== 0 : /fail|error|denied|declined|refused/i.test(item.status);
      return <details className={"ss-tool" + (failed ? " ss-failed" : "")}>
        <summary><span className="ss-tool-name">{item.label}</span>
          {item.summary && <span className="ss-tool-summary" title={item.summary}>{item.summary}</span>}
          <span className="ss-tool-status">{status}</span></summary>
        {item.input && <><h6>Input</h6><pre className="ss-pre">{item.input}</pre></>}
        {item.output ? <><h6>Output</h6><Output value={item.output} /></> : <p className="ss-muted">No output.</p>}
      </details>;
    }
    case "file": {
      const verb = /^(create|add|new)/i.test(item.change) ? "Created" : /^(delete|remove)/i.test(item.change) ? "Deleted" : "Edited";
      const line = <><span>{verb}</span> <code className="ss-path" title={item.path}>{item.path}</code>
        {item.diff && <span className="ss-counts"> (+{item.added} −{item.removed})</span>}</>;
      return item.diff
        ? <details className="ss-edit"><summary>{line}</summary><pre className="ss-pre ss-diff">{item.diff}</pre></details>
        : <p className="ss-edit-line">{line}</p>;
    }
    case "plan": return <Plan data={item.data} />;
    case "approval": return <section className="ss-approval" aria-label="Approval request" tabIndex={0}
      onKeyDown={e => {
        const key = e.key.toLowerCase();
        if (canApprove && !item.outcome && !busy(item.id) && !e.repeat && !e.ctrlKey && !e.metaKey
            && !e.altKey && (key === "a" || key === "d")) {
          e.preventDefault();
          approve(item.id, key === "a" ? "allow" : "deny");
        }
      }}>
      <h5>Approval · {item.label}</h5>
      <pre className="ss-pre">{JSON.stringify(item.details, null, 2)}</pre>
      {item.outcome ? <p>{item.outcome}</p> : canApprove && <div className="wb-actions">
        {APPROVALS.map(([choice, label]) => <button key={choice} disabled={busy(item.id)}
          onClick={() => approve(item.id, choice)}>{label}</button>)}
      </div>}
    </section>;
  }
}

export function Transcript({ turns, attachments, canApprove, approve, busy, rewind, usage }: {
  turns: Turn[]; attachments: string; canApprove: boolean; approve: (id: string, decision: Decision) => void;
  busy: (id: string) => boolean; rewind: Rewinding; usage: Record<number, Telemetry> | undefined;
}) {
  return <>{turns.map(turn => <section className={"ss-turn" + (turn.undone ? " ss-undone" : "")} key={turn.key}>
    {turn.number !== undefined && <h4>Turn {turn.number}{turn.undone && <small> · files rewound</small>}</h4>}
    {turn.items.map(item => <TranscriptItem key={item.key} item={item} attachments={attachments} canApprove={canApprove}
      approve={approve} busy={busy} rewind={rewind} />)}
    {(turn.status === "failed" || turn.status === "interrupted") &&
      <p className={"ss-notice " + (turn.status === "failed" ? "ss-error" : "ss-warning")}>Turn {turn.outcome}</p>}
    {turn.number !== undefined && <Usage label={"Turn " + turn.number + " usage"} telemetry={usage?.[turn.key]} />}
  </section>)}</>;
}
