import { useState } from "react";
import { useQuery } from "@tanstack/react-query";
import { badge } from "./validation/badge";
import "./analytics.css";
import { BenchmarksSection } from "./analytics/Benchmarks";
import { type AnalyticsSession, type Metric, type SortKey, type Summary, aggregate, sessionTokens, sortSessions } from "./analytics/aggregate";

/* Read-only analytics from the existing session listing. Text-only; no prompt text is requested or shown. */

async function load(projectId: string): Promise<AnalyticsSession[]> {
  const response = await fetch(`/api/projects/${projectId}/sessions`, { headers: { "X-Void-Foundry": "local" } });
  if (!response.ok) throw new Error("unavailable");
  const body = await response.json();
  return Array.isArray(body?.sessions) ? body.sessions : [];
}

const UNAVAILABLE = "unavailable";
function show(metric: Metric, sessions: number, format = (n: number) => String(n)) {
  if (metric.total === null) return UNAVAILABLE;
  const text = format(metric.total);
  return metric.reporting < sessions ? `${text} (${metric.reporting} of ${sessions} sessions report)` : text;
}
const dollars = (n: number) => "$" + n.toFixed(4);
const single = (n: number | null | undefined, format = (v: number) => String(v)) => typeof n === "number" ? format(n) : UNAVAILABLE;

function Breakdown({ label, rows, name }: { label: string; rows: Summary[]; name: (s: Summary) => string }) {
  return <div className="table-wrap"><table aria-label={label}>
    <thead><tr><th>{label.startsWith("By provider") ? "Provider" : "Provider / model"}</th><th className="num">Sessions</th><th className="num">Turns</th>
      <th className="num">Tool calls</th><th className="num">Denials</th><th className="num">Tokens</th><th className="num">CLI cost (USD)</th></tr></thead>
    <tbody>{rows.map(s => <tr key={s.key}>
      <th scope="row">{name(s)}</th><td className="num">{s.sessions}</td><td className="num">{show(s.turns, s.sessions)}</td>
      <td className="num">{show(s.toolCalls, s.sessions)}</td><td className="num">{show(s.denials, s.sessions)}</td>
      <td className="num">{show(s.tokens, s.sessions)}</td><td className="num">{show(s.cost, s.sessions, dollars)}</td></tr>)}</tbody>
  </table></div>;
}

type UsageRow = { key: string; calls: number; uncached_input: number | null; cache_write: number | null;
  cache_read: number | null; output: number | null; reasoning_output: number | null; cli_cost_usd: number | null;
  unavailable: string[] };
type UsageReport = { group_by: string; rows: UsageRow[]; totals: UsageRow };
const GROUPS = ["provider", "model", "role", "task", "kind", "day"] as const;
const COLUMNS: [keyof UsageRow, string][] = [["uncached_input", "Uncached input"], ["cache_write", "Cache write"],
  ["cache_read", "Cache read"], ["output", "Output"], ["reasoning_output", "Reasoning output"], ["cli_cost_usd", "CLI cost (USD)"]];

async function loadUsage(projectId: string, groupBy: string): Promise<UsageReport> {
  const response = await fetch(`/api/projects/${projectId}/analytics/usage?group_by=${groupBy}`, { headers: { "X-Void-Foundry": "local" } });
  if (!response.ok) throw new Error("unavailable");
  const body = await response.json();
  if (!Array.isArray(body?.rows) || !body?.totals) throw new Error("unavailable");
  return body;
}

const NOT_REPORTED = "not reported";
const cell = (row: UsageRow, key: keyof UsageRow) => {
  const v = row[key];
  return typeof v !== "number" ? NOT_REPORTED : key === "cli_cost_usd" ? dollars(v) : String(v);
};

/* Per call, task, provider and role usage from the analytics endpoint. Loaded when opened. */
function TokenUsage({ projectId }: { projectId: string }) {
  const [groupBy, setGroupBy] = useState<string>("provider");
  const query = useQuery({ queryKey: ["analytics-usage", projectId, groupBy], queryFn: () => loadUsage(projectId, groupBy), retry: false });
  const report = query.data;
  const all = report ? [...report.rows, report.totals] : [];
  const missing = [...new Set(all.flatMap(r => r.unavailable))];
  return <>
    <div className="toolbar"><label>Group by <select aria-label="Group by" value={groupBy} onChange={e => setGroupBy(e.target.value)}>
      {GROUPS.map(g => <option key={g} value={g}>{g}</option>)}</select></label></div>
    {query.isError ? <p className="error" role="alert">Token usage unavailable. <button onClick={() => void query.refetch()}>Retry</button></p>
      : !report ? <p className="muted" role="status">Loading token usage…</p>
      : !report.rows.length ? <p className="empty">No recorded model calls yet.</p>
      : <>
        <div className="table-wrap"><table aria-label="Token usage">
          <thead><tr><th>{groupBy}</th><th className="num">Calls</th>{COLUMNS.map(([, name]) => <th className="num" key={name}>{name}</th>)}</tr></thead>
          <tbody>{report.rows.map(r => <tr key={r.key}><th scope="row">{r.key}</th><td className="num">{r.calls}</td>
            {COLUMNS.map(([key]) => <td className="num" key={key}>{cell(r, key)}</td>)}</tr>)}</tbody>
          <tfoot><tr><th scope="row">Total</th><td className="num">{report.totals.calls}</td>
            {COLUMNS.map(([key]) => <td className="num" key={key}>{cell(report.totals, key)}</td>)}</tr></tfoot>
        </table></div>
        {missing.length > 0 && <small className="analytics-note">Not every call reported: {missing.join(", ")}. Sums include only reported numbers; nothing is estimated.</small>}
      </>}
  </>;
}

function TokenUsageSection({ projectId }: { projectId: string }) {
  const [open, setOpen] = useState(false);
  return <section className="panel"><h3>Token usage</h3>
    {open ? <TokenUsage projectId={projectId} />
      : <button className="ghost" onClick={() => setOpen(true)}>Show token usage</button>}</section>;
}

const SORTS: [SortKey, string][] = [["date", "Date"], ["provider", "Provider"], ["tokens", "Tokens"]];

export function AnalyticsPage({ projectId }: { projectId: string }) {
  const query = useQuery({ queryKey: ["analytics", projectId], queryFn: () => load(projectId), retry: false });
  const [sort, setSort] = useState<{ key: SortKey; descending: boolean }>({ key: "date", descending: true });
  if (query.isError) return <p className="error" role="alert">Analytics unavailable. <button onClick={() => void query.refetch()}>Retry</button></p>;
  if (!query.data) return <p className="muted" role="status">Loading analytics…</p>;
  if (!query.data.length) return <p className="empty">No sessions yet.</p>;
  const sessions = query.data, summary = aggregate(sessions), total = summary.total;
  const sorted = sortSessions(sessions, sort.key, sort.descending);
  const choose = (key: SortKey) => setSort(s => ({ key, descending: s.key === key ? !s.descending : key !== "provider" }));
  return <div className="analytics-page stack">
    <section className="panel">
      <h3>Totals</h3>
      <dl className="kv analytics-totals" aria-label="Totals">
        {([["Sessions", String(total.sessions)], ["Turns", show(total.turns, total.sessions)],
          ["Tool calls", show(total.toolCalls, total.sessions)], ["Denials", show(total.denials, total.sessions)],
          ["Tokens", show(total.tokens, total.sessions)], ["CLI cost (USD)", show(total.cost, total.sessions, dollars)],
        ] as const).map(([name, value]) => <div key={name}><dt>{name}</dt><dd>{value}</dd></div>)}
      </dl>
      <small className="analytics-note">Latest {sessions.length} human sessions. Metrics missing from session data show as unavailable.</small>
    </section>
    <section className="panel"><h3>By provider</h3>
      <Breakdown label="By provider" rows={summary.byProvider} name={s => s.provider} /></section>
    <section className="panel"><h3>By model</h3>
      <Breakdown label="By provider and model" rows={summary.byModel} name={s => `${s.provider} / ${s.model ?? "default"}`} /></section>
    <section className="panel"><h3>Sessions</h3>
      <div className="toolbar" role="group" aria-label="Sort sessions">{SORTS.map(([key, name]) =>
        <button key={key} className="ghost" aria-pressed={sort.key === key} onClick={() => choose(key)}>
          {name}{sort.key === key ? (sort.descending ? " ▼" : " ▲") : ""}</button>)}</div>
      <div className="table-wrap"><table aria-label="Sessions">
        <thead><tr><th>Date</th><th>Provider</th><th>Model</th><th>State</th><th className="num">Turns</th><th className="num">Tool calls</th>
          <th className="num">Denials</th><th className="num">Tokens</th><th className="num">CLI cost (USD)</th></tr></thead>
        <tbody>{sorted.map(s => <tr key={s.id}>
          <td><time dateTime={s.created_at}>{s.created_at}</time></td><td>{s.provider}</td><td>{s.model ?? "default"}</td>
          <td><span className={badge(s.state)}>{s.state}</span></td><td className="num">{single(s.turns)}</td><td className="num">{single(s.tool_calls)}</td><td className="num">{single(s.denials)}</td>
          <td className="num">{single(sessionTokens(s))}</td><td className="num">{single(s.telemetry?.cli_cost_usd, dollars)}</td></tr>)}</tbody>
      </table></div>
    </section>
    <TokenUsageSection projectId={projectId} />
    <BenchmarksSection />
  </div>;
}
