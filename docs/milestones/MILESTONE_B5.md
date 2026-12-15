# Milestone B.5 — Project intelligence and dynamic agent teams

Status: `[x]` core implemented with scripted providers. The operator requested B.5 ahead of the scheduled sequence. [Verification](../IMPLEMENTATION.md) · [Master roadmap](../MILESTONE.md).

> Scope revision 2026-12-15: B.5 is split into a **core** (requirements, stack detection, an operator-chosen team with suggestions, roadmap, traceability) and **deferred** items (AI-proposed profiles, capability-gap analysis, automatic team changes). The deferred items are marked `[D]` and return only if F's benchmarks show that specialist teams beat a single well-instructed agent plus independent review on cost per verified task. Building them first would add a lot of machinery on an unmeasured assumption.

## Purpose
Turn a project (existing repository, design documents or a written concept) into structured requirements, an approved project-specific specialist team and a versioned project roadmap, so that later execution works from explicit, traceable inputs instead of ad hoc prompts.

## Expected user experience
1. The user registers an existing checkout or creates a new, empty project, then adds design documents or types a concept in Main Chat.
2. Void Foundry shows an analysis: detected stack, requirements grouped by type, missing requirements, contradictions, ambiguities, open decisions as questions, and a complexity assessment.
3. It suggests a team from the existing registry using a deterministic stack-to-role map; the user picks and edits it (project addenda allowed). It also recommends tools, integrations and validation methods. (AI-proposed new profiles are deferred.)
4. It proposes a project roadmap: milestones, features, dependencies and acceptance criteria, each linked to requirements.
5. The user approves, edits or rejects each part. Later requirement changes in chat produce a small roadmap and team revision showing only what is affected.

## Prerequisites
B (conversations, knowledge, plans, fingerprint approvals). Scheduled after C, C.5 and D so that the first end-to-end slice exists before project intelligence is built. Read [PLATFORM_WORKFLOWS.md](../PLATFORM_WORKFLOWS.md), [MULTI_PROJECT.md](../MULTI_PROJECT.md), [ORCHESTRATION.md](../ORCHESTRATION.md), `agent-design/PROJECT_KNOWLEDGE.md` §3–6 and `agent-design/AGENT_REGISTRY.md` §0.

## Functional requirements
| Status | Requirement |
|---|---|
| `[x]` | Existing project onboarding via discovery CLI or confirmed Projects registration |
| `[x]` | New project creation: empty root under an operator-configured parent, after confirmation; no source code required (OD4) |
| `[x]` | Design document ingestion: approve uploaded or in-repo Markdown/text as knowledge sources per project |
| `[x]` | Natural-language concept analysis: a concept typed in chat becomes a stored, versioned project document |
| `[x]` | Repository architecture discovery: deterministic stack detection from manifests (package.json, pyproject, *.csproj, project.godot, etc.), folder roles, test frameworks |
| `[x]` | Functional and nonfunctional requirement extraction with citations |
| `[x]` | Requirement classification (functional, nonfunctional, creative, technical, constraint) and status (confirmed, proposed, unresolved, superseded) |
| `[x]` | Missing requirement detection (checklist per project type plus model suggestions) |
| `[x]` | Contradiction and ambiguity detection, surfaced as questions, never resolved by the model |
| `[x]` | Technology stack analysis and recommendations |
| `[x]` | Project complexity assessment (size, disciplines, risk areas) |
| `[x]` | Team suggestion from a deterministic stack and classification → role map (suggestion only; the operator chooses) |
| `[x]` | Project team as an operator-approved, versioned selection from the registry. The execution roster remains catalog-controlled |
| `[D]` | Capability-tag matching of profiles (deferred until F measures specialist benefit). 13 profiles exist |
| `[D]` | Capability gap analysis citing uncovered requirement IDs |
| `[D]` | Proposed agent profile generation (text only, no authority fields) |
| `[D]` | Human approval of new profiles, bound to the proposal hash |
| `[x]` | Project-specific specialist configuration (addenda, responsibilities, provider preference) as a versioned team |
| `[x]` | Tool and integration recommendations (display only; grants are E) |
| `[x]` | Validation strategy recommendations (inputs to D's validation profiles) |
| `[x]` | Automatic project roadmap generation |
| `[x]` | Milestone and dependency generation (DAG, validated) |
| `[x]` | Requirement-to-task traceability (requirement → roadmap item → plan task) |
| `[x]` | Incremental knowledge refresh with persistent FTS, analyzed section hashes and stale citations |
| `[D]` | Automatic team adjustment when requirements change (core: the impact report lists affected roles for the operator) |
| `[x]` | Project-specific context budgeting (caps per project in the catalog) |
| `[x]` | Human review of the proposed project configuration as a whole |

## Technical requirements
- Reuse the plan machinery: requirements, roadmap and team are versioned JSON bodies with strict schemas, patches, fingerprints and fingerprint-bound approvals (`plans.py`). Do not build a second versioning system.
- Analysis runs as explicit jobs started from chat or the Projects page, one model call per batch of changed sections, never on a timer.
- The capability map and missing-requirement checklists are data files owned by the operator.
- Nothing here is game-specific. Pawns-specific path classes and checks stay in project configuration.

## Security requirements
- Analysis reads only approved knowledge sources and repository metadata, through `checked()` and the existing secret filter. No CLI receives a project path.
- New projects: root must be outside the platform, workspaces and every registered root; registration still starts with all permissions off.
- Profile proposals: schema without `tools`, `permissions`, `execution`, provider, model, budgets or write classes; unknown fields rejected; secret scan and size limits; never activated without approval; never loaded as configuration.
- Team and roadmap approvals do not grant execution. `agent_execution` remains an operator catalog switch.
- Managed projects: do not run analysis that sends Pawns or ChampionsInsight content to a provider unless the operator enables `conversation` for them. Synthetic fixtures only for this milestone's demonstrations.

## Backend deliverables
- `requirements.py`: schema, extraction parsing, classification, gap and contradiction records, versioning.
- `stack.py`: deterministic manifest-based stack detection.
- `registry.py`: profile revisions (proposals and screening deferred).
- `teams.py`: stack-to-role suggestion map, team versions, change impact report.
- `roadmaps.py`: project roadmap schema, generation parsing, impact analysis on requirement change, trace links.
- Onboarding endpoints for a new project and for approving knowledge sources, behind the existing origin and header guard.

## Frontend deliverables
- Projects page: register or create, knowledge sources, analysis view (requirements, gaps, questions, stack, complexity).
- Team panel: suggested team, operator selection and addenda, version history, approve.
- Roadmap view: milestones and features with requirement links, version history, affected markers.
- Main Chat: concept intake and revision requests route to the same jobs.

## Database requirements
New Alembic revision with: `project_documents` (concept text, versions), `requirement_sets` and `requirement_set_versions`, `profile_revisions`, `project_team_versions` (`profile_proposals` deferred), `roadmaps` and `roadmap_versions`, `trace_links`, and approvals reused from the plan approval pattern. Persist the knowledge index metadata (section hashes, freshness) so restart does not need full reindex.

## Agent responsibilities
- Orchestrator: drafts requirement candidates, profile addenda, new profile text and roadmap items. Proposal only.
- Specialists: not called during analysis. Optional single-specialist review of a proposed roadmap section only when the user asks.

## Provider requirements
Uses the existing chat provider path (empty scratch repo, no tools, call budget). Records provider-reported usage per call in a queryable form.

## Token efficiency considerations
- Section hashing: unchanged sections are never re-sent.
- Stack detection, capability matching, gap checklists, impact analysis and trace links are deterministic.
- Prompts carry requirement IDs and one-line summaries, not documents. Team rosters stay at ID, name and short mission.
- One model call per analysis batch, one per roadmap generation, one per affected-item revision.
- Per-project context caps in the catalog.
- Record usage per job so F can compare strategies.

## Automated testing requirements
- Schema tests for every new contract (forbid extra fields, bounds, DAG).
- Adversarial: profile proposal containing permission fields, executable paths, injection text or secrets is rejected; model output cannot confirm requirements or approve anything.
- Impact analysis: changing one requirement marks only dependent roadmap items and plan tasks.
- Incremental analysis: unchanged sections produce no model call (scripted provider counts calls).
- Synthetic onboarding demonstrations below run with scripted providers in CI-style tests, and optionally once with an approved real provider.

## Acceptance scenarios
Three synthetic projects, created in `VoidFoundryWorkspaces` with their own catalog and database:
1. **3D tactical game** (design document, small Godot-like layout): team includes gameplay, animation, VFX, art direction; roadmap covers core mechanics, characters, combat, environments, optimization, release.
2. **Python and React analytics application** (existing code with pyproject and package.json): suggested team excludes art roles; roadmap covers ingestion, metrics, API, dashboards, auth, deployment.
3. **New software project from a written concept** (no source code): stack recommendation with open decisions, team and roadmap proposed from the concept alone.
Each must produce a distinct team suggestion and roadmap. Then change one requirement in each and show selective revision.

## Definition of done
All non-deferred rows `[x]`; the three scenarios pass with scripted providers; usage recorded per job; no managed repository touched; docs updated ([IMPLEMENTATION.md](../IMPLEMENTATION.md), [ORCHESTRATION.md](../ORCHESTRATION.md), [MULTI_PROJECT.md](../MULTI_PROJECT.md)).

## Dependencies on other milestones
B; scheduled after D. Feeds C12–C14 (team-aware dispatch, traceability), D (validation recommendations), E (tool recommendations), F (analytics). F's benchmarks decide whether the `[D]` items return.

## Current implementation status
Core implemented in revision `f520`, the project intelligence API, Projects and Main Chat. All three synthetic acceptance scenarios exercise selective revision. See [the tracker](../IMPLEMENTATION.md) for scope and verification limits.

## Remaining work
`[D]` items wait for F. Runtime selection, execution, validation grants and tool activation remain outside B.5.

## Known blockers
No core blocker. OD2 uses SQLite snapshots of the file seed. OD3 keeps an operator rule file. OD4 uses a configured parent with confirmation. OD6 records usage and enforces context and call caps, with cost-based token quotas left for F.
