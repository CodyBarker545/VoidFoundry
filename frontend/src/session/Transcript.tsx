import { useState } from "react";
import Markdown from "../Markdown";
import { Thumbnail } from "../workbench/Attachments";
import { DismissButton } from "./ActionsMenu";
import { diffCounts, object, rewindTarget, text, type ApprovalItem, type Item, type Telemetry, type Turn } from "./timeline";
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

/** A readable request: a title, the command or paths, a short message; the raw record sits behind Details. */
const approvalSummary = (item: ApprovalItem) => {
  const d = object(item.details);
  const paths = Array.isArray(d.paths) ? d.paths.filter((p): p is string => typeof p === "string") : [];
  if (text(d.tool) === "ExitPlanMode") return "the plan";
  return text(d.command) || paths.join(", ") || text(d.tool) || item.label;
};

const short = (value: string) => value.length > 120 ? value.slice(0, 120) + "…" : value;
/** One plain line per provider event: its name and a short summary, never a JSON box. */
function EventLines({ entries, hideName }: { entries: { label: string; data: Record<string, unknown> }[]; hideName?: boolean }) {
  return <ul className="ss-events">{entries.map((entry, index) => {
    const name = entry.label === "provider.other" ? text(entry.data.method) || text(entry.data.message) || "provider event" : entry.label;
    const summary = Object.entries(entry.data).filter(([field, value]) => (typeof value === "string" || typeof value === "number") && value !== name)
      .map(([field, value]) => field + ": " + value).join(" · ");
    return <li key={index}>{!hideName && <span className="ss-ev-name">{name}</span>}{summary && <span className="ss-ev-sum"> {short(summary)}</span>}</li>;
  })}</ul>;
}

/** The pending request, docked above the message box. */
export function ApprovalCard({ item, approve, busy }: { item: ApprovalItem; approve: (id: string, decision: Decision, note?: string) => void; busy: (id: string) => boolean }) {
  const [note, setNote] = useState("");
  const details = object(item.details);
  const plan = text(details.tool) === "ExitPlanMode";
  const blocked = plan ? text(details.blocked) : "";
  const act = (decision: Decision) => { if (!busy(item.id) && !(blocked && decision !== "deny")) approve(item.id, decision, plan && decision === "deny" && note.trim() ? note.trim() : undefined); };
  return <section className="ss-approval" aria-label="Approval request" tabIndex={0}
    onKeyDown={e => {
      if ((e.target as HTMLElement).closest("input, textarea")) return;
      const key = e.key.toLowerCase();
      if (busy(item.id) || e.repeat || e.ctrlKey || e.metaKey || e.altKey) return;
      if (key === "a") { e.preventDefault(); act("allow"); }
      else if (key === "d") { e.preventDefault(); act("deny"); }
      else if (key === "escape") { e.preventDefault(); e.stopPropagation(); act("deny"); }
    }}>
    <ApprovalBody item={item} />
    {plan && <input className="ss-plan-note" aria-label="Note for Claude (optional)" placeholder="Optional note for Claude when you keep planning"
      maxLength={500} value={note} disabled={busy(item.id)} onChange={e => setNote(e.target.value)} />}
    {plan ? <div className="wb-actions ss-approve-actions">
      <button className="primary" disabled={busy(item.id) || !!blocked} title={blocked || undefined} onClick={() => act("allow")}>Approve plan</button>
      <button disabled={busy(item.id)} onClick={() => act("deny")}>Keep planning</button>
    </div> : <div className="wb-actions ss-approve-actions">
      {APPROVALS.filter(([choice]) => !(details.push === true && choice === "allow_session")).map(([choice, label]) => <button key={choice} className={choice === "allow" ? "primary" : undefined} disabled={busy(item.id)}
        onClick={() => approve(item.id, choice)}>{label}</button>)}
    </div>}
  </section>;
}

function ApprovalBody({ item }: { item: ApprovalItem }) {
  const details = object(item.details);
  const command = text(details.command), tool = text(details.tool), message = text(details.message), diff = text(details.diff), environment = text(details.environment);
  const paths = Array.isArray(details.paths) ? details.paths.filter((p): p is string => typeof p === "string") : [];
  if (tool === "ExitPlanMode") {
    const blocked = text(details.blocked);
    return <>
      <h5>Approve this plan?</h5>
      <div className="ss-plan-text" role="region" aria-label="Proposed plan" tabIndex={0}><Markdown text={text(details.plan)} /></div>
      {blocked && <p className="ss-text" role="note">Approve is off: {blocked}</p>}
    </>;
  }
  const title = details.push === true ? "Allow push?" : item.label === "command" || command ? "Allow command?" : paths.length ? "Allow edit?"
    : tool ? "Allow " + tool + "?" : "Approval needed · " + item.label;
  const counts = diff ? diffCounts(diff) : undefined;
  return <>
    <h5>{title}</h5>
    {command && <code className="ss-cmd">{command}</code>}
    {environment && <p className="ss-text">Environment: {environment}</p>}
    {paths.map(path => <code className="ss-cmd" key={path}>{path}</code>)}
    {counts && <small className="ss-counts">+{counts.added} −{counts.removed}</small>}
    {message && <p className="ss-text">{message}</p>}
    <details className="ss-details"><summary>Details</summary><pre className="ss-pre">{JSON.stringify(item.details, null, 2)}</pre></details>
  </>;
}

function TranscriptItem({ item, attachments, canApprove, approve, busy, rewind, dismissed, dismiss }: { item: Item; attachments: string;
  canApprove: boolean; approve: (id: string, decision: Decision, note?: string) => void; busy: (id: string) => boolean; rewind: Rewinding;
  dismissed: ReadonlySet<number>; dismiss: (key: number) => void }) {
  switch (item.kind) {
    case "checkpoint": return !rewind.canRewind ? null : rewind.open === item.checkpoint
      ? <div className="wb-actions ss-confirm" role="group" aria-label="Confirm rewind">
        <p>Files will be restored to {rewindTarget(item.turn, item.reason)}. The agent still remembers the later turns.</p>
        <button disabled={rewind.busy} onClick={() => rewind.confirm(item.checkpoint)}>Rewind files</button>
        <button onClick={() => rewind.ask(undefined)}>Cancel</button>
      </div>
      : <div className="wb-actions ss-rewind"><button className="ss-rewind-btn" disabled={rewind.busy} onClick={() => rewind.ask(item.checkpoint)}>
        {item.reason !== "before_rewind" ? "Rewind files to here" : item.undoes ? "Undo that rewind" : "Files saved before a failed rewind"}</button></div>;
    case "message": return item.text ? <div className="ss-assistant"><Markdown text={item.text} /></div> : null;
    case "context": return <p className="ss-context">{item.text}</p>;
    case "notice":
      if (item.tone === "warning" && item.sticky) return <p className="ss-notice ss-warning">{item.text}</p>;
      if (item.tone === "warning") return dismissed.has(item.key) ? null : <div className="ss-notice ss-warning ss-dismissible">
        <span>{item.text}</span><DismissButton label="Dismiss warning" onClick={() => dismiss(item.key)} /></div>;
      return <p className={"ss-notice" + (item.tone ? " ss-" + item.tone : "")} title={item.title}>{item.text}</p>;
    case "sent": return <div className="ss-user">
      <p className="ss-user-text">{item.text}</p>
      {item.images > 0 && <div className="ss-user-images">
        {item.attachments.map(id => <Thumbnail key={id} src={attachments + "/" + encodeURIComponent(id)} alt="Attached image" />)}
        <small>{item.images} image{item.images === 1 ? "" : "s"} attached</small>
      </div>}
    </div>;
    case "collapsed": return <details className="ss-other">
      <summary>{item.entries.length === 1 ? item.entries[0].label : item.entries.length + " provider events"}</summary>
      <EventLines entries={item.entries} hideName={item.entries.length === 1} />
    </details>;
    case "other": return <details className="ss-other">
      <summary>{item.entries.length} background event{item.entries.length === 1 ? "" : "s"}</summary>
      <EventLines entries={item.entries} />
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
    case "approval":
      // A pending request is pinned above the message box (ApprovalCard); here it is only a one-line record.
      if (!item.outcome && canApprove) return null;
      return <p className="ss-record" title={item.outcome}>{!item.outcome ? "Not answered" : /^deny/.test(item.outcome) ? (text(object(item.details).tool) === "ExitPlanMode" ? "Kept planning" : "Denied") : "Allowed"}: {approvalSummary(item)}</p>;
  }
}

const NONE: ReadonlySet<number> = new Set();
const FOLDABLE = new Set(["tool", "reasoning", "approval", "other", "collapsed"]);
type ToolRow = Extract<Item, { kind: "tool" }>;
const toolFailed = (item: ToolRow) => item.exit !== undefined ? item.exit !== 0 : /fail|error|denied|declined|refused/i.test(item.status);

/** Runs of consecutive tool rows, thinking, answered approvals and background events fold into one line; a pending approval is pinned elsewhere. */
function fold(items: Item[], canApprove: boolean): (Item | Item[])[] {
  const out: (Item | Item[])[] = [];
  let run: Item[] = [];
  const flush = () => {
    if (run.some(item => item.kind === "tool" || item.kind === "approval")) out.push(run); else out.push(...run);
    run = [];
  };
  for (const item of items) {
    if (item.kind === "approval" && !item.outcome && canApprove) continue;
    if (FOLDABLE.has(item.kind)) run.push(item);
    else { flush(); out.push(item); }
  }
  flush();
  return out;
}

const plural = (n: number, one: string, many = one + "s") => n + " " + (n === 1 ? one : many);
function classify(label: string): "ran" | "read" | "searched" | "edited" | "used" {
  const name = label.toLowerCase();
  if (/^(shell|bash|command|exec|run|terminal)/.test(name)) return "ran";
  if (/^(read|view|cat)/.test(name)) return "read";
  if (/^(grep|glob|search|find|websearch|web_search|ls)/.test(name)) return "searched";
  if (/^(edit|write|patch|update|multiedit|notebook)/.test(name)) return "edited";
  return "used";
}
/** The summary reads as one line; only its trailing "N failed" is marked, so one failed step does not colour the rest. */
function FoldLine({ run }: { run: Item[] }) {
  const line = foldSummary(run);
  const failed = run.filter(item => item.kind === "tool" && toolFailed(item)).length;
  if (!failed) return <>{line}</>;
  const mark = failed + " failed";
  return <>{line.slice(0, -mark.length)}<span className="ss-fold-count">{mark}</span></>;
}
export function foldSummary(run: Item[]): string {
  const count = { ran: 0, read: 0, searched: 0, edited: 0, used: 0 };
  let approvals = 0, failed = 0;
  for (const item of run) {
    if (item.kind === "tool") { count[classify(item.label)]++; if (toolFailed(item)) failed++; }
    else if (item.kind === "approval") approvals++;
  }
  const parts = [count.ran && "ran " + plural(count.ran, "command"), count.read && "read " + plural(count.read, "file"),
    count.searched && "searched " + plural(count.searched, "time"), count.edited && "edited " + plural(count.edited, "file"),
    count.used && "used " + plural(count.used, "tool"), approvals && plural(approvals, "approval"), failed && failed + " failed"].filter(Boolean) as string[];
  const line = parts.join(", ");
  return line.charAt(0).toUpperCase() + line.slice(1);
}

export function Transcript({ turns, attachments, canApprove, approve, busy, rewind, running = false, dismissed = NONE, dismiss = () => {} }: {
  turns: Turn[]; attachments: string; canApprove: boolean; approve: (id: string, decision: Decision, note?: string) => void;
  busy: (id: string) => boolean; rewind: Rewinding;
  running?: boolean; dismissed?: ReadonlySet<number>; dismiss?: (key: number) => void;
}) {
  return <>{turns.map((turn, turnIndex) => <section className={"ss-turn" + (turn.undone ? " ss-undone" : "")} key={turn.key}>
    {turn.number !== undefined && <h4>Turn {turn.number}{turn.undone && <small> · files rewound</small>}</h4>}
    {fold(turn.items, canApprove).map((entry, index, all) => {
      const row = (item: Item) => <TranscriptItem key={item.key} item={item} attachments={attachments} canApprove={canApprove}
        approve={approve} busy={busy} rewind={rewind} dismissed={dismissed} dismiss={dismiss} />;
      if (!Array.isArray(entry)) return row(entry);
      const live = running && turnIndex === turns.length - 1 && !all.slice(index + 1).some(Array.isArray);
      const latest = [...entry].reverse().find((item): item is ToolRow => item.kind === "tool");
      return <details className="ss-fold" key={entry[0].key}>
        <summary>{!live ? <FoldLine run={entry} /> : latest ? "Running: " + (latest.summary || latest.label) : <>Running: <FoldLine run={entry} /></>}</summary>
        <div className="ss-fold-body">{entry.map(row)}</div>
      </details>;
    })}
    {(turn.status === "failed" || turn.status === "interrupted") &&
      <p className={"ss-notice " + (turn.status === "failed" ? "ss-error" : "ss-warning")}>{turn.failure ?? "Turn " + turn.outcome}</p>}
  </section>)}</>;
}
