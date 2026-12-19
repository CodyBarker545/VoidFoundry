import { type FormEvent, useState } from "react";
import { useQuery } from "@tanstack/react-query";
import "./knowledge.css";

/* Search over the active project's approved knowledge. Search only; nothing is changed. Text-only rendering. */

type Hit = { source: string; heading?: string; excerpt?: string; score?: number; authority?: string; labels?: string[] };
type Result = { results: Hit[]; skipped?: unknown[]; configured?: number };

async function search(projectId: string, query: string): Promise<Result> {
  const response = await fetch(`/api/projects/${projectId}/chat/knowledge/search`, {
    method: "POST",
    headers: { "X-Void-Foundry": "local", "Content-Type": "application/json" },
    body: JSON.stringify({ title: query }),
  });
  if (!response.ok) throw new Error("unavailable");
  const body = await response.json();
  return { ...body, results: Array.isArray(body?.results) ? body.results : [] };
}

export function KnowledgePage({ projectId }: { projectId: string }) {
  const [draft, setDraft] = useState("");
  const [submitted, setSubmitted] = useState("");
  const query = useQuery({
    queryKey: ["knowledge", projectId, submitted], enabled: submitted !== "",
    queryFn: () => search(projectId, submitted), retry: false, refetchOnWindowFocus: false, staleTime: Infinity,
  });
  const submit = (event: FormEvent) => {
    event.preventDefault();
    const text = draft.trim().slice(0, 120);
    if (text) setSubmitted(text);
  };
  return <div className="knowledge-page">
    <form className="knowledge-search" onSubmit={submit} role="search">
      <input aria-label="Search knowledge" value={draft} maxLength={120} onChange={e => setDraft(e.target.value)} />
      <button type="submit" className="primary" disabled={!draft.trim()}>Search</button>
    </form>
    {!submitted ? <p className="empty">Search the approved knowledge for this project.</p>
      : query.isError ? <p className="error" role="alert">Search unavailable. <button onClick={() => void query.refetch()}>Retry</button></p>
      : !query.data ? <p className="muted" role="status">Searching…</p>
      : query.data.results.length === 0 ? <p className="empty">No results for "{submitted}".</p>
      : <ol className="knowledge-results" aria-label="Results">{query.data.results.map((hit, i) => <li key={`${hit.source}-${i}`}>
        <strong>{hit.source}</strong>{hit.heading ? <> · <span>{hit.heading}</span></> : null}
        {typeof hit.score === "number" ? <small> · score {hit.score}</small> : null}
        <p>{hit.excerpt ?? ""}</p></li>)}</ol>}
  </div>;
}
export default KnowledgePage;
