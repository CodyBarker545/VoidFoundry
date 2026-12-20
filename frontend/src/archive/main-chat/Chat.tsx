import { useEffect, useRef, useState } from "react";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import Markdown from "../../Markdown";
import Workbench from "../../Workbench";
import { PlanActivity } from "../../Execution";
import Assignment, { AssignmentSummary, assignmentProblem, type AssignmentChoice, type TaskAssignment } from "./Assignment";
import WorkflowPicker from "./WorkflowPicker";
import "./chat.css";

type Project = { id: string; name: string; path: string };
type Thread = { id: string; title: string; archived: boolean; revision: number };
type Member = { name: string; mission: string; preferred_provider: string };
type Provider = { name: string; real: boolean; default: boolean; model?: string | null };
type Permissions = { conversation: boolean; planning: boolean; agent_execution: boolean; apply_changes: boolean };
type Directory = {
  team: Record<string, Member>;
  conversations: Thread[];
  permissions?: Permissions;
  providers?: Provider[];
  budget?: number;
};
type Source = { id: string; kind: string; source: string; heading: string; authority: string; digest: string; labels?: string[] };
type Changes = { added: string[]; modified: string[]; removed: string[]; unchanged: string[]; affected: string[];
  invalidated_approvals?: string[] } | null;
type Meta = {
  provider?: string; model?: string | null; intent?: string; route?: string; command?: string;
  sources?: Source[]; usage?: Record<string, number> | null; error?: string | null; error_message?: string | null;
  plan?: { version: number; changes: Changes } | null; plan_error?: string; plan_ignored?: string;
  legacy?: boolean; mode?: string; context?: { characters: number; sources: number; history_turns: number };
};
type Message = { id: string; role: "user" | "assistant" | "system"; content: string; status: string; meta: Meta };
type Task = { key: string; role: string; title: string; description: string; dependencies: string[];
  deliverables: string[]; acceptance: string[]; validation: string[]; write_scope?: string[]; read_hints?: string[];
  assignment?: TaskAssignment };
type Body = { objective: string; tasks: Task[]; unresolved_decisions: string[]; required_approvals: string[] };
type Version = { version: number; body: Body; changes: Changes; message_id: string | null };
type Plan = { id: string; current_version: number; approvals: Record<string, string>;
  mandatory_approvals: string[]; versions: Version[]; execution_enabled?: boolean; executable_roles?: string[];
  base_revision?: string | null; allowed_providers?: string[] };
type ApprovalRequest = { version: number } & (
  { target: string; assignment?: AssignmentChoice } |
  { run: boolean; assignments?: Record<string, AssignmentChoice> }
);
type ApprovePlan = (request: ApprovalRequest, inline: boolean) => Promise<{ approved: boolean; detail?: string }>;
type Exec = { projectId: string; conversationId: string; refresh: () => void };
type Detail = Thread & { messages: Message[]; plan: Plan | null; active: string | null };
type Live = { id: string; text: string; status: string; provider?: string; model?: string | null };

class HttpError extends Error {
  constructor(public status: number, public detail: string) { super(detail || String(status)); }
}

async function api<T>(url: string, method = "GET", data?: unknown): Promise<T> {
  const response = await fetch(url, {
    method, headers: { "X-Void-Foundry": "local", "Content-Type": "application/json" },
    body: data === undefined ? undefined : JSON.stringify(data), cache: "no-store",
  });
  if (!response.ok) {
    let detail: unknown;
    try { detail = (await response.json()).detail; } catch { /* no body */ }
    const messages = Array.isArray(detail) ? detail.flatMap(item =>
      typeof item?.msg === "string" ? [item.msg] : []) : [];
    throw new HttpError(response.status, typeof detail === "string" ? detail : messages.join(" "));
  }
  return response.json();
}

function explain(e: unknown) {
  if (e instanceof HttpError) {
    if (e.detail) return e.detail + ".";
    if (e.status === 409) return "Conversation changed elsewhere. It has been reloaded; review and retry.";
    if (e.status === 403) return "Not permitted for this project.";
    if (e.status === 422) return "Request rejected by validation.";
  }
  return "Could not reach Void Foundry. Check the backend and retry.";
}

const INTENTS = [["auto", "Auto"], ["ask", "Ask only"], ["plan", "Plan"]] as const;

export default function Chat({ project }: { project: Project }) {
  const workbenchKey = "vf.workbench.open." + project.id;
  const [workbench, setWorkbench] = useState(() => sessionStorage.getItem(workbenchKey) === "yes");
  function openWorkbench(open: boolean) {
    if (open) {
      sessionStorage.removeItem("vf.workbench.session." + project.id);
      sessionStorage.setItem(workbenchKey, "yes");
    }
    else sessionStorage.removeItem(workbenchKey);
    setWorkbench(open);
  }
  const base = "/api/projects/" + project.id + "/chat";
  const [id, choose] = useState("");
  const [filter, search] = useState("");
  const [archived, showArchived] = useState(false);
  const [panel, openPanel] = useState<"" | "team" | "knowledge">("");
  const [busy, lock] = useState(false);
  const [error, report] = useState("");
  const [text, compose] = useState("");
  const [intent, setIntent] = useState("auto");
  const [provider, pickProvider] = useState("");
  const [renaming, setRenaming] = useState<string | null>(null);
  const [live, setLive] = useState<Live | null>(null);
  const reader = useRef<AbortController | null>(null);
  const bottom = useRef<HTMLDivElement | null>(null);
  const queryClient = useQueryClient();

  const directory = useQuery({ queryKey: [base], queryFn: () => api<Directory>(base), retry: false });
  const url = base + "/" + id;
  const history = useQuery({ queryKey: [url], enabled: !!id, retry: false, queryFn: () => api<Detail>(url) });
  const row = history.data;
  const team = directory.data?.team ?? {};
  const perms = directory.data?.permissions;
  const providers = directory.data?.providers ?? [];
  const chosen = providers.find(p => p.name === provider) ?? providers.find(p => p.default) ?? providers[0];

  useEffect(() => () => reader.current?.abort(), []);
  useEffect(() => { bottom.current?.scrollIntoView?.({ block: "end" }); }, [row?.messages.length, live?.text]);
  // Reattach to a response that is still streaming, e.g. after a page refresh.
  useEffect(() => {
    if (row?.active && !live) void follow(row.active);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [row?.active]);

  function switchTo(value: string) {
    reader.current?.abort();
    setLive(null);
    choose(value);
    compose("");
    report("");
    setRenaming(null);
  }

  async function refresh() {
    await Promise.all([history.refetch(), directory.refetch()]);
  }

  async function follow(mid: string) {
    reader.current?.abort();
    const control = new AbortController();
    reader.current = control;
    setLive({ id: mid, text: "", status: "queued" });
    try {
      const response = await fetch(url + "/messages/" + mid + "/stream", {
        headers: { "X-Void-Foundry": "local" }, signal: control.signal, cache: "no-store" });
      if (!response.ok) throw new HttpError(response.status, "");
      const handle = (line: string) => {
        if (!line.trim()) return;
        const event = JSON.parse(line);
        setLive(current => {
          const state = current ?? { id: mid, text: "", status: "queued" };
          if (event.type === "delta") return { ...state, text: state.text + event.text };
          if (event.type === "replace") return { ...state, text: event.text };
          if (event.type === "status") return { ...state, status: event.status,
            provider: event.provider ?? state.provider, model: event.model ?? state.model };
          return state;
        });
      };
      if (response.body?.getReader) {
        const stream = response.body.getReader();
        const decoder = new TextDecoder();
        let buffer = "";
        for (;;) {
          const { done, value } = await stream.read();
          if (done) break;
          buffer += decoder.decode(value, { stream: true });
          const lines = buffer.split("\n");
          buffer = lines.pop() ?? "";
          lines.forEach(handle);
        }
        handle(buffer);
      } else {
        (await response.text()).split("\n").forEach(handle);
      }
    } catch (e) {
      if (control.signal.aborted) return;
      report("Lost the response stream. The answer is still saved when it finishes; reload to see it.");
    }
    if (reader.current === control) {
      reader.current = null;
      setLive(null);
      await refresh();
    }
  }

  async function create() {
    lock(true);
    report("");
    try {
      const next = await api<Thread>(base, "POST", {});
      search("");
      showArchived(false);
      await directory.refetch();
      switchTo(next.id);
    } catch (e) { report(explain(e)); } finally { lock(false); }
  }

  async function edit(payload: object) {
    lock(true);
    report("");
    try {
      const next = await api<Thread>(url, "PATCH", { ...payload, revision: row?.revision });
      setRenaming(null);
      await refresh();
      if (next.archived !== archived) switchTo("");
    } catch (e) {
      report(explain(e));
      await refresh();
    } finally { lock(false); }
  }

  async function send() {
    const body = text.trim();
    if (!body || !row) return;
    lock(true);
    report("");
    try {
      const result = await api<Thread & { active: string | null }>(url + "/messages", "POST", {
        text: body, revision: row.revision, intent, provider: chosen?.name ?? null });
      compose("");
      if (result.active) {
        await history.refetch();
        lock(false);
        await follow(result.active);
      } else await refresh();
    } catch (e) {
      report(explain(e));
      await refresh();
    } finally { lock(false); }
  }

  async function stop() {
    if (!live) return;
    try { await api(url + "/messages/" + live.id + "/cancel", "POST"); }
    catch (e) { report(explain(e)); }
  }

  const approve: ApprovePlan = async (request, inline) => {
    lock(true);
    report("");
    try {
      const result = "run" in request
        ? await api<{ plan: Plan; problems?: string[] }>(url + "/plan/approve-all", "POST", request)
        : { plan: await api<Plan>(url + "/plan/approve", "POST", request) };
      await queryClient.cancelQueries({ queryKey: [url], exact: true });
      queryClient.setQueryData<Detail>([url], detail => detail && { ...detail, plan: result.plan });
      if (result.problems?.length) report("Approved, but the run did not start: " + result.problems.join(" · "));
      if ("run" in request && request.run) {
        void queryClient.invalidateQueries({
          queryKey: [`/api/projects/${project.id}/tasks?conversation_id=${id}`],
        });
      }
      return { approved: true };
    } catch (e) {
      if (inline && e instanceof HttpError && (e.status === 409 || e.status === 422)) {
        if (e.status === 409 && e.detail === "Plan changed") void history.refetch();
        return { approved: false, detail: e.detail || "Approval was rejected. Review the task and retry." };
      }
      report(explain(e));
      await history.refetch();
      return { approved: false };
    } finally { lock(false); }
  };

  const streaming = !!live;
  const conversations = (directory.data?.conversations ?? [])
    .filter(t => t.archived === archived && t.title.toLowerCase().includes(filter.toLowerCase()));
  const versions = new Map((row?.plan?.versions ?? []).map(v => [v.version, v]));

  if (workbench) return <Workbench projectId={project.id} onBack={() => openWorkbench(false)} />;

  return <div className="chat">
    <aside className="library" aria-label="Conversations">
      <button className="ghost" onClick={() => openWorkbench(true)}>New session</button>
      <button className="primary" disabled={busy} onClick={() => void create()}>＋ New conversation</button>
      <input aria-label="Search conversations" placeholder="Search titles" value={filter} onChange={e => search(e.target.value)} />
      <div className="threads">
        {directory.isPending && <small>Loading conversations…</small>}
        {conversations.map(t => <button key={t.id} disabled={busy} aria-pressed={id === t.id}
          onClick={() => switchTo(t.id)} title={t.title}>{t.title}</button>)}
        {directory.isSuccess && !conversations.length && <small>{archived ? "No archived conversations" : "No conversations yet"}</small>}
      </div>
      <label className="toggle"><input type="checkbox" disabled={busy} checked={archived}
        onChange={e => { showArchived(e.target.checked); switchTo(""); }} /> Show archived</label>
      <div className="panels">
        <button aria-expanded={panel === "team"} onClick={() => openPanel(panel === "team" ? "" : "team")}>
          Project team · {Object.keys(team).length}</button>
        <button aria-expanded={panel === "knowledge"} onClick={() => openPanel(panel === "knowledge" ? "" : "knowledge")}>
          Project knowledge</button>
      </div>
    </aside>

    <div className="conversation">
      <div className="bar">
        <div className="heading">
          {row && renaming !== null ? <form className="rename" onSubmit={e => { e.preventDefault();
            const value = renaming.trim(); if (value && value.length <= 120) void edit({ title: value }); }}>
            <input aria-label="Conversation title" autoFocus maxLength={120} value={renaming}
              onChange={e => setRenaming(e.target.value)} onKeyDown={e => { if (e.key === "Escape") setRenaming(null); }} />
            <button className="primary" disabled={busy || !renaming.trim()}>Save</button>
            <button type="button" onClick={() => setRenaming(null)}>Cancel</button>
          </form> : <>
            <strong>{row?.title ?? project.name}</strong>
            {row && <>
              <button className="ghost" disabled={busy || streaming} onClick={() => setRenaming(row.title)}>Rename</button>
              <button className="ghost" disabled={busy || streaming} onClick={() => void edit({ archived: !row.archived })}>
                {row.archived ? "Restore" : "Archive"}</button>
            </>}
          </>}
        </div>
        <div className="badges" aria-label="Project permissions">
          <Badge on={!!perms?.conversation} label="AI conversation" />
          <Badge on={!!perms?.planning} label="Planning" />
          <Badge on={!!perms?.agent_execution} label="Agent execution" />
          <Badge on={false} label="Apply changes" />
        </div>
      </div>

      {(error || directory.isError || history.isError) && <p role="alert" className="error">
        {error || "History unavailable."}
        <button className="ghost" onClick={() => { report(""); void directory.refetch(); if (id) void history.refetch(); }}>Reload</button></p>}

      <div className="log" aria-live="polite">
        {!id ? <div className="empty">
          <h3>{project.name}</h3>
          <p>Start a conversation with the project orchestrator. Ask about the project, or describe a feature to get a development plan with specialist assignments.</p>
          <p><small>Type <code>/help</code> for local commands that never call a model.</small></p>
          <p><small>Save a local brief with <code>/concept text</code>. Use the selected provider for
            <code> /analyze</code>, <code>/roadmap</code> or <code>/revise</code>. Review in Projects.</small></p>
        </div> : !row ? <p className="empty">Loading history…</p> : <>
          {row.messages.length === 0 && !live && <div className="empty"><p>No messages yet.</p></div>}
          {row.messages.map(m => <Bubble key={row.id + ":" + m.id} message={m} team={team} live={live?.id === m.id ? live : null}
            plan={row.plan} version={m.meta.plan ? versions.get(m.meta.plan.version) : undefined}
            onApprove={approve} planning={!!perms?.planning} busy={busy}
            exec={{ projectId: project.id, conversationId: row.id, refresh: () => void history.refetch() }} />)}
          <div ref={bottom} />
        </>}
      </div>

      {row && !row.archived && !row.plan && perms?.planning && <WorkflowPicker projectId={project.id}
        conversationId={row.id} disabled={busy || streaming} onCreated={() => history.refetch()} />}

      {row && !row.archived && <form className="composer" onSubmit={e => { e.preventDefault(); void send(); }}>
        <textarea disabled={busy || streaming} aria-label="Message" maxLength={8000} rows={3}
          placeholder={perms?.conversation ? "Ask about the project or describe what to build…  (Enter to send, Shift+Enter for a new line)"
            : "AI conversation is disabled for this project. Local commands like /help and /search still work."}
          value={text} onChange={e => compose(e.target.value)}
          onKeyDown={e => { if (e.key === "Enter" && !e.shiftKey && !e.nativeEvent.isComposing) { e.preventDefault(); void send(); } }} />
        <div className="controls">
          <select aria-label="Intent" value={intent} onChange={e => setIntent(e.target.value)} disabled={streaming}>
            {INTENTS.filter(([v]) => v !== "plan" || perms?.planning).map(([v, l]) => <option key={v} value={v}>{l}</option>)}
          </select>
          <select aria-label="Provider" value={chosen?.name ?? ""} onChange={e => pickProvider(e.target.value)}
            disabled={streaming || !providers.length}>
            {!providers.length && <option value="">No provider permitted</option>}
            {providers.map(p => <option key={p.name} value={p.name}>{p.real ? p.name : p.name + " (test only)"}{p.model ? " · " + p.model : ""}</option>)}
          </select>
          <small className="budget">{chosen?.real ? `${directory.data?.budget ?? 0} approved model calls left` : chosen ? "No model call" : ""}</small>
          {streaming ? <button type="button" className="stop" onClick={() => void stop()}>■ Stop</button>
            : <button className="primary" disabled={busy || !text.trim()}>Send</button>}
        </div>
        <small>Messages are stored locally in plain text and sent to the selected provider with retrieved project context. Omit secrets.</small>
      </form>}
    </div>

    {panel && <div className="drawer" role="complementary" aria-label={panel === "team" ? "Project team" : "Project knowledge"}>
      <div className="drawer-head"><strong>{panel === "team" ? "Project team" : "Project knowledge"}</strong>
        <button className="ghost" aria-label="Close panel" onClick={() => openPanel("")}>✕</button></div>
      {panel === "team" ? <Team team={team} /> : <Knowledge base={base} />}
    </div>}
  </div>;
}

function Badge({ on, label }: { on: boolean; label: string }) {
  return <span className={"badge " + (on ? "on" : "off")}>{on ? "●" : "○"} {label} {on ? "on" : "off"}</span>;
}

function Bubble({ message: m, team, live, plan, version, onApprove, planning, busy, exec }: {
  message: Message; team: Record<string, Member>; live: Live | null; plan: Plan | null;
  version?: Version; onApprove: ApprovePlan; planning: boolean; busy: boolean; exec?: Exec }) {
  const meta = m.meta ?? {};
  if (m.role === "user") return <div className="msg user">
    <div className="who">You{meta.intent && meta.intent !== "auto" ? " · " + (meta.intent === "ask" ? "ask only" : "plan") : ""}
      {meta.legacy ? " · saved before AI conversation" : ""}</div>
    <div className="text">{m.content}</div>
  </div>;
  const streaming = m.status === "streaming";
  const text = live ? live.text : m.content;
  const who = m.role === "system" ? (meta.route === "execution" ? "Void Foundry · execution" : "Void Foundry · no model call")
    : `Orchestrator · ${live?.provider ?? meta.provider ?? "?"} · ${live?.model ?? meta.model ?? "provider default"}`;
  const usage = meta.usage ? Object.entries(meta.usage).map(([k, v]) => `${k.replace(/_/g, " ")} ${v}`).join(" · ") : "";
  return <div className={"msg " + m.role}>
    <div className="who">{who}{streaming && <span className="pulse"> · {live?.status === "queued" ? "checking provider…" : "streaming"}</span>}
      {meta.provider === "mock" && <span className="tag">test provider</span>}</div>
    {text ? <Markdown text={text} /> : streaming && <p className="typing">Thinking…</p>}
    {!streaming && m.status !== "complete" && <p className="error" role="alert">
      {meta.error_message ?? (m.status === "cancelled" ? "Stopped." : "The response failed.")}</p>}
    {meta.plan_error && <p className="warn">Plan rejected by validation: {meta.plan_error}. Nothing was saved.</p>}
    {meta.plan_ignored && <p className="warn">{meta.plan_ignored}.</p>}
    {!!meta.sources?.length && <div className="sources" aria-label="Sources">
      {meta.sources.map(s => <span key={s.id} className="source" title={`${s.source} · ${s.digest.slice(0, 12)} · ${s.authority}`}>
        <b>{s.id}</b> {s.source}{s.heading && s.heading !== s.source ? " · " + s.heading.replace(/^#+\s*/, "") : ""}
        <span className="kind">{s.kind === "instructions" ? "instructions" : s.authority}</span></span>)}
    </div>}
    {version && plan && <PlanCard key={plan.id + ":" + plan.current_version} plan={plan} version={version}
      changes={meta.plan?.changes ?? null} team={team} onApprove={onApprove} planning={planning} busy={busy} exec={exec} />}
    {(usage || meta.context) && <div className="usage">
      {usage && <span>{usage}</span>}
      {meta.context && <span>context {meta.context.characters.toLocaleString()} chars · {meta.context.sources} sources · {meta.context.history_turns} prior turns</span>}
    </div>}
  </div>;
}

function PlanCard({ plan, version, changes, team, onApprove, planning, busy, exec }: {
  plan: Plan; version: Version; changes: Changes; team: Record<string, Member>;
  onApprove: ApprovePlan; planning: boolean; busy: boolean; exec?: Exec }) {
  const [drafts, setDrafts] = useState(new Map<string, AssignmentChoice>());
  const [approvalError, setApprovalError] = useState<{ keys: string[]; detail: string }>();
  const [announcement, announce] = useState("");
  const executable = new Set(plan.executable_roles ?? []);
  const current = version.version === plan.current_version;
  const body = version.body;
  const allowedProviders = plan.allowed_providers;
  const changed = new Map<string, AssignmentChoice>();
  for (const task of body.tasks) {
    const assignment = task.assignment;
    const draft = drafts.get(task.key);
    if (current && allowedProviders && assignment?.editable && assignment.source !== "binding" && draft
        && (draft.provider !== assignment.provider || draft.model !== assignment.model)) {
      changed.set(task.key, draft);
    }
  }

  function editAssignment(key: string, draft?: AssignmentChoice) {
    setDrafts(previous => {
      const next = new Map(previous);
      if (draft) next.set(key, draft);
      else next.delete(key);
      return next;
    });
    if (approvalError?.keys.includes(key)) setApprovalError(undefined);
  }

  async function submit(target?: string, run = false) {
    const submitted = target === undefined ? changed : new Map([...changed].filter(([key]) => key === target));
    if (allowedProviders && [...submitted.values()].some(draft => assignmentProblem(draft, allowedProviders))) return;

    // Batch error details do not always identify a task. Show them on the affected rows.
    const errorKeys = allowedProviders ? body.tasks.filter(task => task.assignment &&
      (target === undefined ? (changed.size ? changed.has(task.key) : status(task.key) !== "approved") : task.key === target))
      .map(task => task.key) : [];
    setApprovalError(undefined);
    announce("");
    const choice = target === undefined ? undefined : submitted.get(target);
    const result = await onApprove(target === undefined
      ? { version: version.version, run, ...(submitted.size ? { assignments: Object.fromEntries(submitted) } : {}) }
      : { version: version.version, target, ...(choice ? { assignment: choice } : {}) }, errorKeys.length > 0);
    if (!result.approved) {
      if (result.detail) setApprovalError({ keys: errorKeys, detail: result.detail });
      return;
    }
    if (target === undefined) setDrafts(new Map());
    else editAssignment(target);
    if (submitted.size) {
      const titles = body.tasks.filter(task => submitted.has(task.key)).map(task => task.title);
      announce(`Assignment changes approved for ${titles.join(", ")}.`);
    }
  }
  const status = (key: string) => current ? plan.approvals[key] ?? "pending" : "superseded";
  const byRole = new Map<string, Task[]>();
  body.tasks.forEach(t => byRole.set(t.role, [...(byRole.get(t.role) ?? []), t]));
  const mark = (key: string) => !changes || version.version === 1 ? ""
    : changes.added.includes(key) ? "added"
    : changes.modified.includes(key) ? "modified" : changes.affected?.includes(key) ? "affected" : "";
  return <div className={"plan" + (current ? "" : " old")} aria-label={"Development plan version " + version.version}>
    <div className="plan-head">
      <span className="tag">Development plan · v{version.version}</span>
      {!current && <span className="tag muted">superseded by v{plan.current_version}</span>}
      <span className={"tag" + (plan.execution_enabled ? "" : " off")}>{plan.execution_enabled ? "Execution in disposable workspaces" : "Execution disabled"}</span>
    </div>
    <h4>{body.objective}</h4>
    {changes && version.version > 1 && <p className="delta">
      {changes.modified.length > 0 && <>Revised {changes.modified.join(", ")}. </>}
      {changes.added.length > 0 && <>Added {changes.added.join(", ")}. </>}
      {changes.removed.length > 0 && <>Removed {changes.removed.join(", ")}. </>}
      {changes.unchanged.length > 0 && <>Preserved {changes.unchanged.join(", ")}. </>}
      {!!changes.invalidated_approvals?.length && <b>Approvals invalidated: {changes.invalidated_approvals.join(", ")}.</b>}
    </p>}
    <div className="agents" aria-label="Agent assignments">
      {[...byRole].map(([role, tasks]) => <div key={role} className="agent">
        <strong>{team[role]?.name ?? role}</strong>
        <small>{tasks.length} task{tasks.length > 1 ? "s" : ""} · {team[role]?.preferred_provider ?? "?"} · {executable.has(role) ? "can execute" : "execution disabled"}</small>
      </div>)}
    </div>
    <div className="tasks">
      {body.tasks.map(t => <details key={t.key} className={"task " + mark(t.key)} open={!!mark(t.key) || body.tasks.length <= 3}>
        <summary>
          <span className="role">{team[t.role]?.name ?? t.role}</span>
          <span className="title">{t.title}</span>
          {mark(t.key) && <span className="tag">{mark(t.key)}</span>}
          <span className={"state " + status(t.key)}>{status(t.key)}</span>
          {allowedProviders && t.assignment && <AssignmentSummary assignment={t.assignment}
            error={approvalError?.keys.includes(t.key) ? approvalError.detail : undefined} />}
        </summary>
        <p>{t.description}</p>
        {t.dependencies.length > 0 && <p className="deps">After {t.dependencies.join(", ")}</p>}
        <List title="Deliverables" items={t.deliverables} />
        <List title="Acceptance criteria" items={t.acceptance} />
        <List title="Validation" items={t.validation} />
        {!!t.write_scope?.length && <List title="Write scope" items={t.write_scope} />}
        {!!t.read_hints?.length && <List title="Reads" items={t.read_hints} />}
        {current && planning && allowedProviders && t.assignment &&
          <Assignment title={t.title} assignment={t.assignment} allowedProviders={allowedProviders}
            draft={drafts.get(t.key)} disabled={busy} onChange={draft => editAssignment(t.key, draft)} />}
        {current && planning && (status(t.key) !== "approved" || changed.has(t.key)) &&
          <button className="ghost" disabled={busy} onClick={() => void submit(t.key)}>Approve task</button>}
      </details>)}
    </div>
    <List title="Unresolved decisions" items={body.unresolved_decisions} />
    <List title="Required approvals" items={[...plan.mandatory_approvals, ...body.required_approvals]} />
    {current && planning && <div className="plan-foot">
      <span className={"state " + status("plan")}>Plan {status("plan")}</span>
      {status("plan") !== "approved" && <button className="ghost" disabled={busy} onClick={() => void submit("plan")}>Approve plan v{version.version}</button>}
      {changed.size > 0 || body.tasks.some(t => status(t.key) !== "approved") || status("plan") !== "approved"
        ? plan.execution_enabled && exec
          ? <button className="primary" disabled={busy} onClick={() => void submit(undefined, true)}>Approve all and run</button>
          : <button className="ghost" disabled={busy} onClick={() => void submit()}>Approve plan and all tasks</button>
        : null}
      <small>{plan.execution_enabled ? "Approvals are bound to this content, base revision, policy and profiles."
        : "Approval records intent only. Nothing is scheduled or executed."}</small>
    </div>}
    {current && planning && allowedProviders && <div role="status">{announcement}</div>}
    {current && exec && plan.execution_enabled && <PlanActivity projectId={exec.projectId}
      conversationId={exec.conversationId} version={version.version} enabled
      approved={status("plan") === "approved"} onChange={exec.refresh} />}
  </div>;
}

function List({ title, items }: { title: string; items: string[] }) {
  if (!items.length) return null;
  return <div className="list"><small>{title}</small><ul>{items.map((x, i) => <li key={i}>{x}</li>)}</ul></div>;
}

function Team({ team }: { team: Record<string, Member> }) {
  return <div className="team">
    <small>Registered specialists. Profiles describe capabilities; none can execute.</small>
    {Object.entries(team).map(([key, p]) => <details key={key}><summary>{p.name}</summary>
      <p>{p.mission}</p><small>{key} · preferred provider {p.preferred_provider} · execution disabled</small></details>)}
  </div>;
}

type Hit = { source: string; heading: string; authority: string; digest: string; excerpt: string; labels: string[] };
function Knowledge({ base }: { base: string }) {
  const [term, change] = useState("");
  const [query, run] = useState("");
  const search = useQuery({
    queryKey: [base, "knowledge", query], enabled: !!query, retry: false, gcTime: 0,
    queryFn: () => api<{ configured: number; skipped: number; results: Hit[] }>(
      base + "/knowledge/search", "POST", { title: query }),
  });
  return <div className="knowledge">
    <form onSubmit={e => {
      e.preventDefault();
      if (query === term.trim()) void search.refetch();
      else run(term.trim());
    }}>
      <input aria-label="Search Markdown" placeholder="Search approved Markdown" maxLength={120}
        value={term} onChange={e => change(e.target.value)} />
      <button disabled={search.isFetching || !term.trim()}>Search</button>
    </form>
    {search.isFetching ? <small>Checking sources…</small> : search.isError ? <small>Search unavailable</small>
      : search.data && <>
        <small>{search.data.configured ? search.data.results.length + " matches · " + search.data.skipped + " skipped" : "No approved sources"}</small>
        {search.data.results.map((hit, i) => <div key={i} className="hit">
          <strong>{hit.heading}</strong>
          <small>{hit.source} · {hit.digest.slice(0, 10)} · {hit.authority} {hit.labels.join(" ")}</small>
          <p>{hit.excerpt}</p>
        </div>)}
      </>}
  </div>;
}
