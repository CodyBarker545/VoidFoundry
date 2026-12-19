import { ValidationPanel, type Validation } from "./validation/ValidationPanel";
import { ChangeValidation } from "./validation/RunValidation";
import { runDetailQuery } from "./validation/runDetails";
import { Reexecute } from "./validation/Reexecute";
import { CandidateComparison } from "./validation/CandidateComparison";
import { isFinishedExecution, ResultCard, taskDetailQuery, type ReviewVerdict } from "./validation/ResultCard";
export { ValidationPanel, type Validation } from "./validation/ValidationPanel";
import { ChangeApproval, type MergeResult, approvalReason, conflictMessage, OPERATOR_PREFIX, useChangeApproval } from "./workbench/approval";
import { IntegrationLink, IntegrationsList } from "./integrations/Integrations";
import "./execution.css";
import { useCallback, useEffect, useId, useRef, useState } from "react";
import { useQuery } from "@tanstack/react-query";
import { ChangeAssets } from "./changes/AssetPreview";

/* Supervised execution views: plan-card activity, Tasks page and Changes page.
   Every action here is a human decision; patches are never applied (Milestone D). */

export type ExecEvent = { sequence: number; kind: string; summary: string | null; at: string; data?: Record<string, unknown> | null };
export type Execution = {
  id: string; run_id: string; plan_version: number; task_key: string; attempt: number; state: string;
  role: string; title: string; provider: string; model: string | null; error: string | null;
  error_text: string | null; usage: Record<string, number> | null; created_at: string;
  base_revision: string; conversation_id?: string;
  output: { status: string; summary: string; assumptions?: string[]; escalations?: string[];
    violations?: Finding[]; findings?: Finding[]; branch?: string | null; session_id?: string;
    review?: ReviewVerdict | null; validation?: { review?: ReviewVerdict | null } | null } | null;
  patch: { id: string; sha256: string; files: number; status: string } | null;
  events?: ExecEvent[]; contract?: Record<string, unknown>; contract_sha?: string;
};
export type Finding = { rule: string; path?: string | null; detail?: string | null };
export type Run = { id: string; plan_version: number; state: string; tasks: string[]; base_revision: string;
  detail: string | null; conversation_id?: string; created_at: string; source_run_id?: string | null };
type Listing = { executions: Execution[]; runs: Run[]; policy: { agent_execution: boolean; roles: string[];
  role_write: Record<string, string[]>; path_classes: Record<string, { globs: string[]; protection: string }>;
  concurrency: number; max_attempts: number; mode?: string; allow_full_access?: boolean } };
export type Telemetry = { uncached_input: number | null; cache_write: number | null; cache_read: number | null;
  output: number | null; requests: number | null; cli_cost_usd: number | null; unavailable: string[] };
export type LiveSession = { id: string; state: string; outcome: string | null; live: boolean; provider: string;
  model: string | null; mode: string; turns: number; tool_calls: number; denials: number; waiting_approvals: number;
  branch: string | null; error: string | null; last_event: { sequence: number; kind: string; at: string } | null;
  telemetry: Telemetry };
type RunEntry = { task_key: string; execution: Execution | null; session: LiveSession | null;
  validation?: (Validation & { review?: ReviewVerdict | null }) | null };
export type RunDetail = Run & { entries: RunEntry[]; concurrency: number; mode: string };

function reviewableBranch(session: LiveSession | null | undefined, local: boolean) {
  return session?.branch && local && !session.live && (session.outcome === "proposed" || session.outcome === "blocked")
    ? session.branch : null;
}

type SessionEvent = { sequence: number; kind: string; data: Record<string, unknown>; at: string };
type FileChange = { path: string; change: string; lines_added: number; lines_removed: number };
type Change = { id: string; sha256: string; status: string; base_revision: string; files: FileChange[];
  unclaimed: string[]; claimed_unchanged: string[]; created_at: string; execution: Execution };
type ChangeDetail = { id: string; sha256: string; diff: string; manifest: { files: FileChange[]; start_tree: string;
  unclaimed: string[]; claimed_unchanged: string[] }; execution: Execution };

async function call<T>(url: string, method = "GET", data?: unknown): Promise<T> {
  const response = await fetch(url, {
    method, headers: { "X-Void-Foundry": "local", "Content-Type": "application/json" },
    body: data === undefined ? undefined : JSON.stringify(data), cache: "no-store",
  });
  if (!response.ok) {
    let detail: unknown = "";
    try { detail = (await response.json()).detail; } catch { /* no body */ }
    const problems = typeof detail === "object" && detail && "problems" in detail
      ? (detail as { problems: string[] }).problems : [typeof detail === "string" && detail ? detail : `Request failed (${response.status})`];
    throw new Error(problems.join(" · "));
  }
  return response.json();
}

async function branchCall<T>(url: string, data?: unknown): Promise<T> {
  const response = await fetch(url, { method: "POST", cache: "no-store",
    headers: { "X-Void-Foundry": "local", "Content-Type": "application/json" },
    body: data === undefined ? undefined : JSON.stringify(data) });
  if (!response.ok) {
    let detail: unknown;
    try { detail = await response.json(); } catch { /* no body */ }
    throw new Error(conflictMessage(detail));
  }
  return response.json();
}
type IntegrateResult = { integration_id?: string; branch: string; merged: string[]; failed: string | null; conflicts: string[]; commit?: string };

/** Review findings and the merge or discard decision for one task branch (C23, C24 UI). */
type Targets = { current: string | null; branches: string[] };

export function BranchActions({ base, sessionId, branch, findings, held = false, targets, onDone, onApprovalReason }: {
  base: string; sessionId: string; branch: string; findings: Finding[]; held?: boolean; targets?: Targets;
  onApprovalReason?: (sessionId: string, reason: string) => void; onDone: () => void }) {
  const approval = useChangeApproval(`${base}/sessions/${sessionId}`);
  const reason = approvalReason(approval.review);
  useEffect(() => {
    onApprovalReason?.(sessionId, approval.review ? reason : "");
  }, [sessionId, approval.review, reason, onApprovalReason]);
  const [receipt, setReceipt] = useState<{ sessionId: string; target: string; hash: string; revision: string } | null>(null);
  const [confirmed, setConfirmed] = useState(false);
  const [target, setTarget] = useState("");
  const into = target || targets?.current || "";
  const binding = approval.review?.approval;
  const otherTarget = !!binding?.required && !!into && into !== binding.target;
  const accepted = receipt?.sessionId === sessionId && receipt.target === into &&
    receipt.hash === binding?.patch_sha256 && receipt.revision === binding?.revision;
  const mergeReason = otherTarget ? (accepted ? "" : "Approve the selected target before merging.") : reason;
  async function approveSelected() {
    if (!binding) return;
    setReceipt(null);
    const result = await approval.approve(into);
    if (result?.state === "approved" && result.target === into && result.patch_sha256 === binding.patch_sha256)
      setReceipt({ sessionId, target: into, hash: result.patch_sha256, revision: binding.revision });
  }
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [result, setResult] = useState<MergeResult | null>(null);
  async function act(fn: () => Promise<unknown>) {
    setBusy(true); setError("");
    try { await fn(); onDone(); } catch (e) { setReceipt(null); setError((e as Error).message); void approval.refresh();
      if (isOperatorAction((e as Error).message)) onDone();  /* the merge did happen */ } finally { setBusy(false); }
  }
  // Held without gate findings: a validation escalation the operator must confirm.
  const blocked = findings.length > 0 || held;
  return <div className="branch-actions" aria-label={`Branch ${branch}`}>
    {approval.review && <ChangeApproval review={approval.review} onApprove={() => { setReceipt(null); void approval.approve(); }} onRevoke={() => { setReceipt(null); void approval.revoke(); }} busy={busy || approval.busy} detail={approval.error} />}
    {!approval.review && approval.error && <p role="alert">{approval.error}</p>}
    {mergeReason && <p>{mergeReason}</p>}
    {otherTarget && <button disabled={busy || approval.busy || !binding.patch_sha256} onClick={() => void approveSelected()}>
      Approve for {into}</button>}
    {accepted && otherTarget && <p>Approved for {into}.</p>}
    {blocked && <ul className="findings" aria-label="Review findings">{findings.map((f, i) =>
      <li key={i}><span className="warn">{f.rule}</span>{f.path ? <> · <code>{f.path}</code></> : null}{f.detail ? ` · ${f.detail}` : ""}</li>)}</ul>}
    {blocked && <label><input type="checkbox" checked={confirmed} onChange={e => setConfirmed(e.target.checked)} />
      {" "}I reviewed {findings.length ? "these findings" : "the escalation"} and want to merge anyway</label>}
    <div className="exec-bar">
      {targets && (targets.branches?.length ?? 0) > 1 && <select aria-label={`Merge ${branch} into`} value={into}
        onChange={e => setTarget(e.target.value)}>
        {targets.branches.map(b => <option key={b} value={b}>{b}{b === targets.current ? " (checked out)" : ""}</option>)}
      </select>}
      <button className="primary" disabled={busy || approval.busy || !!mergeReason || (blocked && !confirmed)} onClick={() => void act(async () => {
        const r = await branchCall<MergeResult>(`${base}/sessions/${sessionId}/merge`,
          { ...(into && into !== targets?.current ? { target: into } : {}), confirm: blocked && confirmed });
        setResult(r);
      })}>{into ? `Merge into ${into}` : "Merge into current branch"}</button>
      <button className="ghost" disabled={busy} onClick={() => {
        if (window.confirm(`Delete branch ${branch} and its worktree? This cannot be undone.`))
          void act(() => branchCall(`${base}/sessions/${sessionId}/discard`));
      }}>Discard</button>
    </div>
    {result && (result.merged
      ? <><small>{result.already ? "Already merged." : <>Merged as <code>{short(result.commit)}</code>.</>}</small>
        <IntegrationLink base={base} id={result.integration_id} /></>
      : <p className="error" role="alert">Merge stopped on conflicts, nothing was changed: {result.conflicts.join(", ")}</p>)}
    {error && <ErrorLine error={error} />}
  </div>;
}

const isOperatorAction = (message: string) => message.startsWith(OPERATOR_PREFIX);
/** An error line; an operator-action refusal is shown prominently. */
function ErrorLine({ error }: { error: string }) {
  return isOperatorAction(error)
    ? <p className="error" role="alert"><strong>{OPERATOR_PREFIX}</strong>{error.slice(OPERATOR_PREFIX.length)}</p>
    : <p className="error" role="alert">{error}</p>;
}
const ACTIVE = ["queued", "running"];
const tokens = (t?: Telemetry) => {
  if (!t) return "";
  const total = [t.uncached_input, t.cache_write, t.cache_read, t.output].reduce<number>((a, n) => a + (n ?? 0), 0);
  return total ? `${total.toLocaleString()} tokens` + (t.cli_cost_usd != null ? ` · ~$${t.cli_cost_usd.toFixed(2)}` : "") : "";
};

/** One line per timeline event, from normalized session events (AGENT_RUNTIME.md §5). */
function describe(e: SessionEvent): string {
  const d = e.data as Record<string, string | number | undefined>;
  switch (e.kind) {
    case "tool.started": return `${d.tool ?? "tool"}: ${d.summary ?? ""}`;
    case "tool.completed": return `${d.status ?? "done"}${d.reason ? " · " + d.reason : ""}`;
    case "file.changed": return `${d.change ?? "changed"} ${d.path ?? ""}`;
    case "approval.requested": return `${d.kind ?? "request"} needs a decision`;
    case "approval.resolved": return `${d.decision ?? ""} by ${d.decided_by ?? "?"}`;
    case "message.completed": return String(d.text ?? "").slice(0, 400);
    case "turn.failed": return `${d.error ?? "failed"}${d.reason ? " · " + d.reason : ""}`;
    case "session.ended": return String(d.outcome ?? "");
    case "session.cli": return `${d.provider ?? ""} ${d.version ?? ""}`;
    case "session.warning": return String(d.code ?? "");
    default: return "";
  }
}
const QUIET = new Set(["message.delta", "reasoning.delta", "provider.other", "tool.output", "context.usage"]);

/** Read-only, incremental timeline of one session (C19). */
export function SessionTimeline({ projectId, sessionId }: { projectId: string; sessionId: string }) {
  const [events, setEvents] = useState<SessionEvent[]>([]);
  const [live, setLive] = useState(true);
  const [error, setError] = useState("");
  const last = useRef(0);
  useEffect(() => {
    let stop = false;
    last.current = 0;
    setEvents([]);
    async function poll() {
      try {
        const page = await call<{ session: LiveSession; events: SessionEvent[] }>(
          `/api/projects/${projectId}/sessions/${sessionId}/events?after=${last.current}`);
        if (stop) return;
        if (page.events.length) {
          last.current = page.events[page.events.length - 1].sequence;
          setEvents(prev => [...prev, ...page.events]);
        }
        setLive(page.session.live);
        if (page.session.live || page.events.length === 500) setTimeout(() => void poll(), 1000);
      } catch (e) { if (!stop) setError((e as Error).message); }
    }
    void poll();
    return () => { stop = true; };
  }, [projectId, sessionId]);
  const shown = events.filter(e => !QUIET.has(e.kind));
  return <div className="timeline" aria-label="Session timeline">
    {error && <p className="error" role="alert">{error}</p>}
    <ol className="events">{shown.map(e => <li key={e.sequence}><b>{e.kind}</b> {describe(e)}</li>)}</ol>
    <small>{live ? "Live…" : `${shown.length} events`}</small>
  </div>;
}

/** Every task of a run with its live session; open any session, cancel one or all (C19). */
export function RunPanel({ projectId, runId, onChange }: { projectId: string; runId: string; onChange: () => void }) {
  const [selected, setSelected] = useState<{ source: string; id: string } | null>(null);
  const shown = selected?.source === runId ? selected.id : runId;
  return <>
    {shown !== runId && <button type="button" onClick={() => setSelected(null)}>Back to run {runId}</button>}
    <RunPanelContent key={shown} projectId={projectId} runId={shown} onChange={onChange}
      onOpen={id => setSelected({ source: runId, id })} />
  </>;
}

function RunPanelContent({ projectId, runId, onChange, onOpen }: {
  projectId: string; runId: string; onChange: () => void; onOpen: (id: string) => void;
}) {
  const base = `/api/projects/${projectId}`;
  const run = useQuery({ ...runDetailQuery(projectId, runId),
    refetchInterval: q => (q.state.data && (q.state.data.state === "active"
      || q.state.data.entries.some(e => e.session?.live)) ? 1000 : false) });
  const [open, setOpen] = useState("");
  const { openPatch, toggleDiff, diff } = usePatchDiff(`${base}/changes`);
  const panelId = useId();
  const [error, setError] = useState("");
  const [integrated, setIntegrated] = useState<IntegrateResult | null>(null);
  const local = run.data?.mode === "local";
  const targets = useQuery({ queryKey: ["branches", projectId], enabled: local, retry: false,
    queryFn: () => call<Targets>(`${base}/branches`) });
  const [approvalReasons, setApprovalReasons] = useState<Record<string, string>>({});
  const reportApproval = useCallback((id: string, reason: string) => {
    setApprovalReasons(previous => previous[id] === reason ? previous : { ...previous, [id]: reason });
  }, []);
  const [confirmAll, setConfirmAll] = useState(false);
  async function cancel(url: string) {
    setError("");
    try { await call(url, "POST"); await run.refetch(); onChange(); } catch (e) { setError((e as Error).message); }
  }
  const data = run.data;
  if (!data) return null;
  const parallel = data.entries.filter(e => e.session?.live).length;
  const findingsOf = (e: Execution | null) => e?.output?.findings ?? e?.output?.violations ?? [];
  const reviewable = data.entries.filter(({ session: a }) => a && !a.live
    && (a.outcome === "proposed" || a.outcome === "blocked"));
  const anyBlocked = reviewable.some(({ session: a }) => a?.outcome === "blocked");
  const pendingApproval = reviewable.find(({ session }) => session && approvalReasons[session.id])?.session;
  async function integrate() {
    setError(""); setIntegrated(null);
    try { setIntegrated(await branchCall<IntegrateResult>(`${base}/runs/${runId}/integrate`, { confirm: anyBlocked && confirmAll })); }
    catch (e) { setError((e as Error).message); if (isOperatorAction((e as Error).message)) { void run.refetch(); onChange(); } }
  }
  return <div className="run-panel" aria-label="Run view">
    <div className="exec-bar">
      <span className={"state " + data.state}>run {data.state}</span>
      <small>{parallel} of {data.concurrency} running in parallel · {data.mode === "local" ? "own worktree and branch per task" : "disposable workspaces"}</small>
      {data.state === "active" && <button className="ghost" onClick={() => void cancel(`${base}/runs/${data.id}/cancel`)}>Cancel all</button>}
    </div>
    {data.detail && <small>{data.detail}</small>}
    {data.source_run_id && <p>Re-run of {data.source_run_id}</p>}
    <Reexecute base={base} run={data} onQueued={() => void run.refetch()} onOpen={onOpen} />
    {error && <ErrorLine error={error} />}
    <ul className="exec-list">{data.entries.map(({ task_key, execution: e, session: a, validation: v }, index) => {
      const prefix = `${panelId}-${index}`;
      const validationId = v ? `${prefix}-validation` : undefined;
      const branchReview = reviewableBranch(a, local);
      const gateFindings = e?.output?.status === "blocked" ? findingsOf(e).length : 0;
      const reviewId = branchReview || gateFindings ? `${prefix}-review` : validationId;
      const finished = e && isFinishedExecution(e);
      const diffOpen = !!e?.patch && openPatch === e.patch.id;
      const diffId = `${prefix}-diff`;
      return <li key={task_key}>
        {finished && <ResultCard base={base} execution={e} taskKey={task_key} validation={v} validationId={validationId}
          reviewId={reviewId} gateFindings={gateFindings} onOpenDiff={toggleDiff} diffOpen={diffOpen} diffId={diffId} />}
        <span className={"state " + (e?.state ?? "waiting")}>{e?.state ?? "waiting"}</span> <b>{task_key}</b>
        {e && <> · {e.provider}{e.attempt > 1 ? ` · attempt ${e.attempt}` : ""}</>}
        {a && <> · {a.live ? `turn ${a.turns} · ${a.tool_calls} tool calls` : a.outcome ?? a.state}
          {a.waiting_approvals > 0 && <> · <span className="warn">waiting for approval</span></>}
          {a.branch && (a.live || a.outcome === "proposed" || a.outcome === "blocked") && <> · <code>{a.branch}</code></>}
          {tokens(a.telemetry) && <> · {tokens(a.telemetry)}</>}</>}
        {gateFindings > 0 &&
          <> · <span className="warn" id={branchReview ? undefined : reviewId} tabIndex={branchReview ? undefined : -1}>review gate: {gateFindings} finding(s)</span></>}
        {v?.escalation && <> · <span className="warn">validation escalated</span></>}
        {!finished && e?.error_text && <> · {e.error_text}</>}
        {a && <button className="ghost" onClick={() => setOpen(open === a.id ? "" : a.id)}>{open === a.id ? "Close" : "Open"}</button>}
        {e && ACTIVE.includes(e.state) && <button className="ghost" onClick={() => void cancel(`${base}/tasks/${e.id}/cancel`)}>Cancel</button>}
        {a && open === a.id && <SessionTimeline projectId={projectId} sessionId={a.id} />}
        {v && <div id={validationId} tabIndex={-1}><ValidationPanel v={v} base={base} onResolved={() => run.refetch()} /></div>}
        {a && branchReview && <div id={reviewId} tabIndex={-1}>
          <BranchActions key={a.id} onApprovalReason={reportApproval} base={base} sessionId={a.id} branch={branchReview} findings={a.outcome === "blocked" ? findingsOf(e) : []}
            held={a.outcome === "blocked"}
            targets={targets.data}
            onDone={() => { void run.refetch(); onChange(); }} />
        </div>}
        {diffOpen && <div id={diffId}>{diff}</div>}
      </li>;
    })}</ul>
    {data.mode === "local" && data.state !== "active" && reviewable.length > 1 && <div className="exec-bar">
      {anyBlocked && <label><input type="checkbox" checked={confirmAll} onChange={ev => setConfirmAll(ev.target.checked)} />
        {" "}Include branches with review findings</label>}
      <button className="ghost" disabled={!!pendingApproval || (anyBlocked && !confirmAll)} onClick={() => void integrate()}>
        Build integration branch</button>
      {pendingApproval && <p>{pendingApproval.branch}: {approvalReasons[pendingApproval.id]}</p>}
      <small>Merges every task branch, in dependency order, into <code>vf/run-{runId}</code>; your branches are not touched.</small>
    </div>}
    {integrated && (integrated.failed
      ? <p className="error" role="alert">Integration stopped at {integrated.failed} on conflicts ({integrated.conflicts.join(", ")}); the partial branch was removed.</p>
      : <small>Built <code>{integrated.branch}</code> from {integrated.merged.length} branch(es) at <code>{short(integrated.commit)}</code>.</small>)}
    {integrated && !integrated.failed && <IntegrationLink base={base} id={integrated.integration_id} />}
  </div>;
}
const short = (sha?: string | null) => (sha ?? "").slice(0, 10);

export function useTasks(projectId: string, conversationId?: string) {
  const url = `/api/projects/${projectId}/tasks` + (conversationId ? `?conversation_id=${conversationId}` : "");
  return useQuery({
    queryKey: [url], retry: false, queryFn: () => call<Listing>(url),
    refetchInterval: q => (q.state.data?.runs.some(r => r.state === "active") ? 1000 : false),
  });
}

/** Execution controls inside the current plan card. */
export function PlanActivity({ projectId, conversationId, version, approved, enabled, onChange }: {
  projectId: string; conversationId: string; version: number; approved: boolean; enabled: boolean;
  onChange: () => void }) {
  const tasks = useTasks(projectId, conversationId);
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);
  // "Approve all and run" starts a run from the plan card's footer: pick it up.
  const { refetch } = tasks;
  useEffect(() => { void refetch(); }, [approved, refetch]);
  const runs = tasks.data?.runs ?? [];
  const active = runs.find(r => r.state === "active");
  const interrupted = runs.find(r => r.state === "interrupted");
  const shownRun = runs.find(r => r.plan_version === version);  // newest run of this plan version
  const local = tasks.data?.policy.mode === "local";
  const latest = new Map<string, Execution>();
  [...(tasks.data?.executions ?? [])].reverse().filter(e => e.plan_version === version)
    .forEach(e => latest.set(e.task_key, e));
  // When a task changes state the conversation gains a notice: refresh it.
  const signature = [...latest.values()].map(e => e.id + e.state).join();
  const seen = useRef("");
  useEffect(() => {
    if (seen.current && seen.current !== signature) onChange();
    seen.current = signature;
  }, [signature, onChange]);

  async function act(fn: () => Promise<unknown>) {
    setBusy(true); setError("");
    try { await fn(); await tasks.refetch(); onChange(); } catch (e) { setError((e as Error).message); }
    finally { setBusy(false); }
  }
  const base = `/api/projects/${projectId}`;
  if (!enabled) return <p className="exec-note">Agent execution is disabled for this project.</p>;
  return <div className="exec" aria-label="Execution activity">
    <div className="exec-bar">
      {!active && <button className="primary" disabled={busy || !approved}
        onClick={() => void act(() => call(base + "/runs", "POST", { conversation_id: conversationId, version }))}>
        Run approved tasks</button>}
      {active && <button className="ghost" disabled={busy}
        onClick={() => void act(() => call(`${base}/runs/${active.id}/cancel`, "POST"))}>Cancel run</button>}
      {!active && interrupted && <button className="ghost" disabled={busy}
        onClick={() => void act(() => call(`${base}/runs/${interrupted.id}/resume`, "POST"))}>Resume interrupted run</button>}
      <small>{local
        ? (active ? "Tasks run in parallel, each in its own worktree and branch…" : !approved ? "Approve the plan and its tasks to run them."
          : "Each task works on its own branch. Nothing reaches your main branch until you merge.")
        : (active ? "Running in disposable workspaces…" : !approved ? "Approve the plan and its tasks to run them."
          : "Work runs in disposable clones. Patches are proposed only; nothing is applied to the project.")}</small>
    </div>
    {tasks.data?.policy.allow_full_access && <p className="warn full-access" role="note">Full access is allowed for
      sessions you start yourself in this project. Task runs never use it: they stay in Ask mode inside their worktree.</p>}
    {error && <p className="error" role="alert">{error}</p>}
    {shownRun && <RunPanel projectId={projectId} runId={shownRun.id} onChange={() => { void tasks.refetch(); onChange(); }} />}
    {!shownRun && latest.size > 0 && <ul className="exec-list">
      {[...latest.values()].map(e => <li key={e.id}>
        <span className={"state " + e.state}>{e.state}</span> <b>{e.task_key}</b> · attempt {e.attempt} · {e.provider}
        {e.patch && <> · patch <code>{short(e.patch.sha256)}</code> ({e.patch.files} file{e.patch.files === 1 ? "" : "s"})</>}
        {e.error_text && <> · {e.error_text}</>}
        {ACTIVE.includes(e.state) && <button className="ghost" disabled={busy}
          onClick={() => void act(() => call(`${base}/tasks/${e.id}/cancel`, "POST"))}>Cancel</button>}
      </li>)}
    </ul>}
    {runs[0] && !active && runs[0].detail && <small>Last run: {runs[0].state} · {runs[0].detail}</small>}
  </div>;
}

export function TasksPage({ projectId, initialRunId = "" }: { projectId: string; initialRunId?: string }) {
  const tasks = useTasks(projectId);
  const [open, setOpen] = useState("");
  const [openRun, setOpenRun] = useState(initialRunId);
  const detail = useQuery({ ...taskDetailQuery(`/api/projects/${projectId}`, open), enabled: !!open,
    refetchInterval: q => (q.state.data && ACTIVE.includes(q.state.data.state) ? 1000 : false) });
  if (tasks.isError) return <p role="alert">Tasks unavailable.</p>;
  const data = tasks.data;
  const policy = data?.policy;
  return <div className="exec-page">
    <section className="panel">
      <h3>Execution policy</h3>
      {policy && <p>{policy.agent_execution
        ? <>Enabled for {policy.roles.join(", ")} · concurrency {policy.concurrency} · {policy.max_attempts} attempts per task version.</>
        : "Agent execution is disabled for this project."} Applying changes is disabled until Milestone D.</p>}
      {policy && Object.keys(policy.role_write).length > 0 && <ul>
        {Object.entries(policy.role_write).map(([role, classes]) => <li key={role}>
          <b>{role}</b> writes {classes.map(c => `${c} (${policy.path_classes[c]?.globs.join(", ")})`).join("; ")}</li>)}
      </ul>}
    </section>
    <section className="panel">
      <h3>Runs</h3>
      {!openRun && !data?.runs.length && <small>No runs yet. Start one from an approved plan in Main Chat.</small>}
      <ul className="exec-list">{data?.runs.map(r => <li key={r.id}>
        <span className={"state " + r.state}>{r.state}</span> plan v{r.plan_version} · {r.tasks.join(", ")} · base <code>{short(r.base_revision)}</code>
        {r.detail && <> · {r.detail}</>}
        {" "}<button type="button" aria-expanded={openRun === r.id}
          onClick={() => setOpenRun(openRun === r.id ? "" : r.id)}>Run {r.id}</button>
        {openRun === r.id && <RunPanel projectId={projectId} runId={r.id} onChange={() => void tasks.refetch()} />}
      </li>)}</ul>
      {openRun && data && !data.runs.some(r => r.id === openRun) && <>
        <button type="button" onClick={() => setOpenRun("")}>Close run {openRun}</button>
        <RunPanel projectId={projectId} runId={openRun} onChange={() => void tasks.refetch()} />
      </>}
    </section>
    <section className="panel">
      <h3>Task executions</h3>
      {!data?.executions.length && <small>No task executions yet.</small>}
      <div className="table-wrap"><table className="exec-table"><tbody>
        {data?.executions.map(e => <tr key={e.id} aria-selected={open === e.id} onClick={() => setOpen(open === e.id ? "" : e.id)}>
          <td><span className={"state " + e.state}>{e.state}</span></td>
          <td><button type="button" aria-expanded={open === e.id} onClick={event => {
            event.stopPropagation();
            setOpen(open === e.id ? "" : e.id);
          }}>{e.task_key}</button><br /><small>{e.title}</small></td>
          <td>{e.role}<br /><small>{e.provider}{e.model ? " · " + e.model : ""}</small></td>
          <td>v{e.plan_version} · #{e.attempt}</td>
          <td>{e.patch ? <code>{short(e.patch.sha256)}</code> : e.error_text ?? "—"}</td>
        </tr>)}
      </tbody></table></div>
    </section>
    {open && detail.data && <section className="panel" aria-label="Task detail">
      <h3>{detail.data.task_key} · attempt {detail.data.attempt}</h3>
      <CandidateComparison key={detail.data.id} projectId={projectId} execution={detail.data} executions={data?.executions ?? []} />
      {detail.data.output && <p>{detail.data.output.summary}</p>}
      {!!detail.data.output?.violations?.length && <ul className="error">
        {detail.data.output.violations.map((v, i) => <li key={i}>{v.rule}: {v.path ?? "—"}</li>)}</ul>}
      {!!detail.data.output?.escalations?.length && <p className="warn">Escalations: {detail.data.output.escalations.join("; ")}</p>}
      <h4>Events</h4>
      <ol className="events">{detail.data.events?.map(ev => <li key={ev.sequence}><b>{ev.kind}</b> {ev.summary}</li>)}</ol>
      <details><summary>Task contract <code>{short(detail.data.contract_sha)}</code></summary>
        <pre>{JSON.stringify(detail.data.contract, null, 2)}</pre></details>
    </section>}
  </div>;
}

function usePatchDiff(base: string) {
  const [openPatch, setOpenPatch] = useState("");
  const detail = useQuery({ queryKey: [base, openPatch], enabled: !!openPatch, retry: false,
    queryFn: () => call<ChangeDetail>(`${base}/${encodeURIComponent(openPatch)}`) });
  function toggleDiff(id: string) {
    setOpenPatch(previous => previous === id ? "" : id);
  }
  const diff = detail.data ? <pre className="diff" aria-label="Patch diff">{detail.data.diff.split("\n").map((line, i) =>
    <span key={i} className={line.startsWith("+") && !line.startsWith("+++") ? "add"
      : line.startsWith("-") && !line.startsWith("---") ? "del" : line.startsWith("@@") ? "hunk" : ""}>{line + "\n"}</span>)}</pre>
    : detail.isError ? <p role="alert">Patch diff unavailable.</p> : <p role="status">Loading patch diff…</p>;
  return { openPatch, toggleDiff, diff };
}

function ReviewRunButton({ projectId, execution, onOpen }: {
  projectId: string; execution: Execution; onOpen: (runId: string) => void;
}) {
  const run = useQuery(runDetailQuery(projectId, execution.run_id));
  const session = run.data?.entries?.find(entry => entry.execution?.id === execution.id)?.session;
  if (!reviewableBranch(session, run.data?.mode === "local")) return null;
  return <button type="button" className="ghost" onClick={() => onOpen(execution.run_id)}>Review and merge on Tasks</button>;
}

export function ChangesPage({ projectId, onReviewRun }: { projectId: string; onReviewRun?: (runId: string) => void }) {
  const base = `/api/projects/${projectId}/changes`;
  const list = useQuery({ queryKey: [base], retry: false,
    queryFn: () => call<{ changes: Change[]; apply_note: string }>(base) });
  const { openPatch, toggleDiff, diff } = usePatchDiff(base);
  if (list.isError) return <p role="alert">Changes unavailable.</p>;
  return <div className="exec-page">
    <p className="warn">{list.data?.apply_note ?? "Applying patches is disabled."}</p>
    {list.data && !list.data.changes.length && <small>No proposed changes yet.</small>}
    {list.data?.changes.map(c => <section key={c.id} className="panel change">
      <div className="exec-bar">
        <b>{c.execution.task_key}</b> · {c.execution.role} · patch <code>{short(c.sha256)}</code> · base <code>{short(c.base_revision)}</code>
        <span className="tag">{c.status}</span>
        <button className="ghost" onClick={() => toggleDiff(c.id)}>{openPatch === c.id ? "Hide diff" : "View diff"}</button>
        <button disabled title="Applying changes is disabled until Milestone D">Apply</button>
        {onReviewRun && c.execution.run_id && (c.status === "proposed" || c.status === "blocked") &&
          <ReviewRunButton projectId={projectId} execution={c.execution} onOpen={onReviewRun} />}
      </div>
      <ChangeValidation projectId={projectId} runId={c.execution.run_id} executionId={c.execution.id} />
      {c.execution.output?.branch && <ChangeAssets projectId={projectId} changeId={c.id} findings={c.execution.output?.findings ?? c.execution.output?.violations ?? []} />}
      {c.execution.output?.session_id && <IntegrationsList compact base={`/api/projects/${projectId}`} sessionId={c.execution.output.session_id} />}
      <ul className="files">{c.files.map(f => <li key={f.path}><span className={"chg " + f.change}>{f.change}</span> {f.path}
        <small> +{f.lines_added} −{f.lines_removed}</small></li>)}</ul>
      {(c.unclaimed.length > 0 || c.claimed_unchanged.length > 0) && <p className="warn">
        {c.unclaimed.length > 0 && <>Changed but not claimed by the agent: {c.unclaimed.join(", ")}. </>}
        {c.claimed_unchanged.length > 0 && <>Claimed but unchanged: {c.claimed_unchanged.join(", ")}.</>}</p>}
      {openPatch === c.id && diff}
    </section>)}
  </div>;
}
