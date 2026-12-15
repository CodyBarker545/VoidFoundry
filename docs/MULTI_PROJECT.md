# Multi-project architecture
Nullspace Studios · Phase 1 migration

## Operational scope

D:\SoftwareEng\VoidFoundry is the independent control application. Keep each managed checkout and D:\SoftwareEng\VoidFoundryWorkspaces as separate siblings. The latter contains scratch, baselines, benchmarks and artifacts. The migrated SQLite file stays in var/foundry.db under the application. No project code runs. The HTTP interface stays read-only.

backend/projects.json is the operator-managed catalog. To register another existing checkout, add a unique name, absolute local root, repository-relative marker file and source sections. Include at most one default across the catalog and keep execution_enabled false. Restart the backend. Invalid roots, missing Git directories, missing markers, aliases, overlapping paths and attempted permission increases block startup. Keep one default. Restore a missing checkout or remove its catalog entry before restarting. Unlisted database rows remain for history. Renaming a directory requires an explicit ID-preserving database migration.

The registry binds metadata to SQLite IDs by canonical root. Existing project UUIDs survive reseeding. The header picker changes inspection context in this tab. It does not change the default, the security boundary or execution permissions. Refreshing the page restores the default. Main Chat remains disabled. Before enabling chat, display the active name and root in its header and bind each conversation to one immutable project ID. Switching projects should open a separate conversation list.

## Profiles and authority

Claude's 24-file design package in agent-design is preserved verbatim. Its historical game-relative paths and nested workspace assumptions are superseded by this document. Seven reusable design profiles cover orchestration, engineering leadership, code review, QA, security, performance and UI. The game entry references the other six profiles for gameplay, animation, VFX, art direction, characters and environments. ChampionsInsight lists computer vision and retrieval-augmented generation as desired specialties only. No new specialist credentials, tools or working agents have been created.

These IDs describe design material. They never load instructions from Markdown. The three existing runtime definitions in backend/agents.json remain unchanged. Future versioned assignments reference global profile revisions by ID and hash, with separate project-specific addenda. Intersect platform, profile, project and task grants. Denials win. Apply the smallest budget and union all required validations and approvals. No text, role or project may raise the platform ceiling. The present ceiling for project actions is zero.

## Projects page roadmap

1. Validate or create an independent root, inspect Git status, show conflicts and require explicit confirmation. Keep new projects disabled. Support editing descriptions, languages, frameworks, repository settings, protected files, knowledge sources and tool or MCP bindings.
2. Select profile assignments, resource budgets and approval policies. Configure build, test and validation commands as typed allowlisted invocations. Keep executable paths and credentials under operator control.
3. Require a project foreign key for every project task and conversation. Executions and approvals inherit scope from their task, and events, reviews and validations from their execution. Enforce matching IDs on all reads, writes, queues, retries and event subscriptions. Partition session ownership, indexes, caches and audit views by project. Platform diagnostics remain separate, with no project or chat authority.
4. Display scoped history and validation evidence. Gate permission changes behind a distinct operator workflow. Authorize platform maintenance separately, with no ambient access from project workers.

## Isolation required before dispatch

Directory layout alone cannot enforce Windows read isolation. Before granting execution, provision a separate restricted worker per task with access only to a sanitized project snapshot, approved tools and its own output directory. Deny other checkouts, the control application, profile credentials and other workers. Require read-only baselines, unique project/task paths, cleanup and cross-project denial tests. Until then only operator-invoked, fixed smoke prompts in empty disposable repositories are supported.
