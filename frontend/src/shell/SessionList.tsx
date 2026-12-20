import { useState } from "react";
import { Plus } from "lucide-react";

export type SessionRow = {
  id: string; provider: string; model: string | null; mode: string; state: string;
  outcome: string | null; branch: string | null; turns: number; created_at?: string | null;
};
const MODES: Record<string, string> = { plan: "Plan", ask: "Ask", auto: "Auto" };

export function newestFirst(rows: SessionRow[]) {
  return rows
    .map((row, index) => ({ row, index }))
    .sort((a, b) => {
      const x = a.row.created_at ?? "", y = b.row.created_at ?? "";
      return x && y && x !== y ? (x < y ? 1 : -1) : a.index - b.index;
    })
    .map(item => item.row);
}

function started(value?: string | null) {
  if (!value) return "";
  const date = new Date(value.endsWith("Z") || /[+-]\d\d:?\d\d$/.test(value) ? value : value + "Z");
  return isNaN(date.getTime()) ? "" : date.toLocaleString([], { month: "short", day: "numeric", hour: "2-digit", minute: "2-digit" });
}

export function SessionList({ rows, selected, loading, error, onSelect, onNew }: {
  rows: SessionRow[] | undefined; selected: string; loading: boolean; error: boolean;
  onSelect: (id: string) => void; onNew: () => void;
}) {
  const [search, setSearch] = useState("");
  const needle = search.trim().toLowerCase();
  const shown = newestFirst(rows ?? []).filter(row => !needle
    || [row.provider, row.model, row.mode, row.state, row.outcome, row.branch].some(value => value?.toLowerCase().includes(needle)));
  return <div className="sh-sessions">
    <button className="primary" onClick={onNew}><Plus /> New session</button>
    <label>Search sessions<input value={search} onChange={e => setSearch(e.target.value)} placeholder="Provider, model or state" /></label>
    {error && <p role="alert" className="error">Sessions unavailable. Check the local backend.</p>}
    {loading && !error && <p className="muted">Loading sessions…</p>}
    <ul aria-label="Sessions">
      {shown.map(row => <li key={row.id}>
        <button aria-current={selected === row.id ? "true" : undefined} onClick={() => onSelect(row.id)}>
          <b>{row.provider}{row.model ? " · " + row.model : ""}</b>
          <small>{MODES[row.mode] ?? row.mode} · {row.outcome || row.state} · {row.turns} {row.turns === 1 ? "turn" : "turns"}</small>
          {started(row.created_at) && <small>{started(row.created_at)}</small>}
        </button>
      </li>)}
    </ul>
    {rows && !rows.length && !error && <p className="muted">No sessions yet.</p>}
    {rows && rows.length > 0 && !shown.length && <p className="muted">No sessions match.</p>}
  </div>;
}
