import { queryOptions, useQuery } from "@tanstack/react-query";
import type { Execution } from "../Execution";
import { jsonCall } from "../integrations/http";
import { validationStatus, type Validation } from "./ValidationPanel";
import { badge } from "./badge";
import "../validation.css";

export type ReviewVerdict = { status: "passed" | "failed" | "findings"; blocking: number; findings: number };

const FINISHED = new Set(["completed", "failed", "cancelled", "escalated", "blocked"]);
const COMPLETED_OUTPUT = new Set(["implemented", "proposed", "no_change_needed"]);

export function isFinishedExecution(execution: Execution): boolean {
  return FINISHED.has(execution.state);
}

export function taskDetailQuery(base: string, id: string) {
  const url = `${base}/tasks/${encodeURIComponent(id)}`;
  return queryOptions({ queryKey: [url], retry: false,
    queryFn: ({ signal }) => jsonCall<Execution>(url, {}, "GET", undefined, signal) });
}

export function ResultCard({ base, execution, taskKey, validation, validationId, reviewId, gateFindings,
  onOpenDiff, diffOpen, diffId }: {
  base: string;
  execution: Execution;
  taskKey: string;
  validation?: (Validation & { review?: ReviewVerdict | null }) | null;
  validationId?: string;
  reviewId?: string;
  gateFindings: number;
  onOpenDiff: (patchId: string) => void;
  diffOpen: boolean;
  diffId: string;
}) {
  // The run response can omit events. The task detail response includes them.
  const detail = useQuery({ ...taskDetailQuery(base, execution.id), enabled: !execution.events });
  const assignment = (execution.events ?? detail.data?.events)?.find(event => event.kind === "assignment")?.data;
  const provider = typeof assignment?.provider === "string" ? assignment.provider : execution.provider;
  const model = typeof assignment?.model === "string" || assignment?.model === null ? assignment.model : execution.model;
  const source = typeof assignment?.source === "string" ? assignment.source
    : detail.isError ? "source unavailable"
    : !execution.events && detail.isPending ? "looking up source"
    : "source not recorded";
  const { output, patch } = execution;
  const status = output?.status ?? execution.state;
  const verdict = validationStatus(validation);
  const trigger = validation?.escalation?.trigger;
  const validationText = trigger ? `${verdict} (${trigger.replaceAll("_", " ")})` : verdict;
  const review = output?.validation?.review ?? output?.review ?? validation?.review;
  const reviewText = review ? `${review.status} (${review.blocking} blocking, ${review.findings - review.blocking} other)`
    : gateFindings ? `${gateFindings} blocking` : null;

  return <section className="val-result" aria-label={`Result for ${execution.title || taskKey}`}>
    <p><strong>Assigned to</strong> {provider} · {model ?? "default model"} · {source}</p>
    <p><strong>Changes</strong> {patch ? <>
      {patch.files} {patch.files === 1 ? "file" : "files"} · <code>{patch.sha256.slice(0, 12)}</code>
      <button type="button" className="ghost" aria-expanded={diffOpen} aria-controls={diffOpen ? diffId : undefined}
        onClick={() => onOpenDiff(patch.id)}>{diffOpen ? "Hide diff" : "Open diff"}</button>
    </> : "No changes"}</p>
    <p><strong>Validation</strong> <span className={badge(verdict)}>{validationId ? <a href={`#${validationId}`}>{validationText}</a> : validationText}</span></p>
    {reviewText && <p><strong>Review</strong> {reviewId ? <a href={`#${reviewId}`}>{reviewText}</a> : reviewText}</p>}
    <p><strong>Status</strong> {COMPLETED_OUTPUT.has(status) ? "completed" : status}</p>
    {execution.error_text && <p className="error">{execution.error_text}</p>}
  </section>;
}
