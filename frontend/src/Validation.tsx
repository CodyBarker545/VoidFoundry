import { useState } from "react";
import { type Run, useTasks } from "./Execution";
import { IntegrationsList } from "./integrations/Integrations";
import { RunValidation } from "./validation/RunValidation";
import { Requirements } from "./validation/Requirements";
import { Baselines } from "./validation/Baselines";

function RunRow({ projectId, run }: { projectId: string; run: Run }) {
  const [open, setOpen] = useState(false);
  return <li>
    <div className="exec-bar">
      <button className="ghost" aria-expanded={open} onClick={() => setOpen(!open)}>Run {run.id}</button>
      <span className={"state " + run.state}>{run.state}</span>
      <small>Plan v{run.plan_version} · <time dateTime={run.created_at}>{run.created_at}</time></small>
    </div>
    {open && <RunValidation projectId={projectId} runId={run.id} />}
  </li>;
}

export function ValidationPage({ projectId }: { projectId: string }) {
  const [tab, setTab] = useState<"runs" | "integrations" | "requirements" | "baselines">("runs");
  return <div>
    <div className="exec-bar" role="group" aria-label="Validation views">
      <button className="ghost" aria-pressed={tab === "runs"} onClick={() => setTab("runs")}>Runs</button>
      <button className="ghost" aria-pressed={tab === "integrations"} onClick={() => setTab("integrations")}>Integrations</button>
      <button className="ghost" aria-pressed={tab === "requirements"} onClick={() => setTab("requirements")}>Requirements</button>
      <button className="ghost" aria-pressed={tab === "baselines"} onClick={() => setTab("baselines")}>Baselines</button>
    </div>
    {tab === "runs" ? <RunsView projectId={projectId} />
      : tab === "requirements" ? <Requirements key={projectId} projectId={projectId} />
      : tab === "baselines" ? <Baselines key={projectId} projectId={projectId} />
      : <section className="panel"><IntegrationsList base={`/api/projects/${projectId}`} /></section>}
  </div>;
}

function RunsView({ projectId }: { projectId: string }) {
  const tasks = useTasks(projectId);
  if (!tasks.data) {
    if (tasks.isError) return <p role="alert">Validation runs unavailable. <button onClick={() => void tasks.refetch()}>Retry</button></p>;
    return <p role="status">Loading validation runs…</p>;
  }
  const runs = [...tasks.data.runs].sort((a, b) => b.created_at.localeCompare(a.created_at));
  return <section className="panel">
    <h3>Runs</h3>
    {runs.length ? <ul className="exec-list">{runs.map(run =>
      <RunRow key={run.id} projectId={projectId} run={run} />)}</ul> : <p>No runs yet.</p>}
  </section>;
}
