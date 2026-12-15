# Integration Handoff (for Codex)

How to bring this design package into the Void Foundry backend, database, registry and frontend. It is written to fit **Codex's own Phase 2 proposal** in `VoidFoundry/docs/ROADMAP.md` and the standards in `VoidFoundry/AGENTS.md`, `docs/AGENT_STANDARDS.md` and `docs/SECURITY.md`. Where this package and those documents differ, theirs win until the operator decides otherwise. Differences are listed in §11.

This package changed nothing outside `docs/agent-design/`. It does not modify the backend, frontend, `agents.json`, migrations or the game.

## 1. Guiding constraints (from Codex's standards; keep)

- Typed contracts, small modules, Alembic revisions for every schema change.
- CLI specifics stay inside providers. Capability changes need installed-help evidence and failure tests.
- No provider output selects executables, approves work, extends scope or skips validation.
- Synthetic fixtures and disposable repositories for tests. Never invoke a model, upload, add billing, commit or merge without explicit authorization.
- Failures, cancellations and timeouts are recorded separately from quality.

## 2. Recommended phasing (maps onto Codex's Phase 2 items)

| Step | Codex roadmap item | Adds from this package | Exit criteria |
|---|---|---|---|
| 2.0 | — | Contracts as Pydantic models in a new `backend/app/contracts/` package, unused at runtime. Schema tests only. | Round-trip and forbid-extra tests. No runtime behaviour change. |
| 2.1 | Item 1: provider smoke | Record `Usage` and `ExecutionEvent` kinds from sanitized fixtures. | Fixtures captured with operator authorization. |
| 2.2 | Item 2: isolated worker | Workspace manager (GP-FS-3/4) outside both repos, asset overlay copy, restricted worker account, gateway tools, patch manifest computation. | Escape tests (traversal, junction, hardlink, ADS, reserved names, symlinked `.git`), cancellation, crash recovery on disposable data. |
| 2.3 | Item 3: approvals and knowledge | `ApprovalBinding`, approval expiry, audit hash chain, redaction; knowledge index (sections, rule records, conflicts) and a read-only browser. | Approval is invalidated when any bound hash changes (tests). Knowledge browser shows labels, authority and stale flags. |
| 2.4 | Item 4: one human-dispatched task | Registry v2 (13 roles, most disabled), project profile for Pawns, plan validator, patch gate, validation runner, one implementation role + `code_reviewer`, correction loop with `max_corrections=0` at first, then 3. | One synthetic benchmark task (Tier S, `AGENT_EVALUATION.md`) runs end to end with human dispatch and approval, and nothing reaches the game. |
| 2.5 | (deferred per roadmap) | Orchestrator planning, scheduler, leases, more roles, benchmark runner, MCP gateway. | Separate approval from the operator. |

Do not enable the game project as a write target until (a) the designer has committed the game's working tree (ROADMAP M0), (b) step 2.2 escape tests pass, and (c) the operator approves it explicitly.

## 3. Project profile

Add a `project_profiles` concept: an operator-owned YAML/JSON file, validated with Pydantic (`ProjectProfile`, `COMMUNICATION_CONTRACTS.md` §2), and versioned in the database like `agent_configurations`.

- Suggested location: `VoidFoundry/projects/pawns_of_divinity.profile.json` (operator-controlled, same trust level as `agents.json`). Codex's `docs/PAWNS.md` game inventory is the natural human-readable companion.
- Contents for Pawns: the path classes in `AGENT_REGISTRY.md` §0.1, the commands in `GUARDRAIL_POLICIES.md` §5, the validation profiles in `GAME_DEVELOPMENT_WORKFLOWS.md`, domain checks (`layout_invariant`, `test_count_floor`, `core_godot_free`), knowledge sources (`PROJECT_KNOWLEDGE.md` §2), the flake signatures (empty until the operator approves), `test_baseline: 3635`, `enabled_roles`.
- Executables (`dotnet`, Godot, Blender) are resolved from operator configuration. Agents and project files never supply them. The Godot path in the game's `.mcp.json` is **data** and is not trusted as configuration.
- `projects.py` already enumerates the game by metadata. Extend it to use the profile's path classes instead of the hard-coded `SECTIONS`.

## 4. Database (Alembic revisions)

Existing tables kept: `projects`, `agents`, `agent_configurations`, `tasks`, `agent_executions`, `execution_events`, `validation_results`, `review_findings`, `approval_requests`.

| Change | Purpose |
|---|---|
| `jobs` (request text hash, project, state, plan version, budgets) | One per `UserRequest` |
| `plans` (job, version, JSON, sha256, validator result) | Versioned, immutable plans |
| `tasks` (+ job_id, role, spec JSON, spec sha, attempt, max_corrections, status detail) | Task graph nodes |
| `task_edges` | DAG |
| `workspaces` (task, attempt, path, base revision, created, deleted) | Lifecycle and cleanup |
| `leases` (project, path, task, expires) with a unique active (project, path) | Concurrency |
| `patches` (task, attempt, sha256, manifest JSON, gate violations) | Integration input |
| `validation_results` (+ patch sha, profile, outcomes JSON, test summary, verdict) | Extend the existing table |
| `validation_failures` | Classified failures with signatures |
| `review_findings` (+ finding fields from contracts) | Extend the existing table |
| `correction_requests` | Loop history |
| `escalations` | Stops and their reasons |
| `approval_requests` (+ kind, binding JSON, expires_at, decision, decided_by) | Extend the existing table |
| `policy_versions` (version, content sha, activated_at, activated_by) | Policy provenance |
| `project_profiles` (project, version, JSON, sha) | Profile provenance |
| `knowledge_sources`, `knowledge_sections` (FTS5), `rule_records`, `knowledge_conflicts`, `decisions` | Knowledge system |
| `flake_signatures` | Approved flakes |
| `evaluation_runs`, `benchmark_results`, `human_ratings` | Evaluation |
| `audit_log` (prev_hash, hash, event JSON) | Tamper-evident log |

All tables reached by agent-originated data are insert-only from the runtime's perspective. Agent output never updates registry, policy, profile, flake or approval decision tables. No code path exists for it.

## 5. Agent registry migration

Today `app/agents.py` pins `role: Literal["orchestrator","developer","reviewer"]`, `tools: tuple[()]`, `scope: "scratch"`, `corrections: Literal[0]`, `timeout ≤ 60`.

Recommended v2 (behind a schema version field so v1 keeps validating):

```python
class AgentV2(Strict):
    id: RoleId                 # Literal of the 13 IDs, or a pattern plus a check against a static role catalogue
    name: str
    tier: Literal["management", "implementation", "verification"]
    provider_class: Literal["reasoning", "coding", "reviewing", "vision", "mock"]
    provider: Literal["codex", "claude", "mock"]          # binding; operator-chosen
    model: str | None = None
    profile: str               # path of profiles/<id>.md, content sha recorded in the config version
    tools: tuple[ToolId, ...]  # validated against the role catalogue's maximum
    write_classes: tuple[str, ...]
    read_classes: tuple[str, ...]
    timeout: int               # validated against the role's catalogue maximum
    corrections: int = Field(ge=0, le=3)   # catalogue max 3; never relaxable by config
    approval: Literal[True] = True
    knowledge_pack: tuple[str, ...]
    enabled: bool = False
```

- **Role catalogue** = a static Python module containing the per-role *maximums* from `AGENT_REGISTRY.md`. `agents.json` can only narrow them. That keeps "unknown tools, retry increases and relaxed approval settings fail validation".
- Keep `developer` and `reviewer` as aliases that map to `gameplay_engineer` and `code_reviewer` for one migration cycle, then remove them.
- Ship the 13 roles **disabled**. Enable them one at a time as step 2.4 proceeds.
- The `profiles/*.md` files in this package are the source for each role's instruction text. Copy them into an operator-owned location when activating, and record their sha in the configuration version. Do not load them live from `docs/`.

## 6. Backend modules (suggested layout)

```
backend/app/
  contracts/        Pydantic models from COMMUNICATION_CONTRACTS.md
  catalogue.py      role maximums (static)
  profiles.py       ProjectProfile load and validate
  policy.py         existing checked() + effective permissions, tool decisions, patch gate rules
  workspaces.py     create, overlay, destroy; never under ROOT or the game root
  gateway.py        fs/cmd/knowledge/git-read/MCP tool brokering → ToolDecision
  validation.py     run CommandSpec, parse dotnet/trx/godot logs, classify (SELF_CORRECTION §3)
  integrity.py      test-integrity and protected-file diff analysis
  knowledge.py      indexer, FTS5, rule parser, conflicts
  planner.py        plan validator (deterministic) — not the LLM
  scheduler.py      DAG dispatch, leases, budgets (Phase 2.5)
  loop.py           LangGraph state machine for job and task states, correction loop guards
  approvals.py      binding, expiry, decisions (human-only route)
  integration.py    apply approved patch, backup, post-validation, revert
  evaluation.py     metrics and benchmark runner (operator-invoked)
```

Notes:
- **Provider tools.** Keep provider-native tools off (`--tools ""`, read-only sandbox) and expose only gateway tools. For Codex, a writable workspace sandbox can be defence in depth inside the workspace, but the patch gate is the authority. Verify each CLI flag against installed help, as Codex's standards require.
- **Parsers.** Use `dotnet test --logger trx` for structured results. Parse Godot by exit code plus marker lines. **[A]** Confirm the smoke test's success and failure markers.
- **GPU serialization.** Run one Godot render job at a time.
- **Startup reconciler.** Mark executions left `running` as `interrupted`. Phase 1 notes there is no recovery daemon.

## 7. Frontend

| View | Content |
|---|---|
| Central chat | Request input; interpretation; clarification cards (options, never-guess wording); plan card |
| Plan review | Task graph (DAG), per-task scopes with protected classes highlighted, cited rules with labels, approvals list, budget. Approve / narrow / reject |
| Job timeline | Event stream per task (redacted), attempts, validation results, findings |
| Approval inbox | `ApprovalRequest`s with binding info, diff viewer (text), captures gallery for art, expiry |
| Escalations | Reason, history, options |
| Knowledge browser | Sources by tier; sections with labels, as-of and stale flags; conflicts queue; decisions log |
| Registry (read-only) | Roles, maximums vs configured, provider binding, enabled state, config versions |
| Evaluation | Metrics dashboards (`AGENT_EVALUATION.md` §6) |

The UI renders all agent text as plain text (already a Phase 1 property). The approval decision route must accept only same-origin loopback requests with a CSRF token. Agents have no path to it.

## 8. Testing Void Foundry itself

- Contract tests: forbid-extra, frozen, max lengths, authority fields overwritten.
- Policy tests: every GP rule tagged [T] has at least one failing-case test (traversal, junction, hardlink, protected class, uid modification, test-integrity patterns, lease overlap, budget caps, correction limit, approval invalidation).
- Loop tests with the mock provider: scripted attempts covering pass, repeated failure, ineffective correction, scope expansion, test weakening, and timeout.
- Benchmark Tier S as integration tests (mock provider for deterministic expectations).

## 9. Identified risks

| # | Risk | Mitigation |
|---|---|---|
| R1 | The game's `main` has a very large uncommitted working tree (64 M / 56 D / 97 ?? per status doc, more now). Worktrees from `HEAD` miss current work. A bad integration could mix with uncommitted human work. | Designer commits first (ROADMAP M0). Use the GP-GIT-5 pre-flight. Back up before integration (GP-DEST-2). |
| R2 | Git-ignored assets, `Tools/` and `addons/` are absent from worktrees, so builds, tests and renders fail. | Asset overlay copy (GP-FS-4). Measure copy time and disk use first. |
| R3 | Single large entry scene `.tscn` is a write hotspot shared by gameplay and art. | Single-writer lease plus the layout invariant. Prefer sub-scenes for new decoration (recommendation for the designer). |
| R4 | `Tools/` stage builders and landscape bakes overwrite hand edits. | Not allowlisted. Protected-resource approval and backup. |
| R5 | The Godot MCP is fetched by `npx -y` and has write tools (`update_project_uids`, `save_scene`). | Vendor and hash it, apply a per-tool policy, and defer per roadmap. |
| R6 | Known flake (`Handle is not initialized`, ~300 tests) can mask or mimic regressions. | Human-approved signature, one rerun, and a recurrence counts as a real failure. |
| R7 | Provider CLIs send code to vendor services. Rendered captures may also be sent. | Disclose per job. No secrets in the workspace. The operator accepts this per project. |
| R8 | Read-only sandboxes may read outside cwd, and job objects do not restrict file or network access (Codex `SECURITY.md`). | Restricted worker account or AppContainer with ACLs. Gateway-only tools. |
| R9 | `VoidFoundry/` is a new nested repo with no commits, and the game repo excludes it. | The operator commits Void Foundry and backs it up separately. |
| R10 | Subjective art quality cannot be automated, and the designer is the only rater. | Keep art acceptance human. Automate only the invariants. |
| R11 | The GPU and display are needed for smoke and captures. Unattended runs may fail if the session locks. | Measure. Consider an interactive worker session. Classify as `environment`, not quality. |
| R12 | Cost and usage limits: four attempts × reviewers × roles multiply provider usage. | Per-job budgets, the Phase 1 `--max-budget-usd` style caps, and evaluation of cost per verified task. |
| R13 | The documentation contains stale facts (test count 3,423 vs 3,635, old README, obsolete `--smoke-test`). | Knowledge conflicts surface them, and docs tasks are proposed. |
| R14 | Cultural sensitivity (Beothuk Spirit Guardian) cannot be checked by tooling. | A mandatory human-review flag. |

## 10. Decisions requiring human approval

| # | Decision | Recommended default |
|---|---|---|
| D1 | Approve this role set (13) and which to enable first | Enable `gameplay_engineer` + `code_reviewer` only for step 2.4 |
| D2 | Provider bindings per class (Codex vs Claude), and the reviewer-on-the-other-provider independence rule | Implementer Codex, reviewer Claude (matches Phase 1 `agents.json`) |
| D3 | Workspace root outside both repos (path, disk budget) | A separate folder on `D:` with a size cap |
| D4 | Asset overlay strategy (copy vs block-clone vs subset per task) | Copy, scoped per task class |
| D5 | Correction limit default (3) and per-class overrides | 3; 1 for art tasks until subjective review is cheap |
| D6 | Initial budgets (time, tokens, USD) per task and job | Placeholders in GUARDRAIL §13 until calibrated |
| D7 | Flake signature for `Handle is not initialized` | Register after 10-run calibration |
| D8 | Whether agents may ever integrate into the game automatically after human approval, or the human applies patches | Platform applies only after `change` approval, never commits |
| D9 | When to enable MCP (Godot) and which tools | After step 2.5, read and run tools only |
| D10 | Rule-key mapping for `GAME_DESIGN.md` | Operator plus designer curate once |
| D11 | Whether `MobaBeta`/`CliffsideArena` scenes and legacy code are fixtures or archive (affects scopes) | Designer (ROADMAP M0) |
| D12 | Performance budgets beyond the single High/1080p reference | Designer |
| D13 | Whether QA may author new tests in the same job as the fix (locked-test pattern in W5) | Yes, as a separate task with a test-only scope |
| D14 | Paid generation policy (Meshy etc.) and per-job spend cap | Off by default |

## 11. Differences from Codex's current documents (to reconcile)

| Topic | Codex today | This package | Suggested resolution |
|---|---|---|---|
| Roles | `orchestrator`, `developer`, `reviewer` | 13 roles | Alias the old roles during migration (§5) |
| Corrections | `Literal[0]` | Default 3 | Keep 0 until the loop has tests, then raise via the catalogue maximum |
| Timeout | 1–60 s | Minutes (implementation 45 min) | Separate "diagnostic" from "task" execution kinds with different maximums |
| Scope | `scratch` only | Path classes in disposable workspaces | Add after the isolated worker exists |
| Tools | None | Gateway tools | Add after the gateway exists |
| Orchestrator provider | `mock` | `reasoning` class | Keep mock until planning is enabled |

## 12. Recommendations outside this directory (not applied)

These belong to other owners. They are recorded here only and were not changed.

**Pawns of Divinity (designer):**
1. Commit the working tree and make an external backup (ROADMAP M0) before any agent writes are enabled.
2. Fix `DEVELOPMENT_TOOLS.md`'s test count (3,423 → current) and the VS "Checks" profile flag.
3. Add a frame-time benchmark flag (`--benchmark-frame-time`) with fixed camera paths that writes CSV, so performance work is measurable.
4. Consider moving decoration into sub-scenes instanced by the entry scene, to reduce hotspot contention.
5. Document asset naming conventions and a licence register.
6. Confirm and record whether `--beta-smoke-test` supports `--headless`, and its success marker.
7. Consider a small CI workflow later. None exists today, and `.github/` holds only an unrelated `modernize` folder.

**Void Foundry (Codex/operator):**
1. Make a first commit of the nested repository and back it up.
2. Vendor the Godot MCP package rather than using `npx -y` when MCP is enabled.
3. Add the `docs/PAWNS.md`, `docs/TESTING.md` and `docs/PROVIDER_INTEGRATION.md` files that the README links to, if they are not already planned. They were not present when this package was written.
