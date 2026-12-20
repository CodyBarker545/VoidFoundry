// ARCHIVED 2026-12-20 (T-DIR-9a). Not built, not tested. See ./README.md.
// This is the Overview page exactly as it was rendered inside App.tsx: the active project's hero card,
// the provider cards and the agent registry. Restoring it is a normal ticket (see README).
import { Asterisk, Database, FlaskConical, FolderOpen, LockKeyhole, Terminal } from "lucide-react";
import { AgentsPage, type Agent } from "../agents/AgentsPage";
import "./overview.css";

export type Project = {
  id: string;
  name: string;
  path: string;
  default: boolean;
  execution_enabled: boolean;
  description: string;
  technologies: string[];
  specialties: string[];
};
export type Provider = {
  name: string;
  version: string | null;
  auth: string;
  available: boolean;
  capabilities: string[];
};
const names: Record<string, string> = { codex: "Codex CLI", claude: "Claude Code", mock: "Mock" };

// Mesh was the hero card's background; it is still used by the live Projects fallback in App.tsx.
export function Overview({ active, online, database, providers, providersError, providersPending, agents, projectId, Mesh }: {
  active: Project | undefined;
  online: boolean;
  database?: string;
  providers: Provider[] | undefined;
  providersError: boolean;
  providersPending: boolean;
  agents: Agent[];
  projectId?: string;
  Mesh: () => JSX.Element;
}) {
  return (
    <>
      {active && (
        <section className="hero">
          <Mesh />
          <div className="hero-body">
            <h4>
              <FolderOpen />
              Active project{active.default && " · Default"}
            </h4>
            <h2>{active.name}</h2>
            <code>{active.path}</code>
            <div className="hero-meta">
              <span>
                <LockKeyhole /> {active.execution_enabled === false ? "Execution disabled" : "Execution unavailable"}
              </span>
              {online && (
                <span>
                  <Database /> SQLite {database}
                </span>
              )}
            </div>
          </div>
        </section>
      )}
      <h3>Providers</h3>
      {providersError ? (
        <p role="alert" className="error">Provider checks unavailable</p>
      ) : providersPending || !providers ? (
        <p className="muted">Checking local providers…</p>
      ) : (
        <div className="cards">
          {[...providers]
            .sort((a, b) => ["codex", "claude", "mock"].indexOf(a.name) - ["codex", "claude", "mock"].indexOf(b.name))
            .map((p) => {
              const Icon = p.name === "mock" ? FlaskConical : p.name === "codex" ? Terminal : Asterisk;
              return (
                <section key={p.name}>
                  <div className="card-head">
                    <b className={"icon-badge " + p.name}><Icon /></b>
                    <strong>{names[p.name]}</strong>
                    <i className={p.available ? "dot ok" : "dot"} title={p.available ? "Available" : "Unavailable"} />
                  </div>
                  <div className="card-foot">
                    <code>{!p.available ? "Unavailable" : p.version ? "v" + p.version : "Built-in"}</code>
                    <span className={p.auth === "signed out" ? "badge badge-warning" : "badge"}>
                      {p.auth === "not required" ? "No auth required"
                        : p.auth === "unknown" ? "Auth unknown"
                        : p.auth === "signed in" ? "Signed in" : "Signed out"}
                    </span>
                  </div>
                </section>
              );
            })}
        </div>
      )}
      <AgentsPage agents={agents} projectId={projectId} full={false} />
    </>
  );
}
