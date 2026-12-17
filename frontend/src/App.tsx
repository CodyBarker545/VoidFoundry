import { useState } from "react";
import Chat from "./Chat";
import Projects from "./Projects";
import { ReadinessPanel } from "./projects/ReadinessPanel";
import { ValidationPage } from "./Validation";
import { AnalyticsPage } from "./Analytics";
import { SettingsPage } from "./Settings";
import { KnowledgePage } from "./Knowledge";
import { ChangesPage, TasksPage } from "./Execution";
import { useQuery } from "@tanstack/react-query";
import {
  LayoutDashboard,
  MessagesSquare,
  Users,
  Layers,
  FolderOpen,
  Box,
  GitBranch,
  ShieldCheck,
  BookOpen,
  ChartColumn,
  Settings,
  RefreshCw,
  ChevronRight,
  ChevronDown,
  Terminal,
  Orbit,
  CodeXml,
  ScanSearch,
  Database,
  Hexagon,
  FlaskConical,
  Asterisk,
  LockKeyhole,
} from "lucide-react";

const nav = [
  ["Overview", LayoutDashboard],
  ["Main Chat", MessagesSquare],
  ["Agents", Users],
  ["Tasks", Layers],
  ["Projects", FolderOpen],
  ["Assets", Box],
  ["Changes", GitBranch],
  ["Validation", ShieldCheck],
  ["Knowledge", BookOpen],
  ["Analytics", ChartColumn],
  ["Settings", Settings],
] as const;
type Agent = {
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
type Project = {
  id: string;
  name: string;
  path: string;
  default: boolean;
  execution_enabled: boolean;
  description: string;
  technologies: string[];
  specialties: string[];
};
type Provider = {
  name: string;
  version: string | null;
  auth: string;
  available: boolean;
  capabilities: string[];
};
const names: Record<string, string> = {
  codex: "Codex CLI",
  claude: "Claude Code",
  mock: "Mock",
};
function useData<T>(key: string, interval: number | false = false) {
  return useQuery({
    queryKey: [key],
    queryFn: async (): Promise<T> => {
      const r = await fetch("/api/" + key, { headers: { "X-Void-Foundry": "local" } });
      if (!r.ok) throw Error();
      return r.json();
    },
    retry: false,
    refetchInterval: interval,
    refetchOnWindowFocus: false,
  });
}
function Mesh() {
  return (
    <svg
      aria-hidden="true"
      className="mesh"
      viewBox="0 0 600 180"
      preserveAspectRatio="none"
    >
      {Array.from({ length: 54 }, (_, i) => {
        const y = i * 3;
        return (
          <path
            key={i}
            d={`M0 ${129 + y * 0.52} C145 ${157 - y * 0.4} 165 ${-85 + y * 1.8} 294 ${57 + y * 0.73} S470 ${164 - y * 1.5} 610 ${-38 + y * 1.4}`}
            fill="none"
            stroke={i % 5 === 0 ? "#d0b6ff" : "#ac81f4"}
            strokeWidth=".85"
            opacity={0.86 - i * 0.01}
          />
        );
      })}
    </svg>
  );
}
export default function App() {
  const [requested, set] = useState(""),
    [open, toggle] = useState("");
  const [taskRun, setTaskRun] = useState("");
  const health = useData<{ status: string; database: string }>("health", 15000);
  const workspace = useData<{ agents: Agent[]; projects: Project[]; chat_available?: boolean }>(
    "workspace",
  );
  const providers = useData<Provider[]>("providers");
  const page = requested || (workspace.data?.chat_available ? "Main Chat" : "Overview");
  const [selection, selectProject] = useState(() => localStorage.getItem("vf.project") ?? "");
  const projects = workspace.data?.projects ?? [];
  const active =
    projects.find((p) => p.id === selection) ?? projects.find((p) => p.default);
  const overview = page === "Overview",
    online = health.data?.status === "online" && !health.isError;
  const busy = [health, workspace, providers].some((q) => q.isFetching);
  return (
    <div className="shell">
      <aside>
        <div className="brand">
          <svg width="36" height="36" viewBox="0 0 36 36" fill="#ba96ff">
            <path d="M0 4h8l10 18L28 4h8L18 36z" />
            <path d="M12 4h12l-6 11z" />
          </svg>
          <div>
            Void Foundry<small>Nullspace Studios</small>
          </div>
        </div>
        <nav>
          {nav.map(([label, Icon], i) => {
            const planned = !["Overview", "Projects", "Agents", "Settings"].includes(label)
              && !(["Main Chat", "Tasks", "Changes", "Validation", "Analytics", "Knowledge"].includes(label) && workspace.data?.chat_available && active);
            return (
              <div key={label}>
                {[0, 4, 8].includes(i) && (
                  <h4>
                    {i === 0 ? "Workspace" : i === 4 ? "Development" : "System"}
                  </h4>
                )}
                <button
                  disabled={planned}
                  aria-current={page === label ? "page" : undefined}
                  onClick={() => { setTaskRun(""); set(label); }}
                >
                  <Icon />
                  {label}
                  {planned && <small>Planned</small>}
                </button>
              </div>
            );
          })}
        </nav>
        <footer>
          <LockKeyhole /> Local workspace
        </footer>
      </aside>
      <main>
        <header>
          <span className="flex items-center gap-3">
            <Layers /> Workspace <ChevronRight />
            {page}
          </span>
          {active && (
            <select
              className="project-picker"
              aria-label="Active project"
              value={active.id}
              onChange={(event) => {
                localStorage.setItem("vf.project", event.target.value);
                selectProject(event.target.value);
                setTaskRun("");
              }}
            >
              {projects.map((p) => (
                <option key={p.path} value={p.id}>
                  {p.name}
                </option>
              ))}
            </select>
          )}
          <span className="flex items-center gap-4">
            <span>
              <i className={online ? "ok" : ""} />
              {health.isPending
                ? "Connecting"
                : online
                  ? "Backend online"
                  : "Backend offline"}
            </span>
            <button
              title="Refresh status"
              disabled={busy}
              onClick={() =>
                [health, workspace, providers].forEach((q) => q.refetch())
              }
            >
              <RefreshCw className={busy ? "animate-spin" : ""} />
            </button>
          </span>
        </header>
        <article>
          <h1>{page}</h1>
          {workspace.isError ? (
            <p role="alert">
              Workspace unavailable. Check the local backend and refresh.
            </p>
          ) : (
            <>
              {page === "Main Chat" && active && <Chat key={active.id} project={active} />}
              {page === "Tasks" && active && <TasksPage key={active.id} projectId={active.id} initialRunId={taskRun} />}
              {page === "Validation" && active && <ValidationPage key={active.id} projectId={active.id} />}
              {page === "Analytics" && active && <AnalyticsPage key={active.id} projectId={active.id} />}
              {page === "Knowledge" && active && <KnowledgePage key={active.id} projectId={active.id} />}
              {page === "Settings" && <SettingsPage key={active?.id ?? ""} projectId={active?.id} />}
              {page === "Changes" && active && <ChangesPage key={active.id} projectId={active.id} onReviewRun={id => {
                setTaskRun(id);
                set("Tasks");
              }} />}
              {page === "Projects" && active && <ReadinessPanel key={`readiness-${active.id}`} project={active} />}
              {page === "Projects" && active && workspace.data?.chat_available &&
                <Projects key={active.id} project={active} select={id => {
                  localStorage.setItem("vf.project", id);
                  selectProject(id);
                  void workspace.refetch();
                }} />}
              {(overview || (page === "Projects" && !workspace.data?.chat_available)) &&
                projects
                  .filter((p) => !overview || p === active)
                  .map((p) => (
                    <section key={p.path} className="hero">
                      <Mesh />
                      <div className="relative">
                        <h4>
                          <FolderOpen />
                          {p === active ? "Active project" : "Project"}
                          {p.default && " · Default"}
                        </h4>
                        <h2>{p.name}</h2>
                        <code>{p.path}</code>
                        {!overview && (
                          <div className="mt-4 text-sm text-zinc-300">
                            <p>{p.description}</p>
                            <p className="mt-2">{p.technologies.join(" · ")}</p>
                            <p className="mt-2">
                              Specialties · {p.specialties.join(" · ")}
                            </p>
                          </div>
                        )}
                        <div className="mt-5 flex gap-5 text-xs text-zinc-300">
                          {(overview || p !== active) && <span>
                            <LockKeyhole />{" "}
                            {p.execution_enabled === false
                              ? "Execution disabled"
                              : "Execution unavailable"}
                          </span>}
                          {online && (
                            <span>
                              <Database /> SQLite {health.data?.database}
                            </span>
                          )}
                        </div>
                      </div>
                    </section>
                  ))}
              {overview && (
                <>
                  <h3>Providers</h3>
                  {providers.isError ? (
                    <p role="alert">Provider checks unavailable</p>
                  ) : providers.isPending ? (
                    <p>Checking local providers…</p>
                  ) : (
                    <div className="cards">
                      {[...providers.data]
                        .sort(
                          (a, b) =>
                            ["codex", "claude", "mock"].indexOf(a.name) -
                            ["codex", "claude", "mock"].indexOf(b.name),
                        )
                        .map((p) => {
                          const Icon =
                            p.name === "mock"
                              ? FlaskConical
                              : p.name === "codex"
                                ? Terminal
                                : Asterisk;
                          return (
                            <section key={p.name}>
                              <div className="flex items-center gap-3">
                                <b className={p.name}>
                                  <Icon />
                                </b>
                                <strong>{names[p.name]}</strong>
                                <i
                                  className={p.available ? "ok" : ""}
                                  title={
                                    p.available ? "Available" : "Unavailable"
                                  }
                                />
                              </div>
                              <div className="mt-4 flex justify-between text-xs">
                                <code>
                                  {!p.available
                                    ? "Unavailable"
                                    : p.version
                                      ? "v" + p.version
                                      : "Built-in"}
                                </code>
                                <span
                                  className={
                                    p.auth === "signed out"
                                      ? "text-amber-300"
                                      : "text-zinc-300"
                                  }
                                >
                                  {p.auth === "not required"
                                    ? "No auth required"
                                    : p.auth === "unknown"
                                      ? "Auth unknown"
                                      : p.auth === "signed in"
                                        ? "Signed in"
                                        : "Signed out"}
                                </span>
                              </div>
                            </section>
                          );
                        })}
                    </div>
                  )}
                </>
              )}
              {(overview || page === "Agents") && (
                <>
                  <h3>Agent registry</h3>
                  <section>
                    {workspace.data?.agents.map((a, i) => {
                      const Icon = [Orbit, CodeXml, ScanSearch][i] || Hexagon;
                      return (
                        <div key={a.role} className="row">
                          <button
                            aria-expanded={open === a.role}
                            onClick={() =>
                              toggle(open === a.role ? "" : a.role)
                            }
                          >
                            <b>
                              <Icon />
                            </b>
                            <div>
                              <strong>{a.name}</strong>
                              <small>{a.description}</small>
                            </div>
                            <span>{names[a.provider]}</span>
                            <span>{a.enabled ? a.access : "Disabled"}</span>
                            {open === a.role ? (
                              <ChevronDown />
                            ) : (
                              <ChevronRight />
                            )}
                          </button>
                          {open === a.role && (
                            <div className="detail">
                              {a.instructions}
                              <br />
                              Model {a.model ?? "default"} · Timeout {a.timeout}
                              s · {a.scope} only · {a.corrections} retries ·{" "}
                              {a.tools.length} tools ·{" "}
                              {a.approval ? "Approval required" : "No approval"}
                            </div>
                          )}
                        </div>
                      );
                    })}
                  </section>
                </>
              )}
            </>
          )}
        </article>
      </main>
    </div>
  );
}
