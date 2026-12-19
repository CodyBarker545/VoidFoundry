import { useRef, useState } from "react";
import { HttpError, jsonCall } from "../integrations/http";
import "../escalation.css";

export type Escalation = {
  id?: string; execution_id?: string; session_id?: string; trigger: string; reason: string; options: string[];
  resolution: string | null; note?: string | null; resolved_by?: string | null; resolved_at?: string | null;
  branch?: "held" | "resume_pending" | "discarded" | "merged" | "none";
};
export type Decision = "accept_and_hold" | "discard" | "resume_with_note";

export const escalationMessages: Record<string, string> = {
  resolved: "This escalation was already resolved. Refresh to see the decision.",
  note: "Resume with note needs a note.",
  secret: "The note looks like it contains a credential; remove it.",
};
const BRANCH: Record<string, string> = {
  held: "branch held for your merge decision", resume_pending: "branch kept, waiting for more work",
  discarded: "branch discarded", merged: "branch merged", none: "no branch",
};

/** The operator's explicit decision on one escalation. `base` is /api/projects/{pid}. */
export function EscalationPanel({ base, escalation: e, onResolved }: {
  base: string; escalation: Escalation; onResolved?: () => void | Promise<unknown> }) {
  const [note, setNote] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const inFlight = useRef(false);
  async function resolve(decision: Decision) {
    if (!e.id || inFlight.current) return;
    if (decision === "resume_with_note" && !note.trim()) { setError(escalationMessages.note); return; }
    if (decision === "discard" && !window.confirm("Discard this branch and its worktree? This cannot be undone.")) return;
    inFlight.current = true; setBusy(true); setError("");
    try {
      await jsonCall(`${base}/escalations/${encodeURIComponent(e.id)}/resolve`, escalationMessages, "POST",
        { decision, ...(note.trim() ? { note: note.trim() } : {}) });
      setNote("");
      await onResolved?.();
    } catch (err) {
      setError(err instanceof HttpError ? err.message : "Could not resolve the escalation.");
    } finally { inFlight.current = false; setBusy(false); }
  }
  const open = e.resolution === null;
  return <section className="escalation esc-panel" aria-label="Escalation">
    <p role="alert"><b>Escalated</b> ({e.trigger.replaceAll("_", " ")}): {e.reason}</p>
    <small> Options: {e.options.join(" · ")}</small>
    <p role="status" aria-label="Escalation status" className={open ? "badge badge-warning" : "badge badge-success"}>{open ? "Awaiting resolution" : `Resolution: ${e.resolution}`}</p>
    {!open && e.note && <p>Note: {e.note}</p>}
    {!open && (e.resolved_by || e.resolved_at) && <small>Resolved{e.resolved_by ? ` by ${e.resolved_by}` : ""}
      {e.resolved_at ? <> at <time dateTime={e.resolved_at}>{e.resolved_at}</time></> : null}. </small>}
    {e.branch && <small>Branch state: {BRANCH[e.branch] ?? e.branch}.</small>}
    {open && e.id && <div className="esc-note">
      <label>Note <textarea value={note} maxLength={2000} onChange={ev => setNote(ev.target.value)}
        aria-label="Resolution note" /></label>
      <div className="esc-actions">
        <button className="primary" disabled={busy} onClick={() => void resolve("accept_and_hold")}>Accept and hold</button>
        <button className="danger" disabled={busy} onClick={() => void resolve("discard")}>Discard branch</button>
        <button disabled={busy} onClick={() => void resolve("resume_with_note")}>Resume with note</button>
      </div>
    </div>}
    {error && <p className="error" role="alert">{error}</p>}
  </section>;
}
