import { useState } from "react";
import { Lock } from "lucide-react";

type Entry = { key: string; [field: string]: unknown };
type PartName = "requirements" | "team" | "roadmap";
type Part = {
  version: number; fingerprint: string; state: string; outdated: boolean;
  body: { items: Entry[] };
  history: { version: number; changes: string[] }[];
};
export type ConfigView = {
  parts: {
    requirements?: Part; team?: Part; roadmap?: Part;
    configuration?: { fingerprint: string; state: string; outdated: boolean };
  };
  providers?: string[];
  affected?: string[];
  stale?: string[];
  uncovered?: string[];
  affected_tasks?: { plan_version: string; task: string }[];
};
type Target = PartName | "configuration";

const NAMES: PartName[] = ["requirements", "team", "roadmap"];
const headers = { "Content-Type": "application/json", "X-Void-Foundry": "local" };
const MAX_ERROR = 400;

async function post(path: string, body: object) {
  const response = await fetch(path, { headers, method: "POST", body: JSON.stringify(body) });
  const data = await response.json().catch(() => ({}));
  if (!response.ok) {
    const detail = typeof data?.detail === "string" ? data.detail
      : data?.detail ? JSON.stringify(data.detail) : "Check the required fields and limits.";
    throw Error(`${response.status}: ${detail}`.slice(0, MAX_ERROR));
  }
}

export function impactText(source: ConfigView, target: Target): string {
  const view = { stale: source.stale ?? [], uncovered: source.uncovered ?? [], affected: source.affected ?? [],
    affected_tasks: source.affected_tasks ?? [] };
  const lines: string[] = [];
  if (target !== "team") {
    if (view.stale.length && target !== "roadmap") lines.push(`stale requirements: ${view.stale.join(", ")}`);
    if (view.uncovered.length && target !== "requirements") lines.push(`requirements without roadmap items: ${view.uncovered.join(", ")}`);
    if (view.affected.length && target !== "requirements") lines.push(`roadmap items changed: ${view.affected.join(", ")}`);
    if (view.affected_tasks.length && target !== "requirements") {
      lines.push(`plan tasks to re-review: ${view.affected_tasks.map(t => t.task).join(", ")}`);
    }
  }
  return lines.length ? lines.join("; ") : "no listed approvals or plans are affected";
}

function EditItem({ name, part, save, disabled }: {
  name: PartName; part: Part; save: (body: object) => void; disabled: boolean;
}) {
  const [key, setKey] = useState(part.body.items[0]?.key ?? "");
  const item = part.body.items.find(i => i.key === key);
  const [draft, setDraft] = useState<Record<string, string>>({});
  const editable = name === "requirements" ? ["summary", "status"] : name === "team" ? ["responsibilities", "addendum"] : ["title"];
  const value = (field: string) => draft[field] ?? String(item?.[field] ?? "");
  if (!item) return null;
  return <form onSubmit={event => {
    event.preventDefault();
    const changed = Object.fromEntries(Object.entries(draft).filter(([f, v]) => v !== String(item[f] ?? "")));
    if (!Object.keys(changed).length) return;
    save({ part: name, version: part.version, upsert: [{ ...item, ...changed }], remove: [] });
    setDraft({});
  }}>
    <label>Item to edit in {name}
      <select value={key} onChange={event => { setKey(event.target.value); setDraft({}); }}>
        {part.body.items.map(i => <option key={i.key}>{i.key}</option>)}
      </select></label>
    {editable.map(field => field === "status"
      ? <label key={field}>{name} {field}
        <select value={value(field)} onChange={event => setDraft({ ...draft, [field]: event.target.value })}>
          {["proposed", "confirmed", "unresolved", "superseded"].map(s => <option key={s}>{s}</option>)}
        </select></label>
      : <label key={field}>{name} {field}
        <textarea rows={2} value={value(field)} onChange={event => setDraft({ ...draft, [field]: event.target.value })} /></label>)}
    <button disabled={disabled || !Object.keys(draft).length}>Save {name} edit</button>
  </form>;
}

export function ConfigPanel({ projectId, view, refresh }: {
  projectId: string; view: ConfigView; refresh: () => Promise<unknown> | void;
}) {
  const base = `/api/projects/${encodeURIComponent(projectId)}`;
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);
  async function run(path: string, body: object) {
    setBusy(true); setError("");
    try { await post(base + path, body); } catch (e) { setError(e instanceof Error ? e.message : "Request failed"); }
    finally { try { await refresh(); } finally { setBusy(false); } }
  }
  function decide(target: Target, fingerprint: string, decision: "approved" | "rejected", version?: number) {
    const label = target === "configuration" ? "configuration" : `${target} v${version}`;
    if (window.confirm(`${decision === "approved" ? "Approve" : "Reject"} ${label}? Impact: ${impactText(view, target)}.`)) {
      void run("/decisions", { target, fingerprint, decision });
    }
  }
  const pending: { target: Target; label: string; fingerprint: string; version?: number; outdated: boolean }[] = [];
  for (const name of NAMES) {
    const part = view.parts[name];
    if (part && part.state !== "approved" && part.state !== "rejected") {
      pending.push({ target: name, label: `${name} v${part.version}`, fingerprint: part.fingerprint,
        version: part.version, outdated: part.outdated });
    }
  }
  const whole = view.parts.configuration;
  if (whole && whole.state !== "approved" && whole.state !== "rejected") {
    pending.push({ target: "configuration", label: "whole configuration", fingerprint: whole.fingerprint,
      outdated: whole.outdated || NAMES.some(n => view.parts[n]?.state !== "approved") });
  }
  return <section aria-label="Project configuration" className="configPanel">
    <h3>Project configuration</h3>
    {error && <p role="alert">{error}</p>}
    {busy && <p role="status">Saving configuration…</p>}
    <h4>Current configuration</h4>
    <ul>{NAMES.map(name => {
      const part = view.parts[name];
      return part && <li key={name} className="record">
        <strong>{name} · v{part.version} · {part.state}</strong>
        <small> · {part.body.items.length} items{part.outdated ? " · Needs revision" : ""}</small>
        <details><summary>{name} version history</summary>
          <ul>{part.history.map(h => <li key={h.version}>v{h.version} · {h.changes.join(", ") || "Metadata revision"}</li>)}</ul>
        </details>
        <details><summary>Edit {name}</summary>
          <EditItem key={name + part.version} name={name} part={part} disabled={busy}
            save={body => void run("/edit", body)} />
        </details>
      </li>;
    })}</ul>
    <small>Decision time and approver are not shown here: the overview reports only each part's current state.</small>
    <h4>Pending changes</h4>
    {pending.length === 0 ? <p>No changes awaiting a decision.</p> : <ul>{pending.map(p => <li key={p.target} className="record">
      <strong>{p.label} awaits a decision</strong>
      <p>Impact: {impactText(view, p.target)}</p>
      {p.outdated && <p className="notice">Revise or refresh before deciding</p>}
      <button disabled={busy || p.outdated} onClick={() => decide(p.target, p.fingerprint, "approved", p.version)}>
        Review and approve {p.target}</button>
      <button disabled={busy || p.outdated} onClick={() => decide(p.target, p.fingerprint, "rejected", p.version)}>
        Review and reject {p.target}</button>
    </li>)}</ul>}
    <h4><Lock aria-hidden="true" size={14} /> Permissions and providers · Locked</h4>
    <p>Changed in the permissions workflow</p>
    <p>Allowed providers · {(view.providers ?? []).join(", ") || "None"}</p>
    {view.parts.team && <ul aria-label="Provider class preferences">
      {view.parts.team.body.items.map(m => <li key={m.key}>{m.key} · provider class {String(m.preference ?? "default")} · Locked</li>)}
    </ul>}
  </section>;
}
