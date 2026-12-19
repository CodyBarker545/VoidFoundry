import { useState } from "react";
import { useMutation, useQuery } from "@tanstack/react-query";
import { CircleAlert, CircleCheck, CircleMinus, CircleX } from "lucide-react";
import { jsonCall } from "../integrations/http";
import "../projects.css";

type Level = 1 | 2 | 3 | 4;
type Activation = {
  id: string;
  project_id: string;
  level: Level;
  settings_hash: string;
  approved_by: "local-operator";
  note: string | null;
  created_at: string;
};
type ItemStatus = "ok" | "warning" | "missing" | "blocked";
type Readiness = {
  project_id: string;
  name: string;
  state: "not_ready" | "ready" | "activated" | "active";
  level: 0 | Level;
  can_activate: boolean;
  next_level: Level | null;
  execution_enabled: boolean;
  settings_hash: string;
  items: {
    id: "repository" | "remote" | "instructions" | "assets" | "validation" | "switches" | "first_task";
    label: string;
    status: ItemStatus;
    detail: string;
    auto: boolean;
    files: string[];
  }[];
  activations: Activation[];
};

const itemStatuses = {
  ok: { label: "OK", Icon: CircleCheck },
  warning: { label: "Warning", Icon: CircleAlert },
  missing: { label: "Missing", Icon: CircleMinus },
  blocked: { label: "Blocked", Icon: CircleX },
};
const stateLabels = {
  not_ready: "Not ready",
  ready: "Ready",
  activated: "Activated · first supervised task pending",
  active: "Active",
};

export function ReadinessPanel({ project }: {
  project: { id: string; name: string; execution_enabled: boolean };
}) {
  const base = `/api/projects/${encodeURIComponent(project.id)}`;
  const query = useQuery({
    queryKey: ["readiness", project.id],
    queryFn: ({ signal }) => jsonCall<Readiness>(base + "/readiness", {}, "GET", undefined, signal),
    retry: false,
    refetchOnWindowFocus: false,
    refetchOnReconnect: false,
  });
  const [note, setNote] = useState("");
  const activation = useMutation({
    mutationFn: ({ level, note }: { level: Level; note: string }) =>
      jsonCall<Activation>(base + "/activation", {}, "POST", { level, ...(note ? { note } : {}) }),
    onSuccess: async () => {
      setNote("");
      await query.refetch();
    },
  });
  const readiness = query.data;
  const nextLevel = readiness?.next_level ?? null;
  const busy = query.isFetching || activation.isPending;
  const canActivate = readiness?.can_activate && readiness.execution_enabled && !query.isError &&
    readiness.items.every(item => item.status !== "missing" && item.status !== "blocked");

  return <div className="studio"><section className="readiness" aria-label={`${project.name} readiness`}>
    <h2>{project.name} readiness</h2>
    <p className={(readiness?.execution_enabled ?? project.execution_enabled) === true ? "badge badge-success" : "badge badge-neutral"}>{(readiness?.execution_enabled ?? project.execution_enabled) === true ? "Execution enabled" : "Execution disabled"}</p>
    <p className="warn">Local mode does not protect files outside the repository or git-ignored assets in link mode.</p>
    <button type="button" disabled={busy} onClick={() => void query.refetch()}>Refresh readiness</button>
    {query.isFetching && <p className="muted" role="status">Checking readiness…</p>}
    {query.isError && <p className="error" role="alert">{query.error.message}</p>}
    {activation.isError && <p className="error" role="alert">{activation.error.message}</p>}
    {activation.isSuccess && <p className="notice" role="status">Level {activation.data.level} activation recorded.</p>}
    {readiness && <>
      <p className="readiness-state" role="status" aria-label="Readiness status"><strong>{stateLabels[readiness.state]}</strong>{readiness.level > 0 && ` · Level ${readiness.level} recorded`}</p>
      <ul aria-label="Readiness checklist">
        {readiness.items.map(item => {
          const { label, Icon } = itemStatuses[item.status];
          return <li className="record" key={item.id}>
            <strong className={"item-" + item.status}><Icon aria-hidden="true" size={16} /> {item.label} · {label}</strong>
            {!item.auto && <small> · Operator confirmation</small>}
            <p>{item.detail}</p>
            {item.files.length > 0 && <ul>{item.files.map(file => <li key={file}><code>{file}</code></li>)}</ul>}
          </li>;
        })}
      </ul>
      {nextLevel !== null && <div className="activation">
        <label htmlFor="activation-note">Activation note (optional)</label>
        <textarea id="activation-note" rows={2} maxLength={1000} disabled={busy || !canActivate}
          value={note} onChange={event => setNote(event.target.value)} />
        <button type="button" className="primary" disabled={busy || !canActivate} onClick={() => {
          if (canActivate && !busy && window.confirm(`Record level ${nextLevel} activation for ${project.name}?`)) {
            activation.mutate({ level: nextLevel, note: note.trim() });
          }
        }}>Record level {nextLevel} activation</button>
      </div>}
      <p className="muted">Each later level requires a separate decision.</p>
      <ul>
        <li>Level 2 · Validated</li>
        <li>Level 3 · Assets and tools</li>
        <li>Level 4 · Isolated</li>
      </ul>
      <h3>Activation records</h3>
      {readiness.activations.length === 0 ? <p className="empty">No activation records yet.</p> :
        <ul>{readiness.activations.map(record => <li key={record.id}>
          Level {record.level} · {record.approved_by} · <time dateTime={record.created_at}>{record.created_at}</time>
          <details><summary>Settings hash</summary><code>{record.settings_hash}</code></details>
          {record.note && <p>{record.note}</p>}
        </li>)}</ul>}
    </>}
  </section></div>;
}
