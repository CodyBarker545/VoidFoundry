# Void Foundry — Agent Architecture

**Status:** Design artifact (Phase 2 input). Nothing in this package is active configuration.
**Author:** Principal AI systems architect (Claude), for Nullspace Studios.
**Date:** 2026-12-15.
**First managed project:** Pawns of Divinity (`D:\SoftwareEng\Game`).

This document is the entry point to the agent-design package. It records what was found in the repositories, the architectural principles every other document follows, and the overall shape of the multi-agent system.

| Document | Purpose |
|---|---|
| `AGENT_ARCHITECTURE.md` | Repository findings, principles, system layers (this file) |
| `AGENT_REGISTRY.md` | The 13 agent roles: responsibilities, scopes, tools, policies |
| `ORCHESTRATION_WORKFLOW.md` | How one central chat becomes a validated, approved change |
| `COMMUNICATION_CONTRACTS.md` | Pydantic-ready message schemas |
| `GUARDRAIL_POLICIES.md` | Enforceable policies; instruction vs technical controls |
| `SELF_CORRECTION.md` | Bounded validate → review → correct loop |
| `AGENT_EVALUATION.md` | Metrics and the benchmark suite |
| `PROJECT_KNOWLEDGE.md` | Knowledge sources, authority, retrieval, freshness |
| `GAME_DEVELOPMENT_WORKFLOWS.md` | Eight worked orchestration plans |
| `INTEGRATION_HANDOFF.md` | How Codex should build this into Void Foundry |
| `profiles/*.md` | One reusable instruction profile per agent |

---

## 1. Repository findings

Every item is tagged **[V]** verified by reading the repository on 2026-12-15, or **[A]** assumption / inference that must be confirmed before it is relied on.

### 1.1 Pawns of Divinity — structure and architecture

- **[V]** Godot 4.7.2 .NET project; the repository root `D:\SoftwareEng\Game` *is* the Godot project. `project.godot` sets main scene `res://Scenes/CliffsideArenaHollowCourt.tscn`, renderer `gl_compatibility`, autoload `RetroWorld`, editor plugins Terrain3D and `hollow_court_retro_preview`.
- **[V]** Solution `PawnsOfDivinity.sln` → `PawnsOfDivinity.csproj` + `Tests/PawnsOfDivinity.Tests` (xUnit, 131 `.cs` files). `.NET 8` pinned by `global.json`; local NuGet feed `.nuget-local/`.
- **[V]** Three-layer authority model (`Docs/ARCHITECTURE.md`): **Core** (`Scripts/Core/**`, pure C#, namespace `PawnsOfDivinity.Core.*`) decides all gameplay; **Session** (`Scripts/Gameplay/Levels/MobaHotseatSession*.cs`, `CastleControlService`, scoring, timer) owns a match and validates commands with request IDs; **Presentation** (`MobaBetaBattlefield*.cs`, HUD, `StaticTacticalCharacter`, `CharacterAnimationController`, GDScript world tools, shaders) never decides outcomes.
- **[V]** `Scripts/Gameplay/Levels/` holds 136 entries and is the active game. Large partial classes are split by feature (`MobaBetaBattlefield.<Feature>.cs`, `MobaHotseatSession.<Feature>.cs`).
- **[V]** Map authority: tagged `BetaLevelElement` nodes and fixtures in the entry scene, read by `BetaSceneReader`. Meshes are decoration and must never be used to infer gameplay.
- **[V]** Legacy code exists (`Battlefield.cs`, `TacticalMap.cs`, `TacticalUnit.cs`, older `MobaBeta` and `CliffsideArena` scenes, a stray `Scenes/Scenes/...` copy, a nested `project.godot` under `Scenes/Battlefields/prototype/`).

### 1.2 Gameplay systems and authoritative rules

- **[V]** `Docs/GAME_DESIGN.md` is the single rules source. Every rule is labelled **CONFIRMED**, **DEV** (inspector-configurable stand-in) or **UNRESOLVED** (must be rejected, never guessed). §11 lists 17 open decisions; §12 lists superseded rules that must never be implemented.
- **[V]** Systems implemented in core: characters/stats, combat (physical/magic, weapon triangle, hit rolls, counters, follow-ups, shields, healing DR, delayed attacks), statuses, round lifecycle, 18 abilities, economy and shop, neutral goblins, castles/teleport/centre scoring, activation timer.
- **[V]** Determinism: randomness goes through `IRandomRollProvider` / `IRandomIndexProvider`; tests use scripted RNG (AGENTS.md rule 4).

### 1.3 Characters and abilities

- **[V]** Six IDs: `hooded_assassin`, `gentle_guardian`, `time_weaver`, `nigel`, `gravebound_colossus`, `beothuk_spirit_guardian`. Definitions in `Scripts/Core/Characters/Definitions/`; one folder per ability under `Scripts/Core/Abilities/<Character>/<Ability>/` (18 abilities).
- **[V]** In-match: one active per Hollow Court character (Smoke Bomb, Healing Light, Spectral Wall/Wailing Rampart, Spirit Frost, Provoking Roar). Shadow Strike, Brutal Knockback, Impaling Sentinel, Frostbite Arrow and all Time Weaver abilities are core-only. Time Weaver is excluded from Hollow Court by designer decision.
- **[V]** `Docs/CHARACTER_ROSTER.md` carries a production tracker (model/texture/rig/clips/VFX/SFX per character) and per-character "Open" items.
- **[V]** Cultural note in AGENTS.md: Beothuk Spirit Guardian's abilities are invented fiction and must not be presented as claims about Beothuk beliefs or practices.

### 1.4 Scenes, resources, models, rigs, animation

- **[V]** Scenes: entry scene; `Scenes/Battlefields/{HollowCourtLandscape.scn (generated bake), CliffsideArena, MobaBeta, prototype}`; `Scenes/Tests/{CharacterGallery, CharacterAnimationVerification, BattleShopTest}.tscn`.
- **[V]** Characters: `Assets/Characters/Generated/N64*.glb` (Hollow Court), `Assets/Characters/MobaBeta/*.glb` (older six), `Assets/Characters/NPC/Goblin.glb`. Sources under `SourceAssets/characters/` (`.blend`).
- **[V]** Animation state contract (`Docs/ANIMATION_PIPELINE.md`): required Idle, Walk, Attack, HitReaction, Death; optional fallbacks; Dodge/Block/Ability_Cast/Victory must be authored. Clips are in place and never move the fixture. Packed cinematic scenes in `Assets/Animations/Cinematic/`, cue markers (Impact, Smoke_VFX_Start, Healing_Resolve, Wall_Form, Arrow_Release, Taunt_Effect).
- **[V]** Pipeline: Blender 5.2 (`D:/Blender/blender.exe`) running `Tools/BakeCourtActions.py`, `Tools/BakeMixamoAnimations.py` etc.; Godot `Tools/PackCourtActions.gd`.

### 1.5 Environment, shaders and VFX

- **[V]** Hollow Court art pass: `WorldLighting.gd`, `WorldEffects.gd`, `OuterKingdom.gd` (procedural valley), Terrain3D lanes, baked `HollowCourtLandscape.scn`. Shaders: `Assets/Shaders/{Court,Retro}/`, `RangeZone.gdshader`, `Creek.gdshader`, `TerrainRelief.gdshaderinc`; global shader params in `project.godot`.
- **[V]** VFX (`Docs/VFX_PIPELINE.md`): mostly *planned*. Existing: cast rings/motes, shield bubble, ice glyphs, wall spikes (`MobaBetaBattlefield.AbilityEffects.cs`, `AbilityVisuals.cs`). Planned `EffectDirector` + `EffectLibrary` architecture; Priority A/B/C effect list; GL Compatibility budget rules; colour language hex values.
- **[V]** 175 pipeline scripts in `Tools/` (git-ignored), many historical "Stage" builders that **overwrite later hand edits** if rerun.

### 1.6 UI

- **[V]** HUD types: `MobaTacticalHud` (+`.OathSeal` forecast), `MobaCombatHud`, `MobaHudPresentation` (view model, `Capture(session,id)`), `MobaCombatPresentation`, `MobaCommandPresentation`, `MobaHudStyle`, health bars, hover card, shop UI (`MobaBetaBattlefield.Economy.cs`). HUD mock-ups in `.hud-transfer/` (purpose undocumented).
- **[V]** Not built: menus, match setup, draft, pause, settings, results screen.

### 1.7 Tests and validation commands

- **[V]** Commands (AGENTS.md):
  - `dotnet build PawnsOfDivinity.sln` — expect 0 errors, ~87 warnings.
  - `dotnet test Tests/PawnsOfDivinity.Tests/PawnsOfDivinity.Tests.csproj -m:1` — last recorded 3,635 passed / 0 failed.
  - `& $godot --path . -- --beta-smoke-test` — native regression over 15 fixtures, all five abilities and a shop round.
- **[V]** Further checks: `--verify-tactical-grid`, `--verify-tile-picking`, `--verify-model`, `--export-authored-layout`, `--grid-report`, `--capture-<name>`, `CharacterGallery.tscn -- --verify-gallery-abilities`, `CharacterAnimationVerification.tscn`, `ReviewBattlefield.gd`, `BakeLandscape.gd -- --verify-determinism`.
- **[V]** Known flake: intermittent `Handle is not initialized` can fail ~300 scene tests together; rerun resolves.
- **[A]** Wall-clock durations of the full test suite and smoke test are not recorded; timeouts in this package are placeholders until measured.
- **[A]** Whether `--beta-smoke-test` works with `--headless` is not stated; treat as requiring a rendering driver until verified.

### 1.8 Documentation and agent instructions

- **[V]** `AGENTS.md` (root) is the only agent instruction file; no `CLAUDE.md` exists. `Docs/` has 10 live docs plus two JSON source records; `Docs/archive/` (≈50 files) is read-only history.
- **[V]** Known documentation conflicts (useful as knowledge-system test cases): `DEVELOPMENT_TOOLS.md` says 3,423 tests passing while AGENTS.md / PROJECT_STATUS.md say 3,635; `README.md` describes the obsolete 16 × 16 prototype; the VS "Checks" launch profile uses obsolete `--smoke-test`.

### 1.9 Tools and MCP integrations

- **[V]** `.mcp.json` registers one MCP server: `godot` via `npx -y @coding-solo/godot-mcp@0.1.1`, with `GODOT_PATH` set. Exposed tools (observed in this session): `get_project_info`, `get_godot_version`, `list_projects`, `launch_editor`, `run_project`, `stop_project`, `get_debug_output`, `create_scene`, `add_node`, `load_sprite`, `save_scene`, `export_mesh_library`, `get_uid`, `update_project_uids`.
- **[V]** `DEVELOPMENT_TOOLS.md` lists optional Blender MCP and Meshy API (paid; needs approval). Neither is configured in `.mcp.json`.
- **[V]** `.github/` contains only `modernize/java-upgrade` (not relevant); no CI workflow exists.

### 1.10 Void Foundry (current Phase 1 state — read only, not modified)

- **[V]** `VoidFoundry/backend` (FastAPI, SQLAlchemy + Alembic on SQLite `var/foundry.db`, LangGraph, Pydantic v2, pywin32), `VoidFoundry/frontend` (Vite + React + Tailwind + Vitest), `scripts/{backend.ps1, frontend.ps1, verify.py}`.
- **[V]** `backend/agents.json` defines three roles: `orchestrator` (mock), `developer` (codex), `reviewer` (claude). `app/agents.py` pins `role` to those three literals, `tools=()`, `scope="scratch"`, `timeout ≤ 60`, `corrections=0`, `approval=True`, `access="read-only"` — i.e. Phase 1 is deliberately inert.
- **[V]** `app/policy.py` already implements deterministic path checks (no `..`, no drive anchors, no reparse points/symlinks, protected prefixes `.env .git .ssh .aws .codex .claude`, key/cert suffixes) and `approve_scratch` (only `var/scratch/run-*` empty git repos).
- **[V]** `app/process.py` runs providers inside a Windows Job Object with kill-on-close, a scrubbed environment allowlist, output size caps and a hard deadline.
- **[V]** `app/providers.py`: Codex runs `exec --sandbox read-only --ignore-user-config --json`; Claude runs `-p --output-format stream-json ... --tools "" --permission-mode dontAsk --strict-mcp-config --setting-sources "" --max-budget-usd 0.25`. Usage tokens are captured.
- **[V]** Database tables already exist for `projects`, `agents`, `agent_configurations` (versioned JSON settings), `tasks`, `agent_executions`, `execution_events`, `validation_results`, `review_findings`, `approval_requests`.
- **[V]** `app/projects.py` indexes the game by metadata only, never reading contents, and skips `VoidFoundry/`, `artifacts`, `obj`, `bin`, dot-folders.
- **[V]** `VoidFoundry/` is excluded from the game repository by the game's `.git/info/exclude` (`/VoidFoundry/`), by a `.gdignore`, and by an MSBuild `DefaultItemExcludes` pattern. During this design session (13:49 on 2026-12-15) Codex initialised an **independent nested Git repository** in `VoidFoundry/` (no commits yet). Its own `AGENTS.md`, `CLAUDE.md`, `docs/{AGENT_STANDARDS, ARCHITECTURE, DECISIONS, ROADMAP, SECURITY}.md` appeared at the same time.
- **[V]** Codex's `docs/ROADMAP.md` proposes Phase 2 as: manual provider auth and one bounded smoke per provider; an **isolated worker outside the nested repository**; approvals bound to task, project, session, configuration and revision; event replay, redaction and a read-only knowledge browser; then **one human-dispatched task** in a disposable worktree with deterministic validation and independent review. It defers autonomous scheduling, model evaluation, asset previews and MCP execution. This package is designed to slot into that sequence, not replace it (see `INTEGRATION_HANDOFF.md`).
- **[V]** `docs/AGENT_STANDARDS.md`: model text is untrusted; prose is never parsed into permission changes; registry settings describe intent while effective permissions come from deterministic code. `docs/SECURITY.md` lists residual risks (job objects do not restrict file/network access; read-only sandboxes may read outside cwd; path checks cannot defeat hardlinks or races).

---

## 2. Architectural principles

1. **Agents propose; deterministic code disposes.** No model output is executed or applied without passing a deterministic policy gate implemented in application code. The orchestrator is itself an agent and has no more authority than any other.
2. **Roles are provider-independent.** A role is a contract (inputs, outputs, scopes, tools, acceptance). A *provider binding* (Codex, Claude, mock, future local model) is a separate, versioned configuration that can change without changing the role.
3. **Isolated execution, gated integration.** Implementation agents work only inside a disposable workspace. Their result is a diff. The platform, not the agent, applies the diff to the real project, and only after validation, review and human approval.
4. **Least privilege per role and per task.** Each task's effective permission is the *intersection* of the role's maximum scope, the project's policy, and the task's declared scope. Nothing an agent emits can widen it.
5. **Independent verification.** The agent that wrote a change never certifies it. Reviewers run on a separate execution, ideally a different provider, with read-only access to the diff and context.
6. **Bounded everything.** Every loop, retry, token budget, wall-clock time and cost has a hard limit enforced by the runtime. Default correction limit: 3.
7. **Project-agnostic core, project-specific profile.** Pawns of Divinity rules live in a *project profile* (paths, commands, protected resources, knowledge sources, domain checks). The platform ships no game-specific logic in its core.
8. **Evidence over assertion.** An agent saying "tests pass" is not evidence. Only platform-executed validation results count.
9. **The designer owns the game.** Game rules, numbers, roster, scope and art direction belong to the human designer. Agents surface UNRESOLVED decisions; they never resolve them.

## 3. System layers

```
┌───────────────────────────────────────────────────────────────────────────┐
│ Central chat (frontend)                                                   │
│   user requests · plan review · approvals · reports · escalations         │
└───────────────▲───────────────────────────────────────────┬───────────────┘
                │ events (WebSocket)                        │ user messages / decisions
┌───────────────┴───────────────────────────────────────────▼───────────────┐
│ Control plane (deterministic, FastAPI + LangGraph state machine)          │
│   Task graph store · Scheduler · Lease manager · Policy engine            │
│   Approval service · Budget meter · Audit log · Knowledge service         │
└──────▲──────────────────────▲──────────────────────▲──────────────────────┘
       │ AgentAssignment       │ ToolRequest           │ ValidationRun
┌──────┴──────────┐   ┌───────┴─────────┐   ┌─────────┴───────────────────┐
│ Agent runtime   │   │ Tool gateway     │   │ Validation runner           │
│ provider adapter│   │ fs / cmd / MCP / │   │ build · test · smoke · scene│
│ (codex, claude, │   │ git (read) —     │   │ layout diff · test-integrity│
│ mock, future)   │   │ every call gated │   │ · protected-file diff       │
└──────▲──────────┘   └───────▲─────────┘   └─────────▲───────────────────┘
       │                       │                       │
┌──────┴───────────────────────┴───────────────────────┴─────────────────────┐
│ Disposable workspace per task, OUTSIDE both repositories (configurable)    │
│   git worktree of the project at a pinned base commit + read-only asset    │
│   overlay · produces a patch, never writes the real project                │
└────────────────────────────────────────────────────────────────────────────┘
                                   │ approved patch only
                                   ▼
                    Integration service → real project working tree
```

### 3.1 Components

| Component | Kind | Responsibility |
|---|---|---|
| **Orchestrator agent** | LLM role | Interprets requests, drafts plans, routes findings, writes reports. Proposals only. |
| **Plan validator** | Deterministic | Checks a proposed `DevelopmentPlan` against the registry (agent exists, scopes within role maximum, dependency graph is a DAG, every implementation task has validation and review tasks, protected resources flagged). |
| **Scheduler** | Deterministic | Topological dispatch, concurrency limits, file leases, budget checks. |
| **Lease manager** | Deterministic | Exclusive write leases on path globs; conflict detection for overlapping scopes. |
| **Policy engine** | Deterministic | Evaluates every tool request, patch and command against versioned policies. Default deny. |
| **Tool gateway** | Deterministic | The only route from an agent to the filesystem, processes, MCP servers and network. |
| **Validation runner** | Deterministic | Runs project-profile validation commands in the workspace; parses results into `ValidationResult`. |
| **Patch gate** | Deterministic | Diffs workspace vs base; rejects writes outside scope, protected-file edits, binary/asset overwrites, test-integrity violations. |
| **Approval service** | Deterministic + UI | Creates `ApprovalRequest`s; only a human session can resolve them. |
| **Knowledge service** | Deterministic retrieval | Section-level, source-tracked retrieval with authority and freshness metadata. |
| **Audit log** | Append-only | Every event, tool call, decision and approval, hash-chained. |
| **Integration service** | Deterministic | Applies an approved patch to the real project, re-runs validation there, never commits or pushes unless separately approved. |

## 4. Agent taxonomy

| Tier | Agents | Writes code/assets? | Typical provider binding |
|---|---|---|---|
| Management | `orchestrator`, `engineering_lead`, `art_director` | No (plans, specs, reviews) | Strong reasoning model |
| Implementation | `gameplay_engineer`, `ui_engineer`, `environment_artist`, `character_artist`, `animation_engineer`, `vfx_engineer` | Yes, in a workspace, within scope | Strong coding model with workspace-write sandbox |
| Verification | `code_reviewer`, `qa_engineer`, `security_reviewer`, `performance_engineer` | No product writes (QA may author *new* tests when assigned) | Different provider from the implementer where possible |

Management agents may *propose* delegation; only the deterministic scheduler dispatches.

## 5. Execution lifecycle (summary)

```
Request ─► Clarify? ─► Plan (orchestrator + leads) ─► Plan validation ─► Human plan approval
   ─► Schedule (leases) ─► Implement in workspace ─► Patch gate ─► Deterministic validation
   ─► Independent review ─► [Correction loop ≤3] ─► Human change approval
   ─► Integrate into project ─► Post-integration validation ─► Completion report
```

Full detail in `ORCHESTRATION_WORKFLOW.md` and `SELF_CORRECTION.md`.

## 6. Multi-project support

Everything Pawns-of-Divinity-specific lives in a **project profile** (`ProjectProfile`, see `COMMUNICATION_CONTRACTS.md` §2 and `INTEGRATION_HANDOFF.md` §3):

- root path, VCS details, base branch policy;
- path classes (core rules, session, presentation, tests, scenes, assets, sources, tools, docs, archive) as glob sets;
- protected resources and their protection level;
- validation commands with timeouts and result parsers;
- domain checks (e.g. "authored layout unchanged", "test count did not drop");
- knowledge sources with authority tiers;
- which agent roles are enabled and with which extra project instructions.

A second project (e.g. a web service) gets its own profile; agent roles that do not apply (e.g. `character_artist`) are simply disabled for it.

## 7. Key risks (detailed in INTEGRATION_HANDOFF.md §9)

1. `VoidFoundry/` is a brand-new nested Git root with no commits; it is excluded from the game repo, so neither repository backs it up yet.
2. Pawns of Divinity's `main` carries a very large uncommitted working tree; disposable worktrees from `HEAD` would not contain current work.
3. Large assets, `Tools/` and `addons/` are git-ignored, so a plain git worktree cannot build, test or render the game.
4. The entry scene is a single large `.tscn` that both gameplay and art tasks touch — a serialization hotspot.
5. Several `Tools/` builders and the landscape bake overwrite hand edits.
6. The Godot MCP server is fetched via `npx -y` at start-up and includes write-capable tools (`save_scene`, `update_project_uids`).
7. A known flaky failure mode can fail ~300 tests at once and could be misclassified as a regression — or worse, used to excuse one.
