# Milestone E — Asset studio and tool integration

Status: `[ ]` pending. [Master roadmap](../MILESTONE.md). Design input: `agent-design/GUARDRAIL_POLICIES.md` §6–7, §16–17; [PAWNS.md](../PAWNS.md) for one example inventory.

## Purpose
Let projects use approved external tools (MCP servers, Blender, Godot and others) under platform control, and let the studio director inspect assets and other project artifacts visually.

## Expected user experience
The Assets page shows a project's assets with previews: 3D models and animations for games, and suitable previews for software projects (images, diagrams, API schemas, UI screenshots, test reports). Tool recommendations from B.5 appear on the Projects page; the operator grants individual tools; agents can use only granted tools through the gateway.

## Prerequisites
C (worker, session manager, contracts) and C.5 (workbench). B.5 tool recommendations are optional input. Read [SECURITY.md](../SECURITY.md) and [AGENT_RUNTIME.md](../AGENT_RUNTIME.md).

## Functional requirements
| Status | Requirement |
|---|---|
| `[ ]` | Project-specific tool discovery (detect configured tools and MCP declarations as data, never as configuration) |
| `[ ]` | Controlled tool registry: operator-owned, versioned, hashed tool definitions with per-tool policy |
| `[ ]` | MCP integration: platform-launched, vendored and hashed servers running inside the worker, exposed to the agent through the CLI's strict MCP configuration; read and run tools before write tools |
| `[ ]` | Blender integration (operator-resolved executable in the worker, fixed scripts) |
| `[ ]` | Godot integration (operator-resolved executable in the worker, fixed commands; headless Linux builds where possible) |
| `[ ]` | Windows worker for Windows-only toolchains (Codex elevated Windows sandbox or a restricted local account), if a project needs one (OD11) |
| `[ ]` | Operator-owned hooks for agent sessions (project hooks stay data) |
| `[ ]` | Approved external development tools (linters, formatters, test runners) as typed invocations |
| `[ ]` | Asset browsing |
| `[ ]` | Three.js model inspection |
| `[ ]` | Animation playback |
| `[ ]` | Source-to-runtime asset traceability (for example `.blend` → `.glb`) |
| `[ ]` | Asset dependency inspection |
| `[ ]` | Asset registry adapters (per engine or pipeline) |
| `[ ]` | Project-specific asset workflows |
| `[ ]` | Tool permission enforcement (intersection of platform, project, team assignment and task grants) |
| `[ ]` | Asset validation (format, size, naming, references) |
| `[ ]` | Non-game previews and tools for software projects |

## Technical requirements
Adapters per tool type behind one gateway interface. Previews render in the browser from files read through `checked()`. No live engine session is required for browsing.

## Security requirements
Tool grants are an operator workflow, never a profile field or model output. Paid services (for example Meshy) off by default and need per-use approval. Write-capable MCP tools stay denied until separately approved. MCP server paths in project files are untrusted data.

## Backend deliverables
`tools.py` (registry, policy), `gateway.py` extensions for MCP and commands, `assets.py` (indexing, adapters, traceability).

## Frontend deliverables
Assets page with Three.js viewer and animation player; tool grants view on Projects; software-project previews.

## Database requirements
`tools`, `tool_versions`, `tool_grants`, `asset_index`, `asset_links`.

## Agent responsibilities
Art and animation specialists use granted tools only inside task contracts. Reviewers inspect asset validation results.

## Provider requirements
None new. Captures sent to providers require disclosure and approval.

## Token efficiency considerations
Asset metadata and dependency graphs are computed deterministically and summarized for prompts. Images or captures are sent to models only when a task explicitly needs visual review.

## Automated testing requirements
Tool policy denials, MCP gateway allow and deny, vendored-hash mismatch, executable resolution from operator config only, preview rendering with synthetic assets.

## Acceptance scenarios
Synthetic game project: browse a model and play an animation; trace a source asset to its runtime file; a task uses a granted read-only tool, and a denied write tool fails closed. Synthetic web project: browse its UI screenshots and API schema.

## Definition of done
All rows `[x]` on synthetic projects; no managed project tool executed.

## Dependencies on other milestones
C, C.5 (B.5 optional). Feeds F and G.

## Current implementation status
Not started. Assets nav entry is disabled. Pawns tooling is inventoried in [PAWNS.md](../PAWNS.md) only.

## Remaining work
All.

## Known blockers
Agent-design D9 (when to enable MCP, which tools) and D14 (paid generation) need decisions.
