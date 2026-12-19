import { useState } from "react";
import Chat from "./Chat";
import Projects from "./Projects";
import { ReadinessPanel } from "./projects/ReadinessPanel";
import { AddProject, type AddMode } from "./projects/AddProject";
import { ValidationPage } from "./Validation";
import { AnalyticsPage } from "./Analytics";
import { SettingsPage } from "./Settings";
import { KnowledgePage } from "./Knowledge";
import { AgentsPage, type Agent } from "./agents/AgentsPage";
import { ChangesPage, TasksPage } from "./Execution";
import { useQuery } from "@tanstack/react-query";
import { SessionScreen } from "./shell/SessionScreen";
import "./shell/shell.css";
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
  Terminal,
  Database,
  FlaskConical,
  Asterisk,
  LockKeyhole,
  Terminal as SessionsIcon,
  History,
  PanelLeftOpen,
  PanelLeftClose,
} from "lucide-react";

const nav = [
  ["Sessions", SessionsIcon],
  ["Projects", FolderOpen],
  ["Changes", GitBranch],
  ["Validation", ShieldCheck],
  ["Knowledge", BookOpen],
  ["Analytics", ChartColumn],
  ["Settings", Settings],
] as const;
// Retired from the main menu, kept reachable until they are archived (T-DIR-9).
const older = [
  ["Overview", LayoutDashboard],
  ["Main Chat", MessagesSquare],
  ["Agents", Users],
  ["Tasks", Layers],
  ["Assets", Box],
] as const;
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
  const [olderOpen, setOlderOpen] = useState(false);
  const [menuOpen, setMenuOpen] = useState(false);
  const [taskRun, setTaskRun] = useState("");
  const [adding, setAdding] = useState<AddMode | null>(null);
  const health = useData<{ status: string; database: string }>("health", 15000);
  const workspace = useData<{ agents: Agent[]; projects: Project[]; chat_available?: boolean }>(
    "workspace",
  );
  const providers = useData<Provider[]>("providers");
  const page = requested || (workspace.data?.chat_available && workspace.data.projects.length ? "Sessions" : "Overview");
  const [selection, selectProject] = useState(() => localStorage.getItem("vf.project") ?? "");
  const projects = workspace.data?.projects ?? [];
  const active =
    projects.find((p) => p.id === selection) ?? projects.find((p) => p.default);
  const rail = page === "Sessions" && !menuOpen;
  const overview = page === "Overview",
    online = health.data?.status === "online" && !health.isError;
  const busy = [health, workspace, providers].some((q) => q.isFetching);
  return (
    <div className={rail ? "shell rail" : "shell"}>
      <aside>
        <div className="brand">
          <svg className="brand-mark" aria-hidden="true" width="32" height="32" viewBox="0 0 36 36" fill="#ba96ff">
            <path d="M0 4h8l10 18L28 4h8L18 36z" />
            <path d="M12 4h12l-6 11z" />
          </svg>
          <div>
            Void Foundry<small>Nullspace Studios</small>
          </div>
        </div>
        <nav>
          {[...nav, ...(olderOpen ? older : [])].map(([label, Icon]) => {
            const planned = !["Overview", "Projects", "Agents", "Settings"].includes(label)
              && !(["Sessions", "Main Chat", "Tasks", "Changes", "Validation", "Analytics", "Knowledge"].includes(label) && workspace.data?.chat_available && active);
            const isOlder = older.some(([name]) => name === label);
            return (
              <div key={label} className={isOlder ? "older-item" : undefined}>
                {label === "Overview" && olderOpen && <h4>Older pages</h4>}
                <button
                  disabled={planned}
                  aria-current={page === label ? "page" : undefined}
                  {...(rail ? { "aria-label": label, title: label } : {})}
                  onClick={() => { setTaskRun(""); set(label); }}
                >
                  <Icon />
                  <span className="nav-label">{label}</span>
                  {planned && <small>Planned</small>}
                </button>
              </div>
            );
          })}
        </nav>
        <button className="older-toggle" {...(rail ? { "aria-label": "Older pages", title: "Older pages" } : {})} aria-expanded={olderOpen} onClick={() => setOlderOpen(v => !v)}>
          <History /> <span className="nav-label">Older pages</span>
        </button>
        {page === "Sessions" && <button className="menu-toggle" aria-label={menuOpen ? "Collapse menu" : "Expand menu"}
          title={menuOpen ? "Collapse menu" : "Expand menu"} onClick={() => setMenuOpen(v => !v)}>
          {menuOpen ? <PanelLeftClose /> : <PanelLeftOpen />} <span className="nav-label">{menuOpen ? "Collapse menu" : "Expand menu"}</span>
        </button>}
        <footer>
          <LockKeyhole /> Local workspace
        </footer>
      </aside>
      <main>
        <header className="topbar">
          <span className="crumbs">
            <Layers /> Workspace <ChevronRight />
            <span>{page}</span>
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
          <span className="add-project-buttons">
            <button type="button" onClick={() => setAdding("link")}>Link folder</button>
            <button type="button" onClick={() => setAdding("new")}>New project</button>
          </span>
          <span className="topbar-status">
            <span className="status-pill">
              <i className={online ? "dot ok" : "dot"} />
              {health.isPending
                ? "Connecting"
                : online
                  ? "Backend online"
                  : "Backend offline"}
            </span>
            <button
              className="icon-button"
              title="Refresh status"
              disabled={busy}
              onClick={() =>
                [health, workspace, providers].forEach((q) => q.refetch())
              }
            >
              <RefreshCw className={busy ? "spin" : ""} />
            </button>
          </span>
        </header>
        <article className={page === "Sessions" ? "wide" : undefined}>
          {page !== "Sessions" && <div className="page-header">
            <h1>{page}</h1>
          </div>}
          {workspace.isError ? (
            <p role="alert" className="error">
              Workspace unavailable. Check the local backend and refresh.
            </p>
          ) : (
            <>
              {page === "Sessions" && !active && <p className="muted">Select a project to see its sessions.</p>}
              {page === "Sessions" && active && <SessionScreen key={active.id} projectId={active.id} />}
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
                      <div className="hero-body">
                        <h4>
                          <FolderOpen />
                          {p === active ? "Active project" : "Project"}
                          {p.default && " · Default"}
                        </h4>
                        <h2>{p.name}</h2>
                        <code>{p.path}</code>
                        {!overview && (
                          <div className="hero-details">
                            <p>{p.description}</p>
                            <p>{p.technologies.join(" · ")}</p>
                            <p>
                              Specialties · {p.specialties.join(" · ")}
                            </p>
                          </div>
                        )}
                        <div className="hero-meta">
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
                    <p role="alert" className="error">Provider checks unavailable</p>
                  ) : providers.isPending ? (
                    <p className="muted">Checking local providers…</p>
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
                              <div className="card-head">
                                <b className={"icon-badge " + p.name}>
                                  <Icon />
                                </b>
                                <strong>{names[p.name]}</strong>
                                <i
                                  className={p.available ? "dot ok" : "dot"}
                                  title={
                                    p.available ? "Available" : "Unavailable"
                                  }
                                />
                              </div>
                              <div className="card-foot">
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
                                      ? "badge badge-warning"
                                      : "badge"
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
                <AgentsPage
                  agents={workspace.data?.agents ?? []}
                  projectId={active?.id}
                  full={page === "Agents"}
                />
              )}
            </>
          )}
        </article>
      </main>
      {adding && <AddProject initialMode={adding} onClose={() => setAdding(null)} onAdded={async id => {
        await workspace.refetch();
        localStorage.setItem("vf.project", id);
        selectProject(id);
        setTaskRun("");
      }} />}
    </div>
  );
}
