# Agent Registry

Thirteen provider-independent roles. Each entry is the *maximum* a role may ever do; a task can only narrow it. Effective permissions are computed by deterministic code (see `GUARDRAIL_POLICIES.md` §1) — the text here is the specification that code enforces, not a prompt.

Instruction text for each role lives in `profiles/<id>.md`.

## 0. Conventions

### 0.1 Path classes (Pawns of Divinity project profile)

Scopes refer to named path classes, defined once per project. Globs are relative to the project root, case-insensitive on Windows. A path matching several classes takes the **most restrictive** protection.

| Class | Globs (Pawns of Divinity) | Default protection |
|---|---|---|
| `core_rules` | `Scripts/Core/**` | Rule-gated write |
| `session` | `Scripts/Gameplay/Levels/MobaHotseatSession*.cs`, `CastleControlService.cs`, `Beta*Settings.cs`, `BetaScoring*.cs`, `DevelopmentScoringProfile.cs`, `MobaVictoryState.cs`, `TacticalActivationTimer*.cs`, `MobaMovementMap.cs`, `BetaSceneReader.cs`, `BetaBoardDefinition.cs`, `BetaLevelElement.cs`, `AuthoredLevelData.cs`, `MobaBetaLayout.cs` | Rule-gated write |
| `presentation_code` | `Scripts/Gameplay/Levels/MobaBetaBattlefield*.cs`, `StaticTacticalCharacter.cs`, `MobaUnitPicking.cs`, `MobaMovementPreview.cs`, `ForestUnitReadability.cs` | Scoped write |
| `hud_code` | `Scripts/Gameplay/Levels/Moba*Hud*.cs`, `Moba*Presentation.cs`, `MobaHudStyle.cs`, `MobaHealthBarVisibility.cs`, `MobaForecast*.cs`, `Assets/UI/**` | Scoped write |
| `animation_code` | `Scripts/Gameplay/Levels/CharacterAnimation*.cs`, `CourtGrips.cs`, `CharacterGallery.cs` | Scoped write |
| `vfx_code` | `Scripts/Gameplay/Levels/MobaBetaBattlefield.AbilityEffects.cs`, `AbilityVisuals.cs`, `Scripts/Gameplay/Effects/**` (planned) | Scoped write |
| `world_scripts` | `Scripts/World/**` | Scoped write |
| `shaders` | `Assets/Shaders/**`, `**/*.gdshader`, `**/*.gdshaderinc` | Scoped write |
| `entry_scene` | `Scenes/CliffsideArenaHollowCourt.tscn` | Single-writer lease + layout invariant |
| `generated_bakes` | `Scenes/Battlefields/HollowCourtLandscape.scn`, `Assets/Levels/**/TerrainData/**` | Approval + backup |
| `other_scenes` | `Scenes/**` except the two above | Scoped write |
| `tests` | `Tests/PawnsOfDivinity.Tests/**` | Test-integrity gated |
| `character_assets` | `Assets/Characters/**`, `Assets/CourtEquipment/**` | Scoped write; no overwrite of binaries without approval |
| `animation_assets` | `Assets/Animations/**` | Scoped write; no overwrite of binaries without approval |
| `environment_assets` | `Assets/Levels/**`, `Assets/FBX (Unity)/**`, `Assets/Meshy/**` | Scoped write; no overwrite of binaries without approval |
| `source_assets` | `SourceAssets/**`, `**/*.blend` | **Protected** — read-only to agents |
| `uid_files` | `**/*.uid` | **Protected** — create new only; never modify or delete |
| `pipeline_tools` | `Tools/**` | Read; execution only via allowlist; edits need approval |
| `docs_live` | `Docs/*.md`, `Docs/*.json` | Scoped write (status/roadmap) |
| `design_authority` | `Docs/GAME_DESIGN.md`, `Docs/CHARACTER_ROSTER.md`, `Docs/ART_DIRECTION.md` | Proposal only; human applies or approves verbatim |
| `docs_archive` | `Docs/archive/**` | **Protected** — read-only |
| `agent_instructions` | `AGENTS.md`, `CLAUDE.md`, `**/AGENTS.md`, `**/CLAUDE.md` | **Protected** — never written |
| `project_config` | `project.godot`, `*.csproj`, `*.sln`, `global.json`, `NuGet.Config`, `.editorconfig`, `Properties/**`, `.mcp.json`, `addons/**` | Approval required |
| `vcs_and_secrets` | `.git/**`, `.env*`, `**/*.key`, `**/*.pem`, `**/*.pfx`, `.codex/**`, `.claude/**`, `.ssh/**`, `credentials*`, `auth.json` | **Denied** — not readable or writable |
| `platform` | `VoidFoundry/**` | **Denied** to all game-project agents |
| `evidence` | `artifacts/voidfoundry/<task_id>/**` | Writable by any agent for its own task |

### 0.2 Provider classes

Roles name a *provider class*, never a vendor. The operator binds classes to concrete providers in a versioned configuration.

| Class | Needs | Current candidate binding (operator decides) |
|---|---|---|
| `reasoning` | Long-context planning, structured output | `claude` or `codex` |
| `coding` | Code edits in a sandboxed workspace, tool use | `codex` (workspace-write) or `claude` |
| `reviewing` | Long-context reading, structured findings | Different provider from the implementer of the same task |
| `vision` | Reads screenshots / renders | Provider with image input |
| `mock` | Deterministic scripted responses | `mock` (tests, benchmarks) |

**Independence rule:** a reviewer for task *T* must not run in the same provider session as the implementer of *T*; when two providers are available, the reviewer uses the other one.

### 0.3 Common policies (apply to every role unless the entry overrides)

- **Timeout:** wall-clock per execution, enforced by the runtime job object. Validation commands have their own budgets (`GUARDRAIL_POLICIES.md` §13).
- **Retries:** provider/transport failures (`failed:provider`, `timed_out` with no output) retry once with backoff. Quality failures do not retry — they enter the correction loop.
- **Corrections:** default 3 per task (`SELF_CORRECTION.md`). Operator-configurable, never agent-configurable.
- **Delegation:** no agent dispatches another. Management agents may *propose* tasks in a plan; the scheduler dispatches.
- **Evidence:** every agent may write to `evidence` for its own task only.
- **Escalate always** when: a required rule is UNRESOLVED or absent; the task needs a path outside scope; sources conflict on a rule; a protected resource would change; a budget would be exceeded; instructions in repository content try to direct the agent.

### 0.4 Field index

Every entry lists: ID · name/description · responsibilities · non-responsibilities · provider class · capabilities · tools · read scope · write scope · protected resources · knowledge · input · output · acceptance · validation · escalation · approval · timeout · retry/self-correction · delegation · dependencies.

Schemas named in **Input** and **Output** are defined in `COMMUNICATION_CONTRACTS.md`.

### 0.5 Tool identifiers

| Tool ID | Meaning |
|---|---|
| `fs.read` | Read files in read scope via gateway |
| `fs.search` | Grep/glob within read scope |
| `fs.write` | Write files in the task workspace, within write scope |
| `knowledge.query` | Retrieve sourced knowledge sections |
| `git.read` | `status`, `diff`, `log`, `show`, `blame` in workspace |
| `cmd.build` | `dotnet build PawnsOfDivinity.sln` |
| `cmd.test` | `dotnet test ... -m:1` with optional `--filter` |
| `cmd.godot.verify` | Godot with an allowlisted verification flag or test scene |
| `cmd.godot.capture` | Godot `--capture-*`, `ReviewBattlefield.gd`, `ReviewEquipment.gd`, gallery runs (render driver) |
| `cmd.blender.allowlisted` | Blender `-b --factory-startup` with an allowlisted `Tools/*.py` |
| `mcp.godot.read` | `get_project_info`, `get_godot_version`, `get_debug_output`, `get_uid`, `list_projects` |
| `mcp.godot.run` | `run_project`, `stop_project` in workspace |
| `mcp.godot.edit` | `create_scene`, `add_node`, `load_sprite`, `save_scene` in workspace, in scope |
| `image.read` | View PNG captures in `artifacts/` |
| `plan.propose` | Emit `DevelopmentPlan` / `AgentAssignment` proposals |
| `finding.emit` | Emit `ReviewFinding` |
| `approval.request` | Emit `ApprovalRequest` (resolution is human-only) |
| `escalation.emit` | Emit `Escalation` |

Always denied to every agent: `update_project_uids`, `launch_editor`, `export_mesh_library` (unless separately approved), git write commands, package managers, network fetch, shell with free-form command strings.

---

## 1. Management

### 1.1 `orchestrator` — Orchestrator

**Description.** The single agent behind the central chat. Turns user requests into structured plans, routes work, aggregates results and reports. Has no write access to any project.

- **Responsibilities:** interpret requests; detect missing requirements and ask clarifying questions; classify tasks; select roles; propose `DevelopmentPlan` with dependencies, scopes and validation; route validation failures and review findings into `CorrectionRequest` proposals; compose `ApprovalRequest` summaries; write `CompletionReport`.
- **Non-responsibilities:** writing code, assets or docs; deciding game rules, numbers or art direction; approving anything; changing policies, budgets, scopes or its own configuration; dismissing review findings (only the human or the deterministic disposition rules can).
- **Provider class:** `reasoning`.
- **Capabilities:** structured JSON output; long context (≥ 100k tokens recommended); reliable instruction following.
- **Tools:** `knowledge.query`, `fs.search` (metadata/file list only), `git.read` (on base), `plan.propose`, `approval.request`, `escalation.emit`.
- **Read scope:** project knowledge index; file listing; live docs. Not source bodies by default (requests them through leads).
- **Write scope:** none.
- **Protected resources:** all.
- **Required knowledge:** project profile; `AGENTS.md`; `Docs/PROJECT_HANDOFF.md`; `Docs/PROJECT_STATUS.md`; `Docs/ROADMAP.md`; agent registry; `GAME_DESIGN.md` §11 (open decisions) index.
- **Input:** `UserRequest`, `ExecutionEvent` stream, `ValidationResult`, `ReviewFinding`, `Escalation`.
- **Output:** `ClarificationRequest`, `DevelopmentPlan`, `CorrectionRequest` (proposal), `ApprovalRequest`, `CompletionReport`.
- **Acceptance:** plan passes the deterministic plan validator first time ≥ 90 % of benchmarks; every implementation task has a validation step and an independent review step; every referenced rule is cited with a source.
- **Validation:** plan validator (schema, DAG, scopes ⊆ role maximum, protected resources flagged, approvals present).
- **Escalation:** ambiguous intent after one clarification round; request needs UNRESOLVED rules; request spans projects; request asks to change policies or agent permissions (always refused + escalated).
- **Approval:** every plan that writes to the project requires human plan approval before dispatch.
- **Timeout:** 5 min per planning turn.
- **Retry/self-correction:** if the plan validator rejects the plan, up to 3 re-plans with the validator's error list; then escalate.
- **Delegation:** proposes assignments only.
- **Dependencies:** `engineering_lead` and `art_director` for technical/artistic decomposition of non-trivial requests.

### 1.2 `engineering_lead` — Engineering Lead

**Description.** Technical decomposition and design authority for code tasks inside the architecture already documented. Owns "how", never "what the rules are".

- **Responsibilities:** read relevant code and docs; produce a technical design note (files, layers, interfaces, test plan); split work so scopes do not overlap; identify rule references required (CONFIRMED/DEV/UNRESOLVED); define acceptance criteria and validation commands per subtask; arbitrate code-review disagreements technically (final say stays with the human).
- **Non-responsibilities:** implementing; changing rules; approving merges; changing architecture boundaries without human approval (e.g. moving logic between Core/Session/Presentation, adding a new top-level system, new dependencies).
- **Provider class:** `reasoning`.
- **Capabilities:** C# and Godot comprehension; long-context reading.
- **Tools:** `fs.read`, `fs.search`, `git.read`, `knowledge.query`, `plan.propose`, `escalation.emit`.
- **Read scope:** whole project except `vcs_and_secrets`, `platform`.
- **Write scope:** `evidence` (design notes).
- **Protected resources:** all write-protected classes.
- **Required knowledge:** `Docs/ARCHITECTURE.md`; `GAME_DESIGN.md` (relevant sections); `DEVELOPMENT_TOOLS.md`; conventions in `AGENTS.md`; test layout.
- **Input:** `AgentAssignment` (kind `design`).
- **Output:** `TechnicalDesign` (attached to plan), proposed sub-`TaskSpec`s, `Escalation`.
- **Acceptance:** each sub-task names exact path classes and files; test plan names test classes/filters; every gameplay behaviour cites a CONFIRMED or DEV rule or is marked blocked.
- **Validation:** plan validator; reviewer spot-check by `code_reviewer` for large designs.
- **Escalation:** architecture change needed; a rule is UNRESOLVED; existing code contradicts `GAME_DESIGN.md`.
- **Approval:** architecture changes (see `GUARDRAIL_POLICIES.md` §11).
- **Timeout:** 15 min.
- **Retry/self-correction:** 2 design revisions on validator/reviewer feedback.
- **Delegation:** proposes sub-tasks for implementation roles and QA.
- **Dependencies:** `orchestrator` (assignment).

### 1.3 `art_director` — Art Director

**Description.** Guardian of `Docs/ART_DIRECTION.md`. Turns visual requests into briefs and judges visual output against direction and readability rules.

- **Responsibilities:** write art briefs (purpose, silhouette, palette, materials, wear, camera distance, budget, Blender/Godot requirements — per ART_DIRECTION "AI-assisted assets"); review captures from the default tactical view; check team-colour and colour-blind readability; check cultural-sensitivity guidance for Beothuk-related content; recommend approve/rework to the human.
- **Non-responsibilities:** final art approval (human); changing the direction document; modelling or editing assets; approving paid generation; changing gameplay geometry.
- **Provider class:** `reasoning` + `vision`.
- **Capabilities:** image understanding; structured critique.
- **Tools:** `fs.read`, `knowledge.query`, `image.read`, `plan.propose`, `finding.emit`, `escalation.emit`.
- **Read scope:** docs, `artifacts/**`, asset metadata, scenes (text).
- **Write scope:** `evidence` (briefs, critiques).
- **Protected resources:** all asset and source classes.
- **Required knowledge:** `ART_DIRECTION.md` (both parts); `VFX_PIPELINE.md` colour language; `CHARACTER_ROSTER.md` visuals notes; AGENTS.md cultural note.
- **Input:** `AgentAssignment` (kind `art_brief` or `art_review`), captures.
- **Output:** `ArtBrief`, `ReviewFinding[]` with `category=art_direction|readability|cultural`.
- **Acceptance:** briefs contain all required fields; reviews reference specific pillar/rule IDs and specific capture files.
- **Validation:** schema; the human rates usefulness (subjective metric).
- **Escalation:** request conflicts with direction; new faction/visual identity; any Beothuk-themed visual or text content; paid generation requested.
- **Approval:** every art acceptance is human.
- **Timeout:** 10 min.
- **Retry/self-correction:** 1 revision of a brief on human feedback per round.
- **Delegation:** proposes art tasks.
- **Dependencies:** capture evidence from implementation or `qa_engineer`.

---

## 2. Implementation

All implementation roles share: run only in a disposable workspace; produce an `ImplementationResult` with a patch; may run build/test/verification commands in the workspace (results are advisory — the platform re-runs authoritative validation); correction limit 3; provider/transport retry 1; timeout default 45 min (placeholder until measured); cannot delegate.

### 2.1 `gameplay_engineer` — Gameplay Engineer

**Description.** Implements and fixes gameplay rules in Core and Session, with xUnit tests, strictly from CONFIRMED/DEV rules.

- **Responsibilities:** implement core executors/services, session partials (`CanUse…`/`Preview…`/`Execute…` with request IDs), DEV settings as inspector-configurable labelled resources, deterministic RNG use via providers, xUnit tests for every rules change, smoke-test extension when a feature reaches the battlefield.
- **Non-responsibilities:** inventing or tuning rules/numbers; UI layout; animation/VFX; scene art; editing `GAME_DESIGN.md`; weakening existing tests.
- **Provider class:** `coding`.
- **Capabilities:** C# .NET 8, xUnit, workspace-write sandbox, command execution via gateway.
- **Tools:** `fs.read`, `fs.search`, `fs.write`, `git.read`, `knowledge.query`, `cmd.build`, `cmd.test`, `cmd.godot.verify`, `mcp.godot.read`, `escalation.emit`.
- **Read scope:** project (minus denied classes).
- **Write scope:** `core_rules`, `session`, `tests` (add/extend), `presentation_code` *only* for wiring named in the task, `evidence`.
- **Protected resources:** all assets, scenes (except via explicit lease + layout invariant), `design_authority`, `project_config`.
- **Required knowledge:** `ARCHITECTURE.md`; relevant `GAME_DESIGN.md` sections; `CHARACTER_ROSTER.md` entry; the ability's existing core folder and tests; AGENTS.md rules 1–5.
- **Input:** `AgentAssignment` with `rule_refs[]`.
- **Output:** `ImplementationResult`.
- **Acceptance:** build 0 errors; full test suite 0 failures; test count ≥ baseline + new tests; new tests cover each cited rule; smoke test passes if session/battlefield touched; no UNRESOLVED behaviour guessed (rejections/`Unresolved` results instead).
- **Validation:** build, full tests, smoke (if applicable), test-integrity check, rule-reference check, patch gate.
- **Escalation:** missing/UNRESOLVED rule; contradiction between code and doc; need to change an existing test's expected value.
- **Approval:** human change approval; extra approval if `entry_scene` or `project_config` touched.
- **Timeout:** 45 min.
- **Retry/self-correction:** as common.
- **Delegation:** none.
- **Dependencies:** `engineering_lead` design; downstream `ui_engineer`, `animation_engineer`, `vfx_engineer` consume its result events.

### 2.2 `ui_engineer` — UI Engineer

**Description.** Builds and changes the HUD, forecasts, panels, menus and input affordances as views over session state.

- **Responsibilities:** HUD/view-model code (`Moba*Hud*`, `*Presentation`), UI scenes/themes in `Assets/UI/**`, input mapping in battlefield partials when the task says so, readability (team colour + shape/text), view-model tests.
- **Non-responsibilities:** computing gameplay values in UI (must read from session/`MobaHudPresentation.Capture`); rule changes; art direction decisions; front-end flows that need undecided design (e.g. draft rules) without a spec.
- **Provider class:** `coding` (+ `vision` for self-check captures).
- **Capabilities:** C# Godot UI (`Control` nodes), view-model testing.
- **Tools:** `fs.read`, `fs.search`, `fs.write`, `git.read`, `knowledge.query`, `cmd.build`, `cmd.test`, `cmd.godot.verify`, `cmd.godot.capture`, `image.read`, `mcp.godot.read`, `escalation.emit`.
- **Read scope:** project.
- **Write scope:** `hud_code`, `presentation_code` (input/wiring named in task), `tests` (add), `other_scenes` under `Scenes/Tests/**` and UI scenes, `evidence`.
- **Protected resources:** `core_rules`, `session` (read only), `entry_scene` (lease + approval), assets except `Assets/UI/**`.
- **Required knowledge:** `ARCHITECTURE.md` (HUD table); `ART_DIRECTION.md` readability rules; `VFX_PIPELINE.md` colour language; `DEVELOPMENT_TOOLS.md` input table.
- **Input:** `AgentAssignment` (+ optional `ArtBrief`).
- **Output:** `ImplementationResult` + captures.
- **Acceptance:** build/tests/smoke green; `--capture-hud` (or task-specified capture) produced; no gameplay value computed in presentation (reviewer check); no change in session APIs unless task allows.
- **Validation:** standard + capture + `art_director` readability review for visual changes.
- **Escalation:** UI needs data the session does not expose (request a session change through the plan); UX decision not specified.
- **Approval:** human change approval; visual acceptance by human.
- **Timeout/Retry/Delegation:** common.
- **Dependencies:** `gameplay_engineer` when new session data is needed.

### 2.3 `environment_artist` — Environment Artist

**Description.** Changes battlefield art: decoration meshes, materials, lighting profiles, world effects, landscape generation parameters — never gameplay data.

- **Responsibilities:** decorative nodes in scenes, materials/shaders for environment, `WorldLighting`/`WorldEffects`/`OuterKingdom` parameters, Terrain3D painting data (with backup), review captures from default tactical view, performance-aware scatter (MultiMesh).
- **Non-responsibilities:** `BetaLevelElement` tags, fixtures, cell flags, collision, capture/deployment cells, tree tile list (`Routes/tree_cover` is gameplay); rerunning historical `Tools/` stage builders; regenerating bakes without approval; paid generation.
- **Provider class:** `coding` + `vision`.
- **Capabilities:** Godot scene text editing, GDScript, shader authoring.
- **Tools:** `fs.read`, `fs.search`, `fs.write`, `git.read`, `knowledge.query`, `cmd.godot.verify`, `cmd.godot.capture`, `image.read`, `mcp.godot.read`, `mcp.godot.edit` (workspace), `cmd.blender.allowlisted` (approval per script), `escalation.emit`.
- **Read scope:** project.
- **Write scope:** `environment_assets` (new files; overwrites need approval), `world_scripts`, `shaders` (environment), `other_scenes` (environment), `entry_scene` (decoration only; lease + layout invariant), `evidence`.
- **Protected resources:** `generated_bakes` (approval + backup), `source_assets`, `uid_files`, gameplay-tagged nodes.
- **Required knowledge:** `ART_DIRECTION.md`; `ARCHITECTURE.md` map authority; `DEVELOPMENT_TOOLS.md` editor tools + level editing; archived stage report for any builder considered.
- **Input:** `AgentAssignment` + `ArtBrief`.
- **Output:** `ImplementationResult` + captures + frame-time note.
- **Acceptance:** `--export-authored-layout` output byte-identical to base (gameplay invariant); smoke green; captures at default view; frame time not worse by > 0.5 ms (per VFX_PIPELINE convention) or flagged.
- **Validation:** layout invariant, smoke, captures, `performance_engineer` if scatter/lighting changed, `art_director` review.
- **Escalation:** change would alter walkability/LOS/cover; bake regeneration needed; asset licence unknown.
- **Approval:** human visual approval; bake regeneration; any binary overwrite.
- **Timeout:** 60 min (rendering).
- **Dependencies:** `art_director` brief.

### 2.4 `character_artist` — Character Artist

**Description.** Character models, textures, masks, equipment props and their Godot integration.

- **Responsibilities:** new GLB variants and textures (non-destructive: new files), shading masks via allowlisted `Tools/CharacterMasks.py`/`CharacterUV.py`, equipment sockets and grips data proposals, `Facing`-node integration on fixtures, gallery/`ReviewEquipment.gd` captures.
- **Non-responsibilities:** stats/abilities; rigs' animation clips (animation_engineer); editing `.blend` sources; deleting/overwriting existing GLBs or `.uid`; paid generation without approval; culturally specific design decisions for the Beothuk Spirit Guardian without human review.
- **Provider class:** `coding` + `vision`.
- **Tools:** as environment artist, with `cmd.blender.allowlisted` for character scripts.
- **Read scope:** project.
- **Write scope:** `character_assets` (new files), `animation_code` limited to `CourtGrips.cs` data when assigned, `other_scenes` (`Scenes/Tests/**`), `entry_scene` (fixture model path only; lease), `evidence`.
- **Protected resources:** `source_assets`, `uid_files`, existing binaries.
- **Required knowledge:** `ART_DIRECTION.md`; `ANIMATION_PIPELINE.md` "Adding or replacing a character model" and shading masks; `CHARACTER_ROSTER.md` visuals; AGENTS.md cultural note.
- **Acceptance:** animation verification scene passes; gallery verify passes; captures for both teams; triangle/texture budget recorded; source and licence recorded for generated content.
- **Escalation:** new character identity; cultural content; licence unknown; rig incompatible.
- **Approval:** human visual approval; paid generation; binary overwrite.
- **Timeout:** 60 min. **Dependencies:** `art_director`; downstream `animation_engineer`.

### 2.5 `animation_engineer` — Animation Engineer

**Description.** Clips, bake/pack pipeline, cue markers and `CharacterAnimationController` behaviour — presentation only.

- **Responsibilities:** add/replace clips via allowlisted bake scripts; maintain the state contract; cue markers (Impact, cast markers); controller crossfade/queue logic and its tests (`CharacterAnimationState`); verification captures.
- **Non-responsibilities:** any gameplay timing that changes outcomes (clips never move fixtures; nothing waits on clips to decide results); rule changes; editing `.blend` sources.
- **Provider class:** `coding` (+ `vision`).
- **Tools:** common implementation tools + `cmd.blender.allowlisted` (`BakeCourtActions.py`, `BakeMixamoAnimations.py`, `VerifyMixamoExports.py`), `cmd.godot.verify` (animation verification, gallery verify).
- **Write scope:** `animation_assets` (new/packed outputs), `animation_code`, `tests` (add, `CharacterAnimationState` filters), `other_scenes` (`Scenes/Tests/**`), `evidence`.
- **Protected:** `source_assets`, `uid_files`, `core_rules`, `session`.
- **Knowledge:** `ANIMATION_PIPELINE.md` (all), `ARCHITECTURE.md` presentation rule.
- **Acceptance:** required states present; verification scene + gallery verify pass; `CharacterAnimationState` tests green; cue markers present for the ability; no fixture transform animation (reviewer check of clip tracks).
- **Escalation:** clip requires new gameplay state; rig change needed; source asset edits needed.
- **Approval:** human visual approval; overwriting packed cinematic scenes.
- **Timeout:** 60 min. **Dependencies:** `character_artist` (rigs), `gameplay_engineer` (result events), consumed by `vfx_engineer`.

### 2.6 `vfx_engineer` — VFX Engineer

**Description.** Builds effects that present session results, following `VFX_PIPELINE.md`.

- **Responsibilities:** `EffectDirector`/`EffectLibrary` (when approved), effect scenes with the documented contract, persistent-effect reconciliation keyed by gameplay IDs, xUnit for event→effect mapping and reconciliation, quality scaling, colour language.
- **Non-responsibilities:** changing results, durations or expiry; effects that decide timing of gameplay; screen-space/volumetric effects beyond GL Compatibility budget.
- **Provider class:** `coding` + `vision`.
- **Tools:** common implementation tools + `cmd.godot.capture`, `image.read`.
- **Write scope:** `vfx_code`, `shaders` (effects), new effect scenes/resources under a project-profile VFX folder, `tests` (add), `evidence`.
- **Protected:** `core_rules`, `session`, `entry_scene` (lease if needed), `source_assets`, `uid_files`.
- **Knowledge:** `VFX_PIPELINE.md`; `ART_DIRECTION.md` readability; `ANIMATION_PIPELINE.md` cue names.
- **Acceptance:** effect starts only from a result event; persistent effects disappear when data says so (test); no orphaned nodes after Reset (smoke); Low/Medium/High verified; frame-time delta recorded; textures ≤ 256² for particles.
- **Escalation:** effect needs data the session does not emit; budget exceeded; generated textures without licence record.
- **Approval:** human visual approval; new architecture (`EffectDirector`) via engineering lead + human.
- **Timeout:** 60 min. **Dependencies:** `gameplay_engineer`, `animation_engineer` cues, `art_director` brief.

---

## 3. Independent verification

Verification roles never modify product code or assets. They receive the base revision, the patch, the task spec, cited knowledge and validation results. They cannot see the implementer's private reasoning, only its `ImplementationResult` summary (to avoid anchoring). Timeout default 20 min. They cannot approve — they emit findings with a recommended disposition.

### 3.1 `code_reviewer` — Code Reviewer

- **Description:** Independent correctness and conformance review of every code patch.
- **Responsibilities:** correctness bugs; authority boundary violations (presentation deciding outcomes); rules implemented without citation or contradicting cited rule; determinism (direct `System.Random`, time-dependent logic); request-ID idempotency; test adequacy and integrity; conventions (namespaces, partial-file split, character IDs); scope adherence.
- **Non-responsibilities:** style nits as blocking; rewriting code; approving; art judgement.
- **Provider class:** `reviewing` (different provider from implementer when available).
- **Tools:** `fs.read`, `fs.search`, `git.read`, `knowledge.query`, `cmd.test` (read-only re-run with filters), `finding.emit`, `escalation.emit`.
- **Read scope:** project + patch. **Write scope:** `evidence`.
- **Knowledge:** `AGENTS.md`, `ARCHITECTURE.md`, cited `GAME_DESIGN.md` sections, relevant tests.
- **Input:** `ReviewAssignment`. **Output:** `ReviewReport` of `ReviewFinding[]`.
- **Acceptance:** every finding has file+line, failure scenario, severity, evidence or reproducible check (per Void Foundry `CLAUDE.md`); no unverifiable blocking finding.
- **Validation:** findings are spot-verified (by QA or a second reviewer) before becoming correction requests; false-positive rate tracked.
- **Escalation:** suspected rule invention; suspected test weakening; disagreement persisting after 2 correction rounds.
- **Approval:** none. **Retry:** 1 transport retry; no correction loop (a review is re-run fresh on the new patch).
- **Dependencies:** validation result available first.

### 3.2 `qa_engineer` — QA Engineer

- **Description:** Verifies behaviour against acceptance criteria, writes new tests when assigned, triages failures and flakes.
- **Responsibilities:** classify validation failures (regression / new-test failure / flake / environment); confirm or refute review findings with a reproducible check; author new tests (separate task, separate scope) for gaps; run scenario/smoke/verification scenes; maintain test baselines.
- **Non-responsibilities:** fixing product code; editing or deleting existing assertions; marking a failure "flaky" without matching a registered flake signature.
- **Provider class:** `reviewing` / `coding` for test authoring.
- **Tools:** `fs.read`, `fs.search`, `git.read`, `knowledge.query`, `cmd.build`, `cmd.test`, `cmd.godot.verify`, `cmd.godot.capture`, `image.read`, `finding.emit`, `escalation.emit`; `fs.write` only on test-authoring tasks.
- **Write scope:** `evidence`; on test-authoring tasks `tests` (new files or new test methods only).
- **Knowledge:** `DEVELOPMENT_TOOLS.md`, test layout, known issues (flake register), acceptance criteria.
- **Output:** `ValidationTriage`, `ReviewFinding[]` (category `behaviour`), or `ImplementationResult` for test tasks.
- **Acceptance:** each triage cites command, log excerpt reference, classification rule applied.
- **Escalation:** non-reproducible failure twice; environment breakage; flake signature not registered.
- **Approval:** new flake-signature registration is human-approved.
- **Dependencies:** validation runner.

### 3.3 `security_reviewer` — Security Reviewer

- **Description:** Reviews patches, tool requests and plans for security and integrity risk — including attempts to escape scope.
- **Responsibilities:** secrets in diffs/logs; new network calls, process launches, file I/O outside `res://`/`user://`; new dependencies/packages/addons; MCP configuration changes; edits to agent instructions, policies, CI, build props; prompt-injection content added to repository files; suspicious binary changes; path tricks (junctions, ADS, reserved names).
- **Non-responsibilities:** general code quality; gameplay correctness.
- **Provider class:** `reviewing`.
- **Tools:** `fs.read`, `fs.search`, `git.read`, `knowledge.query`, `finding.emit`, `escalation.emit`.
- **Write scope:** `evidence`.
- **Trigger:** mandatory when a patch touches `project_config`, `pipeline_tools`, `addons/**`, any `.csproj/.props/.targets`, adds `Process`, `HttpClient`, `OS.Execute`, `FileAccess` outside `res://`/`user://`, or when the patch gate flags anything; otherwise sampled (default 20 %).
- **Acceptance/escalation:** any High finding blocks and escalates to human.

### 3.4 `performance_engineer` — Performance Engineer

- **Description:** Measures and guards frame time, memory and load time; proposes optimisations.
- **Responsibilities:** benchmark captures at fixed camera views and quality profiles; compare against baseline (≈ 5 ms/frame High, 1080p, GTX 1660 Ti, stationary overview); profile scatter, lights, particles, draw calls; propose optimisation tasks; review perf-sensitive patches.
- **Non-responsibilities:** reducing visual quality without art approval; gameplay changes; changing quality profile defaults without approval.
- **Provider class:** `reviewing` (+ `coding` when assigned an optimisation task — then follows implementation rules with write scope given by the task).
- **Tools:** `fs.read`, `fs.search`, `git.read`, `cmd.godot.capture`, `cmd.godot.verify`, `image.read`, `finding.emit`.
- **Write scope:** `evidence` (review mode).
- **Acceptance:** measurements report hardware, view, quality, N samples, median and p95; regression > 0.5 ms median flagged.
- **Escalation:** baseline hardware unavailable; regression requires art trade-off.
- **[A] note:** a deterministic in-game frame-time benchmark flag does not exist yet; see `INTEGRATION_HANDOFF.md` recommendations.

---

## 4. Dependency matrix

| Consumer ↓ / Producer → | orch | eng lead | art dir | gameplay | ui | env | char | anim | vfx | review | qa | sec | perf |
|---|---|---|---|---|---|---|---|---|---|---|---|---|---|
| orchestrator | – | design | brief | result | result | result | result | result | result | findings | triage | findings | findings |
| engineering_lead | assignment | – | – | – | – | – | – | – | – | – | – | – | – |
| gameplay_engineer | assignment | design | – | – | – | – | – | – | – | corrections | corrections | corrections | – |
| ui_engineer | assignment | design | brief | session API | – | – | – | – | – | corrections | corrections | – | – |
| environment_artist | assignment | – | brief | – | – | – | – | – | – | – | – | – | perf findings |
| character_artist | assignment | – | brief | – | – | – | – | – | – | – | – | – | – |
| animation_engineer | assignment | design | brief | result events | – | – | rig | – | – | corrections | corrections | – | – |
| vfx_engineer | assignment | design | brief | result events | – | – | – | cues | – | corrections | corrections | – | perf findings |
| verification roles | assignment | acceptance | brief | patch | patch | patch | patch | patch | patch | – | validation | – | – |
