import { useState } from "react";
import { Lock } from "lucide-react";
import "../projects.css";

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
  roles?: Record<string, string>;
  suggestion?: string[];
  affected_roles?: string[];
  inventory?: { addenda?: Record<string, Entry> };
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
  name: "requirements" | "roadmap"; part: Part; save: (body: object) => void; disabled: boolean;
}) {
  const [key, setKey] = useState(part.body.items[0]?.key ?? "");
  const item = part.body.items.find(i => i.key === key);
  const [draft, setDraft] = useState<Record<string, string>>({});
  const editable = name === "requirements" ? ["summary", "status"] : ["title"];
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

const CLASSES = ["coding", "reviewing", "reasoning", "vision", "mock"];

function TeamEditor({ view, part, members, set, save, disabled }: {
  view: ConfigView; part: Part; members: Entry[]; set: (m: Entry[]) => void;
  save: (body: object) => void; disabled: boolean;
}) {
  const change = (key: string, edits: Entry | Record<string, unknown>) =>
    set(members.map(m => m.key === key ? { ...m, ...edits } : m));
  const roles = view.roles ?? {};
  return <div>
    <p>Suggested · {(view.suggestion ?? []).map(k => roles[k]).join(", ")}</p>
    {!!view.affected_roles?.length && <p className="notice">Review roles · {view.affected_roles.join(", ")}</p>}
    <div className="gridRoles">{Object.entries(roles).map(([key, name]) => {
      const m = members.find(i => i.key === key);
      return <div key={key}>
        <label><input type="checkbox" checked={!!m} disabled={key === "orchestrator"}
          onChange={() => set(m ? members.filter(i => i.key !== key) : [...members, view.inventory?.addenda?.[key] ?? { key }])} /> {name}</label>
        {m && <details><summary>Responsibilities and addendum</summary>
          <textarea aria-label={name + " responsibilities"} placeholder="Responsibilities" maxLength={500}
            value={String(m.responsibilities ?? "")} onChange={e => change(key, { responsibilities: e.target.value })} />
          <textarea aria-label={name + " addendum"} placeholder="Project guidance" maxLength={1000}
            value={String(m.addendum ?? "")} onChange={e => change(key, { addendum: e.target.value })} />
          <select aria-label={name + " provider class"} value={String(m.preference ?? "")}
            onChange={e => change(key, { preference: e.target.value || null })}>
            <option value="">Default provider class</option>
            {CLASSES.map(p => <option key={p}>{p}</option>)}
          </select>
        </details>}
      </div>;
    })}</div>
    <button disabled={disabled} onClick={() => save({ part: "team", version: part.version, upsert: members,
      remove: part.body.items.filter(m => !members.some(i => i.key === m.key)).map(m => m.key) })}>Save team revision</button>
    <button onClick={() => set(part.body.items)}>Discard team edits</button>
    <small>Approval applies to the saved version only. Save changes first.</small>
  </div>;
}

function JsonEditor({ name, part, save, disabled, changed }: {
  name: "requirements" | "roadmap"; part: Part; save: (body: object) => void; disabled: boolean;
  changed: (edited: boolean) => void;
}) {
  const [invalid, setInvalid] = useState(false);
  const original = JSON.stringify(part.body, null, 2);
  return <form onSubmit={event => {
    event.preventDefault();
    try {
      const { items, ...fields } = JSON.parse(String(new FormData(event.currentTarget).get("body")));
      const remove = part.body.items.filter(t => !items.some((i: Entry) => i.key === t.key)).map(t => t.key);
      setInvalid(false);
      save({ ...fields, part: name, version: part.version, upsert: items, remove });
    } catch { setInvalid(true); }
  }}>
    <textarea name="body" aria-label={name + " proposal JSON"} rows={14} defaultValue={original}
      onChange={event => changed(event.target.value !== original)} />
    <button type="reset" onClick={() => { changed(false); setInvalid(false); }}>Discard {name} JSON edits</button>
    <button disabled={disabled}>Save {name} JSON revision</button>{invalid && <span className="error">Invalid JSON</span>}
  </form>;
}

export function ConfigPanel({ projectId, view, refresh }: {
  projectId: string; view: ConfigView; refresh: () => Promise<unknown> | void;
}) {
  const base = `/api/projects/${encodeURIComponent(projectId)}`;
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);
  const teamPart = view.parts.team;
  const [members, setMembers] = useState<Entry[]>(teamPart?.body.items ?? []);
  const [json, setJson] = useState<Record<string, boolean>>({});
  const teamDirty = !!teamPart && JSON.stringify(members) !== JSON.stringify(teamPart.body.items);
  const editing = (name: PartName) => (name === "team" ? teamDirty : !!json[name]);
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
        version: part.version, outdated: part.outdated || editing(name) });
    }
  }
  const whole = view.parts.configuration;
  if (whole && whole.state !== "approved" && whole.state !== "rejected") {
    pending.push({ target: "configuration", label: "whole configuration", fingerprint: whole.fingerprint,
      outdated: whole.outdated || NAMES.some(n => view.parts[n]?.state !== "approved") });
  }
  return <section aria-label="Project configuration" className="configPanel">
    <h3>Project configuration</h3>
    {error && <p className="error" role="alert">{error}</p>}
    {busy && <p className="muted" role="status">Saving configuration…</p>}
    <h4>Current configuration</h4>
    <ul>{NAMES.map(name => {
      const part = view.parts[name];
      return part && <li key={name} className="record">
        <strong>{name} · v{part.version} · {part.state}</strong>
        <small> · {part.body.items.length} items{part.outdated ? " · Needs revision" : ""}</small>
        <details><summary>{name} version history</summary>
          <ul>{part.history.map(h => <li key={h.version}>v{h.version} · {h.changes.join(", ") || "Metadata revision"}</li>)}</ul>
        </details>
        {name === "team"
          ? <details open><summary>Edit {name}</summary>
            <TeamEditor key={part.version} view={view} part={part} members={members} set={setMembers}
              disabled={busy} save={body => void run("/edit", body)} /></details>
          : <>
            <details><summary>Edit {name}</summary>
              <EditItem key={name + part.version} name={name} part={part} disabled={busy}
                save={body => void run("/edit", body)} />
            </details>
            <details><summary>Advanced: edit {name} proposal JSON</summary>
              <JsonEditor key={name + part.version} name={name} part={part} disabled={busy}
                changed={edited => setJson({ ...json, [name]: edited })}
                save={body => void run("/edit", body)} />
            </details>
          </>}
      </li>;
    })}</ul>
    <small>Decision time and approver are not shown here: the overview reports only each part's current state.</small>
    <h4>Pending changes</h4>
    {pending.length === 0 ? <p className="empty">No changes awaiting a decision.</p> : <ul>{pending.map(p => <li key={p.target} className="record">
      <strong>{p.label} awaits a decision</strong>
      <p>Impact: {impactText(view, p.target)}</p>
      {p.outdated && <p className="notice">Refresh or revise before deciding</p>}
      <button className="primary" disabled={busy || p.outdated} onClick={() => decide(p.target, p.fingerprint, "approved", p.version)}>
        Review and approve {p.target}</button>
      <button disabled={busy || p.outdated} onClick={() => decide(p.target, p.fingerprint, "rejected", p.version)}>
        Review and reject {p.target}</button>
    </li>)}</ul>}
    <h4><Lock aria-hidden="true" size={14} /> Permissions and providers · Locked</h4>
    <p>Changed in the permissions workflow</p>
    <p>Allowed providers · {(view.providers ?? []).join(", ") || "None"}</p>
  </section>;
}
