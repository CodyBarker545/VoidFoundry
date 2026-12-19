# Milestone E — Asset studio and tool integration

Status: `[ ]` pending. [Master roadmap](../MILESTONE.md). Design input: `agent-design/GUARDRAIL_POLICIES.md` §6–7, §16–17; [PAWNS.md](../PAWNS.md) for one example inventory.

## Purpose
Let projects use approved external tools (MCP servers, Blender, Godot, Meshy and others) under platform control, move assets in and out of the worker safely, and let the studio director inspect and approve assets visually. Design: [AGENT_RUNTIME.md §13–14](../AGENT_RUNTIME.md#13-assets-in-and-out-of-the-worker).

> Revised 2026-12-15: in trusted local mode (default), agents already use the operator's own Blender MCP, Godot MCP and Meshy setup from Milestone C (C22). E's priority for local mode is the asset side: `assets.mode` (`copy`, `link`, `none`), the asset exit with previews and per-asset approval, Meshy job and cost tracking, and placement into the project. The worker-side tool rows below apply to isolated mode only.

## Expected user experience
The Assets page shows a project's assets with previews: 3D models and animations for games, and suitable previews for software projects (images, diagrams, API schemas, UI screenshots, test reports). Tool recommendations from B.5 appear on the Projects page; the operator grants individual tools; agents can use only granted tools through the gateway.

## Prerequisites
C (session manager, contracts, local mode) and C.5 (workbench). B.5 tool recommendations are optional input. Read [SECURITY.md](../SECURITY.md) and [AGENT_RUNTIME.md](../AGENT_RUNTIME.md).

## Functional requirements
| Status | Requirement |
|---|---|
| `[ ]` | Project-specific tool discovery (detect configured tools and MCP declarations as data, never as configuration) |
| `[ ]` | Controlled tool registry: operator-owned, versioned, hashed tool definitions with per-tool policy |
| `[ ]` | MCP integration: platform-launched, vendored and hashed servers running inside the worker, exposed to the agent through the CLI's strict MCP configuration; read and run tools before write tools |
| `[ ]` | Blender integration: pinned Linux build in the worker, background mode, allowlisted scripts, and a Blender MCP against a platform-started instance where it works headless (else the Windows worker) |
| `[ ]` | Godot integration: pinned Linux (.NET) build in the worker, headless; Godot MCP server in the worker for both Claude Code and Codex; fixed commands for import, build, tests and export |
| `[ ]` | Meshy integration: platform-owned MCP tool in the worker; API key held on the host and added by the egress proxy only to granted requests; per-use approval with expected cost; per-project budget; results through the asset exit |
| `[ ]` | Read-only asset overlay into the worker (approved asset folders, LFS materialized by the platform, cached per project and revision) |
| `[ ]` | Asset exit: declared output folder and manifest, type and size checks, hashes and provenance, preview, per-asset approval bound to hash, placement in the project's storage mode (Git, LFS or ignored folder), registry adapter update, headless engine import |
| `[ ]` | Windows worker for Windows-only toolchains (Codex elevated Windows sandbox or a restricted local account), if a project needs one (OD11) |
| `[ ]` | Operator-owned hooks for agent sessions (project hooks stay data) |
| `[ ]` | Approved external development tools (linters, formatters, test runners) as typed invocations |
| `[ ]` | Asset browsing |
| `[~]` mock | Three.js model inspection (first slice: inline preview of a branch `.glb` on the Changes card; no inspection data or Assets page yet). 2026-12-19: the preview exists (`frontend/src/changes/AssetPreview.tsx`, `ChangeAssets` used at `Execution.tsx:12` and `Workbench.tsx:5`; T-BE-25 `3689f2c`, three 0.187.0); the viewer was never rendered with real WebGL, so the evidence is mock (jsdom) only. |
| `[x]` | Review flag for a branch `.glb` (T-BE-36): a valid `.glb` within 50 MiB on a local branch is a `GP-ASSET-1` finding (merge needs the operator's confirm), other binaries stay refused, the gate diff holds blob ids so a 5+ MiB file keeps; the workbench kept-session id also serves the asset routes; the asset list shows "3D asset: review before merging" |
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
Tool grants are an operator workflow, never a profile field or model output. Paid services (for example Meshy) off by default and need per-use approval; their API keys never enter the worker. Assets leave the worker only through the asset exit; files changed inside the read-only overlay are rejected. Write-capable MCP tools stay denied until separately approved. MCP server paths in project files are untrusted data.

## Backend deliverables
`tools.py` (registry, policy), `gateway.py` extensions for MCP and commands, `assets.py` (indexing, adapters, traceability).

## Frontend deliverables
Assets page with Three.js viewer and animation player; tool grants view on Projects; software-project previews.

## Database requirements
`tools`, `tool_versions`, `tool_grants`, `asset_index`, `asset_links`, `asset_outputs` (hash, provenance, decision), `paid_usage` (Meshy jobs and cost).

## Agent responsibilities
Art and animation specialists use granted tools only inside task contracts. Reviewers inspect asset validation results.

## Provider requirements
None new. Captures sent to providers require disclosure and approval.

## Token efficiency considerations
Asset metadata and dependency graphs are computed deterministically and summarized for prompts. Images or captures are sent to models only when a task explicitly needs visual review.

## Automated testing requirements
Tool policy denials, MCP gateway allow and deny, vendored-hash mismatch, executable resolution from operator config only, preview rendering with synthetic assets.

## Acceptance scenarios
Synthetic game project: an agent writes a Blender script that produces a model, the model leaves through the asset exit, is previewed and approved, and is placed and imported by headless Godot; a Meshy request is approved, charged to the budget and its model arrives the same way; browse a model and play an animation; trace a source asset to its runtime file; a task uses a granted read-only tool, and a denied write tool fails closed. Synthetic web project: browse its UI screenshots and API schema.

## Definition of done
All rows `[x]` on synthetic projects; no managed project tool executed.

## Dependencies on other milestones
C, C.5 (B.5 optional). Feeds F and G.

## Current implementation status
First slice only (2026-12-17, T-BE-25): a `.glb` that a kept task branch adds or modifies is listed on its Changes card (path, size, sha256, GLB header check) and previewed inline with three.js (orbit, zoom, reset), read from the branch with `git cat-file`. This is a derived listing, no table, read-only. Still not built: the asset exit with manifest and provenance, per-asset approval bound to hash, placement, generation tools, the Assets page, animation, non-GLB formats. The Assets nav entry is disabled. Pawns tooling is inventoried in [PAWNS.md](../PAWNS.md) only.

## Remaining work
All.

## Known blockers
Agent-design D9 (when to enable MCP, which tools) and D14 (paid generation) need decisions.
