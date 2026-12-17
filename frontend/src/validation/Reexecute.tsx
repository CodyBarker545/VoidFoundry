import { useMutation } from "@tanstack/react-query";
import { useState } from "react";
import type { Run, RunDetail } from "../Execution";
import { HttpError, jsonCall } from "../integrations/http";

type Preview = {
  run_id: string; plan_version: number; base_revision: string; selection_hash: string;
  tasks: { key: string; reason: "failed" | "path_overlap" | "dependent"; because: string[] }[];
  retained: string[];
};
const reasons: Record<Preview["tasks"][number]["reason"], string> = {
  failed: "Failed, cancelled or held",
  path_overlap: "Path overlap",
  dependent: "Dependent",
};

export function Reexecute({ base, run, onQueued, onOpen }: {
  base: string; run: RunDetail; onQueued: () => void; onOpen: (id: string) => void;
}) {
  const url = `${base}/runs/${encodeURIComponent(run.id)}`;
  const [selectionChanged, setSelectionChanged] = useState(false);
  const preview = useMutation({
    mutationFn: () => jsonCall<Preview>(`${url}/reexecute-preview`, {}),
  });
  const retry = useMutation({
    mutationFn: (selection_hash: string) => jsonCall<Run>(`${url}/reexecute`, {}, "POST", { selection_hash }),
    onSuccess: () => { setSelectionChanged(false); onQueued(); },
    onError: error => {
      if (error instanceof HttpError && error.status === 409 && error.code === "selection_stale") {
        setSelectionChanged(true);
        preview.mutate();
      }
    },
  });
  if (!["failed", "completed", "cancelled"].includes(run.state) || run.source_run_id === undefined) return null;
  const failed = run.entries.filter(({ execution }) => execution &&
    (["failed", "cancelled", "blocked"].includes(execution.state) || execution.output?.status === "blocked"));
  if (!failed.length && !preview.data && !preview.isPending && !retry.data) return null;
  const stale = retry.error instanceof HttpError && retry.error.status === 409 && retry.error.code === "selection_stale";
  const selection = preview.data;
  return <div>
    {failed.length > 0 && <p>Failed, cancelled or held tasks: {failed.map(e => e.task_key).join(", ")}.</p>}
    {!selection && !retry.isSuccess && <button type="button" disabled={preview.isPending || retry.isPending}
      onClick={() => { retry.reset(); preview.mutate(); }}>Re-run failed/affected tasks</button>}
    {preview.isPending && <p role="status">Loading re-run preview…</p>}
    {preview.error && <p role="alert">{preview.error.message}</p>}
    {selectionChanged && <p role="status">The re-run selection changed. Review the updated preview before confirming.</p>}
    {selection && !retry.isSuccess && <section aria-label="Re-run preview">
      <h5>Re-run preview</h5>
      <ul>{selection.tasks.map(task => <li key={task.key}>
        <code>{task.key}</code> · {reasons[task.reason]}
        {task.because.length > 0 && <> · Because {task.because.join(", ")}</>}
      </li>)}</ul>
      <p>Retained tasks: {selection.retained.join(", ") || "None"}.</p>
      <button type="button" disabled={retry.isPending || preview.isPending}
        onClick={() => retry.mutate(selection.selection_hash)}>Confirm re-run</button>
    </section>}
    {retry.error && !stale && <p role="alert">{retry.error.message}</p>}
    {retry.isPending && <p role="status">Queuing re-run…</p>}
    {retry.data && <>
      <p role="status">Queued tasks: {retry.data.tasks.join(", ")}.</p>
      <button type="button" onClick={() => onOpen(retry.data.id)}>View new attempts in run {retry.data.id}</button>
    </>}
  </div>;
}
