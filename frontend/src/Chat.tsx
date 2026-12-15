import { useState } from "react";
import { useQuery } from "@tanstack/react-query";
import "./chat.css";

type Project = { id: string; name: string; path: string };
type Thread = { id: string; title: string; archived: boolean; revision: number };
type Directory = {
  team: Record<string, { name: string; mission: string }>;
  conversations: Thread[];
};
type Message = {
  id: string;
  request: { text: string; mode: string; workflow?: string; agent?: string };
  route: string;
  proposal?: { tasks: { key: string; role: string; acceptance: string[]; dependencies: string[] }[] };
};

async function api<T>(url: string, method = "GET", data?: unknown): Promise<T> {
  const response = await fetch(url, {
    method, headers: { "X-Void-Foundry": "local", "Content-Type": "application/json" },
    body: JSON.stringify(data), cache: "no-store",
  });
  if (!response.ok) throw Error(String(response.status));
  return response.json();
}

export default function Chat({ project }: { project: Project }) {
  const base = "/api/projects/" + project.id + "/chat";
  const [id, choose] = useState("");
  const [filter, search] = useState("");
  const [archived, showArchived] = useState(false);
  const [busy, lock] = useState(false);
  const [error, report] = useState("");
  const [text, compose] = useState("");
  const [mode, select] = useState("Auto");
  const [workflow, template] = useState("");
  const [agent, assign] = useState("");
  const directory = useQuery({ queryKey: [base], queryFn: () => api<Directory>(base), retry: false });
  const url = base + "/" + id;
  const history = useQuery({ queryKey: [url], enabled: !!id, retry: false,
    queryFn: () => api<Thread & { messages: Message[] }>(url) });
  const row = history.data;
  const team = Object.entries(directory.data?.team ?? {});
  function switchTo(value: string) {
    choose(value);
    compose("");
    report("");
    select("Auto");
    template("");
    assign("");
  }
  async function save(action: "create" | "edit" | "append", payload: object) {
    lock(true);
    report("");
    try {
      const next = action === "create" ? await api<Thread>(base, "POST", payload)
        : await api<Thread>(url, action === "edit" ? "PATCH" : "POST", { ...payload, revision: row?.revision });
      if (action === "create") { search(""); showArchived(false); switchTo(next.id); }
      else {
        if (action === "append") compose("");
        await history.refetch();
        if (next.archived !== archived) switchTo("");
      }
      await directory.refetch();
    } catch (e) {
      report(String(e).includes("409") ? "Conversation changed. Reload and review before saving." : "Could not save. Check the conversation and retry.");
    } finally { lock(false); }
  }
  function title(create: boolean) {
    const value = window.prompt("Conversation title", create ? "" : row?.title)?.trim();
    if (value && value.length <= 120) void save(create ? "create" : "edit", { title: value });
    else if (value) report("Use a title of 120 characters or fewer.");
  }
  return <div className="chat">
    <div className="context"><strong>{project.name}</strong> · Local history only · Execution disabled
      <small>{project.path}</small></div>
    <div className="library">
      <button className="primary" disabled={busy} onClick={() => title(true)}>＋ New conversation</button>
      <input aria-label="Search conversations" placeholder="Search titles" value={filter} onChange={e => search(e.target.value)} />
      <label><input type="checkbox" disabled={busy} checked={archived} onChange={e => {showArchived(e.target.checked); switchTo("");}} /> Archived</label>
      {directory.isPending && <p>Loading conversations…</p>}
      {directory.data?.conversations.filter(t => t.archived === archived && t.title.toLowerCase().includes(filter.toLowerCase()))
        .map(t => <button key={t.id} disabled={busy} aria-pressed={id === t.id} onClick={() => switchTo(t.id)}>{t.title}</button>)}
      <Knowledge base={base} />
      <details><summary>Project team · {team.length}</summary>
        {team.map(([key,p]) => <details key={key}><summary>{p.name}</summary><small>{p.mission}</small></details>)}
      </details>
    </div>
    <section>
      {(error || directory.isError || history.isError) && <p role="alert">{error || "History unavailable."}
        <button onClick={() => {report(""); void directory.refetch(); if (id) void history.refetch();}}>Reload</button></p>}
      {!id ? <p>Open a conversation or create one to record a project objective.</p> : !row ? <p>Loading history…</p> : <>
        <div className="actions"><strong>{row.title}</strong>
          <button disabled={busy} onClick={() => title(false)}>Rename</button>
          <button disabled={busy} onClick={() => save("edit",{archived: !archived})}>{archived ? "Restore" : "Archive"}</button>
        </div>
        {row.messages.map(m => <div className="turn" key={m.id}>
          <small>{m.request.workflow || m.request.mode} {m.request.agent} · {m.route}</small>
          <p>{m.request.text}</p>
          {m.proposal && <details open><summary>Draft plan · awaiting review</summary>
            {m.proposal.tasks.map(t => <div key={t.key}><strong>{t.role}</strong> {t.dependencies.length ? "after " + t.dependencies.join(", ") : ""}
              <small>{t.acceptance.join(" · ")}</small></div>)}</details>}
        </div>)}
        {!row.archived && <form onSubmit={e => {e.preventDefault(); void save("append", { text, mode,
          agent: mode === "Direct Agent" ? agent : null, workflow: mode === "Auto" ? workflow || null : null });}}>
          <textarea disabled={busy} aria-label="Project objective" maxLength={8000} rows={4}
            placeholder="Describe your objective…" value={text} onChange={e => compose(e.target.value)} />
          <div className="actions">
            <select aria-label="Mode" value={mode} onChange={e => select(e.target.value)}>
              {["Auto","Direct Agent","Direct Codex","Direct Claude","Planning Only","Review Only"].map(m => <option key={m}>{m}</option>)}
            </select>
            {mode === "Auto" && <select aria-label="Workflow" value={workflow} onChange={e => template(e.target.value)}>
              <option value="">Conversation</option>{["Feature","Bug fix","Refactor","Independent review"].map(w => <option key={w}>{w}</option>)}</select>}
            {mode === "Direct Agent" && <select required aria-label="Agent" value={agent} onChange={e => assign(e.target.value)}>
              <option value="">Choose agent</option>{team.map(([key,p]) => <option key={key} value={key}>{p.name}</option>)}</select>}
            <button className="primary" disabled={busy || !text.trim()}>Save message</button>
          </div>
          <small>Stored locally in plain text. Omit secrets. No model will receive this message.</small>
        </form>}
      </>}
    </section>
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
  return <details><summary>Project knowledge</summary>
    <form onSubmit={e => {
      e.preventDefault();
      if (query === term.trim()) void search.refetch();
      else run(term.trim());
    }}>
      <input aria-label="Search Markdown" placeholder="Search Markdown" maxLength={120}
        value={term} onChange={e => change(e.target.value)} />
      <button disabled={search.isFetching || !term.trim()}>Search</button>
    </form>
    {search.isFetching ? <small>Checking sources…</small> : search.isError ? <small>Search unavailable</small>
      : search.data && <>
        <small>{search.data.configured ? search.data.results.length + " matches · " + search.data.skipped + " skipped" : "No approved sources"}</small>
        {search.data.results.map((hit, i) => <div key={i}>
          <strong>{hit.heading}</strong>
          <small>{hit.source} · {hit.digest.slice(0, 10)} · {hit.authority} {hit.labels.join(" ")}</small>
          <p>{hit.excerpt}</p>
        </div>)}
      </>}
  </details>;
}
