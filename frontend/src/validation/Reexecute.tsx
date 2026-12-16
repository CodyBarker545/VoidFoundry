import { useMutation } from "@tanstack/react-query";
import type { Run, RunDetail } from "../Execution";
import { jsonCall } from "../integrations/http";

export function Reexecute({ base, run, onQueued, onOpen }: {
  base: string; run: RunDetail; onQueued: () => void; onOpen: (id: string) => void;
}) {
  const retry = useMutation({
    mutationFn: () => jsonCall<Run>(`${base}/runs/${encodeURIComponent(run.id)}/reexecute`, {}, "POST"),
    onSuccess: onQueued,
  });
  if (!["failed", "completed", "cancelled"].includes(run.state) || run.source_run_id === undefined) return null;
  const failed = run.entries.filter(({ execution }) => execution &&
    (["failed", "cancelled", "blocked"].includes(execution.state) || execution.output?.status === "blocked"));
  if (!failed.length && !retry.data) return null;
  return <div>
    {failed.length > 0 && <p>Failed, cancelled or held tasks: {failed.map(e => e.task_key).join(", ")}.</p>}
    <button type="button" disabled={retry.isPending || retry.isSuccess} onClick={() => {
      const seeds = failed.map(e => e.task_key).join(", ");
      if (window.confirm(`Re-run failed or affected tasks from run ${run.id}? Failed, cancelled or held: ${seeds}. The server selects overlapping tasks and dependents from this run.`)) retry.mutate();
    }}>Re-run failed/affected tasks</button>
    {retry.error && <p role="alert">{retry.error.message}</p>}
    {retry.isPending && <p role="status">Queuing re-run…</p>}
    {retry.data && <>
      <p role="status">Queued tasks: {retry.data.tasks.join(", ")}.</p>
      <button type="button" onClick={() => onOpen(retry.data.id)}>View new attempts in run {retry.data.id}</button>
    </>}
  </div>;
}
