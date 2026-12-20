import { useState } from "react";
import Projects from "./Projects";
import { ReadinessPanel } from "./projects/ReadinessPanel";
import { AddProject, type AddMode } from "./projects/AddProject";
import { ValidationPage } from "./Validation";
import { AnalyticsPage } from "./Analytics";
import { SettingsPage } from "./Settings";
import { KnowledgePage } from "./Knowledge";
import { ChangesPage, TasksPage } from "./Execution";
import { useQuery } from "@tanstack/react-query";
import { SessionScreen } from "./shell/SessionScreen";
import "./shell/shell.css";
import {
  Layers,
  FolderOpen,
  GitBranch,
  ShieldCheck,
  BookOpen,
  ChartColumn,
  Settings,
  RefreshCw,
  ChevronRight,
  Database,
  LockKeyhole,
  Terminal as SessionsIcon,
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
// The retired pages (Overview, Main Chat, Agents, Tasks, Assets) were archived in T-DIR-9a: see src/archive/README.md.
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
  const [menuOpen, setMenuOpen] = useState(false);
  const [taskRun, setTaskRun] = useState("");
  const [adding, setAdding] = useState<AddMode | null>(null);
  const health = useData<{ status: string; database: string }>("health", 15000);
  const workspace = useData<{ projects: Project[]; chat_available?: boolean }>(
    "workspace",
  );
  const providers = useData<unknown>("providers");
  const page = requested || (workspace.data?.chat_available && workspace.data.projects.length ? "Sessions" : "Projects");
  const [selection, selectProject] = useState(() => localStorage.getItem("vf.project") ?? "");
  const projects = workspace.data?.projects ?? [];
  const active =
    projects.find((p) => p.id === selection) ?? projects.find((p) => p.default);
  const rail = page === "Sessions" && !menuOpen;
  const online = health.data?.status === "online" && !health.isError;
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
          {nav.map(([label, Icon]) => {
            const planned = !["Projects", "Settings"].includes(label) && !(workspace.data?.chat_available && active);
            return (
              <div key={label}>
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
            <button type="button" onClick={() => setAdding("link")}>New project</button>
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
              {page === "Projects" && !workspace.data?.chat_available &&
                projects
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
                        <div className="hero-details">
                            <p>{p.description}</p>
                            <p>{p.technologies.join(" · ")}</p>
                            <p>
                              Specialties · {p.specialties.join(" · ")}
                            </p>
                        </div>
                        <div className="hero-meta">
                          {p !== active && <span>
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
