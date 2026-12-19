import { useCallback, useEffect, useRef, useState } from "react";
import { HttpError, jsonCall } from "./http";
import { Regressions, type Regression } from "../validation/Regressions";
import { badge } from "../validation/badge";
import "../integrations.css";

export type ValidationRun = { id: string; attempt: number; passed: boolean; revision: string; base_revision: string; regression?: Regression | null;
  seconds: number; checks: { name: string; kind: string; exit_code: number | null; total: number | null;
    timed_out: boolean; missing: boolean; evidence: string | null }[];
  failures: { check: string; cls: string; detail: string; test: string | null; route: string }[]; created_at: string };
export type Integration = {
  id: string; kind: "merge" | "integrate"; state: "merged" | "validated" | "validation_failed" | "reverted" | "revert_failed";
  reason: string | null; session_id: string | null; run_id: string | null; target: string; target_before: string;
  merge_commit: string; patch_sha256: string | null; approval_id: string | null;
  members: { session_id: string; branch: string; revision: string; patch_sha256: string | null; approval_id: string | null }[];
  revert_commit: string | null; reverted_by: string | null; reverted_at: string | null; validated_at: string | null;
  can_revert: boolean; revert_reason?: string | null;
  validation: { required: boolean; revert_on_failure: boolean; runs: ValidationRun[] };
  created_at: string; updated_at: string };

export const revertMessages: Record<string, string> = {
  state: "This integration cannot be reverted in its current state.",
  conflict: "The revert conflicts with later changes on the target. Nothing was changed.",
  moved: "The target branch moved since this merge. Nothing was changed.",
  not_on_target: "The merge commit is not on the target branch. Nothing was changed.",
  dirty_target: "The target branch has uncommitted changes. Commit or stash them first.",
  target_checked_out: "The target branch is checked out elsewhere. Nothing was changed.",
  not_restored: "The revert failed and the target branch was not restored to its earlier state. Operator action is needed: inspect the target branch in the repository.",
  git: "Git refused the operation.",
};

const short = (sha?: string | null) => (sha ?? "").slice(0, 10);
export const POLL_MS = 3000;
const MAX_POLLS = 60;

/** State with its validation result in words. */
/** Badge classes for an integration: green only when merged work passed validation. */
export function integrationBadge(i: Integration): string {
  if (i.state === "merged") {
    if (!i.validation.required) return badge("merged");
    const last = i.validation.runs.at(-1);
    return badge(last ? (last.passed ? "passed" : "failed") : "running");
  }
  return badge(i.state);
}

export function integrationStatus(i: Integration): string {
  const runs = i.validation.runs;
  const last = runs.at(-1);
  if (i.state === "merged") return i.validation.required
    ? (last ? `merged, validation ${last.passed ? "passed" : "failed"} (attempt ${last.attempt})` : "merged, validating…")
    : "merged";
  if (i.state === "validated") return "validated";
  if (i.state === "validation_failed") return i.validation.revert_on_failure ? "validation failed, reverted automatically" : "validation failed";
  if (i.state === "reverted") return "reverted";
  return "revert failed";
}

/** Loads one integration and polls while its post-merge validation is running. Responses older than the
 * last local update (revert, refresh) are dropped. `capped` is true when polling stopped at the cap. */
export function useIntegration(base: string, id: string, pollMs = POLL_MS, maxPolls = MAX_POLLS) {
  const [data, setDataState] = useState<Integration | null>(null);
  const [error, setError] = useState("");
  const [capped, setCapped] = useState(false);
  const [nonce, setNonce] = useState(0);
  const generation = useRef(0);
  useEffect(() => { generation.current++; setDataState(null); setError(""); setCapped(false); }, [base, id]);
  useEffect(() => {
    let stop = false, timer: ReturnType<typeof setTimeout> | undefined, polls = 0;
    const mine = ++generation.current;
    setCapped(false);
    async function load() {
      try {
        const next = await jsonCall<Integration>(`${base}/integrations/${encodeURIComponent(id)}`, {});
        if (stop || mine !== generation.current) return;
        setDataState(next); setError("");
        if (next.state === "merged" && next.validation.required) {
          if (++polls < maxPolls) timer = setTimeout(() => void load(), pollMs);
          else setCapped(true);
        }
      } catch (e) { if (!stop && mine === generation.current) setError(e instanceof HttpError ? e.message : "Integration unavailable."); }
    }
    void load();
    return () => { stop = true; if (timer) clearTimeout(timer); };
  }, [base, id, pollMs, maxPolls, nonce]);
  /** Local result (e.g. a revert response): newer than any poll in flight. */
  const setData = useCallback((next: Integration) => { generation.current++; setDataState(next); }, []);
  /** Fetches the record again (and resumes polling if validation is still running). */
  const refresh = useCallback(() => setNonce(n => n + 1), []);
  return { data, error, capped, setData, refresh };
}

export function IntegrationDetail({ base, id, pollMs, maxPolls, onUpdate }: {
  base: string; id: string; pollMs?: number; maxPolls?: number; onUpdate?: (entry: Integration) => void;
}) {
  const { data: i, error, capped, setData, refresh } = useIntegration(base, id, pollMs, maxPolls);
  const [busy, setBusy] = useState(false);
  const inFlight = useRef(false);
  const [result, setResult] = useState("");
  const [failure, setFailure] = useState<{ code: string; message: string } | null>(null);
  async function revert() {
    if (!i || inFlight.current) return;
    if (!window.confirm(`Revert merge commit ${short(i.merge_commit)} on ${i.target}? This adds a revert commit to ${i.target}.`)) return;
    inFlight.current = true; setBusy(true); setResult(""); setFailure(null);
    try {
      const out = await jsonCall<{ reverted: boolean; commit: string | null; integration: Integration }>(
        `${base}/integrations/${encodeURIComponent(i.id)}/revert`, revertMessages, "POST");
      setData(out.integration);
      onUpdate?.(out.integration);
      setResult(`Reverted as commit ${short(out.commit)}.`);
    } catch (e) {
      setFailure(e instanceof HttpError ? { code: e.code, message: e.message } : { code: "", message: "Revert failed." });
      refresh();  // the backend records revert_failed on a refusal: show the real state, not a stale "merged"
    } finally { inFlight.current = false; setBusy(false); }
  }
  if (!i) return error ? <p className="error" role="alert">{error}</p> : <p className="muted" role="status">Loading integration…</p>;
  return <section className="integration int-detail" aria-label={`Integration ${i.id}`}>
    <p><b>{i.kind === "merge" ? "Merge" : "Integration branch"}</b> into <code>{i.target}</code> · merge commit <code>{short(i.merge_commit)}</code>
      {" "}(target before <code>{short(i.target_before)}</code>)</p>
    <p role="status">State: <span className={integrationBadge(i)}>{integrationStatus(i)}</span>{i.reason ? ` · ${i.reason}` : ""}</p>
    {i.state === "merged" && i.validation.required && !i.validation.runs.length && !capped && <small>Post-merge validation is running.</small>}
    {capped && <p className="warn" role="status">Validation is still running; this view stopped refreshing automatically.
      {" "}<button className="ghost" onClick={refresh}>Refresh</button></p>}
    {(i.revert_commit || i.reverted_at) && <p>Reverted{i.reverted_by ? ` by ${i.reverted_by}` : ""}
      {i.revert_commit ? <> as <code>{short(i.revert_commit)}</code></> : null}
      {i.reverted_at ? <> at <time dateTime={i.reverted_at}>{i.reverted_at}</time></> : null}.</p>}
    {i.revert_reason && !failure && <p className="error" role="alert">Last revert refused: {revertMessages[i.revert_reason] ?? i.revert_reason.replaceAll("_", " ")}</p>}
    {i.members.length > 0 && <><h5>Members</h5><ul aria-label="Integration members">{i.members.map(m =>
      <li key={m.session_id + m.revision}><code>{m.branch}</code> · revision <code>{short(m.revision)}</code>
        {m.patch_sha256 ? <> · patch <code>{short(m.patch_sha256)}</code></> : null}</li>)}</ul></>}
    {i.validation.runs.length > 0 && <><h5>Validation runs</h5><ul aria-label="Integration validation runs">{i.validation.runs.map(r =>
      <li key={r.id}>Attempt {r.attempt} · {r.passed ? "passed" : `failed · ${r.failures.length} failure(s)`} · <code>{short(r.revision)}</code> · {r.seconds}s
        {r.regression && <Regressions regression={r.regression} />}
        {r.failures.length > 0 && <ul>{r.failures.map((f, n) => <li key={n}>{f.cls} · {f.detail.replaceAll("_", " ")} · check <code>{f.check}</code>{f.test ? <> · <code>{f.test}</code></> : null}</li>)}</ul>}
        {r.checks.length > 0 && <ul>{r.checks.map(c => <li key={c.name}><b>{c.name}</b> · {c.kind} · {c.missing ? "missing" : c.timed_out ? "timed out" : `exit ${c.exit_code ?? "unknown"}`}</li>)}</ul>}
      </li>)}</ul></>}
    {i.can_revert && <button className="ghost" disabled={busy} onClick={() => void revert()}>Revert this merge</button>}
    {result && <p className="notice" role="status">{result}</p>}
    {failure && (failure.code === "not_restored"
      ? <p className="error" role="alert"><strong>Operator action needed.</strong> {failure.message}</p>
      : <p className="error" role="alert">{failure.message}</p>)}
  </section>;
}

/** After a merge or integrate: a link-style control that opens the integration record inline. */
export function IntegrationLink({ base, id }: { base: string; id?: string | null }) {
  const [open, setOpen] = useState(false);
  if (!id) return null;
  return <div className="int-link">
    <button className="ghost" aria-expanded={open} onClick={() => setOpen(!open)}>
      {open ? "Hide" : "View"} integration {id}</button>
    {open && <IntegrationDetail base={base} id={id} />}
  </div>;
}

/** Integrations of a project, optionally for one session or run. `compact` renders nothing when empty or unavailable. */
export function IntegrationsList({ base, sessionId, runId, compact = false }: {
  base: string; sessionId?: string; runId?: string; compact?: boolean }) {
  const [items, setItems] = useState<Integration[] | null>(null);
  const [error, setError] = useState(false);
  const [open, setOpen] = useState("");
  const query = new URLSearchParams();
  if (sessionId) query.set("session_id", sessionId);
  if (runId) query.set("run_id", runId);
  const url = `${base}/integrations${query.size ? "?" + query : ""}`;
  const load = useCallback(async () => {
    setError(false);
    try { setItems((await jsonCall<{ integrations: Integration[] }>(url, {})).integrations); }
    catch { setError(true); }
  }, [url]);
  useEffect(() => { void load(); }, [load]);
  if (compact && (!items || !items.length)) return null;
  if (error) return <p className="error" role="alert">Integrations unavailable. <button onClick={() => void load()}>Retry</button></p>;
  if (!items) return <p className="muted" role="status">Loading integrations…</p>;
  return <section aria-label="Integrations">
    {!compact && <h3>Integrations</h3>}
    {items.length ? <ul className="int-list">{items.map(i => <li key={i.id}>
      <div className="int-bar">
        <span className="badge badge-neutral">{i.kind}</span> into <code>{i.target}</code> · <code>{short(i.merge_commit)}</code>
        <span className={integrationBadge(i)} role="status" aria-label={`Integration ${i.id} status`}>{integrationStatus(i)}</span>
        {i.revert_commit && <small>reverted as <code>{short(i.revert_commit)}</code></small>}
        <button className="ghost" aria-expanded={open === i.id} onClick={() => setOpen(open === i.id ? "" : i.id)}>
          {open === i.id ? "Hide" : "View"} {i.id}</button>
      </div>
      {open === i.id && <IntegrationDetail base={base} id={i.id}
        onUpdate={entry => setItems(current => current?.map(item => item.id === entry.id ? entry : item) ?? null)} />}
    </li>)}</ul> : <p className="empty">No integrations yet.</p>}
  </section>;
}
