import { useMutation } from "@tanstack/react-query";
import { useState } from "react";
import type { Run, RunDetail } from "../Execution";
import { conflictCode, HttpError } from "../integrations/http";
import "../validation.css";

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
const PROBLEM_LIMIT = 20;

class ReexecuteError extends HttpError {
  constructor(status: number, code: string, message: string, readonly problems: string[]) {
    super(status, code, message);
  }
}

async function reexecuteCall<T>(url: string, method = "GET", data?: { selection_hash: string }): Promise<T> {
  const response = await fetch(url, { method, cache: "no-store",
    headers: { "X-Void-Foundry": "local", "Content-Type": "application/json" },
    body: data === undefined ? undefined : JSON.stringify(data) });
  const body: { detail?: unknown; problems?: unknown } | null = await response.json().catch(() => null);
  if (!response.ok) {
    const detail = body?.detail;
    const nested = detail && typeof detail === "object" ? detail as { detail?: unknown; problems?: unknown } : null;
    const message = nested ? nested.detail : detail;
    const plain = typeof message === "string" ? message.trim() : "";
    const reported = nested?.problems ?? body?.problems;
    const problems = response.status === 409 && Array.isArray(reported)
      ? reported.filter((item): item is string => typeof item === "string") : [];
    throw new ReexecuteError(response.status, conflictCode(body),
      response.status === 404 ? "Not found." : plain || `Request failed (${response.status}).`, problems);
  }
  return body as T;
}

function ReexecuteAlert({ error }: { error: Error }) {
  const problems = error instanceof ReexecuteError ? error.problems : [];
  if (!problems.length) return <p className="error" role="alert">{error.message}</p>;
  return <div className="error" role="alert">
    <p>{error.message}</p>
    <ul>{problems.slice(0, PROBLEM_LIMIT).map((problem, i) => <li key={i}>{problem}</li>)}</ul>
    {problems.length > PROBLEM_LIMIT && <p>and {problems.length - PROBLEM_LIMIT} more</p>}
  </div>;
}

export function Reexecute({ base, run, onQueued, onOpen }: {
  base: string; run: RunDetail; onQueued: () => void; onOpen: (id: string) => void;
}) {
  const url = `${base}/runs/${encodeURIComponent(run.id)}`;
  const [selectionChanged, setSelectionChanged] = useState(false);
  const preview = useMutation({
    mutationFn: () => reexecuteCall<Preview>(`${url}/reexecute-preview`),
  });
  const retry = useMutation({
    mutationFn: (selection_hash: string) => reexecuteCall<Run>(`${url}/reexecute`, "POST", { selection_hash }),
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
  const retryHasProblems = retry.error instanceof ReexecuteError && retry.error.problems.length > 0;
  const selection = preview.data;
  return <div className="val-reexecute">
    {failed.length > 0 && <p>Failed, cancelled or held tasks: {failed.map(e => e.task_key).join(", ")}.</p>}
    {!selection && !retry.isSuccess && <button type="button" className="primary" disabled={preview.isPending || retry.isPending}
      onClick={() => { retry.reset(); preview.mutate(); }}>Re-run failed/affected tasks</button>}
    {preview.isPending && <p className="muted" role="status">Loading re-run preview…</p>}
    {preview.error && <ReexecuteAlert error={preview.error} />}
    {selectionChanged && <p className="warn" role="status">The re-run selection changed. Review the updated preview before confirming.</p>}
    {selection && !retry.isSuccess && <section className="val-compare" aria-label="Re-run preview">
      <h5>Re-run preview</h5>
      <ul className="val-detail">{selection.tasks.map(task => <li key={task.key}>
        <code>{task.key}</code> · {reasons[task.reason]}
        {task.because.length > 0 && <> · Because {task.because.join(", ")}</>}
      </li>)}</ul>
      <p>Retained tasks: {selection.retained.join(", ") || "None"}.</p>
      <button type="button" className="primary" disabled={retry.isPending || preview.isPending}
        onClick={() => retry.mutate(selection.selection_hash)}>Confirm re-run</button>
    </section>}
    {retry.error && (!stale || retryHasProblems) && <ReexecuteAlert error={retry.error} />}
    {retry.isPending && <p className="muted" role="status">Queuing re-run…</p>}
    {retry.data && <>
      <p className="notice" role="status">Queued tasks: {retry.data.tasks.join(", ")}.</p>
      <button type="button" onClick={() => onOpen(retry.data.id)}>View new attempts in run {retry.data.id}</button>
    </>}
  </div>;
}
