import { useState } from "react";
import { useMutation } from "@tanstack/react-query";
import type { Execution } from "../Execution";
import { jsonCall } from "../integrations/http";
import { ApprovalError, approvalCall } from "../workbench/approval";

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

export function CandidateComparison({ projectId, execution, executions }: {
  projectId: string; execution: Execution; executions: Execution[];
}) {
  const [other, setOther] = useState("");
  const [changedNotice, setChangedNotice] = useState("");
  const url = `/api/projects/${encodeURIComponent(projectId)}/tasks/${encodeURIComponent(execution.id)}`;
  const choices = executions.filter(e => e.id !== execution.id && e.task_key === execution.task_key
    && e.base_revision === execution.base_revision && e.provider !== execution.provider);
  const preview = useMutation({
    mutationFn: (id: string) => jsonCall<Comparison>(
      `${url}/candidate-comparison?` + new URLSearchParams({ other_execution_id: id }), {}),
  });
  const pick = useMutation({
    mutationFn: ({ otherId, winner, loser }: { otherId: string; winner: Candidate; loser: Candidate }) =>
      approvalCall<DecisionResult>(`${url}/candidate-decision`, {
        other_execution_id: otherId,
        winner_execution_id: winner.execution_id,
        expected_winner_revision: winner.revision,
        expected_loser_revision: loser.revision,
      }),
    onError: (error, { otherId, winner, loser }) => {
      if (error instanceof ApprovalError && error.status === 409 && error.code === "stale_revision") {
        const body = error.body as ChangedSides & { detail?: ChangedSides };
        const changed = body.changed ?? body.detail?.changed ?? [];
        const branches = changed.map(side => `${side} (${side === "winner" ? winner.branch : loser.branch})`);
        const notice = branches.length
          ? `Changed revisions: ${branches.join(", ")}. Review the updated comparison before confirming.`
          : "A candidate revision changed. Review the updated comparison before confirming.";
        setChangedNotice(`${error.message} ${notice}`);
        preview.mutate(otherId);
      }
    },
  });
  if (!choices.length) return null;
  const comparison = preview.variables === other ? preview.data : undefined;
  const candidates = comparison?.candidates;
  const decision = pick.data ? {
    winner_execution_id: pick.data.winner.execution_id, decided_at: pick.data.decided_at,
  } : comparison?.decision;
  const winnerBranch = pick.data?.winner.branch ?? candidates?.find(c => c.execution_id === decision?.winner_execution_id)?.branch;
  const loserBranch = pick.data?.loser.branch ?? candidates?.find(c => c.execution_id !== decision?.winner_execution_id)?.branch;
  const stale = pick.error instanceof ApprovalError && pick.error.status === 409 && pick.error.code === "stale_revision";
  const changedFiles = (candidate: Candidate) => {
    const patch = executions.find(e => e.id === candidate.execution_id)?.patch;
    return patch?.sha256 === candidate.patch_sha256 ? patch.files : "Unavailable";
  };
  return <section aria-label="Candidate comparison">
    <h4>Candidate comparison</h4>
    <label>Other attempt <select value={other} disabled={pick.isPending} onChange={e => {
      setOther(e.target.value);
      preview.reset();
      pick.reset();
      setChangedNotice("");
    }}>
      <option value="">Select an attempt</option>
      {choices.map(e => <option key={e.id} value={e.id}>{e.provider} · attempt {e.attempt} · {e.state}</option>)}
    </select></label>{" "}
    <button type="button" disabled={!choices.some(e => e.id === other) || preview.isPending || pick.isPending || !!decision}
      onClick={() => { pick.reset(); preview.mutate(other); }}>Compare candidates</button>
    {preview.isPending && <p role="status">Loading candidate comparison…</p>}
    {preview.error && <p role="alert">{preview.error.message}</p>}
    {pick.error && !stale && <p role="alert">{pick.error.message}</p>}
    {changedNotice && <p role="status">{changedNotice}</p>}
    {pick.isPending && <p role="status">Recording candidate decision…</p>}
    {decision && <div role="status">
      <p>Winner: <code>{winnerBranch ?? decision.winner_execution_id}</code> · Decided at{" "}
        <time dateTime={decision.decided_at}>{decision.decided_at}</time></p>
      {loserBranch && <p>Discarded: <code>{loserBranch}</code></p>}
    </div>}
    {candidates && <table className="exec-table" aria-label="Compared candidates">
      <thead><tr><th scope="col">Candidate evidence</th>{candidates.map(c =>
        <th scope="col" key={c.execution_id}>{c.provider}</th>)}</tr></thead>
      <tbody>
        <tr><th scope="row">Branch</th>{candidates.map(c => <td key={c.execution_id}><code>{c.branch}</code></td>)}</tr>
        <tr><th scope="row">Revision</th>{candidates.map(c => <td key={c.execution_id}><code>{c.revision}</code></td>)}</tr>
        <tr><th scope="row">Patch SHA-256</th>{candidates.map(c => <td key={c.execution_id}><code>{c.patch_sha256}</code></td>)}</tr>
        <tr><th scope="row">Changed files</th>{candidates.map(c => <td key={c.execution_id}>{changedFiles(c)}</td>)}</tr>
        <tr><th scope="row">Validation</th>{candidates.map(c => <td key={c.execution_id}>{c.validation}</td>)}</tr>
        <tr><th scope="row">Review</th>{candidates.map(c => <td key={c.execution_id}>{c.review}</td>)}</tr>
        {!decision && <tr><th scope="row">Decision</th>{candidates.map((winner, index) => {
          const loser = candidates[index === 0 ? 1 : 0];
          return <td key={winner.execution_id}>
            <button type="button" disabled={pick.isPending} aria-label={`Keep this one (${winner.branch})`}
              onClick={() => {
                if (window.confirm(`Keep ${winner.branch}? This will delete branch ${loser.branch}.`)) {
                  setChangedNotice("");
                  pick.mutate({ otherId: other, winner, loser });
                }
              }}>Keep this one</button>
          </td>;
        })}</tr>}
      </tbody>
    </table>}
  </section>;
}
