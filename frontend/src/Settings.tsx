import { useQuery } from "@tanstack/react-query";
import { display } from "./settings/redact";
import { AuditLog } from "./settings/AuditLog";
import { badge } from "./validation/badge";
import "./settings.css";

/* Read-only settings. No control here changes configuration; text-only rendering. */

type ReviewPolicy = {
  mode: "on" | "off";
  require_cross_provider: string[];
  cross_provider_lines: number;
  opt_out_reason: string | null;
  timeout: number;
  rules: Record<string, string>;
  review_all: boolean;
};
type Policy = Record<string, unknown> & { review_policy?: ReviewPolicy | null };
type Provider = { name: string; version: string | null; auth: string; available: boolean; capabilities?: string[] };
type ProviderOverview = {
  name: string;
  available: boolean;
  cli_version: string | null;
  verified_fixture_version: string | null;
  verified: boolean;
  default_model: string | null;
  projects_allowing: string[];
  last_failure: { at: string; category: string; message: string | null } | null;
  recent: { sessions: number; failed: number; usage_limited: number; since: string };
};
type ProvidersOverview = {
  providers: ProviderOverview[];
  budget: { limit: number | null; used: number; remaining: number | null };
  measured_at: string;
};
type Workspace = { projects?: { id: string; name: string }[]; agents?: unknown[] };

type ResourceItem = { kind: string; project_id: string | null; session_id: string | null; path_label: string;
  bytes: number; files: number; modified_at: string | null; state: "active" | "kept" | "orphaned" | "unknown" };
type Resources = {
  workspaces: { root: string; total_bytes: number; items: ResourceItem[]; truncated: boolean };
  disk: { free_bytes: number | null; total_bytes: number | null };
  processes: { kind: string; session_id: string | null; pid: number | null; started_at: string | null; alive: boolean }[];
  measured_at: string; seconds: number;
};

function size(bytes: number | null | undefined): string {
  if (bytes === null || bytes === undefined) return "unknown";
  const units = ["B", "KB", "MB", "GB", "TB"];
  let value = bytes, unit = 0;
  while (value >= 1024 && unit < units.length - 1) { value /= 1024; unit += 1; }
  return `${unit ? value.toFixed(1) : value} ${units[unit]}`;
}

async function read<T>(url: string): Promise<T> {
  const response = await fetch(url, { headers: { "X-Void-Foundry": "local" } });
  if (!response.ok) throw new Error("unavailable");
  return response.json();
}

const KNOWN: [string, string][] = [
  ["agent_execution", "Agent execution"], ["mode", "Execution mode"], ["roles", "Roles"],
  ["concurrency", "Concurrency"], ["max_attempts", "Max attempts"], ["timeout", "Timeout (s)"],
  ["allow_full_access", "Full access allowed"], ["apply_changes", "Apply changes"],
  ["validation_profile", "Validation profile"], ["correction_rounds", "Correction rounds"],
];

function Rows({ rows }: { rows: [string, string, unknown][] }) {
  return <dl className="kv">{rows.map(([key, label, value]) => <div key={key}><dt>{label}</dt><dd>{display(key, value)}</dd></div>)}</dl>;
}

export function SettingsPage({ projectId }: { projectId?: string }) {
  const options = { retry: false, refetchOnWindowFocus: false };
  const workspace = useQuery({ queryKey: ["settings-workspace"], queryFn: () => read<Workspace>("/api/workspace"), ...options });
  const providerOverview = useQuery({ queryKey: ["settings-provider-overview"],
    queryFn: () => read<ProvidersOverview>("/api/providers/overview"), ...options });
  const providers = useQuery({ queryKey: ["settings-providers"], queryFn: () => read<Provider[]>("/api/providers"),
    enabled: providerOverview.isError, ...options });
  const policy = useQuery({
    queryKey: ["settings-policy", projectId], enabled: Boolean(projectId), ...options,
    queryFn: async () => (await read<{ policy?: Policy }>(`/api/projects/${projectId}/tasks`)).policy ?? {},
  });
  const resources = useQuery({ queryKey: ["settings-resources"], queryFn: () => read<Resources>("/api/resources"), ...options });
  const known = new Set(KNOWN.map(([key]) => key));
  const rows: [string, string, unknown][] = [];
  if (policy.data) {
    for (const [key, label] of KNOWN) if (key in policy.data) rows.push([key, label, policy.data[key]]);
    for (const [key, value] of Object.entries(policy.data))
      if (!known.has(key) && key !== "review_policy") rows.push([key, key.replace(/_/g, " "), value]);
  }
  const review = policy.data?.review_policy;
  return <div className="settings-page stack">
    <p className="muted readable">Settings are read-only here. The operator changes them in the catalog files.</p>
    <section aria-label="Workspace">
      <h3>Workspace</h3>
      {workspace.isError ? <p className="error" role="alert">Workspace information unavailable.</p>
        : !workspace.data ? <p className="muted" role="status">Loading workspace…</p>
        : <Rows rows={[
          ["projects", "Projects", (workspace.data.projects ?? []).map(p => p.name)],
          ["agents", "Agents", (workspace.data.agents ?? []).length],
        ]} />}
    </section>
    <section aria-label="Providers">
      <h3>Providers</h3>
      {providerOverview.data ? <ProvidersView data={providerOverview.data} />
        : providers.isError ? <p className="error" role="alert">Provider information unavailable.</p>
        : !providers.data ? <p className="muted" role="status">Loading providers…</p>
        : <><p className="warn" role="status">Provider overview unavailable. Showing basic status.</p>
          <div className="table-wrap"><table><thead><tr><th>Provider</th><th>Version</th><th>Sign-in</th><th>Available</th></tr></thead>
          <tbody>{providers.data.map(p => <tr key={p.name}><th scope="row">{p.name}</th>
            <td>{p.version ?? "not reported"}</td><td>{p.auth}</td><td>{p.available ? "yes" : "no"}</td></tr>)}</tbody></table></div></>}
    </section>
    <section aria-label="Execution and validation policy">
      <h3>Execution and validation policy</h3>
      {!projectId ? <p className="empty">Select a project to see its policy.</p>
        : policy.isError ? <p className="error" role="alert">Policy unavailable.</p>
        : !policy.data ? <p className="muted" role="status">Loading policy…</p>
        : <><Rows rows={rows} />
          <h4>Effective review policy</h4>
          {review ? <Rows rows={[
            ["review_mode", "Independent review", review.mode],
            ["require_cross_provider", "Protected-path globs", review.require_cross_provider],
            ["cross_provider_lines", "Cross-provider line threshold",
              review.mode === "off" || !review.cross_provider_lines ? "Off" : `More than ${review.cross_provider_lines} added plus removed lines`],
            ["review_all", "Review all validated tasks", review.review_all],
            ["review_timeout", "Review timeout (seconds)", review.timeout],
            ["review_rules", "Additional review rules", review.rules],
            ...(review.opt_out_reason ? [["opt_out_reason", "Operator override reason", review.opt_out_reason] as [string, string, unknown]] : []),
          ]} /> : <p className="muted">{review === null ? "No review policy applies." : "Effective review policy unavailable."}</p>}
        </>}
    </section>
    <section aria-label="Resources">
      <h3>Resources</h3>
      <div className="toolbar"><button type="button" onClick={() => void resources.refetch()} disabled={resources.isFetching}>Refresh</button></div>
      {resources.isError ? <p className="error" role="alert">Resource information unavailable.</p>
        : !resources.data ? <p className="muted" role="status">Loading resources…</p>
        : <ResourcesView data={resources.data} />}
    </section>
    <AuditLog />
  </div>;
}

function ProvidersView({ data }: { data: ProvidersOverview }) {
  const { providers, budget } = data;
  return <>
    <p className="settings-budget">{budget.remaining === null ? "No approved model call limit" : `${budget.remaining} approved model calls left`}
      {` (${budget.used} used${budget.limit === null ? "" : ` of ${budget.limit}`})`}</p>
    <div className="cards">{providers.map(provider => <section key={provider.name} aria-label={provider.name}>
      <h4>{provider.name}</h4>
      <dl className="kv">
        <div><dt>Status</dt><dd><span className={badge(provider.available ? "ok" : "failed")}>{provider.available ? "Available" : "Unavailable"}</span></dd></div>
        <div><dt>CLI version</dt><dd>{provider.cli_version ?? "Unknown"}{" "}
          <span title={provider.verified_fixture_version ? `Fixture version ${provider.verified_fixture_version}` : undefined}
            className={provider.verified ? "badge badge-success" : "badge badge-warning"}>
            {provider.verified ? "Verified" : "Unverified"}
          </span>
        </dd></div>
        <div><dt>Default model</dt><dd>{provider.default_model ?? "Provider default"}</dd></div>
        <div><dt>Projects allowing it</dt><dd>{provider.projects_allowing.join(", ") || "None"}</dd></div>
        <div><dt>Last failure</dt><dd>{provider.last_failure ? <>
          <time dateTime={provider.last_failure.at}>{new Date(provider.last_failure.at).toLocaleString()}</time>
          {" · "}{provider.last_failure.message ?? "Uncategorized provider failure"}
        </> : "No categorized failure in the last 7 days"}</dd></div>
        <div><dt>Last 7 days</dt><dd>Sessions {provider.recent.sessions} · Failed turns {provider.recent.failed}
          {` · Usage-limited turns ${provider.recent.usage_limited}`}</dd></div>
      </dl>
    </section>)}</div>
  </>;
}

function ResourcesView({ data }: { data: Resources }) {
  const orphaned = data.workspaces.items.filter(i => i.state === "orphaned");
  const orphanedBytes = orphaned.reduce((sum, i) => sum + i.bytes, 0);
  return <div className="stack">
    <div className="settings-facts"><p>Disk: {size(data.disk.free_bytes)} free of {size(data.disk.total_bytes)}</p>
    <p>Workspaces: {size(data.workspaces.total_bytes)} in {data.workspaces.items.length} folders
      {data.workspaces.truncated ? " (partial: limits reached)" : ""}</p>
    <p>Orphaned: {size(orphanedBytes)} in {orphaned.length} folders. Cleanup is manual for now; nothing here deletes anything.</p></div>
    <div className="table-wrap"><table aria-label="Workspace folders"><thead><tr><th>Folder</th><th>State</th><th className="num">Size</th><th className="num">Files</th><th>Modified</th></tr></thead>
      <tbody>{data.workspaces.items.map(i => <tr key={i.path_label}><th scope="row">{i.path_label}</th>
        <td><span className={badge(i.state)}>{i.state}</span></td><td className="num">{size(i.bytes)}</td><td className="num">{i.files}</td><td>{i.modified_at ?? "unknown"}</td></tr>)}</tbody></table></div>
    <h4>Tracked processes</h4>
    {data.processes.length === 0 ? <p className="empty">No tracked processes.</p>
      : <ul className="settings-processes" aria-label="Tracked processes">{data.processes.map((p, n) => <li key={n}>
        {p.kind}{p.session_id ? ` ${p.session_id}` : ""}{p.pid !== null ? ` (pid ${p.pid})` : ""}: {p.alive ? "running" : "stopped"}
      </li>)}</ul>}
    <small>measured in {data.seconds} s</small>
  </div>;
}
export default SettingsPage;
