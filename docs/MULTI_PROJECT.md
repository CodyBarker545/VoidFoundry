# Multi-project architecture
Nullspace Studios · Phase 1 migration

## Operational scope

D:\SoftwareEng\VoidFoundry is the independent control application. Keep each managed checkout and D:\SoftwareEng\VoidFoundryWorkspaces as separate siblings. The latter contains scratch, baselines, benchmarks and artifacts. The migrated SQLite file stays in var/foundry.db under the application. No project code runs. Local chat writes affect only platform storage.

backend/projects.json is the operator-managed catalog. To register another existing checkout, add a unique name, absolute local root, repository-relative marker file and source sections. Include at most one default across the catalog and keep execution_enabled false. Restart the backend. Invalid roots, missing Git directories, missing markers, aliases, overlapping paths and attempted permission increases block startup. Keep one default. Restore a missing checkout or remove its catalog entry before restarting. Unlisted database rows remain for history. Renaming a directory requires an explicit ID-preserving database migration.

The registry binds metadata to SQLite IDs by canonical root. Existing project UUIDs survive reseeding. The picker persists the last project ID in local storage. Main Chat displays its name and root. Switching remounts the conversation list, team and knowledge search under the new ID. See [current behavior](IMPLEMENTATION.md).

## Profiles and authority

### B.5 registration and review

The operator can still edit the catalog manually. The Projects page also supports live registration under `VF_PROJECTS_PARENT`, an existing canonical absolute directory configured before startup. With no parent the registration endpoint refuses requests. The operator confirms a single child folder, a unique name and, for an existing checkout, a repository-relative marker. Registration checks reserved and registered roots, including historical database paths. It atomically replaces the catalog with the existing entries plus a disabled entry. Restart after external catalog edits. Use one server process. Folder creation, catalog replacement and SQLite commit cannot form a single atomic operation. After an interrupted registration inspect the folder and catalog before retrying.

Creation makes an empty directory. A null catalog marker denotes a concept root, which cannot enable execution. Once the operator supplies a Git checkout and marker, they can update the catalog and restart. No source files, Git metadata, provider permissions or execution settings are created by onboarding. A project needs operator-enabled conversation and an allowed provider for model-backed analysis. Local refresh needs neither.

Select a project in the header. Approve individual repository Markdown or text paths, an inline concept, or a UTF-8 text upload. Uploads are local platform records. Repository references follow the live file. Replacing a concept or uploading the same file name creates another version. The project index combines those approvals with catalog knowledge, retaining catalog authority and marking additional material untrusted. All approved sources may enter conversation retrieval. Persisted SQLite FTS caches sit beside the database, one per project. Protect database backups and caches as plaintext project content. Removing a catalog entry hides its records without erasing them.

An initial analysis proposes a team from the operator's `backend/intelligence.json` rules and the hashed profile seed. Review responsibilities, addenda and optional provider classes in Projects. A revision never changes the catalog roster, provider allowlist, tools or execution policy. Separate execution work can later consume the approved selection. Tool, integration and validation suggestions are informational.

Claude's 24-file design package in agent-design is preserved verbatim. Its historical game-relative paths and nested workspace assumptions are superseded by this document. Seven reusable design profiles cover orchestration, engineering leadership, code review, QA, security, performance and UI. The game entry references the other six profiles for gameplay, animation, VFX, art direction, characters and environments. ChampionsInsight lists computer vision and retrieval-augmented generation as desired specialties only. No new specialist credentials, tools or working agents have been created.

These IDs describe design material. They never load instructions from Markdown. The three existing runtime definitions in backend/agents.json remain unchanged. Future versioned assignments reference global profile revisions by ID and hash, with separate project-specific addenda. Intersect platform, profile, project and task grants. Denials win. Apply the smallest budget and union all required validations and approvals. No text, role or project may raise the platform ceiling. The present ceiling for project actions is zero.

The target model has three levels: a global agent registry, a human-approved project team, and task-level selection. The 13 profiles are the initial registry, not a maximum. New profiles can be proposed for a genuine capability gap, but they need approval and never carry permissions. See [PLATFORM_WORKFLOWS.md §2–6](PLATFORM_WORKFLOWS.md) and [Milestone B.5](milestones/MILESTONE_B5.md). The Projects page roadmap below is scheduled across B.5 (items 1–2), C (item 3) and F/G (item 4).

## Projects page roadmap

1. Validate or create an independent root, inspect Git status, show conflicts and require explicit confirmation. Keep new projects disabled. Support editing descriptions, languages, frameworks, repository settings, protected files, knowledge sources and tool or MCP bindings.
2. Select profile assignments, resource budgets and approval policies. Configure build, test and validation commands as typed allowlisted invocations. Keep executable paths and credentials under operator control.
3. Require a project foreign key for every project task and conversation. Executions and approvals inherit scope from their task, and events, reviews and validations from their execution. Enforce matching IDs on all reads, writes, queues, retries and event subscriptions. Partition session ownership, indexes, caches and audit views by project. Platform diagnostics remain separate, with no project or chat authority.
4. Display scoped history and validation evidence. Gate permission changes behind a distinct operator workflow. Authorize platform maintenance separately, with no ambient access from project workers.

## Isolation required before dispatch

Revised 2026-12-15: for the operator's own projects, execution uses **trusted local mode** (own worktree and branch per agent, no pushes, human merge; see [AGENT_RUNTIME.md §2](AGENT_RUNTIME.md#2-architecture-and-execution-modes)), enabled per project through Milestone G's checklist. The rest of this section applies to the optional isolated mode. Directory layout alone cannot enforce Windows read isolation. For isolated mode, provision a separate restricted worker per task with access only to a sanitized project snapshot, approved tools and its own output directory. Deny other checkouts, the control application, profile credentials and other workers. Require read-only baselines, unique project/task paths, cleanup and cross-project denial tests. Until then only operator-invoked, fixed smoke prompts in empty disposable repositories are supported. From 2026-12-15 the worker is a Milestone C deliverable: a dedicated WSL2 distribution with no Windows drives, no interop, per-project users and homes, and allowlisted egress ([AGENT_RUNTIME.md §3](AGENT_RUNTIME.md#3-worker-isolation)). G re-verifies it per project with that project's real dependencies.
