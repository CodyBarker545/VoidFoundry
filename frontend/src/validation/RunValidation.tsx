import { useState } from "react";
import { useQuery } from "@tanstack/react-query";
import type { RunDetail } from "../Execution";
import { ValidationPanel, validationStatus } from "./ValidationPanel";
import { badge } from "./badge";
import { runDetailQuery } from "./runDetails";
import "../validation.css";

function RunEntries({ run, projectId, onResolved }: { run: RunDetail; projectId: string; onResolved: () => void }) {
  if (!run.entries?.length) return <p className="empty">No task entries for this run.</p>;
  return <ul className="val-list">{run.entries.map(entry => <li key={entry.task_key}>
    <strong className="val-task">{entry.task_key}</strong>
    {entry.validation ? <ValidationPanel v={entry.validation} base={`/api/projects/${projectId}`} onResolved={onResolved} /> : <p className="muted">not validated</p>}
  </li>)}</ul>;
}

export function RunValidation({ projectId, runId }: { projectId: string; runId: string }) {
  const run = useQuery(runDetailQuery(projectId, runId));
  if (run.data) return <RunEntries run={run.data} projectId={projectId} onResolved={() => void run.refetch()} />;
  if (run.isError) return <p className="error" role="alert">Run validation unavailable. <button onClick={() => void run.refetch()}>Retry</button></p>;
  return <p className="muted" role="status">Loading run validation…</p>;
}

export function ChangeValidation({ projectId, runId, executionId }: {
  projectId: string; runId: string; executionId: string;
}) {
  const [open, setOpen] = useState(false);
  const run = useQuery({ ...runDetailQuery(projectId, runId), enabled: !!runId });
  const entry = run.data?.entries?.find(item => item.execution?.id === executionId);
  return <div>
    <div className="val-bar">
      <b>Validation</b>
      <span role="status" aria-label="Change validation status" className={badge(validationStatus(entry?.validation))}>{runId && run.isLoading ? "Loading validation…" : validationStatus(entry?.validation)}</span>
      {runId && <button className="ghost" aria-expanded={open} onClick={() => setOpen(!open)}>
        {open ? "Hide" : "View"} run {runId}
      </button>}
    </div>
    {open && <section className="panel" aria-label={`Run ${runId}`}>
      <h3>Run {runId}</h3>
      {run.data ? <><p>Plan v{run.data.plan_version} · {run.data.state}</p><RunEntries run={run.data} projectId={projectId} onResolved={() => void run.refetch()} /></>
        : <p className="muted">{run.isLoading ? "Loading run validation…" : "not validated"}</p>}
    </section>}
  </div>;
}
