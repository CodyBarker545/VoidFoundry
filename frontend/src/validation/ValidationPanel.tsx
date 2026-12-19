import { EscalationPanel, type Escalation } from "../escalation/EscalationPanel";
import { Regressions, type Regression } from "./Regressions";
import { badge } from "./badge";
import "../validation.css";

/** Milestone D: platform validation, correction rounds and escalation for one task attempt. */
type ValidationFailure = { check: string; cls: string; detail: string; test: string | null; route: string };
type IntegrityFinding = { rule: string; path: string; detail: string; test?: string | null };
type ValidationAttempt = {
  id?: string; regression?: Regression | null;
  attempt: number; passed: boolean; revision: string; seconds: number; patch_lines: number; gate: number;
  checks: { name: string; kind: string; exit_code: number | null; total: number | null; timed_out: boolean;
            missing: boolean; evidence: string | null }[];
  failures: ValidationFailure[]; integrity: IntegrityFinding[] };
export type Validation = {
  attempts: ValidationAttempt[]; corrections: { round: number; reason: string; items: number }[];
  escalation: Escalation | null };

const ROUTE: Record<string, string> = { agent: "sent to the agent", operator: "needs you", none: "not blocking" };

export function validationStatus(v?: Validation | null) {
  if (v?.escalation) return "escalated";
  const latest = v?.attempts.at(-1);
  if (!latest) return "not validated";
  return latest.passed ? "passed" : "failed";
}

/** Validation attempts, failures routed to the agent, correction rounds and any escalation. */
export function ValidationPanel({ v, base, onResolved }: {
  v: Validation; base?: string; onResolved?: () => void | Promise<unknown> }) {
  const status = validationStatus(v);
  return <div className="val-panel" aria-label="Validation">
    <div className="val-bar">
      <b>Validation</b>
      <span role="status" aria-label="Validation status" className={badge(status)}>{status}</span>
      <small>{v.attempts.length} attempt(s) · {v.corrections.length} correction round(s)</small>
    </div>
    <ol className="val-attempts">{v.attempts.map(a => <li key={a.id ?? a.attempt}>
      Attempt {a.attempt} · <code>{a.revision}</code> · {a.passed ? "passed" : `failed · ${a.failures.length} failure(s)`}
      {a.integrity.length > 0 && <> · <span className="warn">{a.integrity.length} test-integrity finding(s)</span></>}
      {a.gate > 0 && <> · <span className="warn">{a.gate} gate violation(s)</span></>} · {a.seconds}s
      {a.regression && <Regressions regression={a.regression} onAccepted={onResolved}
        endpoint={base && a.id ? `${base}/validation-runs/${encodeURIComponent(a.id)}/accept-regressions` : undefined} />}
      {a.failures.length > 0 && <ul className="val-detail" aria-label={`Attempt ${a.attempt} failures`}>{a.failures.map((f, i) =>
        <li key={i}><span className={f.route === "none" ? "" : "warn"}>{f.cls}</span> · {f.detail.replaceAll("_", " ")}
          {f.test ? <> · <code>{f.test}</code></> : <> · check <code>{f.check}</code></>} · {ROUTE[f.route] ?? f.route}</li>)}</ul>}
      {a.integrity.length > 0 && <ul className="val-detail" aria-label={`Attempt ${a.attempt} integrity`}>{a.integrity.map((f, i) =>
        <li key={i}><span className="warn">{f.rule}</span> · <code>{f.path}</code>{f.test ? <> · <code>{f.test}</code></> : null} · {f.detail}</li>)}</ul>}
      {a.checks.length > 0 && <ul className="val-detail" aria-label={`Attempt ${a.attempt} checks`}>{a.checks.map(c => <li key={c.name}>
        <b>{c.name}</b> · {c.kind} · {c.missing ? "missing" : c.timed_out ? "timed out" : `exit ${c.exit_code ?? "unknown"}`}
        {c.total != null && <> · {c.total} tests</>}
        {c.evidence && <details><summary>Evidence from {c.name}</summary><pre>{c.evidence}</pre></details>}
      </li>)}</ul>}
    </li>)}</ol>
    {v.corrections.length > 0 && <ul className="val-corrections" aria-label="Correction rounds">{v.corrections.map(c =>
      <li key={c.round}>Round {c.round}: {c.items} item(s) sent back to the same session ({c.reason})</li>)}</ul>}
    {v.escalation && <EscalationPanel base={base ?? ""} escalation={base ? v.escalation : { ...v.escalation, id: undefined }}
      onResolved={onResolved} />}
  </div>;
}
