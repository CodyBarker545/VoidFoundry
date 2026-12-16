import { useMutation } from "@tanstack/react-query";
import { jsonCall } from "../integrations/http";

export type Regression = {
  baseline_id: string;
  findings: { check: string; kind: "new_failure" | "lost_tests" | "slower"; baseline: number; actual: number }[];
  accepted_by: "local-operator" | null;
  accepted_at: string | null;
};

export function Regressions({ regression, endpoint, onAccepted }: {
  regression: Regression; endpoint?: string; onAccepted?: () => void | Promise<unknown>;
}) {
  const accept = useMutation({
    mutationFn: (url: string) => jsonCall<Regression>(url, {}, "POST"),
    onSuccess: () => onAccepted?.(),
  });
  const current = accept.data ?? regression;
  if (!current.findings.length) return null;
  return <section aria-label="Regressions">
    <h5>Regressions</h5>
    <p>Baseline <code>{current.baseline_id}</code></p>
    <ul>{current.findings.map((f, i) => <li key={i}>
      {f.check}: {f.kind === "new_failure" ? "new failure"
        : f.kind === "lost_tests" ? `test count ${f.baseline} → ${f.actual}`
        : `duration ${f.baseline}s → ${f.actual}s`}
    </li>)}</ul>
    {current.accepted_by ? <p role="status">Accepted by {current.accepted_by}
      {current.accepted_at && <> at <time dateTime={current.accepted_at}>{current.accepted_at}</time></>}.</p>
      : endpoint && <button type="button" disabled={accept.isPending} onClick={() => {
        if (window.confirm("Accept the measured regressions for this validation attempt? Ordinary validation checks still apply.")) accept.mutate(endpoint);
      }}>Accept regression</button>}
    {accept.error && <p role="alert">{accept.error.message}</p>}
  </section>;
}
