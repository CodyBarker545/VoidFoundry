import { useState } from "react";
import { useQuery } from "@tanstack/react-query";
import type { RunDetail } from "../Execution";
import { ValidationPanel, validationStatus } from "./ValidationPanel";
import { runDetailQuery } from "./runDetails";

function RunEntries({ run, projectId, onResolved }: { run: RunDetail; projectId: string; onResolved: () => void }) {
  if (!run.entries?.length) return <p>No task entries for this run.</p>;
  return <ul className="exec-list">{run.entries.map(entry => <li key={entry.task_key}>
    <strong>{entry.task_key}</strong>
    {entry.validation ? <ValidationPanel v={entry.validation} base={`/api/projects/${projectId}`} onResolved={onResolved} /> : <p>not validated</p>}
  </li>)}</ul>;
}

export function RunValidation({ projectId, runId }: { projectId: string; runId: string }) {
  const run = useQuery(runDetailQuery(projectId, runId));
  if (run.data) return <RunEntries run={run.data} projectId={projectId} onResolved={() => void run.refetch()} />;
  if (run.isError) return <p role="alert">Run validation unavailable. <button onClick={() => void run.refetch()}>Retry</button></p>;
  return <p role="status">Loading run validation…</p>;
}

export function ChangeValidation({ projectId, runId, executionId }: {
  projectId: string; runId: string; executionId: string;
}) {
  const [open, setOpen] = useState(false);
  const run = useQuery({ ...runDetailQuery(projectId, runId), enabled: !!runId });
  const entry = run.data?.entries?.find(item => item.execution?.id === executionId);
  return <div>
    <div className="exec-bar">
      <b>Validation</b>
      <span role="status" aria-label="Change validation status">{runId && run.isLoading ? "Loading validation…" : validationStatus(entry?.validation)}</span>
      {runId && <button className="ghost" aria-expanded={open} onClick={() => setOpen(!open)}>
        {open ? "Hide" : "View"} run {runId}
      </button>}
    </div>
    {open && <section aria-label={`Run ${runId}`}>
      <h3>Run {runId}</h3>
      {run.data ? <><p>Plan v{run.data.plan_version} · {run.data.state}</p><RunEntries run={run.data} projectId={projectId} onResolved={() => void run.refetch()} /></>
        : <p>{run.isLoading ? "Loading run validation…" : "not validated"}</p>}
    </section>}
  </div>;
}
