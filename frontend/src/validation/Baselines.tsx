import { useMutation, useQuery } from "@tanstack/react-query";
import { jsonCall } from "../integrations/http";
import "../validation.css";

type Baseline = {
  id: string;
  revision: string;
  profile: string;
  checks: { name: string; passed: boolean; total: number | null; seconds: number }[];
  created_at: string;
};

export function Baselines({ projectId }: { projectId: string }) {
  const url = `/api/projects/${encodeURIComponent(projectId)}/validation-baselines`;
  const baselines = useQuery({
    queryKey: [url], retry: false,
    queryFn: ({ signal }) => jsonCall<{ baselines: Baseline[] }>(url, {}, "GET", undefined, signal),
  });
  const measure = useMutation({
    mutationFn: () => jsonCall<Baseline>(url, {}, "POST"),
    onSuccess: () => baselines.refetch(),
  });
  return <section className="panel" aria-label="Validation baselines">
    <h3>Validation baselines</h3>
    {baselines.isPending && <p className="muted" role="status">Loading validation baselines…</p>}
    {baselines.error && <p className="error" role="alert">{baselines.error.message} <button onClick={() => void baselines.refetch()}>Retry</button></p>}
    {measure.error && <p className="error" role="alert">{measure.error.message}</p>}
    {measure.isPending && <p className="muted" role="status">Measuring validation baseline…</p>}
    {measure.isSuccess && <p className="notice" role="status">Validation baseline recorded.</p>}
    {baselines.data && <>
      <div className="toolbar"><button type="button" className="primary" disabled={measure.isPending} onClick={() => {
        if (window.confirm("Run the configured validation checks on the current target commit and record a baseline?")) measure.mutate();
      }}>Measure baseline</button></div>
      {baselines.data.baselines.length ? <ul className="val-list">{baselines.data.baselines.map(b =>
        <li key={b.id}>
          <details>
            <summary><code>{b.revision.slice(0, 12)}</code> · <time dateTime={b.created_at}>{b.created_at}</time></summary>
            <p className="val-meta">Validation profile digest <code>{b.profile}</code></p>
            <ul className="val-detail">{b.checks.map(c => <li key={c.name}>
              {c.name} · {c.passed ? "passed" : "failed"}{c.total != null && ` · ${c.total} tests`} · {c.seconds}s
            </li>)}</ul>
          </details>
        </li>)}</ul> : <p className="empty">No validation baselines recorded.</p>}
    </>}
  </section>;
}
