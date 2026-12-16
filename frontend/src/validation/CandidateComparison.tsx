import { useState } from "react";
import { useMutation } from "@tanstack/react-query";
import type { Execution } from "../Execution";
import { jsonCall } from "../integrations/http";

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

export function CandidateComparison({ projectId, execution, executions }: {
  projectId: string; execution: Execution; executions: Execution[];
}) {
  const [other, setOther] = useState("");
  const choices = executions.filter(e => e.id !== execution.id && e.task_key === execution.task_key
    && e.base_revision === execution.base_revision && e.provider !== execution.provider);
  const preview = useMutation({
    mutationFn: (id: string) => jsonCall<{ candidates: [Candidate, Candidate] }>(
      `/api/projects/${encodeURIComponent(projectId)}/tasks/${encodeURIComponent(execution.id)}/candidate-comparison?`
      + new URLSearchParams({ other_execution_id: id }), {}),
  });
  if (!choices.length) return null;
  const candidates = preview.variables === other ? preview.data?.candidates : undefined;
  const changedFiles = (candidate: Candidate) => {
    const patch = executions.find(e => e.id === candidate.execution_id)?.patch;
    return patch?.sha256 === candidate.patch_sha256 ? patch.files : "Unavailable";
  };
  return <section aria-label="Candidate comparison">
    <h4>Candidate comparison</h4>
    <label>Other attempt <select value={other} onChange={e => {
      setOther(e.target.value);
      preview.reset();
    }}>
      <option value="">Select an attempt</option>
      {choices.map(e => <option key={e.id} value={e.id}>{e.provider} · attempt {e.attempt} · {e.state}</option>)}
    </select></label>{" "}
    <button type="button" disabled={!choices.some(e => e.id === other) || preview.isPending}
      onClick={() => preview.mutate(other)}>Compare candidates</button>
    {preview.isPending && <p role="status">Loading candidate comparison…</p>}
    {preview.error && <p role="alert">{preview.error.message}</p>}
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
      </tbody>
    </table>}
  </section>;
}
