import { useQuery } from "@tanstack/react-query";
import { display } from "./settings/redact";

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
type Workspace = { projects?: { id: string; name: string }[]; agents?: unknown[] };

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
  return <dl>{rows.map(([key, label, value]) => <div key={key}><dt>{label}</dt><dd>{display(key, value)}</dd></div>)}</dl>;
}

export function SettingsPage({ projectId }: { projectId?: string }) {
  const options = { retry: false, refetchOnWindowFocus: false };
  const workspace = useQuery({ queryKey: ["settings-workspace"], queryFn: () => read<Workspace>("/api/workspace"), ...options });
  const providers = useQuery({ queryKey: ["settings-providers"], queryFn: () => read<Provider[]>("/api/providers"), ...options });
  const policy = useQuery({
    queryKey: ["settings-policy", projectId], enabled: Boolean(projectId), ...options,
    queryFn: async () => (await read<{ policy?: Policy }>(`/api/projects/${projectId}/tasks`)).policy ?? {},
  });
  const known = new Set(KNOWN.map(([key]) => key));
  const rows: [string, string, unknown][] = [];
  if (policy.data) {
    for (const [key, label] of KNOWN) if (key in policy.data) rows.push([key, label, policy.data[key]]);
    for (const [key, value] of Object.entries(policy.data))
      if (!known.has(key) && key !== "review_policy") rows.push([key, key.replace(/_/g, " "), value]);
  }
  const review = policy.data?.review_policy;
  return <div className="settings-page">
    <p>Settings are read-only here. The operator changes them in the catalog files.</p>
    <section aria-label="Workspace">
      <h3>Workspace</h3>
      {workspace.isError ? <p role="alert">Workspace information unavailable.</p>
        : !workspace.data ? <p role="status">Loading workspace…</p>
        : <Rows rows={[
          ["projects", "Projects", (workspace.data.projects ?? []).map(p => p.name)],
          ["agents", "Agents", (workspace.data.agents ?? []).length],
        ]} />}
    </section>
    <section aria-label="Providers">
      <h3>Providers</h3>
      {providers.isError ? <p role="alert">Provider information unavailable.</p>
        : !providers.data ? <p role="status">Loading providers…</p>
        : <table><thead><tr><th>Provider</th><th>Version</th><th>Sign-in</th><th>Available</th></tr></thead>
          <tbody>{providers.data.map(p => <tr key={p.name}><th scope="row">{p.name}</th>
            <td>{p.version ?? "not reported"}</td><td>{p.auth}</td><td>{p.available ? "yes" : "no"}</td></tr>)}</tbody></table>}
    </section>
    <section aria-label="Execution and validation policy">
      <h3>Execution and validation policy</h3>
      {!projectId ? <p>Select a project to see its policy.</p>
        : policy.isError ? <p role="alert">Policy unavailable.</p>
        : !policy.data ? <p role="status">Loading policy…</p>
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
          ]} /> : <p>{review === null ? "No review policy applies." : "Effective review policy unavailable."}</p>}
        </>}
    </section>
  </div>;
}
export default SettingsPage;
