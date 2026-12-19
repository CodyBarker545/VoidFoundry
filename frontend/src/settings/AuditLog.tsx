import { useInfiniteQuery, useQuery } from "@tanstack/react-query";
import { useState } from "react";
import "../settings.css";

/* Read-only audit log: entries newest first, paged with before_seq, plus a chain check. */

type Entry = { seq: number; created_at: string; project_id: string | null; actor: string; action: string;
  subject_type: string; subject_id: string; data: Record<string, unknown>; hash: string; prev_hash: string };
type Verification = { ok: boolean; rows: number; first_bad_seq: number | null; reason: string | null };

const PAGE = 50;
const LABELS: Record<string, string> = {
  "change.approve": "Change approved", "change.revoke": "Approval revoked", "branch.merge": "Branch merged",
  "branch.discard": "Branch discarded", "escalation.resolve": "Escalation resolved",
  "candidate.decide": "Candidate decided", "plan.approve": "Plan approved", "plan.approve_all": "All plans approved",
  "regression.accept": "Regression accepted",
};
const ACTIONS = Object.keys(LABELS);

export function actionLabel(action: string): string {
  if (LABELS[action]) return LABELS[action];
  const text = action.replace(/[._]/g, " ").trim();
  return text ? text[0].toUpperCase() + text.slice(1) : action;
}

function shown(value: unknown): string {
  const text = typeof value === "string" ? value : JSON.stringify(value) ?? String(value);
  return text.length > 200 ? `${text.slice(0, 200)}…` : text;
}

async function read<T>(url: string): Promise<T> {
  const response = await fetch(url, { headers: { "X-Void-Foundry": "local" } });
  if (!response.ok) throw new Error("unavailable");
  return response.json();
}

export function AuditLog() {
  const [action, setAction] = useState("");
  const log = useInfiniteQuery({
    queryKey: ["settings-audit", action], retry: false, refetchOnWindowFocus: false,
    initialPageParam: undefined as number | undefined,
    queryFn: ({ pageParam }) => {
      const params = new URLSearchParams({ limit: String(PAGE) });
      if (action) params.set("action", action);
      if (pageParam !== undefined) params.set("before_seq", String(pageParam));
      return read<Entry[]>(`/api/audit?${params}`);
    },
    getNextPageParam: last => last.length === PAGE ? last[last.length - 1].seq : undefined,
  });
  const chain = useQuery({ queryKey: ["settings-audit-verify"], enabled: false, retry: false,
    gcTime: 0, queryFn: () => read<Verification>("/api/audit/verify") });
  const entries = log.data?.pages.flat() ?? [];
  return <section aria-label="Audit log">
    <h3>Audit log</h3>
    <div className="toolbar"><label>Action{" "}
      <select value={action} onChange={e => setAction(e.target.value)}>
        <option value="">All actions</option>
        {ACTIONS.map(a => <option key={a} value={a}>{LABELS[a]}</option>)}
      </select>
    </label>
    <button type="button" onClick={() => void chain.refetch()} disabled={chain.isFetching}>Verify chain</button></div>
    {chain.isError ? <p className="error audit-chain" role="alert">Chain check unavailable.</p>
      : chain.data ? <p className={chain.data.ok ? "notice audit-chain" : "error audit-chain"} role="status">{chain.data.ok ? `Chain intact (${chain.data.rows} entries)`
        : `Chain broken at entry ${chain.data.first_bad_seq}: ${chain.data.reason}`}</p> : null}
    {log.isError ? <p className="error" role="alert">Audit log unavailable.</p>
      : !log.data ? <p className="muted" role="status">Loading audit log…</p>
      : entries.length === 0 ? <p className="empty">No audit entries.</p>
      : <div className="table-wrap"><table className="audit-table" aria-label="Audit entries">
        <thead><tr><th>Time</th><th>Action</th><th>Project</th><th>Subject</th><th>Details</th><th>Hash</th></tr></thead>
        <tbody>{entries.map(e => <tr key={e.seq}>
          <td><time dateTime={e.created_at}>{new Date(e.created_at).toLocaleString()}</time></td>
          <td>{actionLabel(e.action)}</td>
          <td>{e.project_id ?? "none"}</td>
          <td>{e.subject_type} {e.subject_id}</td>
          <td><small>{Object.entries(e.data ?? {}).map(([k, v]) => <span key={k}>{`${k}: ${shown(v)}`}{" "}</span>)}</small></td>
          <td><code>{e.hash.slice(0, 8)}</code></td>
        </tr>)}</tbody></table></div>}
    {log.hasNextPage ? <button type="button" className="audit-more" onClick={() => void log.fetchNextPage()} disabled={log.isFetchingNextPage}>Older</button> : null}
  </section>;
}
export default AuditLog;
