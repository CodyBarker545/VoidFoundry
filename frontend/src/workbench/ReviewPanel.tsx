import { useEffect, useState } from "react";
import { ApprovalError, approvalCall, type ReviewFinding } from "./approval";

export type ReviewRequest = { nonce: number; provider?: "claude" | "codex" };
type Phase = "queued" | "running" | "passed" | "failed" | "error";
type State = {
  phase: Phase; provider: string | null; sameProvider: boolean | null; revision: string | null;
  reason: string | null; findings: ReviewFinding[];
};
type Started = { review_id: string; revision: string };
type Polled = { state: string; reason: string | null; findings: ReviewFinding[]; provider: string | null; revision: string };
type Listing = {
  approval: { revision: string } | null;
  reviews: { review_id?: string; same_provider: boolean; provider: string | null }[] | null;
};
export const NO_DIFF = "No committed diff yet. Keep the branch first, then run /review.";
const POLL_MS = 1000;

/** The backend's own 409/422 message, verbatim; anything unexpected keeps the generic text. */
function refusal(e: unknown): string {
  if (e instanceof ApprovalError) {
    const body = e.body as { detail?: unknown } | null;
    const inner = body?.detail as { detail?: unknown } | unknown[] | string | undefined;
    if (typeof inner === "string") return inner;
    if (inner && !Array.isArray(inner) && typeof inner.detail === "string") return inner.detail;
    if (Array.isArray(inner) && inner.length && typeof (inner[0] as { msg?: unknown }).msg === "string")
      return (inner[0] as { msg: string }).msg;
  }
  return (e as Error).message;
}

export function ReviewPanel({ url, request, openApproval }: { url: string; request: ReviewRequest; openApproval: () => void }) {
  const [state, setState] = useState<State>();
  const [error, setError] = useState("");

  useEffect(() => {
    let live = true;
    let timer: ReturnType<typeof setTimeout> | undefined;
    setState(undefined);
    setError("");
    async function run() {
      try {
        const before = await approvalCall<Listing>(url + "/review");
        if (!live) return;
        const revision = before.approval?.revision;
        if (!revision) { setError(NO_DIFF); return; }
        const started = await approvalCall<Started>(url + "/review", { revision, ...(request.provider ? { provider: request.provider } : {}) });
        if (!live) return;
        setState({ phase: "queued", provider: request.provider ?? null, sameProvider: null, revision: started.revision, reason: null, findings: [] });
        const listing = await approvalCall<Listing>(url + "/review").catch(() => null);
        const mine = listing?.reviews?.find(r => r.review_id === started.review_id);
        if (live && mine) setState(old => old && { ...old, provider: mine.provider ?? old.provider, sameProvider: mine.same_provider });
        const endpoint = url + "/reviews/" + encodeURIComponent(started.review_id);
        const poll = async () => {
          try {
            const review = await approvalCall<Polled>(endpoint);
            if (!live) return;
            const terminal = review.state !== "running";
            setState(old => ({
              phase: review.state === "running" ? "running" : review.state === "passed" ? "passed"
                : review.state === "findings" ? "failed" : "error",
              provider: review.provider ?? old?.provider ?? null, sameProvider: old?.sameProvider ?? null,
              revision: review.revision, reason: review.reason, findings: review.findings,
            }));
            if (!terminal) timer = setTimeout(poll, POLL_MS);
          } catch (e) {
            if (live) setError(refusal(e));  // a failed poll ends polling; /review again to retry
          }
        };
        timer = setTimeout(poll, POLL_MS);  // queued until the first poll
      } catch (e) {
        if (live) setError(refusal(e));
      }
    }
    void run();
    return () => { live = false; clearTimeout(timer); };
  }, [url, request.nonce, request.provider]);

  return <section className="wb-card" aria-label="Session review">
    <h4>Review</h4>
    {error && <p role="alert">{error}</p>}
    {state && <>
      <p role="status">State: {state.phase}{state.provider && <> · reviewer {state.provider}</>}
        {state.sameProvider !== null && <> · same provider: {state.sameProvider ? "yes" : "no"}</>}</p>
      {state.revision && <p>Revision <code>{state.revision.slice(0, 12)}</code></p>}
      {state.reason && <p>{state.reason}</p>}
      {state.provider === "mock" && (state.phase === "failed" || state.phase === "error") &&
        <p role="note">The mock reviewer only returns scripted replies; use Claude or Codex for a real review.</p>}
      {state.findings.length > 0 && <ul aria-label="Review findings">{state.findings.map((f, i) => <li key={i}>
        {f.severity} · {f.path}{f.line != null && `:${f.line}`} · {f.rule} · {f.evidence}
      </li>)}</ul>}
      {state.phase === "passed" && <button type="button" onClick={openApproval}>Open change approval</button>}
    </>}
  </section>;
}
