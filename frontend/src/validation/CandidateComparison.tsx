import { useState } from "react";
import { useMutation } from "@tanstack/react-query";
import type { Execution } from "../Execution";
import { ApprovalError, approvalCall } from "../workbench/approval";
import { badge } from "./badge";
import "../validation.css";

type Candidate = {
  execution_id: string;
  session_id: string;
  provider: string;
  branch: string;
  revision: string;
  patch_sha256: string;
  validation: "passed" | "failed" | "missing";
  review: "passed" | "findings" | "failed" | "missing";
};
type Decision = { winner_execution_id: string; decided_at: string };
type DecisionResult = {
  winner: Candidate;
  loser: Pick<Candidate, "execution_id" | "session_id" | "branch" | "revision"> & { outcome: "discarded" };
  decided_by: "local-operator";
  decided_at: string;
};
type Comparison = { candidates: [Candidate, Candidate]; decision: Decision | null };
type ChangedSides = { changed?: ("winner" | "loser")[] };
type PendingDecision = {
  winner_execution_id: string;
  loser_execution_id: string;
  expected_winner_revision: string;
  expected_loser_revision: string;
};
type PendingDetails = { pending?: PendingDecision };
type DecisionRequest = Omit<PendingDecision, "loser_execution_id"> & { other_execution_id: string };
type DecisionSubmission = { request: DecisionRequest; branches?: Record<"winner" | "loser", string> };

export function CandidateComparison({ projectId, execution, executions }: {
  projectId: string; execution: Execution; executions: Execution[];
}) {
  const [other, setOther] = useState("");
  const [changedNotice, setChangedNotice] = useState("");
  const url = `/api/projects/${encodeURIComponent(projectId)}/tasks/${encodeURIComponent(execution.id)}`;
  const choices = executions.filter(e => e.id !== execution.id && e.task_key === execution.task_key
    && e.base_revision === execution.base_revision && e.provider !== execution.provider);
  const preview = useMutation({
    mutationFn: (id: string) => approvalCall<Comparison>(
      `${url}/candidate-comparison?` + new URLSearchParams({ other_execution_id: id })),
  });
  const pick = useMutation({
    mutationFn: ({ request }: DecisionSubmission) => approvalCall<DecisionResult>(`${url}/candidate-decision`, request),
    retry: false,
    onSuccess: (_, { request, branches }) => {
      if (!branches) {
        setOther(request.other_execution_id);
        preview.mutate(request.other_execution_id);
      }
    },
    onError: (error, { request, branches }) => {
      if (branches && error instanceof ApprovalError && error.status === 409 && error.code === "stale_revision") {
        const body = error.body as ChangedSides & { detail?: ChangedSides };
        const changed = body.changed ?? body.detail?.changed ?? [];
        const changedBranches = changed.map(side => `${side} (${branches[side]})`);
        const notice = changedBranches.length
          ? `Changed revisions: ${changedBranches.join(", ")}. Review the updated comparison before confirming.`
          : "A candidate revision changed. Review the updated comparison before confirming.";
        setChangedNotice(`${error.message} ${notice}`);
        preview.mutate(request.other_execution_id);
      }
    },
  });
  if (!choices.length) return null;
  const comparison = preview.variables === other ? preview.data : undefined;
  const candidates = comparison?.candidates;
  const previewError = preview.error;
  const incomplete = previewError instanceof ApprovalError && previewError.status === 409
    && previewError.code === "decision_incomplete";
  const pending = incomplete ? (previewError.body as { detail?: PendingDetails }).detail?.pending : undefined;
  const picked = pick.variables?.branches ? pick.data : undefined;
  const decision = picked ? {
    winner_execution_id: picked.winner.execution_id, decided_at: picked.decided_at,
  } : comparison?.decision;
  const winnerBranch = picked?.winner.branch ?? candidates?.find(c => c.execution_id === decision?.winner_execution_id)?.branch;
  const loserBranch = picked?.loser.branch ?? candidates?.find(c => c.execution_id !== decision?.winner_execution_id)?.branch;
  const stale = pick.variables?.branches && pick.error instanceof ApprovalError
    && pick.error.status === 409 && pick.error.code === "stale_revision";
  const changedFiles = (candidate: Candidate) => {
    const patch = executions.find(e => e.id === candidate.execution_id)?.patch;
    return patch?.sha256 === candidate.patch_sha256 ? patch.files : "Unavailable";
  };
  return <section className="val-compare" aria-label="Candidate comparison">
    <h4>Candidate comparison</h4>
    <div className="toolbar"><label>Other attempt <select value={other} disabled={pick.isPending} onChange={e => {
      setOther(e.target.value);
      preview.reset();
      pick.reset();
      setChangedNotice("");
    }}>
      <option value="">Select an attempt</option>
      {choices.map(e => <option key={e.id} value={e.id}>{e.provider} · attempt {e.attempt} · {e.state}</option>)}
    </select></label>
    <button type="button" disabled={!choices.some(e => e.id === other) || preview.isPending || pick.isPending || !!decision}
      onClick={() => { pick.reset(); preview.mutate(other); }}>Compare candidates</button></div>
    {preview.isPending && <p className="muted" role="status">Loading candidate comparison…</p>}
    {previewError && <p className="error" role={pending && pick.error ? undefined : "alert"}>{previewError.message}
      {incomplete && !pending && " The decision can be finished from the comparison page once the server reports which branch was kept."}
    </p>}
    {pending && <button type="button" disabled={pick.isPending} onClick={() => {
      setChangedNotice("");
      pick.mutate({ request: {
        other_execution_id: pending.winner_execution_id === execution.id ? pending.loser_execution_id : pending.winner_execution_id,
        winner_execution_id: pending.winner_execution_id,
        expected_winner_revision: pending.expected_winner_revision,
        expected_loser_revision: pending.expected_loser_revision,
      } });
    }}>Finish the decision (keep {pending.winner_execution_id} at {pending.expected_winner_revision.slice(0, 10)})</button>}
    {pick.error && !stale && <p className="error" role="alert">{pick.error.message}</p>}
    {changedNotice && <p className="warn" role="status">{changedNotice}</p>}
    {pick.isPending && <p className="muted" role="status">Recording candidate decision…</p>}
    {decision && <div className="notice" role="status">
      <p>Winner: <code>{winnerBranch ?? decision.winner_execution_id}</code> · Decided at{" "}
        <time dateTime={decision.decided_at}>{decision.decided_at}</time></p>
      {loserBranch && <p>Discarded: <code>{loserBranch}</code></p>}
    </div>}
    {candidates && <div className="table-wrap"><table className="val-table" aria-label="Compared candidates">
      <thead><tr><th scope="col">Candidate evidence</th>{candidates.map(c =>
        <th scope="col" key={c.execution_id}>{c.provider}</th>)}</tr></thead>
      <tbody>
        <tr><th scope="row">Branch</th>{candidates.map(c => <td key={c.execution_id}><code>{c.branch}</code></td>)}</tr>
        <tr><th scope="row">Revision</th>{candidates.map(c => <td key={c.execution_id}><code>{c.revision}</code></td>)}</tr>
        <tr><th scope="row">Patch SHA-256</th>{candidates.map(c => <td key={c.execution_id}><code>{c.patch_sha256}</code></td>)}</tr>
        <tr><th scope="row">Changed files</th>{candidates.map(c => <td key={c.execution_id}>{changedFiles(c)}</td>)}</tr>
        <tr><th scope="row">Validation</th>{candidates.map(c => <td key={c.execution_id}><span className={badge(c.validation === "missing" ? "" : c.validation)}>{c.validation}</span></td>)}</tr>
        <tr><th scope="row">Review</th>{candidates.map(c => <td key={c.execution_id}><span className={badge(c.review === "findings" ? "stale" : c.review === "missing" ? "" : c.review)}>{c.review}</span></td>)}</tr>
        {!decision && <tr><th scope="row">Decision</th>{candidates.map((winner, index) => {
          const loser = candidates[index === 0 ? 1 : 0];
          return <td key={winner.execution_id}>
            <button type="button" disabled={pick.isPending} aria-label={`Keep this one (${winner.branch})`}
              onClick={() => {
                if (window.confirm(`Keep ${winner.branch}? This will delete branch ${loser.branch}.`)) {
                  setChangedNotice("");
                  pick.mutate({
                    request: {
                      other_execution_id: other, winner_execution_id: winner.execution_id,
                      expected_winner_revision: winner.revision, expected_loser_revision: loser.revision,
                    },
                    branches: { winner: winner.branch, loser: loser.branch },
                  });
                }
              }}>Keep this one</button>
          </td>;
        })}</tr>}
      </tbody>
    </table></div>}
  </section>;
}
