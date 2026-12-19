import { useMutation } from "@tanstack/react-query";
import { useId, useState } from "react";
import { ApprovalError, approvalCall } from "../workbench/approval";
import "../validation.css";

export type Regression = {
  baseline_id: string;
  findings: { check: string; kind: "new_failure" | "lost_tests" | "slower"; baseline: number; actual: number; test?: string | null }[];
  accepted_by: "local-operator" | null;
  accepted_at: string | null;
  accepted_note: string | null;
};

const NOTE_LIMIT = 500;

function acceptanceError(error: Error) {
  if (error instanceof ApprovalError && error.status === 422) {
    const detail = (error.body as { detail?: unknown } | null)?.detail;
    if (typeof detail === "string") return detail;
    if (Array.isArray(detail)) {
      const messages = detail.flatMap(item => typeof item?.msg === "string" ? [item.msg] : []);
      if (messages.length) return messages.join(" · ");
    }
  }
  return error.message;
}

export function Regressions({ regression, endpoint, onAccepted }: {
  regression: Regression; endpoint?: string; onAccepted?: () => void | Promise<unknown>;
}) {
  const [note, setNote] = useState("");
  const counterId = useId();
  const trimmedNote = note.trim();
  const length = Array.from(trimmedNote).length;
  const valid = length > 0 && length <= NOTE_LIMIT;
  const accept = useMutation({
    mutationFn: ({ url, note }: { url: string; note: string }) => approvalCall<Regression>(url, { note }),
    onSuccess: () => onAccepted?.(),
  });
  const current = accept.data ?? regression;
  if (!current.findings.length) return null;
  return <section className="val-regress" aria-label="Regressions">
    <h5>Regressions</h5>
    <p>Baseline <code>{current.baseline_id}</code></p>
    <ul>{current.findings.map((f, i) => <li key={i}>
      {f.test ? `${f.check} › ${f.test} — ` : `${f.check}: `}{f.kind === "new_failure" ? (f.test ? "newly failing" : "new failure")
        : f.kind === "lost_tests" ? `test count ${f.baseline} → ${f.actual}`
        : `duration ${f.baseline}s → ${f.actual}s`}
    </li>)}</ul>
    {current.accepted_by ? <div className="notice" role="status">
      <p>Accepted by {current.accepted_by}
        {current.accepted_at && <> at <time dateTime={current.accepted_at}>{current.accepted_at}</time></>}.</p>
      {current.accepted_note && <p>{current.accepted_note}</p>}
    </div> : endpoint && <>
      <label>Acceptance note <textarea required value={note} onChange={e => setNote(e.target.value)}
        aria-describedby={counterId} aria-invalid={length > NOTE_LIMIT} disabled={accept.isPending} /></label>
      <p id={counterId} role="status">{length} / {NOTE_LIMIT} characters</p>
      <button type="button" disabled={!valid || accept.isPending} onClick={() => {
        if (window.confirm("Accept the measured regressions for this validation attempt? Ordinary validation checks still apply."))
          accept.mutate({ url: endpoint, note: trimmedNote });
      }}>Accept regression</button>
    </>}
    {accept.error && <p className="error" role="alert">{acceptanceError(accept.error)}</p>}
  </section>;
}
