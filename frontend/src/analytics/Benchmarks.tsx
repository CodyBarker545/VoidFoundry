import { useState } from "react";
import { useQuery } from "@tanstack/react-query";
import "../analytics.css";

/* Read-only benchmark results from /api/evaluation. Runs are started only by the operator command;
   nothing here can start, stop or change a run. Absent numbers show "not reported", never zero or an estimate. */

type Usage = { totals?: Record<string, number>; reported_by?: Record<string, number> };
type RunSummary = {
  id: string; created_at?: string; suite: string; suite_hash: string; state: string; stop_reason?: string | null;
  budget?: { max_model_calls?: number; max_seconds?: number; repetitions?: number };
  used?: { model_calls?: number; seconds?: number; stopped_by?: string };
  configuration?: { provider?: string; model?: string | null; profile_revision?: string | null; profile_injected?: boolean;
    configuration_version?: string; strategy?: string };
  attempts?: number; verified_rate?: number | null; median_seconds?: number | null; usage?: Usage;
};
type Result = { id: string; task_key: string; repetition: number; outcome: string;
  checks?: { passed?: number; failed?: number; failing?: string[]; findings?: number; files_changed?: number; reason?: string };
  seconds: number; usage?: Record<string, unknown> };
type RunDetail = RunSummary & { results: Result[] };

const PAGE = 25;
const HEADERS = { "X-Void-Foundry": "local" };
const NOT_REPORTED = "not reported";

async function get(url: string): Promise<any> {
  const response = await fetch(url, { headers: HEADERS });
  if (!response.ok) throw new Error("unavailable");
  return response.json();
}

const rate = (n: number | null | undefined) => typeof n === "number" ? `${(n * 100).toFixed(1)}%` : "n/a";
const secs = (n: number | null | undefined) => typeof n === "number" ? `${n}s` : "n/a";
const label = (s: string) => s.replace(/_/g, " ");

export function stateText(run: RunSummary): string {
  if (run.state === "stopped") {
    const by = run.used?.stopped_by;
    const why = by === "model_calls" ? "model calls" : by === "seconds" ? "time" : by ? label(by) : null;
    return `stopped: ${run.stop_reason ?? "unknown"}${why ? ` (${why})` : ""}`;
  }
  return run.stop_reason ? `${run.state}: ${run.stop_reason}` : run.state;
}

const budgetText = (run: RunSummary) => {
  const b = run.budget ?? {}, u = run.used ?? {};
  const part = (name: string, used?: number, max?: number) => `${name} ${typeof used === "number" ? used : NOT_REPORTED}/${typeof max === "number" ? max : "?"}`;
  return `${part("calls", u.model_calls, b.max_model_calls)}, ${part("seconds", u.seconds, b.max_seconds)}`;
};

const usageText = (usage?: Record<string, unknown>) => {
  const entries = Object.entries(usage ?? {}).filter(([, v]) => typeof v === "number");
  return entries.length ? entries.map(([k, v]) => `${label(k)} ${v}`).join(", ") : NOT_REPORTED;
};

const totalsText = (usage?: Usage) => {
  const totals = Object.entries(usage?.totals ?? {});
  return totals.length ? totals.map(([k, v]) => `${label(k)} ${v}${usage?.reported_by?.[k] !== undefined ? ` (${usage.reported_by[k]} attempts report)` : ""}`).join(", ") : NOT_REPORTED;
};

const modelText = (run: RunSummary) => `${run.configuration?.provider ?? "?"} / ${run.configuration?.model ?? "default"}`;

function checksText(r: Result) {
  const c = r.checks ?? {};
  if (r.outcome === "skipped") return c.reason ? `skipped (${c.reason})` : "skipped";
  const bits = [`${c.passed ?? 0} passed`, `${c.failed ?? 0} failed`];
  if (c.failing?.length) bits.push(`failing: ${c.failing.join("; ")}`);
  if (typeof c.findings === "number") bits.push(`${c.findings} findings`);
  return bits.join(", ");
}

function Detail({ id }: { id: string }) {
  const query = useQuery<RunDetail>({ queryKey: ["benchmark-run", id], queryFn: () => get(`/api/evaluation/runs/${encodeURIComponent(id)}`), retry: false });
  const run = query.data;
  if (query.isError) return <p className="error" role="alert">Run detail unavailable.</p>;
  if (!run) return <p className="muted" role="status">Loading run…</p>;
  const cfg = run.configuration ?? {};
  const groups = new Map<string, Result[]>();
  for (const r of run.results ?? []) groups.set(r.task_key, [...(groups.get(r.task_key) ?? []), r]);
  return <div className="bench-detail" aria-label="Run detail" role="region">
    <h4>Run {run.suite} ({stateText(run)})</h4>
    <dl className="kv" aria-label="Run configuration">
      <div><dt>Provider / model</dt><dd>{modelText(run)}</dd></div>
      <div><dt>Strategy</dt><dd>{cfg.strategy ?? "unknown"}</dd></div>
      <div><dt>Profile revision</dt><dd>{cfg.profile_revision ?? "none"}</dd></div>
      <div><dt>Profile</dt><dd>{cfg.profile_injected === false ? "profile not injected (label only)" : cfg.profile_injected ? "profile injected" : "unknown"}</dd></div>
      <div><dt>Configuration version</dt><dd>{cfg.configuration_version ?? "unknown"}</dd></div>
    </dl>
    {[...groups].map(([key, rows]) => <section key={key} aria-label={`Task ${key}`}>
      <h5>{key}</h5>
      <div className="table-wrap"><table aria-label={`Results for ${key}`}>
        <thead><tr><th className="num">Repetition</th><th>Outcome</th><th>Checks</th><th className="num">Seconds</th><th>Usage</th></tr></thead>
        <tbody>{rows.map(r => <tr key={r.id}><td className="num">{r.repetition}</td><td>{r.outcome}</td><td>{checksText(r)}</td>
          <td className="num">{r.outcome === "skipped" ? "n/a" : r.seconds}</td><td>{r.outcome === "skipped" ? NOT_REPORTED : usageText(r.usage)}</td></tr>)}</tbody>
      </table></div>
    </section>)}
  </div>;
}

function Comparison({ runs }: { runs: RunSummary[] }) {
  const hashes = new Set(runs.map(r => r.suite_hash));
  if (hashes.size > 1) return <p className="error" role="alert">These runs used different suites (suite hashes differ), so they cannot be compared.</p>;
  return <div className="table-wrap"><table aria-label="Run comparison">
    <thead><tr><th>Run</th><th className="num">Verified rate</th><th className="num">Median seconds</th><th>Reported usage</th></tr></thead>
    <tbody>{runs.map(r => <tr key={r.id}><th scope="row">{`${modelText(r)} (${r.configuration?.strategy ?? "?"}, ${r.created_at ?? r.id})`}</th>
      <td className="num">{rate(r.verified_rate)}</td><td className="num">{secs(r.median_seconds)}</td><td>{totalsText(r.usage)}</td></tr>)}</tbody>
  </table></div>;
}

function Benchmarks() {
  const [offset, setOffset] = useState(0);
  const [selected, setSelected] = useState<string | null>(null);
  const [chosen, setChosen] = useState<string[]>([]);
  const [comparing, setComparing] = useState(false);
  const query = useQuery<{ total: number; runs: RunSummary[] }>({ queryKey: ["benchmark-runs", offset],
    queryFn: () => get(`/api/evaluation/runs?limit=${PAGE}&offset=${offset}`), retry: false });
  const data = query.data;
  if (query.isError) return <p className="error" role="alert">Benchmarks unavailable. <button onClick={() => void query.refetch()}>Retry</button></p>;
  if (!data) return <p className="muted" role="status">Loading benchmarks…</p>;
  if (!data.total && !data.runs.length) return <p className="empty">No benchmark runs yet. Runs are started by the operator from the command line
    (<code>python -m backend.app.evaluation run ...</code>); this page only shows their results.</p>;
  const toggle = (id: string) => { setComparing(false); setChosen(c => c.includes(id) ? c.filter(x => x !== id) : [...c, id]); };
  const picked = data.runs.filter(r => chosen.includes(r.id));
  return <>
    <div className="table-wrap"><table aria-label="Benchmark runs">
      <thead><tr><th>Compare</th><th>Started</th><th>Suite</th><th>Provider / model</th><th>Strategy</th><th>State</th>
        <th className="num">Verified rate</th><th className="num">Median seconds</th><th className="num">Repetitions</th><th>Budget used</th><th>Detail</th></tr></thead>
      <tbody>{data.runs.map(r => <tr key={r.id}>
        <td><input type="checkbox" aria-label={`Compare ${r.id}`} checked={chosen.includes(r.id)} onChange={() => toggle(r.id)} /></td>
        <td><time dateTime={r.created_at}>{r.created_at ?? "n/a"}</time></td><td>{r.suite}</td><td>{modelText(r)}</td>
        <td>{r.configuration?.strategy ?? "unknown"}</td><td>{stateText(r)}</td><td className="num">{rate(r.verified_rate)}</td>
        <td className="num">{secs(r.median_seconds)}</td><td className="num">{r.budget?.repetitions ?? "n/a"}</td><td>{budgetText(r)}</td>
        <td><button className="ghost" aria-pressed={selected === r.id} onClick={() => setSelected(selected === r.id ? null : r.id)}>
          {selected === r.id ? "Hide" : "Details"}</button></td></tr>)}</tbody>
    </table></div>
    <div className="analytics-pager" role="group" aria-label="Benchmark paging">
      <button className="ghost" disabled={offset === 0} onClick={() => setOffset(Math.max(0, offset - PAGE))}>Newer runs</button>
      <span> {data.total ? `${offset + 1}-${offset + data.runs.length} of ${data.total}` : "0 runs"} </span>
      <button className="ghost" disabled={offset + PAGE >= data.total} onClick={() => setOffset(offset + PAGE)}>Older runs</button>
    </div>
    <button className="ghost" disabled={picked.length < 2} onClick={() => setComparing(true)}>Compare selected runs</button>
    {chosen.length === 1 && <small className="analytics-note"> Select at least two runs to compare.</small>}
    {comparing && picked.length >= 2 && <Comparison runs={picked} />}
    {selected && <Detail id={selected} />}
    <small className="analytics-note">Numbers only as recorded by the runner; usage a provider did not report shows as not reported and nothing is estimated.</small>
  </>;
}

export function BenchmarksSection() {
  const [open, setOpen] = useState(false);
  return <section className="panel"><h3>Benchmarks</h3>
    {open ? <Benchmarks /> : <button className="ghost" onClick={() => setOpen(true)}>Show benchmarks</button>}</section>;
}
