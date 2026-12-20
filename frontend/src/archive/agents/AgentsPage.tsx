import { useState } from "react";
import { useQuery } from "@tanstack/react-query";
import "./agents.css";
import { badge } from "../../validation/badge";
import { ChevronDown, ChevronRight, CodeXml, Hexagon, Lock, Orbit, ScanSearch } from "lucide-react";

export type Agent = {
  name: string;
  role: string;
  description: string;
  provider: string;
  enabled: boolean;
  access: string;
  timeout: number;
  instructions: string;
  approval: boolean;
  corrections: number;
  scope: string;
  model: string | null;
  tools: string[];
};
type Field = { field: string; value: unknown; authority: boolean };
type RegistryRole = { role: string; fields: Field[]; profile: { id: string; hash: string } | null;
  configuration: { id: string; hash: string } | null };
type Change = { field: string; change: string; before?: unknown; after?: unknown };
type Revision = { id: string; created_at: string; hash: string; created_by: string; changes: Change[] };
type TeamVersion = { version: number; created_at: string; status: string; decided_by: string | null;
  members: { role: string }[] };
const names: Record<string, string> = { codex: "Codex CLI", claude: "Claude Code", mock: "Mock" };
const icons = [Orbit, CodeXml, ScanSearch];

async function read<T>(path: string): Promise<T> {
  const r = await fetch(path, { headers: { "X-Void-Foundry": "local" } });
  if (!r.ok) throw Error();
  return r.json();
}

/* Hashes and lengths only: prompt text never reaches the page. */
function show(value: unknown): string {
  if (value === null || value === undefined) return "none";
  if (typeof value === "object") {
    const o = value as { length?: number; sha256?: string };
    if (typeof o.length === "number" && o.sha256) return `${o.length} chars, sha256 ${o.sha256.slice(0, 12)}`;
    return JSON.stringify(value);
  }
  return String(value);
}

function Revisions({ role }: { role: string }) {
  const q = useQuery({ queryKey: ["agent-revisions", role], retry: false, refetchOnWindowFocus: false,
    queryFn: () => read<{ revisions: Revision[] }>(`/api/agents/${encodeURIComponent(role)}/revisions`) });
  const items = q.data?.revisions;
  return (
    <section className="agents-revisions" aria-label={`Revisions of ${role}`}>
      <h4>Profile revisions</h4>
      {q.isError && <p className="error" role="alert">Revisions unavailable</p>}
      {items && items.length === 0 && <p className="muted">No profile revisions</p>}
      <ul>
        {items?.map((r) => (
          <li key={r.id}>
            <code>{r.hash.slice(0, 12)}</code> · {r.created_at} · {r.created_by}
            <ul>
              {r.changes.map((c) => (
                <li key={c.field}>
                  {c.field} {c.change}
                  {c.change === "changed" && `: ${show(c.before)} to ${show(c.after)}`}
                  {c.change === "added" && `: ${show(c.after)}`}
                </li>
              ))}
            </ul>
          </li>
        ))}
      </ul>
    </section>
  );
}

function TeamVersions({ projectId }: { projectId: string }) {
  const q = useQuery({ queryKey: ["team-versions", projectId], retry: false, refetchOnWindowFocus: false,
    queryFn: () => read<{ versions: TeamVersion[] }>(`/api/projects/${encodeURIComponent(projectId)}/team/versions`) });
  const versions = q.data?.versions;
  return (
    <>
      <h3 className="agents-team-title">Team versions</h3>
      <section className="agents-team" aria-label="Team versions">
        {q.isError && <p className="error" role="alert">Team versions unavailable</p>}
        {versions && versions.length === 0 && <p className="empty">No team versions</p>}
        {versions?.map((v) => (
          <div key={v.version} className="row">
            <div className="detail">
              <strong>Version {v.version}</strong> <span className={badge(v.status)}>{v.status}</span> · {v.created_at}
              {v.decided_by && <> · decided by {v.decided_by}</>}
              <br />
              <span>{v.members.map((m) => m.role).join(", ")}</span>
            </div>
          </div>
        ))}
      </section>
    </>
  );
}

/* Read only. `full` adds authority fields, revisions and team versions; the Overview keeps the list. */
export function AgentsPage({ agents, projectId, full }: { agents: Agent[]; projectId?: string; full: boolean }) {
  const [open, toggle] = useState("");
  const registry = useQuery({ queryKey: ["agent-registry"], enabled: full, retry: false,
    refetchOnWindowFocus: false, queryFn: () => read<{ agents: RegistryRole[] }>("/api/agents") });
  const detail = new Map((registry.data?.agents ?? []).map((a) => [a.role, a]));
  return (
    <>
      <h3 className="agents-registry-title">Agent registry</h3>
      <section className="agents-registry">
        {agents.map((a, i) => {
          const Icon = icons[i] || Hexagon;
          const extra = detail.get(a.role);
          return (
            <div key={a.role} className="row">
              <button aria-expanded={open === a.role} onClick={() => toggle(open === a.role ? "" : a.role)}>
                <b>
                  <Icon />
                </b>
                <div>
                  <strong>{a.name}</strong>
                  <small>{a.description}</small>
                </div>
                <span>{names[a.provider]}</span>
                <span>{a.enabled ? a.access : "Disabled"}</span>
                {open === a.role ? <ChevronDown /> : <ChevronRight />}
              </button>
              {open === a.role && (
                <div className="detail">
                  {a.instructions}
                  <br />
                  Model {a.model ?? "default"} · Timeout {a.timeout}s · {a.scope} only · {a.corrections} retries ·{" "}
                  {a.tools.length} tools · {a.approval ? "Approval required" : "No approval"}
                  {full && extra && (
                    <>
                      <ul className="agents-authority" aria-label={`Authority fields of ${a.role}`}>
                        {extra.fields
                          .filter((f) => f.authority)
                          .map((f) => (
                            <li key={f.field}>
                              <Lock aria-hidden="true" size={12} /> {f.field}: {show(f.value)} <small>(read-only)</small>
                            </li>
                          ))}
                      </ul>
                      {extra.configuration && <small>Configuration {extra.configuration.hash.slice(0, 12)}</small>}
                    </>
                  )}
                  {full && <Revisions role={a.role} />}
                </div>
              )}
            </div>
          );
        })}
      </section>
      {full && projectId && <TeamVersions projectId={projectId} />}
    </>
  );
}
