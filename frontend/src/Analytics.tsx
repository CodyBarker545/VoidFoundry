import { useState } from "react";
import { useQuery } from "@tanstack/react-query";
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
  return <table aria-label={label}>
    <thead><tr><th>{label.startsWith("By provider") ? "Provider" : "Provider / model"}</th><th>Sessions</th><th>Turns</th>
      <th>Tool calls</th><th>Denials</th><th>Tokens</th><th>CLI cost (USD)</th></tr></thead>
    <tbody>{rows.map(s => <tr key={s.key}>
      <th scope="row">{name(s)}</th><td>{s.sessions}</td><td>{show(s.turns, s.sessions)}</td>
      <td>{show(s.toolCalls, s.sessions)}</td><td>{show(s.denials, s.sessions)}</td>
      <td>{show(s.tokens, s.sessions)}</td><td>{show(s.cost, s.sessions, dollars)}</td></tr>)}</tbody>
  </table>;
}

const SORTS: [SortKey, string][] = [["date", "Date"], ["provider", "Provider"], ["tokens", "Tokens"]];

export function AnalyticsPage({ projectId }: { projectId: string }) {
  const query = useQuery({ queryKey: ["analytics", projectId], queryFn: () => load(projectId), retry: false });
  const [sort, setSort] = useState<{ key: SortKey; descending: boolean }>({ key: "date", descending: true });
  if (query.isError) return <p role="alert">Analytics unavailable. <button onClick={() => void query.refetch()}>Retry</button></p>;
  if (!query.data) return <p role="status">Loading analytics…</p>;
  if (!query.data.length) return <p>No sessions yet.</p>;
  const sessions = query.data, summary = aggregate(sessions), total = summary.total;
  const sorted = sortSessions(sessions, sort.key, sort.descending);
  const choose = (key: SortKey) => setSort(s => ({ key, descending: s.key === key ? !s.descending : key !== "provider" }));
  return <>
    <section className="panel">
      <h3>Totals</h3>
      <dl aria-label="Totals">
        {([["Sessions", String(total.sessions)], ["Turns", show(total.turns, total.sessions)],
          ["Tool calls", show(total.toolCalls, total.sessions)], ["Denials", show(total.denials, total.sessions)],
          ["Tokens", show(total.tokens, total.sessions)], ["CLI cost (USD)", show(total.cost, total.sessions, dollars)],
        ] as const).map(([name, value]) => <div key={name}><dt>{name}</dt><dd>{value}</dd></div>)}
      </dl>
      <small>Latest {sessions.length} human sessions. Metrics a provider does not report show as unavailable.</small>
    </section>
    <section className="panel"><h3>By provider</h3>
      <Breakdown label="By provider" rows={summary.byProvider} name={s => s.provider} /></section>
    <section className="panel"><h3>By model</h3>
      <Breakdown label="By provider and model" rows={summary.byModel} name={s => `${s.provider} / ${s.model ?? "default"}`} /></section>
    <section className="panel"><h3>Sessions</h3>
      <div role="group" aria-label="Sort sessions">{SORTS.map(([key, name]) =>
        <button key={key} className="ghost" aria-pressed={sort.key === key} onClick={() => choose(key)}>
          {name}{sort.key === key ? (sort.descending ? " ▼" : " ▲") : ""}</button>)}</div>
      <table aria-label="Sessions">
        <thead><tr><th>Date</th><th>Provider</th><th>Model</th><th>State</th><th>Turns</th><th>Tool calls</th>
          <th>Denials</th><th>Tokens</th><th>CLI cost (USD)</th></tr></thead>
        <tbody>{sorted.map(s => <tr key={s.id}>
          <td><time dateTime={s.created_at}>{s.created_at}</time></td><td>{s.provider}</td><td>{s.model ?? "default"}</td>
          <td>{s.state}</td><td>{single(s.turns)}</td><td>{single(s.tool_calls)}</td><td>{single(s.denials)}</td>
          <td>{single(sessionTokens(s))}</td><td>{single(s.telemetry?.cli_cost_usd, dollars)}</td></tr>)}</tbody>
      </table>
    </section>
  </>;
}
