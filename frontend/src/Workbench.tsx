import { EscalationPanel } from "./escalation/EscalationPanel";
import { IntegrationLink } from "./integrations/Integrations";
import { ApprovalError, ChangeApproval, type MergeResult, OPERATOR_PREFIX, approvalCall, approvalReason, useChangeApproval } from "./workbench/approval";
import { ContextMeter } from "./workbench/ContextMeter";
import { ChangeAssets } from "./changes/AssetPreview";
import { AttachmentTray, type Attachment, MAX_ATTACHMENTS, attachmentMessage, imageFiles, uploadImage } from "./workbench/Attachments";
import { ReviewPanel, type ReviewRequest } from "./workbench/ReviewPanel";
import { useEffect, useMemo, useRef, useState } from "react";
import { ITEM_DRAG_TYPE, deliver, useReferenceBridge } from "./shell/reference";
import type { FormEvent } from "react";
import { ApprovalCard, Transcript } from "./session/Transcript";
import { Usage, formatMoney } from "./session/Usage";
import { ActionsMenu, DismissButton } from "./session/ActionsMenu";
import { ModelPicker } from "./session/ModelPicker";
import { parseSlash } from "./session/slash";
import { timeline, object, text, type ApprovalItem, type Entry, type Telemetry } from "./session/timeline";
import "./workbench.css";

type AgentSession = {
  id: string; provider: string; model: string | null; effort: string | null; mode: string;
  state: string; outcome: string | null; branch: string | null; turns: number;
  running: boolean; interruptible: boolean; telemetry: Telemetry; error?: string | null; images?: boolean;
};
type Detail = AgentSession & { turn_telemetry: Record<number, Telemetry> };
type Model = { id: string | null; label?: string; modes: string[] };
type Provider = { id: string; name: string; efforts: string[]; models: Model[]; model_catalog_pending?: boolean };
type Directory = { sessions: AgentSession[]; providers: Provider[]; enabled: boolean };
type Decision = "allow" | "allow_session" | "deny";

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


export default function Workbench({ projectId, onBack, sessionId, onSessionChange, embedded, onBoardChange }: {
  projectId: string; onBack?: () => void; sessionId?: string; onSessionChange?: (id: string | null) => void; embedded?: boolean; onBoardChange?: () => void;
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
  const [dismissedWarnings, setDismissedWarnings] = useState<Record<string, number[]>>({});
  const actions = useRef(new Set<string>());
  const bottom = useRef<HTMLDivElement>(null);
  const [atBottom, setAtBottom] = useState(true);
  const composer = useRef<HTMLTextAreaElement>(null);
  const bridge = useReferenceBridge();
  const selected = session?.id === id ? session : undefined;
  const entries = events.id === id ? events.entries : [];
  // Provider-neutral: a board post, a checkpoint or the end of a turn means the board has (or may have) new cards.
  const boardSeen = useRef({ id: "", sequence: 0 });
  useEffect(() => {
    const latest = entries.reduce((top, entry) => ["board.posted", "turn.checkpoint", "turn.completed", "turn.failed", "turn.interrupted"].includes(entry.kind) ? Math.max(top, entry.sequence) : top, 0);
    const seen = boardSeen.current;
    if (seen.id !== id) boardSeen.current = { id, sequence: latest };
    else if (latest > seen.sequence) { seen.sequence = latest; onBoardChange?.(); }
  }, [entries, id]); // eslint-disable-line react-hooks/exhaustive-deps
  const turns = useMemo(() => timeline(entries.filter(entry => entry.sequence > (cuts[id] ?? 0))), [entries, cuts, id]);
  const provider = directory?.providers.find(p => p.id === providerId) ?? directory?.providers[0];
  const model = provider?.models.find(m => (m.id ?? "") === modelId) ?? provider?.models[0];
  const selectedMode = model?.modes.includes(mode) ? mode : model?.modes[0];
  const url = base + "/" + encodeURIComponent(id);
  const working = selected?.running || pending.has("send:" + id);
  const ending = pending.has("end:" + id);
  const active = selected?.state === "active";
  const dismissed = useMemo(() => new Set(dismissedWarnings[id] ?? []), [dismissedWarnings, id]);
  const pendingApprovals = active ? turns.flatMap(turn => turn.items).filter((item): item is ApprovalItem => item.kind === "approval" && !item.outcome) : [];
  const sessionProvider = directory?.providers.find(p => p.id === selected?.provider);
  const sessionOptions = sessionProvider && { efforts: sessionProvider.efforts, models: sessionProvider.models };
  const note = error || pollError;
  const noteView = note ? <div className="wb-note">
    <p className="wb-alert" role="alert">{note}</p>
    <DismissButton label="Dismiss error" onClick={() => { setError(""); setPollError(""); }} />
  </div> : null;
  const providerSession = text(entries.find(entry => entry.kind === "session.started")?.data.provider_session);
  const canAttach = selected?.state === "active" && selected.images !== false && !working && !ending;

  useEffect(() => {
    const control = new AbortController();
    let timer: ReturnType<typeof setTimeout> | undefined;
    let delay = 500;
    let pendingCatalog = false;
    async function loadDirectory() {
      try {
        const data = await request<Directory>(base, { signal: control.signal });
        if (control.signal.aborted) return;
        setDirectory(data);
        pendingCatalog = data.providers.some(provider => provider.model_catalog_pending);
      } catch (error) {
        if (!control.signal.aborted && !pendingCatalog) setError(failure(error));
      }
      if (!control.signal.aborted && pendingCatalog) {
        timer = setTimeout(loadDirectory, delay);
        delay = Math.min(delay * 2, 5_000);
      }
    }
    void loadDirectory();
    return () => {
      control.abort();
      clearTimeout(timer);
    };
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

  const follow = useRef(true);
  useEffect(() => { follow.current = true; setAtBottom(true); }, [id]);
  useEffect(() => { if (follow.current) bottom.current?.scrollIntoView?.({ block: "end" }); }, [id, entries.length]);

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
    const slash = parseSlash(input, { models: sessionProvider?.models, efforts: sessionProvider?.efforts,
      modes: Array.from(new Set(sessionProvider?.models.flatMap(m => m.modes) ?? [])) });
    if (slash.kind === "error") { setError(slash.message); return; }
    if (slash.kind === "change") {
      void act("settings:" + id, async () => {
        const response = await fetch(url + "/settings", { method: "PATCH", cache: "no-store",
          headers: { "X-Void-Foundry": "local", "Content-Type": "application/json" }, body: JSON.stringify(slash.change) });
        if (!response.ok) {
          const detail = object(await response.json().catch(() => null)).detail;
          throw new Error(text(detail) || text(object(detail).detail) || "The change was refused.");
        }
        setMessage("");
        refresh(value => value + 1);
      });
      return;
    }
    if (input.startsWith("/")) {
      setMessage("");
      if (input === "/clear") setCuts(previous => ({ ...previous, [id]: entries.at(-1)?.sequence ?? 0 }));
      else if (input === "/diff") openDiff();
      else if (input === "/review" || input.startsWith("/review ")) startReview(input.slice(7).trim());
      else setPanel(previous => ({ ...previous, [id]: input === "/cost" ? "cost" : "help" }));
      return;
    }
    if (!input || working || ending || uploading > 0) return;
    follow.current = true;
    const sending = attachments;
    void act("send:" + id, async () => {
      setMessage("");
      setAttached(previous => ({ ...previous, [id]: [] }));
      try {
        const reply = await request<{ outcome: string }>(url + "/messages", {
          data: sending.length ? { text: input, attachments: sending.map(item => item.id) } : { text: input } });
        if (current.current === id && reply.outcome === "failed") setError("The agent turn failed. See the timeline.");
      } catch (e) {
        setMessage(previous => previous || input); // drafts are per session: this is the sender's, whichever is selected
        if ((e as { code?: string }).code !== "attachment_unknown") setAttached(previous => ({ ...previous, [id]: previous[id]?.length ? previous[id] : sending }));
        if (current.current === id) throw e; // the banner belongs to the selected session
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

  /** A board card sent to the chat: its reference goes in at the cursor (the end when the box is not focused), and its picture is attached. */
  function addReference(reference: string, image?: File) {
    if (!active) { setError("This session has ended, so the message box is read-only."); return; }
    const box = composer.current;
    const focused = !!box && document.activeElement === box;
    const start = focused ? box.selectionStart : null, end = focused ? box.selectionEnd : null;
    let caret = 0;
    if (reference) setMessage(old => {
      const from = Math.min(start ?? old.length, old.length), to = Math.min(end ?? old.length, old.length);
      const before = old.slice(0, from), after = old.slice(to);
      const add = (before && !/\s$/.test(before) ? " " : "") + reference + (after && !/^\s/.test(after) ? " " : after ? "" : " ");
      caret = (before + add).length;
      return before + add + after;
    });
    if (reference) setTimeout(() => { composer.current?.focus(); composer.current?.setSelectionRange(caret, caret); }, 0);
    if (!image) return;
    // At the image limit the text still goes in; addImages tells the human why the picture did not.
    if (selected?.images === false) setError("This session's provider does not accept images, so only the reference was added.");
    else addImages([image]);
  }
  const composerSession = useMemo(() => ({}), [projectId, id]);
  useEffect(() => {
    if (!bridge) return;
    bridge.addReference = addReference;
    bridge.composerSession = composerSession;
    return () => {
      if (bridge.addReference !== addReference) return;
      bridge.addReference = null;
      bridge.composerSession = undefined;
    };
  });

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

  function approve(approval: string, decision: Decision, note?: string) {
    void act("approval:" + approval, async () => {
      await request(url + "/approvals/" + encodeURIComponent(approval), { data: note ? { decision, note } : { decision } });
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
      {!selected && noteView}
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
            {provider.models.map(m => <option key={m.id ?? ""} value={m.id ?? ""}>{m.label ?? m.id ?? "Provider default"}</option>)}
          </select></label>
          <label>Effort<select disabled={!provider.efforts.length} value={provider.efforts.includes(effort) ? effort : ""}
            onChange={e => setEffort(e.target.value)}>
            <option value="">{provider.efforts.length ? "Provider default" : "Unavailable"}</option>
            {provider.efforts.map(level => <option key={level}>{level}</option>)}
          </select></label>
          <button className="primary" disabled={pending.has("create") || !selectedMode}>Start session</button>
        </form>}
      </>}
      {id && !selected && !pollError && <p>Loading session…</p>}
      {selected && <>
        <header className="wb-head">
          <div className="wb-head-line" title={[
            "Session " + id, selected.branch ? "Branch " + selected.branch : "", providerSession ? "Provider session " + providerSession : "",
            "Mode " + (MODE_NAMES[selected.mode] ?? selected.mode), selected.turns + " turns"].filter(Boolean).join(" · ")}>
            <h3>{selected.provider}</h3>
            <span className="wb-meta">{selected.outcome || selected.state}</span>
            <ContextMeter events={entries} />
          </div>
          <div className="wb-head-actions">
            {selected.state === "active" && (selected.running || selected.interruptible) &&
              <button type="button" disabled={!selected.interruptible || pending.has("interrupt:" + id)} onClick={() =>
                void act("interrupt:" + id, async () => { await request(url + "/interrupt", { data: {} }); })}>
                Interrupt
              </button>}
            <ModelPicker projectId={projectId} session={selected} options={sessionOptions} onChanged={() => refresh(value => value + 1)} />
            <ActionsMenu>
              {selected.state === "active" &&
                <button type="button" role="menuitem" disabled={!selected.branch || working || ending} onClick={() => setConfirming(previous => ({ ...previous, [id]: "keep" }))}>Keep branch</button>}
              {(selected.state === "active" || selected.branch) &&
                <button type="button" role="menuitem" disabled={working || ending} onClick={() => setConfirming(previous => ({ ...previous, [id]: "discard" }))}>Discard</button>}
              <button type="button" role="menuitem" onClick={openDiff} disabled={!selected.branch}>Session diff</button>
              <button type="button" role="menuitem" onClick={() => startReview("")} disabled={!selected.branch || selected.state !== "ended" || (selected.outcome !== "proposed" && selected.outcome !== "blocked")}>Review branch</button>
              <Usage label="Session usage" telemetry={selected.telemetry} always />
              {turns.filter(turn => turn.number !== undefined).map(turn => <Usage key={turn.key} label={"Turn " + turn.number + " usage"} telemetry={selected.turn_telemetry[turn.key]} />)}
              <button type="button" role="menuitem" onClick={() => void navigator.clipboard?.writeText(id)?.catch(() => {})}>Copy session id</button>
            </ActionsMenu>
          </div>
          {selected.outcome === "keep_failed" && ending && <p role="status">Checking the branch…</p>}
          {selected.outcome === "keep_failed" && !ending && <p role="alert">The branch could not be checked ({selected.error?.replace("keep_failed: ", "").replace(/_/g, " ").trim() || "reason not recorded"}). Your work is kept on {selected.branch}; discard it when you are done.</p>}
          {confirming[id] && <div className="wb-actions" role="group" aria-label="Confirm end session">
            <p>{confirming[id] === "keep"
              ? "End this session and keep its branch for review? Empty branches are discarded."
              : "Discard this session’s workspace and branch?"}</p>
            <button disabled={working || ending} onClick={() => end(confirming[id]!)}>Confirm</button>
            <button onClick={() => setConfirming(previous => ({ ...previous, [id]: undefined }))}>Cancel</button>
          </div>}
        </header>
        <div className={embedded && (panel[id] === "diff" || panel[id] === "review") ? "wb-overlay" : "wb-panel-host"}>
        {embedded && (panel[id] === "diff" || panel[id] === "review") && <header>
          <button onClick={() => setPanel(previous => ({ ...previous, [id]: "" }))}>Close</button>
        </header>}
        <div className="wb-panels">
          {panel[id] === "diff" && <section className="wb-card" aria-label="Session diff">
            <DiffApproval key={url} url={url} refreshVersion={diffVersion} refreshSession={() => refresh(value => value + 1)}
              assets={selected.state === "ended" && (selected.outcome === "proposed" || selected.outcome === "blocked") ? { projectId, changeId: id } : undefined} />
            {diff[id] ? <DiffFiles patch={diff[id]} /> : <p>No committed diff available.</p>}
          </section>}
          {panel[id] === "review" && reviews[id] && <ReviewPanel key={url} url={url} request={reviews[id]} openApproval={openDiff} />}
          {panel[id] === "cost" && <section className="wb-card">
            CLI cost (USD) {typeof selected.telemetry.cli_cost_usd === "number" ? formatMoney(selected.telemetry.cli_cost_usd) : "Unavailable"}
          </section>}
          {panel[id] === "help" && <p>/help · /diff · /review [claude|codex] · /cost · /clear. Enter sends, Shift+Enter adds a new line, Esc interrupts, A or D acts on a focused approval.</p>}
        </div>
        </div>
        <div className="wb-log-wrap">
        <div className="wb-log" aria-label="Session timeline" aria-live="polite"
          onScroll={e => { const el = e.currentTarget; follow.current = el.scrollHeight - el.scrollTop - el.clientHeight < 80; setAtBottom(follow.current); }}>
          <Transcript turns={turns} attachments={url + "/attachments"} running={!!working}
            canApprove={selected.state === "active"} approve={approve} busy={approval => pending.has("approval:" + approval)}
            dismissed={dismissed} dismiss={key => setDismissedWarnings(previous => ({ ...previous, [id]: [...(previous[id] ?? []), key] }))}
            rewind={{ canRewind: selected.state === "active" && !working && !ending, open: rewinding[id], busy: pending.has("rewind:" + id),
              ask: checkpoint => setRewinding(previous => ({ ...previous, [id]: checkpoint })), confirm: rewind }} />
          <div ref={bottom} />
        </div>
        {!atBottom && <button type="button" className="wb-jump" onClick={() => { follow.current = true; setAtBottom(true); bottom.current?.scrollIntoView?.({ block: "end" }); }}>Jump to latest</button>}
        </div>
        {noteView}
        {pendingApprovals.length > 0 && <div className="wb-pinned">
          {pendingApprovals.map(item => <ApprovalCard key={item.key} item={item} approve={approve} busy={approval => pending.has("approval:" + approval)} />)}
        </div>}
        <form className="wb-composer" onSubmit={send}
          onPaste={e => { const files = imageFiles(e.clipboardData?.files); if (files.length) { e.preventDefault(); addImages(files); } }}
          onDragOver={e => {
            const types = Array.from(e.dataTransfer?.types ?? []);
            if (types.includes(ITEM_DRAG_TYPE) || (canAttach && types.includes("Files"))) e.preventDefault();
          }}
          onDrop={e => {
            const card = Array.from(e.dataTransfer?.types ?? []).includes(ITEM_DRAG_TYPE) ? e.dataTransfer.getData(ITEM_DRAG_TYPE) : "";
            if (card) { e.preventDefault(); void deliver(bridge, bridge?.resolve?.(card) ?? null); return; }
            const files = imageFiles(e.dataTransfer?.files); if (files.length) { e.preventDefault(); addImages(files); } }}>
          {query !== undefined && suggestions.length > 0 && <ul aria-label="Workspace suggestions">
            {suggestions.map(item => <li key={item.path}><button type="button" onClick={() => {
              const path = item.path + (item.folder ? "/" : "");
              setMessage(message.slice(0, message.lastIndexOf("@")) + (path.includes(" ") ? '@"' + path + '"' : "@" + path) + " ");
            }}>{item.path}{item.folder ? "/" : ""}</button></li>)}
          </ul>}
          {active && selected.images !== false && <AttachmentTray url={url} items={attachments} uploading={uploading} disabled={!canAttach}
            provider={directory?.providers.find(p => p.id === selected.provider)?.name ?? selected.provider} onPick={addImages}
            onRemove={removed => setAttached(previous => ({ ...previous, [id]: (previous[id] ?? []).filter(item => item.id !== removed) }))} />}
          <textarea ref={composer} aria-label="Message" placeholder={active ? "Message the agent" : ""} disabled={!active || working || ending} rows={2} maxLength={90_000}
            value={message} onChange={e => setMessage(e.target.value)} onKeyDown={e => {
              if (e.key === "Enter" && !e.shiftKey && !e.nativeEvent.isComposing && e.keyCode !== 229) {
                e.preventDefault();
                e.currentTarget.form?.requestSubmit();
              }
            }} />
          <button className="primary" disabled={!active || working || ending || uploading > 0 || !message.trim()}>{working ? "Running…" : "Send"}</button>
          {!active && <p className="ss-composer-note">This session has {selected.outcome ? "ended (" + selected.outcome.replaceAll("_", " ") + ")" : "ended"}, so the transcript is read-only.</p>}
        </form>
      </>}
    </section>
  </div>;
}
