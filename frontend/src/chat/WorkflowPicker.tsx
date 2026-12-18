import { useState } from "react";

type Placeholder = { name: string; label: string; max_length: number };
type Preview = { key: string; role: string; title: string; description: string };
type Workflow = { name: string; description: string; task_count: number; placeholders: Placeholder[]; tasks: Preview[] };

async function call<T>(url: string, method = "GET", data?: unknown): Promise<T> {
  const response = await fetch(url, {
    method, headers: { "X-Void-Foundry": "local", "Content-Type": "application/json" },
    body: data === undefined ? undefined : JSON.stringify(data), cache: "no-store",
  });
  if (!response.ok) {
    let detail: unknown;
    try { detail = (await response.json()).detail; } catch { /* no body */ }
    throw new Error(typeof detail === "string" && detail ? detail : `Request failed (${response.status}).`);
  }
  return response.json();
}

// Same single-pass substitution the server uses. This is only a preview; the server fills and validates.
export function fillText(text: string, values: Record<string, string>) {
  return text.replace(/\{([a-z][a-z0-9_]{0,31})\}/g, (whole, name: string) => values[name]?.trim() || whole);
}

/** Offered only while a conversation has no plan. Creates an unapproved plan version; nothing runs. */
export default function WorkflowPicker({ projectId, conversationId, disabled, onCreated }: {
  projectId: string; conversationId: string; disabled?: boolean; onCreated: () => void | Promise<unknown>;
}) {
  const [open, setOpen] = useState(false);
  const [list, setList] = useState<Workflow[] | null>(null);
  const [name, setName] = useState("");
  const [values, setValues] = useState<Record<string, string>>({});
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);
  const chosen = list?.find(w => w.name === name);
  const complete = !!chosen && chosen.placeholders.every(p => values[p.name]?.trim());

  async function show() {
    setOpen(true);
    setError("");
    if (list) return;
    try { setList(await call<Workflow[]>("/api/workflows")); }
    catch (e) { setError(e instanceof Error ? e.message : "Workflows unavailable."); }
  }

  function pick(next: string) {
    setName(next);
    setValues({});
    setError("");
  }

  async function create() {
    if (!chosen || !complete) return;
    setBusy(true);
    setError("");
    try {
      await call(`/api/projects/${projectId}/conversations/${conversationId}/plan/from-workflow`, "POST",
        { workflow: chosen.name, values: Object.fromEntries(chosen.placeholders.map(p => [p.name, values[p.name].trim()])) });
      setOpen(false);
      await onCreated();
    } catch (e) {
      setError(e instanceof Error ? e.message : "Could not create the plan.");
    } finally { setBusy(false); }
  }

  if (!open) return <div className="workflow-picker">
    <button className="ghost" disabled={disabled} onClick={() => void show()}>Start from workflow</button>
  </div>;

  return <section className="workflow-picker" aria-label="Start from workflow">
    <strong>Start from workflow</strong>
    <small>Creates an unapproved plan. You still review and approve it; nothing runs from here.</small>
    {error && <p role="alert" className="error">{error}</p>}
    {!list && !error && <p>Loading workflows…</p>}
    {list && <label>Workflow
      <select aria-label="Workflow" value={name} onChange={e => pick(e.target.value)}>
        <option value="">Choose a workflow</option>
        {list.map(w => <option key={w.name} value={w.name}>{w.name}</option>)}
      </select></label>}
    {chosen && <>
      <p>{chosen.description} <small>({chosen.task_count} tasks)</small></p>
      {chosen.placeholders.map(p => <label key={p.name}>{p.label}
        <input aria-label={p.label} maxLength={p.max_length} value={values[p.name] ?? ""}
          onChange={e => setValues({ ...values, [p.name]: e.target.value })} /></label>)}
      <ol aria-label="Task preview">
        {chosen.tasks.map(t => <li key={t.key}><strong>{fillText(t.title, values)}</strong>{" "}
          <small>{t.role}</small><br /><small>{fillText(t.description, values)}</small></li>)}
      </ol>
    </>}
    <div className="controls">
      <button className="primary" disabled={!complete || busy} onClick={() => void create()}>Create plan</button>
      <button className="ghost" disabled={busy} onClick={() => setOpen(false)}>Cancel</button>
    </div>
  </section>;
}
