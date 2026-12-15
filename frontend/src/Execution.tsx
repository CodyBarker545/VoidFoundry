import { useEffect, useRef, useState } from "react";
import { useQuery } from "@tanstack/react-query";

/* Supervised execution views: plan-card activity, Tasks page and Changes page.
   Every action here is a human decision; patches are never applied (Milestone D). */

export type ExecEvent = { sequence: number; kind: string; summary: string | null; at: string };
export type Execution = {
  id: string; run_id: string; plan_version: number; task_key: string; attempt: number; state: string;
  role: string; title: string; provider: string; model: string | null; error: string | null;
  error_text: string | null; usage: Record<string, number> | null; created_at: string;
  base_revision: string; conversation_id?: string;
  output: { status: string; summary: string; assumptions?: string[]; escalations?: string[];
    violations?: { rule: string; path: string | null }[] } | null;
  patch: { id: string; sha256: string; files: number; status: string } | null;
  events?: ExecEvent[]; contract?: Record<string, unknown>; contract_sha?: string;
};
export type Run = { id: string; plan_version: number; state: string; tasks: string[]; base_revision: string;
  detail: string | null; conversation_id?: string; created_at: string };
type Listing = { executions: Execution[]; runs: Run[]; policy: { agent_execution: boolean; roles: string[];
  role_write: Record<string, string[]>; path_classes: Record<string, { globs: string[]; protection: string }>;
  concurrency: number; max_attempts: number } };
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

const ACTIVE = ["queued", "running"];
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
  const runs = tasks.data?.runs ?? [];
  const active = runs.find(r => r.state === "active");
  const interrupted = runs.find(r => r.state === "interrupted");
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
      <small>{active ? "Running in disposable workspaces…" : !approved ? "Approve the plan and its tasks to run them."
        : "Work runs in disposable clones. Patches are proposed only; nothing is applied to the project."}</small>
    </div>
    {error && <p className="error" role="alert">{error}</p>}
    {latest.size > 0 && <ul className="exec-list">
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

export function TasksPage({ projectId }: { projectId: string }) {
  const tasks = useTasks(projectId);
  const [open, setOpen] = useState("");
  const detail = useQuery({ queryKey: ["task", open], enabled: !!open, retry: false,
    queryFn: () => call<Execution>(`/api/projects/${projectId}/tasks/${open}`),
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
      {!data?.runs.length && <small>No runs yet. Start one from an approved plan in Main Chat.</small>}
      <ul className="exec-list">{data?.runs.map(r => <li key={r.id}>
        <span className={"state " + r.state}>{r.state}</span> plan v{r.plan_version} · {r.tasks.join(", ")} · base <code>{short(r.base_revision)}</code>
        {r.detail && <> · {r.detail}</>}</li>)}</ul>
    </section>
    <section className="panel">
      <h3>Task executions</h3>
      {!data?.executions.length && <small>No task executions yet.</small>}
      <table className="exec-table"><tbody>
        {data?.executions.map(e => <tr key={e.id} aria-selected={open === e.id} onClick={() => setOpen(open === e.id ? "" : e.id)}>
          <td><span className={"state " + e.state}>{e.state}</span></td>
          <td><b>{e.task_key}</b><br /><small>{e.title}</small></td>
          <td>{e.role}<br /><small>{e.provider}{e.model ? " · " + e.model : ""}</small></td>
          <td>v{e.plan_version} · #{e.attempt}</td>
          <td>{e.patch ? <code>{short(e.patch.sha256)}</code> : e.error_text ?? "—"}</td>
        </tr>)}
      </tbody></table>
    </section>
    {open && detail.data && <section className="panel" aria-label="Task detail">
      <h3>{detail.data.task_key} · attempt {detail.data.attempt}</h3>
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

export function ChangesPage({ projectId }: { projectId: string }) {
  const base = `/api/projects/${projectId}/changes`;
  const list = useQuery({ queryKey: [base], retry: false,
    queryFn: () => call<{ changes: Change[]; apply_note: string }>(base) });
  const [open, setOpen] = useState("");
  const detail = useQuery({ queryKey: [base, open], enabled: !!open, retry: false,
    queryFn: () => call<ChangeDetail>(`${base}/${open}`) });
  if (list.isError) return <p role="alert">Changes unavailable.</p>;
  return <div className="exec-page">
    <p className="warn">{list.data?.apply_note ?? "Applying patches is disabled."}</p>
    {list.data && !list.data.changes.length && <small>No proposed changes yet.</small>}
    {list.data?.changes.map(c => <section key={c.id} className="panel change">
      <div className="exec-bar">
        <b>{c.execution.task_key}</b> · {c.execution.role} · patch <code>{short(c.sha256)}</code> · base <code>{short(c.base_revision)}</code>
        <span className="tag">{c.status}</span>
        <button className="ghost" onClick={() => setOpen(open === c.id ? "" : c.id)}>{open === c.id ? "Hide diff" : "View diff"}</button>
        <button disabled title="Applying changes is disabled until Milestone D">Apply</button>
      </div>
      <ul className="files">{c.files.map(f => <li key={f.path}><span className={"chg " + f.change}>{f.change}</span> {f.path}
        <small> +{f.lines_added} −{f.lines_removed}</small></li>)}</ul>
      {(c.unclaimed.length > 0 || c.claimed_unchanged.length > 0) && <p className="warn">
        {c.unclaimed.length > 0 && <>Changed but not claimed by the agent: {c.unclaimed.join(", ")}. </>}
        {c.claimed_unchanged.length > 0 && <>Claimed but unchanged: {c.claimed_unchanged.join(", ")}.</>}</p>}
      {open === c.id && detail.data && <pre className="diff" aria-label="Patch diff">{detail.data.diff.split("\n").map((line, i) =>
        <span key={i} className={line.startsWith("+") && !line.startsWith("+++") ? "add"
          : line.startsWith("-") && !line.startsWith("---") ? "del" : line.startsWith("@@") ? "hunk" : ""}>{line + "\n"}</span>)}</pre>}
    </section>)}
  </div>;
}
