import { EscalationPanel } from "./escalation/EscalationPanel";
import { IntegrationLink } from "./integrations/Integrations";
import { ApprovalError, ChangeApproval, type MergeResult, OPERATOR_PREFIX, approvalCall, approvalReason, useChangeApproval } from "./workbench/approval";
import { ContextMeter } from "./workbench/ContextMeter";
import { ChangeAssets } from "./changes/AssetPreview";
import { AttachmentTray, type Attachment, MAX_ATTACHMENTS, attachmentMessage, imageFiles, uploadImage } from "./workbench/Attachments";
import { ReviewPanel, type ReviewRequest } from "./workbench/ReviewPanel";
import { useEffect, useMemo, useRef, useState } from "react";
import type { FormEvent } from "react";
import "./workbench.css";

type Telemetry = Record<string, number | null | string[]>;
type AgentSession = {
  id: string; provider: string; model: string | null; effort: string | null; mode: string;
  state: string; outcome: string | null; branch: string | null; turns: number;
  running: boolean; interruptible: boolean; telemetry: Telemetry; error?: string | null; images?: boolean;
};
type Detail = AgentSession & { turn_telemetry: Record<number, Telemetry> };
type Model = { id: string | null; modes: string[] };
type Provider = { id: string; name: string; efforts: string[]; models: Model[] };
type Directory = { sessions: AgentSession[]; providers: Provider[]; enabled: boolean };
type Entry = { sequence: number; kind: string; data: Record<string, unknown>; at?: string };
type Decision = "allow" | "allow_session" | "deny";
type TextItem = { kind: "message" | "reasoning"; key: number; text: string };
type ToolItem = { kind: "tool"; key: number; label: string; summary: string; status: string; output: string; exit?: number };
type ApprovalItem = { kind: "approval"; key: number; id: string; label: string; details: unknown; outcome?: string };
type Item = TextItem | ToolItem | ApprovalItem |
  { kind: "file"; key: number; path: string; change: string; diff: string } |
  { kind: "plan"; key: number; data: Record<string, unknown> } |
  { kind: "notice"; key: number; text: string } |
  { kind: "sent"; key: number; text: string; images: number } |
  { kind: "checkpoint"; key: number; checkpoint: number; turn: number; reason: string; undoes?: boolean } |
  { kind: "collapsed"; key: number; entries: { label: string; data: Record<string, unknown> }[] };
type Turn = { key: number; number?: number; items: Item[]; outcome?: string };

function DiffApproval({ url, refreshVersion, refreshSession, assets }: { url: string; refreshVersion: number; refreshSession: () => void; assets?: { projectId: string; changeId: string } }) {
  const approval = useChangeApproval(url, refreshVersion);
  const { review } = approval;
  const reason = approvalReason(review);
  const [merging, setMerging] = useState(false);
  const [result, setResult] = useState<MergeResult | null>(null);
  const [error, setError] = useState("");
  const [findingsFor, setFindingsFor] = useState<string | null>(null);
  const binding = JSON.stringify([review?.approval?.target, review?.approval?.patch_sha256, review?.findings, review?.reviews]);
  async function merge(confirm: boolean) {
    setMerging(true);
    setError("");
    setResult(null);
    setFindingsFor(null);
    try {
      setResult(await approvalCall<MergeResult>(url + "/merge", { target: review?.approval?.target, confirm }));
    } catch (e) {
      setError(failure(e));
      if (e instanceof ApprovalError && e.status === 409 && e.code === "findings") setFindingsFor(binding);
    } finally {
      await approval.refresh();
      refreshSession();
      setMerging(false);
    }
  }
  const disabled = merging || approval.busy || !!reason;
  const base = url.replace(/\/sessions\/[^/]+$/, "");
  return <>
    {assets && <ChangeAssets projectId={assets.projectId} changeId={assets.changeId}
      findings={(review?.findings ?? []).flatMap(f => f.rule ? [{ rule: f.rule, path: f.path }] : [])} />}
    {review && <><p>{review.outcome ? (review.findings ?? []).length + " review findings" : "Review pending"}</p>
      <ChangeApproval review={review} onApprove={() => void approval.approve()} onRevoke={approval.revoke} busy={merging || approval.busy} /></>}
    {review?.escalation && <EscalationPanel base={base} escalation={review.escalation}
      onResolved={() => { void approval.refresh(); refreshSession(); }} />}
    {reason && <p>{reason}</p>}
    {approval.error && <p role="alert">{approval.error}</p>}
    {error && <p role="alert">{error.startsWith(OPERATOR_PREFIX) ? <><strong>{OPERATOR_PREFIX}</strong>{error.slice(OPERATOR_PREFIX.length)}</> : error}</p>}
    {findingsFor === binding
      ? <button disabled={disabled} onClick={() => void merge(true)}>Merge anyway</button>
      : <button disabled={disabled} onClick={() => void merge(false)}>Merge</button>}
    {result && (result.merged
      ? <><p role="status">{result.already ? "Already merged" : "Merged"} at <code>{result.commit}</code>.</p>
        <IntegrationLink base={base} id={result.integration_id} /></>
      : <p role="alert">Merge stopped on conflicts: {result.conflicts.join(", ")}</p>)}
    {review?.findings?.map((finding, index) => { const f = object(finding); return <section key={index}><strong>{text(f.severity) || "Finding"}</strong> {text(f.path)}{typeof f.line === "number" && ":" + f.line}<p>{text(f.message) || text(f.evidence)}</p>{text(f.message) && text(f.evidence) && <p>{text(f.evidence)}</p>}</section>; })}
  </>;
}

const MODE_NAMES: Record<string, string> = { plan: "Plan", ask: "Ask", auto: "Auto" };
const METRICS = [
  ["uncached_input", "Uncached input"], ["cache_write", "Cache write"], ["cache_read", "Cache read"],
  ["output", "Output"], ["reasoning_output", "Reasoning output"], ["requests", "Requests"], ["cli_cost_usd", "CLI cost (USD)"],
];
const OUTPUT_LIMIT = 8_000;
const APPROVALS: [Decision, string][] = [["allow", "Allow once"], ["allow_session", "Allow for session"], ["deny", "Deny"]];
const text = (x: unknown) => typeof x === "string" ? x : "";
const object = (x: unknown): Record<string, unknown> =>
  x && typeof x === "object" && !Array.isArray(x) ? x as Record<string, unknown> : {};

async function request<T>(path: string, { data, signal }: { data?: unknown; signal?: AbortSignal } = {}): Promise<T> {
  const response = await fetch(path, {
    cache: "no-store", signal, method: data === undefined ? "GET" : "POST",
    headers: { "X-Void-Foundry": "local", "Content-Type": "application/json" },
    body: data === undefined ? undefined : JSON.stringify(data),
  });
  const body = await response.json().catch(() => null);
  if (!response.ok) {
    const detail = object(body).detail;
    const code = text(object(detail).code);
    throw Object.assign(new Error((code === "too_large" || code === "attachment_unknown" || code === "images_unsupported" ? attachmentMessage(code, true) : undefined) ?? (text(detail) || text(object(detail).detail) ||
      (response.status === 422 ? "Session request was rejected." : "Session request failed."))), { code });
  }
  return body as T;
}
const failure = (e: unknown) => e instanceof Error ? e.message : "Session request failed.";

const rewindTarget = (turn: unknown, reason: string) =>
  reason === "before_rewind" ? "just before the earlier rewind" : `the end of turn ${typeof turn === "number" ? turn : "?"}`;

function timeline(events: Entry[]): Turn[] {
  let turn: Turn = { key: 0, items: [] };
  const turns = [turn];
  const tools = new Map<string, ToolItem>();
  const approvals = new Map<string, ApprovalItem>();
  let draft: TextItem | undefined;
  let thoughts: TextItem | undefined;
  // The operator's message is recorded before the turn starts, so it opens the next turn.
  let sent: Item | undefined;
  const seen = new Set<number>();
  const saved = new Map<number, Item>();
  for (const { sequence: key, kind, data } of events) {
    if (kind === "message.sent") {
      if (seen.has(key)) continue;
      seen.add(key);
      if (sent) turns.push(turn = { key: sent.key, items: [sent] });
      sent = { kind: "sent", key, text: text(data.text), images: Array.isArray(data.attachments) ? data.attachments.length : 0 };
    } else if (kind === "turn.started") {
      turn = { key, number: turns.length, items: sent ? [sent] : [] };
      sent = undefined;
      turns.push(turn);
      draft = thoughts = undefined;
      tools.clear();
    } else if (kind === "message.delta" || kind === "message.completed") {
      if (!draft) {
        draft = { kind: "message", key, text: "" };
        turn.items.push(draft);
      }
      if (kind === "message.delta") draft.text += text(data.text);
      else {
        draft.text = text(data.text) || draft.text;
        draft = undefined;
      }
    } else if (kind === "reasoning.delta") {
      if (!thoughts) {
        thoughts = { kind: "reasoning", key, text: "" };
        turn.items.push(thoughts);
      }
      thoughts.text += text(data.text);
    } else if (kind === "tool.started" || kind === "tool.output" || kind === "tool.completed") {
      const id = text(data.call_id);
      let tool = tools.get(id);
      if (!tool) {
        tool = { kind: "tool", key, label: text(data.tool) || "Tool", summary: "", status: "Running", output: "" };
        if (id) tools.set(id, tool);
        turn.items.push(tool);
      }
      if (kind === "tool.started") tool.summary = text(data.summary);
      if (kind === "tool.output" || (kind === "tool.completed" && !tool.output)) {
        const part = kind === "tool.output" ? text(data.text) || text(data.output) : text(data.output);
        if (part && tool.output.length <= OUTPUT_LIMIT) {
          const output = [tool.output, part].filter(Boolean).join("\n");
          tool.output = output.length > OUTPUT_LIMIT ? output.slice(0, OUTPUT_LIMIT) + "\n[Output truncated]" : output;
        }
      }
      if (kind === "tool.completed") {
        tool.status = [text(data.status) || "Completed", text(data.reason)].filter(Boolean).join(" · ");
        if (typeof data.exit_code === "number") tool.exit = data.exit_code;
      }
    } else if (kind === "file.changed") {
      turn.items.push({ kind: "file", key, path: text(data.path), change: text(data.change), diff: text(data.diff) });
    } else if (kind === "plan.updated") {
      turn.items.push({ kind: "plan", key, data });
    } else if (kind === "approval.requested") {
      const id = text(data.request_id);
      const item: ApprovalItem = { kind: "approval", key, id,
        label: text(data.kind).replaceAll("_", " "), details: data.details };
      approvals.set(id, item);
      turn.items.push(item);
    } else if (kind === "approval.resolved") {
      const item = approvals.get(text(data.request_id));
      if (item) item.outcome = [text(data.decision), text(data.reason)].filter(Boolean).join(" · ");
    } else if (kind === "turn.completed" || kind === "turn.failed" || kind === "turn.interrupted") {
      turn.outcome = [kind.slice(5), text(data.error)].filter(Boolean).join(" · ");
    } else if (["session.started", "session.resumed", "session.ended", "context.usage", "attachment.added", "checkpoint.created"].includes(kind)) {
      const labels: Record<string, string> = { "session.started": "Session started", "session.resumed": "Session resumed", "session.ended": "Session ended", "context.usage": data.compacted === true ? "Context compacted" : "Context usage", "attachment.added": "Attachment added", "checkpoint.created": "Checkpoint created" };
      const details = Object.entries(data).filter(([field, value]) => field !== "compacted" && (typeof value === "string" || typeof value === "number"))
        .map(([field, value]) => `${field.replaceAll("_", " ")}: ${value}`);
      turn.items.push({ kind: "notice", key, text: [labels[kind], ...details].join(" · ") });
    } else if (kind === "turn.checkpoint" && typeof data.checkpoint === "number") {
      const item: Item = { kind: "checkpoint", key, checkpoint: data.checkpoint, turn: typeof data.turn === "number" ? data.turn : 0, reason: text(data.reason) };
      saved.set(data.checkpoint, item);
      turn.items.push(item);
    } else if (kind === "workspace.rewound") {
      const before = typeof data.before === "number" ? saved.get(data.before) : undefined;
      if (before?.kind === "checkpoint") before.undoes = true;
      turn.items.push({ kind: "notice", key, text: `Files rewound to ${rewindTarget(data.turn, (typeof data.checkpoint === "number" && saved.get(data.checkpoint)?.kind === "checkpoint" ? (saved.get(data.checkpoint) as { reason: string }).reason : ""))} · ${data.restored} restored · ${data.removed} removed. The agent still remembers the later turns.` });
    } else if (kind === "provider.other" || kind === "session.cli") {
      const last = turn.items.at(-1);
      if (last?.kind === "collapsed") last.entries.push({ label: kind, data });
      else turn.items.push({ kind: "collapsed", key, entries: [{ label: kind, data }] });
    } else if (kind === "session.warning" && text(data.text)) {
      turn.items.push({ kind: "notice", key, text: text(data.text) });
    }
  }
  if (sent) turns.push({ key: sent.key, items: [sent] });
  return turns.filter(group => group.items.length || group.number !== undefined);
}

function DiffFiles({ patch }: { patch: string }) {
  const chunks = patch.split(/(?=^diff --git )/m).filter(Boolean);
  return <>{chunks.map((chunk, index) => {
    if (!chunk.startsWith("diff --git ")) return <pre key={index}>{chunk}</pre>;
    const noticeMatch = chunk.match(/\n(\[(?:Diff )?truncated[^\n]*\])\s*$/i);
    const fileChunk = noticeMatch ? chunk.slice(0, noticeMatch.index) : chunk;
    const lines = fileChunk.split("\n");
    const header = lines[0];
    const rename = lines.find(line => line.startsWith("rename to "))?.slice(10);
    const quoted = /^diff --git "a\/.*" "b\/(.*)"$/.exec(header)?.[1];
    const name = rename || quoted || /^diff --git a\/.* b\/(.*)$/.exec(header)?.[1] || "Diff";
    let added = 0, removed = 0, inHunk = false;
    for (const line of lines) {
      if (line.startsWith("@@ ")) inHunk = true;
      else if (inHunk && line.startsWith("+")) added++;
      else if (inHunk && line.startsWith("-")) removed++;
    }
    return <div key={index}><details><summary>{name} +{added} -{removed}</summary><pre>{fileChunk}</pre></details>{noticeMatch && <pre>{noticeMatch[1]}</pre>}</div>;
  })}</>;
}

function Usage({ label, telemetry }: { label: string; telemetry?: Telemetry }) {
  return <details className="wb-usage"><summary>{label}</summary><dl>
    {METRICS.map(([key, name]) => <div key={key}>
      <dt>{name}</dt><dd>{typeof telemetry?.[key] === "number" ? telemetry[key] : "Unavailable"}</dd>
    </div>)}
  </dl></details>;
}

function Plan({ data }: { data: Record<string, unknown> }) {
  const items = Array.isArray(data.items) ? data.items : [];
  return <section className="wb-card"><h5>Todo list</h5>
    {text(data.text) && <p className="wb-text">{text(data.text)}</p>}
    {!!items.length && <ul>{items.map((entry, index) => {
      const item = object(entry);
      const summary = text(entry) || text(item.step) || text(item.content);
      return summary ? <li key={index}>{summary}{text(item.status) && <small> · {text(item.status)}</small>}</li> : null;
    })}</ul>}
    {!items.length && !text(data.text) && <p>No pending items</p>}
  </section>;
}

type Rewinding = { canRewind: boolean; open?: number; busy: boolean; ask: (checkpoint?: number) => void; confirm: (checkpoint: number) => void };

function TimelineItem({ item, canApprove, approve, busy, rewind }: { item: Item; canApprove: boolean;
  approve: (id: string, decision: Decision) => void; busy: (id: string) => boolean; rewind: Rewinding }) {
  switch (item.kind) {
    case "checkpoint": return !rewind.canRewind ? null : rewind.open === item.checkpoint
      ? <div className="wb-actions" role="group" aria-label="Confirm rewind">
        <p>Files will be restored to {rewindTarget(item.turn, item.reason)}. The agent still remembers the later turns.</p>
        <button disabled={rewind.busy} onClick={() => rewind.confirm(item.checkpoint)}>Rewind files</button>
        <button onClick={() => rewind.ask(undefined)}>Cancel</button>
      </div>
      : <div className="wb-actions"><button disabled={rewind.busy} onClick={() => rewind.ask(item.checkpoint)}>
        {item.reason !== "before_rewind" ? "Rewind files to here" : item.undoes ? "Undo that rewind" : "Files saved before a failed rewind"}</button></div>;
    case "message":
    case "notice": return <p className="wb-text">{item.text}</p>;
    case "sent": return <p className="wb-text wb-sent">{item.text}{item.images > 0 && <small> · {item.images} image{item.images === 1 ? "" : "s"} attached</small>}</p>;
    case "collapsed": return <details className="wb-card">
      <summary>{item.entries.length === 1 ? item.entries[0].label : item.entries.length + " provider events"}</summary>
      {item.entries.map((entry, index) => <pre key={index}>{JSON.stringify(entry.data, null, 2)}</pre>)}
    </details>;
    case "reasoning": return <details className="wb-card"><summary>Reasoning</summary><p className="wb-text">{item.text}</p></details>;
    case "tool": return <details className="wb-card"><summary>
      {item.label} {item.summary} · {item.status}{item.exit !== undefined && " · Exit " + item.exit}
    </summary>{item.output && <pre>{item.output}</pre>}</details>;
    case "file": return <section className="wb-card"><h5>{item.path} · {item.change}</h5>{item.diff && <pre>{item.diff}</pre>}</section>;
    case "plan": return <Plan data={item.data} />;
    case "approval": return <section className="wb-card wb-approval" aria-label="Approval request" tabIndex={0}
      onKeyDown={e => {
        const key = e.key.toLowerCase();
        if (canApprove && !item.outcome && !busy(item.id) && !e.repeat && !e.ctrlKey && !e.metaKey
            && !e.altKey && (key === "a" || key === "d")) {
          e.preventDefault();
          approve(item.id, key === "a" ? "allow" : "deny");
        }
      }}>
      <h5>Approval · {item.label}</h5>
      <pre>{JSON.stringify(item.details, null, 2)}</pre>
      {item.outcome ? <p>{item.outcome}</p> : canApprove && <div className="wb-actions">
        {APPROVALS.map(([choice, label]) => <button key={choice} disabled={busy(item.id)}
          onClick={() => approve(item.id, choice)}>{label}</button>)}
      </div>}
    </section>;
  }
}

export default function Workbench({ projectId, onBack, sessionId, onSessionChange, embedded }: {
  projectId: string; onBack?: () => void; sessionId?: string; onSessionChange?: (id: string | null) => void; embedded?: boolean;
}) {
  const base = "/api/projects/" + encodeURIComponent(projectId) + "/sessions";
  const bookmark = "vf.workbench.session." + projectId;
  const [id, setId] = useState(() => embedded ? sessionId ?? "" : sessionStorage.getItem(bookmark) ?? "");
  const current = useRef(id);
  const [directory, setDirectory] = useState<Directory>();
  const [session, setSession] = useState<Detail>();
  const [events, setEvents] = useState<{ id: string; entries: Entry[] }>({ id: "", entries: [] });
  const [version, refresh] = useState(0);
  const [error, setError] = useState("");
  const [pollError, setPollError] = useState("");
  const [providerId, setProvider] = useState("");
  const [modelId, setModel] = useState("");
  const [effort, setEffort] = useState("");
  const [mode, setMode] = useState("plan");
  const [drafts, setDrafts] = useState<Record<string, string>>({});
  const message = drafts[id] ?? "";
  function setMessage(value: string | ((old: string) => string)) {
    setDrafts(previous => ({ ...previous, [id]: typeof value === "string" ? value : value(previous[id] ?? "") }));
  }
  const [attached, setAttached] = useState<Record<string, Attachment[]>>({});
  const [uploads, setUploads] = useState<Record<string, number>>({});
  const attachments = attached[id] ?? [];
  const uploading = uploads[id] ?? 0;
  const [tabs, setTabs] = useState<string[]>(() => id ? [id] : []);
  const [cuts, setCuts] = useState<Record<string, number>>({});
  const [panel, setPanel] = useState<Record<string, string>>({});
  const [diffVersion, setDiffVersion] = useState(0);
  const [diff, setDiff] = useState<Record<string, string>>({});
  const [reviews, setReviews] = useState<Record<string, ReviewRequest>>({});
  const [stateFilter, setStateFilter] = useState("");
  const [providerFilter, setProviderFilter] = useState("");
  const [search, setSearch] = useState("");
  const [notifications, setNotifications] = useState(false);
  const notify = useRef(false);
  const [suggestions, setSuggestions] = useState<{ path: string; folder: boolean }[]>([]);
  const mention = /(?:^|\s)@([^\s@"]*)$/.exec(message);
  const query = mention?.[1];
  const [confirming, setConfirming] = useState<Record<string, "keep" | "discard" | undefined>>({});
  const [rewinding, setRewinding] = useState<Record<string, number | undefined>>({});
  const [pending, setPending] = useState<Set<string>>(new Set());
  const actions = useRef(new Set<string>());
  const bottom = useRef<HTMLDivElement>(null);
  const selected = session?.id === id ? session : undefined;
  const entries = events.id === id ? events.entries : [];
  const turns = useMemo(() => timeline(entries.filter(entry => entry.sequence > (cuts[id] ?? 0))), [entries, cuts, id]);
  const provider = directory?.providers.find(p => p.id === providerId) ?? directory?.providers[0];
  const model = provider?.models.find(m => (m.id ?? "") === modelId) ?? provider?.models[0];
  const selectedMode = model?.modes.includes(mode) ? mode : model?.modes[0];
  const url = base + "/" + encodeURIComponent(id);
  const working = selected?.running || pending.has("send:" + id);
  const ending = pending.has("end:" + id);
  const canAttach = selected?.state === "active" && selected.images !== false && !working && !ending;

  useEffect(() => {
    const control = new AbortController();
    void request<Directory>(base, { signal: control.signal }).then(data => {
      if (!control.signal.aborted) setDirectory(data);
    }, e => {
      if (!control.signal.aborted) setError(failure(e));
    });
    return () => control.abort();
  }, [base, version]);

  useEffect(() => {
    if (!id) return;
    const control = new AbortController();
    let cursor = 0;
    let replay = true;
    let timer: ReturnType<typeof setTimeout>;
    setEvents({ id, entries: [] });
    setPollError("");
    async function poll() {
      try {
        const detail = await request<Detail>(url, { signal: control.signal });
        let batch: Entry[];
        do {
          ({ events: batch } = await request<{ events: Entry[] }>(url + "/events?after=" + cursor,
            { signal: control.signal }));
          if (control.signal.aborted) return;
          if (batch.length) {
            cursor = batch[batch.length - 1].sequence;
            const page = batch;
            if (!replay && notify.current && document.hidden && typeof Notification !== "undefined"
              && Notification.permission === "granted") {
              for (const event of page) {
                if (event.kind === "approval.requested" || event.kind === "turn.completed") {
                  new Notification(event.kind === "approval.requested" ? "Agent approval requested" : "Agent turn completed");
                }
              }
            }
            setEvents(previous => ({ id, entries: [...(previous.id === id ? previous.entries : []), ...page] }));
          }
        } while (batch.length === 500);
        replay = false;
        if (control.signal.aborted) return;
        setSession(detail);
        setDirectory(previous => previous && { ...previous,
          sessions: [detail, ...previous.sessions.filter(item => item.id !== id)] });
        setPollError("");
        if (detail.state === "active" || detail.running) timer = setTimeout(poll, 400);
      } catch (e) {
        if (!control.signal.aborted) {
          setPollError(failure(e));
          timer = setTimeout(poll, 1_000);
        }
      }
    }
    void poll();
    return () => { control.abort(); clearTimeout(timer); };
  }, [id, url, version]);

  useEffect(() => { bottom.current?.scrollIntoView?.({ block: "end" }); }, [id, entries.length]);

  function select(value: string) {
    current.current = value;
    if (embedded) { /* the shell owns the selection (URL hash) */ }
    else if (value) {
      sessionStorage.setItem(bookmark, value);
      setTabs(previous => previous.includes(value) ? previous : [...previous, value]);
    }
    else sessionStorage.removeItem(bookmark);
    setId(value);
    setError("");
    setPollError("");
  }

  useEffect(() => {
    if (embedded && (sessionId ?? "") !== current.current) select(sessionId ?? "");
  }, [embedded, sessionId]);

  async function act(key: string, action: () => Promise<void>) {
    if (actions.current.has(key)) return;
    actions.current.add(key);
    setPending(new Set(actions.current));
    setError("");
    try {
      await action();
    } catch (e) {
      setError(failure(e));
    } finally {
      actions.current.delete(key);
      setPending(new Set(actions.current));
    }
  }

  function create(e: FormEvent) {
    e.preventDefault();
    if (!provider || !model || !selectedMode) return;
    void act("create", async () => {
      const opened = await request<AgentSession>(base, { data: {
        provider: provider.id, model: model.id, mode: selectedMode, effort: provider.efforts.includes(effort) ? effort : null,
      } });
      setSession({ ...opened, turn_telemetry: {} });
      select(opened.id);
      onSessionChange?.(opened.id);
    });
  }

  function send(e: FormEvent) {
    e.preventDefault();
    const input = message.trim();
    if (input.startsWith("/")) {
      setMessage("");
      if (input === "/clear") setCuts(previous => ({ ...previous, [id]: entries.at(-1)?.sequence ?? 0 }));
      else if (input === "/diff") openDiff();
      else if (input === "/review" || input.startsWith("/review ")) startReview(input.slice(7).trim());
      else setPanel(previous => ({ ...previous, [id]: input === "/cost" ? "cost" : "help" }));
      return;
    }
    if (!input || working || ending || uploading > 0) return;
    const sending = attachments;
    void act("send:" + id, async () => {
      setMessage("");
      setAttached(previous => ({ ...previous, [id]: [] }));
      try {
        const reply = await request<{ outcome: string }>(url + "/messages", {
          data: sending.length ? { text: input, attachments: sending.map(item => item.id) } : { text: input } });
        if (current.current === id && reply.outcome === "failed") setError("The agent turn failed. See the timeline.");
      } catch (e) {
        if (current.current === id) setMessage(previous => previous || input);
        if ((e as { code?: string }).code !== "attachment_unknown") setAttached(previous => ({ ...previous, [id]: previous[id]?.length ? previous[id] : sending }));
        throw e;
      }
    });
  }

  function addImages(files: File[]) {
    if (!files.length || selected?.images === false) return;
    if (!canAttach) { setError("Images can be attached when the session is active and idle."); return; }
    const room = MAX_ATTACHMENTS - attachments.length - uploading;
    const target = id, targetUrl = url;
    setError(room < files.length ? "At most " + MAX_ATTACHMENTS + " images can be attached to one message." : "");
    for (const file of files.slice(0, Math.max(room, 0))) {
      setUploads(previous => ({ ...previous, [target]: (previous[target] ?? 0) + 1 }));
      uploadImage(targetUrl, file).then(item => {
        setAttached(previous => ({ ...previous, [target]: [...(previous[target] ?? []), item] }));
      }, e => {
        if (current.current === target) setError(failure(e));
      }).finally(() => setUploads(previous => ({ ...previous, [target]: Math.max((previous[target] ?? 1) - 1, 0) })));
    }
  }

  useEffect(() => {
    if (!selected?.interruptible) return;
    function onKey(e: KeyboardEvent) {
      if (e.key !== "Escape" || e.repeat) return;
      e.preventDefault();
      void act("interrupt:" + id, async () => { await request(url + "/interrupt", { data: {} }); });
    }
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [selected?.interruptible, id, url]);

  function rewind(checkpoint: number) {
    void act("rewind:" + id, async () => {
      setRewinding(previous => ({ ...previous, [id]: undefined }));
      await request(url + "/rewind", { data: { checkpoint } });
    });
  }

  function approve(approval: string, decision: Decision) {
    void act("approval:" + approval, async () => {
      await request(url + "/approvals/" + encodeURIComponent(approval), { data: { decision } });
    });
  }

  useEffect(() => {
    setSuggestions([]);
    if (query === undefined || !selected?.branch || selected.state !== "active") return;
    const controller = new AbortController();
    void request<{ entries: { path: string; folder: boolean }[] }>(
      url + "/tree?q=" + encodeURIComponent(query), { signal: controller.signal },
    ).then(data => { if (!controller.signal.aborted) setSuggestions(data.entries); }, () => {});
    return () => controller.abort();
  }, [query, url, selected?.branch, selected?.state]);

  function startReview(argument: string) {
    if (argument && argument !== "claude" && argument !== "codex") {
      setPanel(previous => ({ ...previous, [id]: "help" }));
      return;
    }
    setReviews(previous => ({ ...previous, [id]: { nonce: (previous[id]?.nonce ?? 0) + 1, provider: argument || undefined } as ReviewRequest }));
    setPanel(previous => ({ ...previous, [id]: "review" }));
  }

  function openDiff() {
    setDiffVersion(value => value + 1);
    setPanel(previous => ({ ...previous, [id]: "diff" }));
    if (!selected?.branch) return;
    void act("diff:" + id, async () => {
      const result = await request<{ diff: string }>(url + "/diff");
      setDiff(previous => ({ ...previous, [id]: result.diff }));
    });
  }

  async function enableNotifications() {
    if (notifications) {
      notify.current = false;
      setNotifications(false);
    } else if (typeof Notification !== "undefined") {
      const granted = await Notification.requestPermission() === "granted";
      notify.current = granted;
      setNotifications(granted);
    }
  }

  function end(outcome: "keep" | "discard") {
    setConfirming(previous => ({ ...previous, [id]: undefined }));
    void act("end:" + id, async () => {
      const detail = await request<AgentSession>(url + "/end", { data: { outcome } });
      if (current.current === id) setSession(previous => ({ ...detail, turn_telemetry: previous?.turn_telemetry ?? {} }));
      refresh(value => value + 1);
      onSessionChange?.(id);
    });
  }

  return <div className={embedded ? "workbench embedded" : "workbench"}>
    {!embedded && <aside className="wb-side" aria-label="Workbench sessions">
      <div className="wb-actions">
        <button onClick={onBack}>Main Chat</button>
        <button onClick={() => select("")}>New session</button>
      </div>
      <h3>Sessions</h3>
      <button onClick={() => void enableNotifications()} aria-pressed={notifications}>Browser notifications</button>
      <label>Search sessions<input value={search} onChange={e => setSearch(e.target.value)} /></label>
      <label>Filter state<select value={stateFilter} onChange={e => setStateFilter(e.target.value)}><option value="">All states</option>{[...new Set(directory?.sessions.map(row => row.state))].map(value => <option key={value}>{value}</option>)}</select></label>
      <label>Filter provider<select value={providerFilter} onChange={e => setProviderFilter(e.target.value)}><option value="">All providers</option>{[...new Set(directory?.sessions.map(row => row.provider))].map(value => <option key={value}>{value}</option>)}</select></label>
      <ul>{directory?.sessions.filter(row => (!stateFilter || row.state === stateFilter) && (!providerFilter || row.provider === providerFilter) && [row.id, row.provider, row.model, row.branch, row.state, row.outcome].some(value => value?.toLowerCase().includes(search.toLowerCase()))).map(row => <li key={row.id}>
        <button aria-current={id === row.id ? "true" : undefined} onClick={() => select(row.id)}>
          {row.provider}{row.model ? " · " + row.model : ""}
          <small>{MODE_NAMES[row.mode]} · {row.outcome || row.state} · {row.turns} turns</small>
          {row.branch && <small>{row.branch}</small>}
        </button>
      </li>)}</ul>
      {directory && !directory.sessions.length && <p>No workbench sessions yet.</p>}
    </aside>}
    <section className="wb-main" aria-label="Agent workbench">
      {!embedded && tabs.length > 0 && <div className="wb-actions" aria-label="Open sessions">
        {tabs.map((tab, index) => <button key={tab} onClick={() => select(tab)} aria-pressed={tab === id}>
          Open session {index + 1}
        </button>)}
      </div>}
      {(error || pollError) && <p className="wb-alert" role="alert">{error || pollError}</p>}
      {!id && <>
        <h3>New session</h3>
        {directory && !directory.enabled && <p>Agent execution is disabled for this project.</p>}
        {directory?.enabled && !provider && <p>No providers are available for this project.</p>}
        {!directory && !error && <p>Loading session settings…</p>}
        {directory?.enabled && provider && <form className="wb-settings" onSubmit={create}>
          <label>Provider<select value={provider.id} onChange={e => {
            setProvider(e.target.value); setModel(""); setEffort(""); setMode("plan");
          }}>{directory.providers.map(p => <option key={p.id} value={p.id}>{p.name}</option>)}</select></label>
          <label>Model<select value={model?.id ?? ""} onChange={e => setModel(e.target.value)}>
            {provider.models.map(m => <option key={m.id ?? ""} value={m.id ?? ""}>{m.id ?? "Provider default"}</option>)}
          </select></label>
          <label>Effort<select disabled={!provider.efforts.length} value={provider.efforts.includes(effort) ? effort : ""}
            onChange={e => setEffort(e.target.value)}>
            <option value="">{provider.efforts.length ? "Provider default" : "Unavailable"}</option>
            {provider.efforts.map(level => <option key={level}>{level}</option>)}
          </select></label>
          <label>Mode<select value={selectedMode} onChange={e => setMode(e.target.value)}>
            {model?.modes.map(value => <option key={value} value={value}>{MODE_NAMES[value]}</option>)}
          </select></label>
          <button className="primary" disabled={pending.has("create") || !selectedMode}>Start session</button>
        </form>}
      </>}
      {id && !selected && !pollError && <p>Loading session…</p>}
      {selected && <>
        <header>
          <h3>{selected.provider}{selected.model ? " · " + selected.model : ""}</h3>
          <p className="wb-meta">{MODE_NAMES[selected.mode]} · {selected.effort ? selected.effort + " effort · " : ""}
            {selected.outcome || selected.state} · {selected.turns} turns {selected.branch && " · " + selected.branch}</p>
          {selected.outcome === "keep_failed" && ending && <p role="status">Checking the branch…</p>}
          {selected.outcome === "keep_failed" && !ending && <p role="alert">The branch could not be checked ({selected.error?.replace("keep_failed: ", "").replace(/_/g, " ").trim() || "reason not recorded"}). Your work is kept on {selected.branch}; discard it when you are done.</p>}
          <ContextMeter events={entries} />
          <div className="wb-actions">
            {selected.state === "active" && <>
              <button disabled={!selected.interruptible || pending.has("interrupt:" + id)} onClick={() =>
                void act("interrupt:" + id, async () => { await request(url + "/interrupt", { data: {} }); })}>
                Interrupt
              </button>
              <button disabled={!selected.branch || working || ending} onClick={() => setConfirming(previous => ({ ...previous, [id]: "keep" }))}>Keep branch</button>
            </>}
            {(selected.state === "active" || selected.branch) &&
              <button disabled={working || ending} onClick={() => setConfirming(previous => ({ ...previous, [id]: "discard" }))}>Discard</button>}
          </div>
          {confirming[id] && <div className="wb-actions" role="group" aria-label="Confirm end session">
            <p>{confirming[id] === "keep"
              ? "End this session and keep its branch for review? Empty branches are discarded."
              : "Discard this session’s workspace and branch?"}</p>
            <button disabled={working || ending} onClick={() => end(confirming[id]!)}>Confirm</button>
            <button onClick={() => setConfirming(previous => ({ ...previous, [id]: undefined }))}>Cancel</button>
          </div>}
          <button onClick={openDiff} disabled={!selected.branch}>Session diff</button>
          <button onClick={() => startReview("")} disabled={!selected.branch || selected.state !== "ended" || (selected.outcome !== "proposed" && selected.outcome !== "blocked")}>Review branch</button>
          <Usage label="Session usage" telemetry={selected.telemetry} />
        </header>
        <div className="wb-panels">
          {panel[id] === "diff" && <section className="wb-card" aria-label="Session diff">
            <DiffApproval key={url} url={url} refreshVersion={diffVersion} refreshSession={() => refresh(value => value + 1)}
              assets={selected.state === "ended" && (selected.outcome === "proposed" || selected.outcome === "blocked") ? { projectId, changeId: id } : undefined} />
            {diff[id] ? <DiffFiles patch={diff[id]} /> : <p>No committed diff available.</p>}
          </section>}
          {panel[id] === "review" && reviews[id] && <ReviewPanel key={url} url={url} request={reviews[id]} openApproval={openDiff} />}
          {panel[id] === "cost" && <section className="wb-card">
            CLI cost (USD) {selected.telemetry.cli_cost_usd ?? "Unavailable"}
          </section>}
          {panel[id] === "help" && <p>/help · /diff · /review [claude|codex] · /cost · /clear. Enter sends, Shift+Enter adds a new line, Esc interrupts, A or D acts on a focused approval.</p>}
        </div>
        <div className="wb-log" aria-label="Session timeline" aria-live="polite">
          {turns.map(turn => <section className="wb-turn" key={turn.key}>
            {turn.number !== undefined && <h4>Turn {turn.number}{turn.outcome && " · " + turn.outcome}</h4>}
            {turn.items.map(item => <TimelineItem key={item.key} item={item} approve={approve}
              rewind={{ canRewind: selected.state === "active" && !working && !ending, open: rewinding[id], busy: pending.has("rewind:" + id),
                ask: checkpoint => setRewinding(previous => ({ ...previous, [id]: checkpoint })), confirm: rewind }}
              canApprove={selected.state === "active"} busy={approval => pending.has("approval:" + approval)} />)}
            {turn.number !== undefined && <Usage label={"Turn " + turn.number + " usage"}
              telemetry={selected.turn_telemetry[turn.key]} />}
          </section>)}
          <div ref={bottom} />
        </div>
        {selected.state === "active" && <form className="wb-composer" onSubmit={send}
          onPaste={e => { const files = imageFiles(e.clipboardData?.files); if (files.length) { e.preventDefault(); addImages(files); } }}
          onDragOver={e => { if (canAttach && Array.from(e.dataTransfer?.types ?? []).includes("Files")) e.preventDefault(); }}
          onDrop={e => { const files = imageFiles(e.dataTransfer?.files); if (files.length) { e.preventDefault(); addImages(files); } }}>
          <label>Message<textarea disabled={working || ending} rows={3} maxLength={90_000}
            value={message} onChange={e => setMessage(e.target.value)} onKeyDown={e => {
              if (e.key === "Enter" && !e.shiftKey && !e.nativeEvent.isComposing && e.keyCode !== 229) {
                e.preventDefault();
                e.currentTarget.form?.requestSubmit();
              }
            }} /></label>
          {query !== undefined && suggestions.length > 0 && <ul aria-label="Workspace suggestions">
            {suggestions.map(item => <li key={item.path}><button type="button" onClick={() => {
              const path = item.path + (item.folder ? "/" : "");
              setMessage(message.slice(0, message.lastIndexOf("@")) + (path.includes(" ") ? '@"' + path + '"' : "@" + path) + " ");
            }}>{item.path}{item.folder ? "/" : ""}</button></li>)}
          </ul>}
          {selected.images !== false && <AttachmentTray url={url} items={attachments} uploading={uploading} disabled={!canAttach}
            provider={directory?.providers.find(p => p.id === selected.provider)?.name ?? selected.provider} onPick={addImages}
            onRemove={removed => setAttached(previous => ({ ...previous, [id]: (previous[id] ?? []).filter(item => item.id !== removed) }))} />}
          <button className="primary" disabled={working || ending || uploading > 0 || !message.trim()}>{working ? "Running…" : "Send"}</button>
        </form>}
      </>}
    </section>
  </div>;
}
