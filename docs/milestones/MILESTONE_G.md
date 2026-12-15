# Milestone G — Managed project activation

Status: `[ ]` pending. [Master roadmap](../MILESTONE.md). Checklist origin: [IMPLEMENTATION.md](../IMPLEMENTATION.md) "Managed activation checklist" (preserved there and expanded here).

## Purpose
Move a real managed project from metadata-only registration to supervised AI-assisted development, one project at a time, with explicit human authorization at each step.

## Expected user experience
The Projects page shows a readiness report per project. The studio director works through the checklist, approves baselines, team, tools and policies, and activates the project at a limited level. Activation widens only by further explicit approval.

Activation levels (revised 2026-12-15):

| Level | What it allows | Needs |
|---|---|---|
| 1 · Supervised workbench | Workbench sessions on the project in the worker; every change is a patch the human validates, reviews and applies (D) | C, C.5, D verified; this milestone's checklist for the project |
| 2 · Approved tasks | Plan tasks run by the task runner within named path classes | Level 1 in use; B.5 core for the project's team and roadmap |
| 3 · Tools | Granted E tools (MCP, Blender, Godot) in sessions and tasks | E verified; tool grants |
| 4 · Wider scope | More path classes, concurrency, nonzero correction rounds for the project | F measurements; explicit approval |

## Prerequisites
For level 1: C, C.5 and D complete and independently verified on synthetic projects. Higher levels need the milestones listed in the table above. Read [SECURITY.md](../SECURITY.md), [MULTI_PROJECT.md](../MULTI_PROJECT.md) "Isolation required before dispatch", [PAWNS.md](../PAWNS.md) for Pawns of Divinity.

## Functional requirements
| Status | Requirement |
|---|---|
| `[ ]` | Readiness assessment (automated report plus owner confirmation that concurrent refactoring has ended) |
| `[ ]` | Repository integrity verification (identity, history, working state, ignored dependency inventory, asset registry, authoritative rules) |
| `[ ]` | Approved baseline creation (commit or backup owned by the project owner) |
| `[ ]` | Dependency provisioning for disposable workspaces (for example git-ignored asset overlays) |
| `[ ]` | Project-specific security policies (path classes, protection, credential boundaries, budget) |
| `[ ]` | Tool authorization (E grants) |
| `[ ]` | Validation baselines measured fresh, with timeouts; unknown rules resolved with the owner |
| `[ ]` | Agent team approval (B.5 team version) |
| `[ ]` | Isolation verification for this project: re-run C's worker escape tests with the project's real dependencies, toolchain and network needs on a disposable copy; confirm cross-project denials |
| `[ ]` | Limited supervised implementation (exact approval invalidation and conflict-safe apply demonstrated first) |
| `[ ]` | Progressive activation by scope |
| `[ ]` | Explicit human authorization for each activation step. No automatic merge, commit or push |

## Technical requirements
The C worker ([AGENT_RUNTIME.md §3](../AGENT_RUNTIME.md#3-worker-isolation)), provisioned with the project's dependencies (for example git-ignored asset overlays) and, where a Windows-only toolchain is unavoidable, the E Windows worker.

## Security requirements
Pawns of Divinity and ChampionsInsight remain execution-disabled until each is individually approved here. Permission changes remain operator-only catalog edits. `apply_changes` is enabled per project only after this milestone's checks pass.

## Backend deliverables
Readiness checks, baseline records, activation records with scope, worker isolation module.

## Frontend deliverables
Readiness report and activation workflow on Projects.

## Database requirements
`project_baselines`, `activations` (scope, approver, time, policy hash).

## Agent responsibilities
Team as approved for the project; no new authority.

## Provider requirements
Operator acceptance that project content is sent to provider services (agent-design R7).

## Token efficiency considerations
Baselines and readiness are deterministic. Limited activation keeps early tasks small and measurable.

## Automated testing requirements
Cross-project denial tests, isolation escape tests, activation scope enforcement, all on disposable copies.

## Acceptance scenarios
On a disposable copy of a project: readiness passes, baseline recorded, one limited task runs, is validated, reviewed, approved, applied and rolled back. Only then, with separate approval, repeat on the real project.

## Definition of done
Per project: all rows `[x]` and a recorded activation decision by the owner.

## Dependencies on other milestones
C, C.5, D for level 1; B.5, E, F for higher levels.

## Current implementation status
Not started. Both managed projects are metadata-only with no `permissions` block.

## Remaining work
All.

## Known blockers
Pawns of Divinity: large uncommitted working tree and git-ignored assets (agent-design R1, R2). Owner decisions D3, D4, D7, D8, D10–D12 in `agent-design/INTEGRATION_HANDOFF.md` §10.
