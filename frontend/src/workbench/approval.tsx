import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { HttpError, jsonCall } from "../integrations/http";
import { ValidationStatus, type WorkbenchValidation } from "./ValidationOverride";

export type ReviewFinding = { severity: string; path: string | null; line: number | null; rule: string | null; evidence: string | null };
type ReviewIdentity = {
  review_id: string; session_id: string; revision: string;
  validation_attempt: number | null; trigger: "manual" | "automatic";
};
type QueuedReview = ReviewIdentity & { trigger: "manual"; state: "running" };
type ReviewResult = ReviewIdentity & {
  state: "running" | "passed" | "findings" | "failed";
  reason: string | null; findings: ReviewFinding[]; provider: string | null;
  started_at: string; finished_at: string | null;
};
type ReviewAttempt = {
  attempt?: number; review_id?: string; trigger?: ReviewIdentity["trigger"]; validation_attempt?: number | null;
  status: string; reason: string | null; provider: string | null; model: string | null;
  same_provider: boolean; revision: string | null; seconds: number | null; telemetry: unknown; findings: ReviewFinding[];
};
export type Review = {
  escalation?: import("../escalation/EscalationPanel").Escalation | null;
  outcome: string | null; findings?: ReviewFinding[]; reviews: ReviewAttempt[] | null;
  workbench_validation?: WorkbenchValidation | null;
  approval: { required: boolean; state: string; stale: boolean | string[]; patch_sha256: string;
    revision: string; target: string; approved: boolean } | null;
};
type ApprovalView = Review & { manualReview?: { url: string; refresh: () => Promise<void> }; validationActions?: { url: string; refresh: () => Promise<void> } };
export type Conflict = { code: string; detail: unknown };
const messages: Record<string, string> = { approval_missing: "Approval is required before merging.", approval_stale: "Approval is stale. Review the updated change and approve it again.", approval_revoked: "Approval was revoked. Approve the change again.", changed: "The change has changed. Refresh the review.", target: "The target branch is invalid or has changed.", state: "The session is not ready for this action.", findings: "Confirm the review findings first.", empty: "There are no changes to integrate.", dirty_target: "The target branch has uncommitted changes.", exists: "The integration branch already exists.", git: "Git refused the operation.", integration_record_failed: "Operator action needed. The change was written to the repository, but no integration record was saved, so post-merge validation and Revert are unavailable here. Inspect the target branch in the repository." };
export const OPERATOR_PREFIX = "Operator action needed.";
function parseConflict(body: unknown) {
  const obj = (body && typeof body === "object" ? body : {}) as Partial<Conflict>;
  const nested = obj.detail && typeof obj.detail === "object" ? obj.detail as Partial<Conflict> : {};
  const code = obj.code || nested.code || "";
  const detail = obj.code ? obj.detail : nested.detail;
  return { code, detail, fallback: typeof obj.detail === "string" ? obj.detail : "Request failed." };
}
export function conflictMessage(body: unknown): string {
  const { code, detail, fallback } = parseConflict(body);
  if (code === "cross_provider_review_required")
    return typeof detail === "string" && detail ? detail : "A passing cross-provider review of this commit is required.";
  const suffix = detail == null ? "" : typeof detail === "string" ? detail : JSON.stringify(detail);
  return (messages[code] || (typeof detail === "string" ? detail : fallback)) + ((code === "approval_stale" || code === "integration_record_failed") && suffix ? " " + suffix : "");
}
export class ApprovalError extends Error {
  constructor(readonly status: number, readonly code: string, readonly body: unknown) {
    super(conflictMessage(body));
  }
}
export type MergeResult = { integration_id?: string; merged: boolean; commit: string | null; conflicts: string[]; already?: boolean };
export async function approvalCall<T>(url: string, data?: unknown): Promise<T> {
  const response = await fetch(url, { method: data === undefined ? "GET" : "POST", cache: "no-store", headers: { "X-Void-Foundry": "local", "Content-Type": "application/json" }, body: data === undefined ? undefined : JSON.stringify(data) });
  const body = await response.json().catch(() => null);
  if (!response.ok) throw new ApprovalError(response.status, parseConflict(body).code, body);
  return body as T;
}
export function approvalReason(review: Review | null): string {
  if (!review) return "Review is loading or unavailable.";
  const state = approvalLabel(review.approval);
  if (state === "Stale") return "Approval is stale. Review and approve the updated change.";
  if (state === "Revoked") return "Approval was revoked.";
  if (state === "Required and missing") return "Approval is required before merging.";
  return "";
}

function approvalLabel(approval: Review["approval"]) {
  if (!approval?.required) return "Not required";
  if (approval.state === "revoked") return "Revoked";
  const stale = Array.isArray(approval.stale) ? approval.stale.length > 0 : approval.stale;
  if (stale || approval.state === "stale") return "Stale";
  return approval.approved || approval.state === "approved" ? "Approved" : "Required and missing";
}

function ReviewFindings({ findings }: { findings: ReviewFinding[] }) {
  return <ul>{findings.map((f, i) => <li key={i}>
    {f.severity} · {f.path}{f.line != null && `:${f.line}`} · {f.rule} · {f.evidence}
  </li>)}</ul>;
}

function ManualReview({ url, revision, busy, refresh }: {
  url: string; revision: string; busy: boolean; refresh: () => Promise<void>;
}) {
  const [submitting, setSubmitting] = useState(false);
  const [reviewId, setReviewId] = useState<string | null>(null);
  const [result, setResult] = useState<ReviewResult | null>(null);
  const [error, setError] = useState("");
  const lifetime = useRef<AbortController | null>(null);
  useEffect(() => {
    const controller = new AbortController();
    lifetime.current = controller;
    return () => controller.abort();
  }, []);

  useEffect(() => {
    if (!reviewId) return;
    const controller = new AbortController();
    let timer: ReturnType<typeof setTimeout>;
    const endpoint = `${url}/reviews/${encodeURIComponent(reviewId)}`;
    async function poll() {
      try {
        const review = await jsonCall<ReviewResult>(endpoint, {}, "GET", undefined, controller.signal);
        if (controller.signal.aborted) return;
        setError("");
        if (review.state === "running") timer = setTimeout(poll, 1000);
        else {
          setResult(review);
          setReviewId(null);
          void refresh();
        }
      } catch (e) {
        if (controller.signal.aborted) return;
        setError((e as Error).message);
        if (e instanceof HttpError && (e.status === 403 || e.status === 404)) setReviewId(null);
        else timer = setTimeout(poll, 1000);
      }
    }
    void poll();
    return () => { controller.abort(); clearTimeout(timer); };
  }, [url, reviewId, refresh]);

  async function requestReview() {
    const signal = lifetime.current?.signal;
    setSubmitting(true);
    setError("");
    try {
      const queued = await jsonCall<QueuedReview>(`${url}/review`, {}, "POST", { revision }, signal);
      if (!signal?.aborted) {
        setResult(null);
        setReviewId(queued.review_id);
      }
    } catch (e) {
      if (signal?.aborted) return;
      setError((e as Error).message);
      if (e instanceof HttpError && e.status === 409 && e.code === "branch_changed") await refresh();
    } finally {
      if (!signal?.aborted) setSubmitting(false);
    }
  }

  return <>
    <p>Branch tip: <code>{revision}</code></p>
    <button type="button" disabled={busy || submitting || reviewId !== null}
      onClick={() => void requestReview()}>Request review</button>
    {submitting && <p role="status">Requesting review…</p>}
    {reviewId && <p role="status">Manual review running…</p>}
    {error && <p role="alert">{error}</p>}
    {result && <div role="status">
      <p>Manual review {result.state} for <code>{result.revision}</code>{result.provider && <> · {result.provider}</>}.</p>
      {result.reason && <p>{result.reason}</p>}
      {result.findings.length > 0 && <ReviewFindings findings={result.findings} />}
    </div>}
  </>;
}

export function ChangeApproval({ review, onApprove, onRevoke, busy, detail }: {
  review: ApprovalView; onApprove: () => void; onRevoke: () => void; busy: boolean; detail?: string;
}) {
  const a = review.approval;
  return <section aria-label="Change approval">
    <h4>Reviews</h4>
    {(review.reviews ?? []).map((r, i) => <section key={r.review_id ?? i}>
      <p>{r.trigger === "manual" ? "Manual review" : `Attempt ${r.attempt}`}: {r.status}
        {r.provider && <> · {r.provider} · {r.model || "Default model"}</>} {r.same_provider && <strong>Same provider</strong>}</p>
      {r.reason && <p>{r.reason}</p>}
      <ReviewFindings findings={r.findings ?? []} />
    </section>)}
    {review.manualReview && a?.revision && <ManualReview key={review.manualReview.url}
      {...review.manualReview} revision={a.revision} busy={busy} />}
    {review.workbench_validation && review.validationActions && <ValidationStatus {...review.validationActions}
      validation={review.workbench_validation} busy={busy} />}
    <p>Approval: {approvalLabel(a)}</p>
    {Array.isArray(a?.stale) && a.stale.length > 0 && <p>Changed fields: {a.stale.join(", ")}</p>}
    {detail && <p role="alert">{detail}</p>}
    {a?.required && <>
      <p>Patch SHA-256: <code>{a.patch_sha256}</code> · Target: {a.target}</p>
      <button disabled={busy || !a.patch_sha256} onClick={() => onApprove()}>Approve change</button>
      <button disabled={busy} onClick={() => onRevoke()}>Revoke</button>
    </>}
  </section>;
}

export function useChangeApproval(url: string, refreshVersion?: number) {
  const [snapshot, setSnapshot] = useState<{ url: string; review: Review } | null>(null);
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);
  const generation = useRef(0);
  const latestRead = useRef(0);
  const review = snapshot?.url === url ? snapshot.review : null;

  const refresh = useCallback(async () => {
    const owner = generation.current;
    const read = ++latestRead.current;
    try {
      const next = await approvalCall<Review>(url + "/review");
      if (owner === generation.current && read === latestRead.current) setSnapshot({ url, review: next });
    } catch (e) {
      if (owner === generation.current && read === latestRead.current) {
        setSnapshot(null);
        setError((e as Error).message);
      }
    }
  }, [url]);
  useEffect(() => {
    setError("");
    setBusy(false);
    return () => { generation.current++; };
  }, [url]);
  const view = useMemo<ApprovalView | null>(() => {
    // Task branch actions use the unversioned call. Workbench diffs pass their refresh version.
    const keptTask = refreshVersion === undefined && (review?.outcome === "proposed" || review?.outcome === "blocked");
    if (refreshVersion !== undefined && review?.workbench_validation) return { ...review, validationActions: { url, refresh } };
    return keptTask && review ? { ...review, manualReview: { url, refresh } } : review;
  }, [refreshVersion, review, url, refresh]);
  useEffect(() => { void refresh(); }, [refresh, refreshVersion]);

  async function action<T>(path: string, data: unknown) {
    const owner = generation.current;
    setBusy(true);
    setError("");
    try {
      const result = await approvalCall<T>(url + path, data);
      if (owner === generation.current) return result;
    } catch (e) {
      if (owner === generation.current) setError((e as Error).message);
    } finally {
      if (owner === generation.current) await refresh();
      if (owner === generation.current) setBusy(false);
    }
  }
  function approve(target = review?.approval?.target) {
    if (review?.approval) return action<{ target: string; state: string; patch_sha256: string }>(
      "/approval", { patch_sha256: review.approval.patch_sha256, target });
  }
  return { review: view, error, busy, refresh, approve, revoke: () => action("/approval/revoke", {}) };
}
