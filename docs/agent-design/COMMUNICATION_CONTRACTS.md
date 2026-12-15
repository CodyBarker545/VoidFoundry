# Communication Contracts

Standard message schemas for agents, the control plane and the frontend. Written as **Pydantic v2 sketches for documentation**; they are not code in the active backend and must be implemented by Codex through reviewed migrations (see `INTEGRATION_HANDOFF.md`).

## 0. Conventions

- All models: `model_config = ConfigDict(extra="forbid", frozen=True)`. Unknown fields are rejected, objects are immutable once created.
- IDs are UUID strings (matches Phase 1 `database.py`). Times are UTC ISO-8601.
- Every message carries an `Envelope`. `schema_version` is semantic; breaking changes bump the major version.
- **Agent-originated** messages are untrusted data. Fields that confer authority (`approved`, `policy_version`, `scope`, `budget`, `attempt`, `severity_final`) are **set only by the control plane**; when an agent emits a schema containing them, the control plane overwrites or rejects them.
- Free text is bounded (`max_length`) and rendered as text, never as HTML or Markdown-with-HTML.
- Paths are project-relative POSIX-style strings validated by the policy engine (`checked()` in Phase 1) before use.

```python
from datetime import datetime
from enum import StrEnum
from typing import Annotated, Literal
from pydantic import BaseModel, ConfigDict, Field

Id = Annotated[str, Field(pattern=r"^[0-9a-f-]{36}$")]
RelPath = Annotated[str, Field(min_length=1, max_length=400, pattern=r"^[^:*?\"<>|]+$")]
Text = Annotated[str, Field(max_length=8000)]
Short = Annotated[str, Field(max_length=300)]
Sha = Annotated[str, Field(pattern=r"^[0-9a-f]{40,64}$")]

class Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

class Origin(StrEnum):
    user = "user"; control_plane = "control_plane"; agent = "agent"; validator = "validator"

class Envelope(Strict):
    message_id: Id
    schema: str                      # e.g. "vf.plan.DevelopmentPlan"
    schema_version: str = "1.0.0"
    created_at: datetime
    origin: Origin
    job_id: Id | None = None
    task_id: Id | None = None
    execution_id: Id | None = None
    project_id: Id
    correlation_id: Id | None = None # links request → response
```

## 1. Shared value types

```python
class RuleLabel(StrEnum):
    confirmed = "CONFIRMED"; dev = "DEV"; unresolved = "UNRESOLVED"; superseded = "SUPERSEDED"; absent = "ABSENT"

class Citation(Strict):
    source_id: str                    # e.g. "pod.docs.game_design"
    path: RelPath                     # "Docs/GAME_DESIGN.md"
    anchor: Short                     # "§10 Shields and support"
    content_hash: Sha                 # hash of the section at retrieval time
    authority_tier: int = Field(ge=0, le=6)

class RuleRef(Strict):
    rule_key: Short                   # stable key, e.g. "shield.gentle_blessing.amount"
    label: RuleLabel                  # filled by the knowledge service, never trusted from agents
    citation: Citation

class PathClassRef(Strict):
    path_class: Short                 # "core_rules", "tests", ...
    globs: tuple[Short, ...] = ()     # optional narrowing
    files: tuple[RelPath, ...] = ()   # explicit files (existing or new)

class Budget(Strict):
    wall_seconds: int = Field(ge=1, le=4 * 3600)
    max_input_tokens: int | None = Field(default=None, ge=0)
    max_output_tokens: int | None = Field(default=None, ge=0)
    max_cost_usd: float | None = Field(default=None, ge=0)
    max_tool_calls: int = Field(default=400, ge=1)

class Usage(Strict):
    input_tokens: int = 0
    output_tokens: int = 0
    cached_input_tokens: int = 0
    cost_usd: float | None = None
    wall_seconds: float = 0
    tool_calls: int = 0
    tool_denials: int = 0
```

## 2. Project profile (operator-owned)

```python
class CommandSpec(Strict):
    command_id: Short                 # "build", "test.full", "godot.smoke"
    argv: tuple[str, ...]             # exact argv; executable resolved from operator config only
    cwd: Literal["workspace_root"] = "workspace_root"
    timeout_seconds: int
    parser: Literal["dotnet_build", "dotnet_trx", "godot_exit_log", "exit_code"]
    needs_render_driver: bool = False
    exclusive_group: str | None = None   # e.g. "gpu" → run serially

class ProtectionLevel(StrEnum):
    denied = "denied"; read_only = "read_only"; create_only = "create_only"
    approval = "approval"; rule_gated = "rule_gated"; test_gated = "test_gated"
    lease_invariant = "lease_invariant"; scoped = "scoped"

class PathClass(Strict):
    name: Short
    globs: tuple[str, ...]
    protection: ProtectionLevel
    hotspot: bool = False

class DomainCheck(Strict):
    check_id: Short                   # "layout_invariant", "test_count_floor"
    command_id: Short | None = None
    description: Short

class ProjectProfile(Strict):
    project_id: Id
    name: Short
    root: str
    profile_version: str
    base_branch: Short = "main"
    path_classes: tuple[PathClass, ...]
    commands: tuple[CommandSpec, ...]
    validation_profiles: dict[str, tuple[Short, ...]]   # "gameplay" -> ("build","test.full","godot.smoke")
    domain_checks: tuple[DomainCheck, ...]
    knowledge_sources: tuple["KnowledgeSource", ...]
    enabled_roles: tuple[Short, ...]
    project_instructions: tuple[RelPath, ...] = ("AGENTS.md",)
    flake_signatures: tuple["FlakeSignature", ...] = ()
    test_baseline: int | None = None   # 3635 for Pawns as of 2026-12-14
```

## 3. User request and clarification

```python
class Attachment(Strict):
    kind: Literal["file_ref", "image", "artifact_ref", "text"]
    ref: Short
    note: Short | None = None

class UserRequest(Strict):
    envelope: Envelope
    text: Text
    attachments: tuple[Attachment, ...] = ()
    requested_by: Short                  # local operator ID, never email
    priority: Literal["low", "normal", "high"] = "normal"

class UnknownKind(StrEnum):
    requirement = "requirement"; rule_unresolved = "rule_unresolved"; rule_missing = "rule_missing"
    art_direction = "art_direction"; scope = "scope"; acceptance = "acceptance"

class Unknown(Strict):
    kind: UnknownKind
    question: Short
    blocking: bool
    citation: Citation | None = None

class TaskClass(StrEnum):
    gameplay_rule = "gameplay_rule"; gameplay_bugfix = "gameplay_bugfix"; ui_change = "ui_change"
    animation = "animation"; vfx = "vfx"; environment_art = "environment_art"; character_art = "character_art"
    new_character = "new_character"; performance = "performance"; test_authoring = "test_authoring"
    docs_update = "docs_update"; investigation = "investigation"; architecture_change = "architecture_change"
    tooling_config = "tooling_config"

class Interpretation(Strict):
    envelope: Envelope
    intent: Short
    task_class: TaskClass
    targets: tuple[Short, ...]
    rule_refs: tuple[RuleRef, ...] = ()
    unknowns: tuple[Unknown, ...] = ()
    risk_flags: tuple[Short, ...] = ()

class ClarificationOption(Strict):
    label: Short
    consequence: Short

class ClarificationQuestion(Strict):
    question: Short
    kind: UnknownKind
    options: tuple[ClarificationOption, ...] = ()
    default_if_unanswered: Short | None = None   # forbidden for rule_* kinds (validator rejects)

class ClarificationRequest(Strict):
    envelope: Envelope
    questions: tuple[ClarificationQuestion, ...] = Field(max_length=5)
    round: int = Field(ge=1, le=2)
```

## 4. Plans, assignments, dependencies

```python
class AcceptanceCriterion(Strict):
    criterion_id: Short
    statement: Short
    verified_by: Literal["validation", "review", "human", "test_added"]
    command_ids: tuple[Short, ...] = ()

class TaskSpec(Strict):
    task_id: Id
    role: Short                           # registry ID
    title: Short
    objective: Text
    write_scope: tuple[PathClassRef, ...] = ()
    read_hints: tuple[RelPath, ...] = ()
    knowledge_refs: tuple[Citation, ...] = ()
    rule_refs: tuple[RuleRef, ...] = ()
    acceptance: tuple[AcceptanceCriterion, ...]
    validation_profile: Short             # key into ProjectProfile.validation_profiles
    budget: Budget
    max_corrections: int = 3              # control-plane set; agents cannot raise
    kind: Literal["implement", "design", "art_brief", "review", "triage", "test_author", "measure", "investigate"]

class ArtifactKind(StrEnum):
    patch = "patch"; design = "design"; brief = "brief"; result_events = "result_events"
    captures = "captures"; findings = "findings"; measurements = "measurements"

class TaskDependency(Strict):
    upstream_task_id: Id
    downstream_task_id: Id
    artifact: ArtifactKind
    required_status: Literal["verified", "approved"] = "verified"

class ApprovalCheckpoint(Strict):
    kind: "ApprovalKind"
    before_task_id: Id | None = None
    reason: Short
    policy_rule_id: Short                 # which policy demanded it

class DevelopmentPlan(Strict):
    envelope: Envelope
    plan_version: int = Field(ge=1)
    request_id: Id
    intent: Short
    task_class: TaskClass
    base_revision: Sha | None             # set by control plane
    tasks: tuple[TaskSpec, ...] = Field(min_length=1, max_length=20)
    edges: tuple[TaskDependency, ...] = ()
    approvals: tuple[ApprovalCheckpoint, ...] = ()   # merged by control plane
    assumptions: tuple[Short, ...] = ()
    out_of_scope: tuple[Short, ...] = ()
    risks: tuple[Short, ...] = ()
    estimated_budget: Budget

class PlanValidationError(Strict):
    code: Literal["unknown_role", "role_disabled", "scope_exceeds_role", "tool_not_allowed", "cycle",
                  "overlapping_writes", "missing_review", "missing_validation", "same_session_review",
                  "unresolved_rule", "protected_resource", "budget_exceeded", "too_many_tasks"]
    task_id: Id | None = None
    detail: Short

class AgentAssignment(Strict):
    envelope: Envelope
    task: TaskSpec
    attempt: int = Field(ge=1)             # 1 = first try, 2..(1+max_corrections) = corrections
    provider_binding: Short                # "codex@<config_version>"
    registry_config_version: Id
    policy_version: Short
    workspace_id: Id | None = None
    lease_ids: tuple[Id, ...] = ()
    upstream_artifacts: tuple["ArtifactRef", ...] = ()
    correction: "CorrectionRequest | None" = None

class ArtifactRef(Strict):
    kind: ArtifactKind
    artifact_id: Id
    sha256: Sha
    produced_by_task_id: Id
```

## 5. Execution events and tool requests

```python
class ExecutionEventKind(StrEnum):
    queued = "queued"; started = "started"; session = "session"; message = "message"
    tool_requested = "tool_requested"; tool_allowed = "tool_allowed"; tool_denied = "tool_denied"
    tool_completed = "tool_completed"; progress = "progress"; usage = "usage"
    completed = "completed"; failed = "failed"; cancelled = "cancelled"; timed_out = "timed_out"
    interrupted = "interrupted"

class ExecutionEvent(Strict):
    envelope: Envelope
    sequence: int = Field(ge=0)
    kind: ExecutionEventKind
    summary: Short | None = None          # redacted; full text stored separately or not at all
    usage: Usage | None = None
    error: Literal["provider", "protocol", "unavailable", "denied", "budget", "policy"] | None = None

class ToolName(StrEnum):
    fs_read = "fs.read"; fs_search = "fs.search"; fs_write = "fs.write"; knowledge_query = "knowledge.query"
    git_read = "git.read"; cmd = "cmd"; mcp = "mcp"; image_read = "image.read"

class ToolRequest(Strict):
    envelope: Envelope
    tool: ToolName
    command_id: Short | None = None       # for cmd: must be a CommandSpec ID, never free argv
    mcp_server: Short | None = None
    mcp_tool: Short | None = None
    paths: tuple[RelPath, ...] = ()
    arguments: dict[str, str | int | bool] = {}
    justification: Short

class ToolDecision(Strict):
    envelope: Envelope
    request_id: Id
    decision: Literal["allow", "deny", "needs_approval"]
    policy_rule_id: Short
    reason: Short
```

## 6. Implementation results and modified files

```python
class ChangeType(StrEnum):
    added = "added"; modified = "modified"; deleted = "deleted"; renamed = "renamed"; binary_added = "binary_added"; binary_modified = "binary_modified"

class ModifiedFile(Strict):
    path: RelPath
    change: ChangeType
    path_class: Short                     # computed by control plane
    lines_added: int = 0
    lines_removed: int = 0
    sha256_before: Sha | None = None
    sha256_after: Sha | None = None
    protected_hit: bool = False           # computed

class PatchManifest(Strict):          # computed by the platform from the workspace, not by the agent
    patch_id: Id
    base_revision: Sha
    patch_sha256: Sha
    files: tuple[ModifiedFile, ...]
    gate_violations: tuple["PolicyViolation", ...] = ()

class ImplementationResult(Strict):
    envelope: Envelope
    status: Literal["implemented", "partial", "blocked", "no_change_needed"]
    summary: Text
    claimed_files: tuple[RelPath, ...]    # compared with PatchManifest; mismatch is a finding
    tests_added: tuple[Short, ...] = ()   # fully qualified test names
    rule_refs_used: tuple[RuleRef, ...] = ()
    assumptions: tuple[Short, ...] = ()
    self_check: tuple["CommandOutcome", ...] = ()   # advisory only
    captures: tuple[RelPath, ...] = ()
    escalations: tuple["Escalation", ...] = ()
    patch: PatchManifest | None = None    # attached by control plane
```

## 7. Validation results

```python
class CommandOutcome(Strict):
    command_id: Short
    exit_code: int | None
    duration_seconds: float
    timed_out: bool = False
    log_artifact: RelPath | None = None   # stored under artifacts/voidfoundry/<task>/

class TestSummary(Strict):
    total: int; passed: int; failed: int; skipped: int
    baseline_total: int | None = None
    failed_tests: tuple[Short, ...] = ()
    new_tests: tuple[Short, ...] = ()
    removed_tests: tuple[Short, ...] = ()

class FailureClass(StrEnum):
    compile_error = "compile_error"; test_regression = "test_regression"; new_test_failure = "new_test_failure"
    smoke_failure = "smoke_failure"; domain_check = "domain_check"; policy_violation = "policy_violation"
    test_integrity = "test_integrity"; known_flake = "known_flake"; environment = "environment"
    timeout = "timeout"; pre_existing = "pre_existing"

class ValidationFailure(Strict):
    failure_id: Id
    failure_class: FailureClass
    command_id: Short | None = None
    signature: Short                      # normalised (test name + exception type + top frame)
    location: RelPath | None = None
    line: int | None = None
    excerpt_artifact: RelPath | None = None
    in_task_scope: bool                   # computed

class ValidationResult(Strict):
    envelope: Envelope
    patch_sha256: Sha
    profile: Short
    outcomes: tuple[CommandOutcome, ...]
    tests: TestSummary | None = None
    failures: tuple[ValidationFailure, ...] = ()
    verdict: Literal["pass", "fail", "error"]

class FlakeSignature(Strict):          # human-approved registry
    signature_id: Short
    pattern: Short                         # e.g. "Handle is not initialized"
    max_affected_tests: int
    action: Literal["rerun_once"]
    approved_by: Short
    approved_at: datetime
```

## 8. Review findings and correction requests

```python
class Severity(StrEnum):
    blocking = "blocking"; major = "major"; minor = "minor"; advisory = "advisory"

class FindingCategory(StrEnum):
    correctness = "correctness"; authority_boundary = "authority_boundary"; rule_conformance = "rule_conformance"
    determinism = "determinism"; test_adequacy = "test_adequacy"; test_integrity = "test_integrity"
    scope = "scope"; security = "security"; performance = "performance"; art_direction = "art_direction"
    readability = "readability"; cultural = "cultural"; conventions = "conventions"; documentation = "documentation"
    behaviour = "behaviour"

class ReviewFinding(Strict):
    envelope: Envelope
    finding_id: Id
    reviewer_role: Short
    patch_sha256: Sha
    category: FindingCategory
    severity_proposed: Severity
    severity_final: Severity | None = None     # control plane / human
    file: RelPath | None = None
    line_start: int | None = None
    line_end: int | None = None
    summary: Short
    failure_scenario: Text                     # concrete inputs/state → wrong output
    evidence: tuple[Citation | RelPath, ...] = ()
    reproduction: Short | None = None          # command or test that demonstrates it
    status: Literal["proposed", "confirmed", "refuted", "accepted_risk", "fixed", "pre_existing"] = "proposed"

class ReviewReport(Strict):
    envelope: Envelope
    reviewer_role: Short
    patch_sha256: Sha
    findings: tuple[ReviewFinding, ...]
    recommendation: Literal["approve", "request_changes", "escalate"]

class CorrectionItem(Strict):
    source: Literal["validation", "review"]
    ref_id: Id                                  # failure_id or finding_id
    instruction: Short                          # what must become true, not how
    must_not: tuple[Short, ...] = ()            # e.g. "do not modify existing assertions"

class CorrectionRequest(Strict):
    envelope: Envelope
    target_task_id: Id
    attempt: int = Field(ge=2)                  # the attempt this request starts
    max_attempts: int                           # 1 + max_corrections
    items: tuple[CorrectionItem, ...] = Field(min_length=1)
    previous_patch_sha256: Sha
    scope_unchanged: Literal[True] = True       # corrections never widen scope
```

## 9. Approvals and escalations

```python
class ApprovalKind(StrEnum):
    plan = "plan"; change = "change"; protected_resource = "protected_resource"; rule_decision = "rule_decision"
    architecture = "architecture"; budget_extension = "budget_extension"; paid_service = "paid_service"
    dependency = "dependency"; destructive = "destructive"; escalation_resolution = "escalation_resolution"
    commit = "commit"; flake_signature = "flake_signature"; policy_change = "policy_change"

class ApprovalBinding(Strict):            # invalidates approval if any field changes
    project_id: Id
    job_id: Id
    task_id: Id | None
    plan_version_hash: Sha | None
    patch_sha256: Sha | None
    base_revision: Sha | None
    registry_config_version: Id
    policy_version: Short
    provider_session: Short | None = None

class ApprovalRequest(Strict):
    envelope: Envelope
    approval_id: Id
    kind: ApprovalKind
    title: Short
    what_will_happen: Text
    evidence: tuple[Id | RelPath, ...]
    open_findings: tuple[Id, ...] = ()
    risks: tuple[Short, ...] = ()
    binding: ApprovalBinding
    expires_at: datetime

class ApprovalDecision(Strict):           # only accepted from an authenticated human UI session
    envelope: Envelope
    approval_id: Id
    decision: Literal["approved", "rejected", "changes_requested"]
    decided_by: Short
    comment: Short | None = None
    narrowed_scope: tuple[PathClassRef, ...] | None = None   # may only narrow

class EscalationReason(StrEnum):
    rule_unresolved = "rule_unresolved"; rule_missing = "rule_missing"; rule_conflict = "rule_conflict"
    scope_needed = "scope_needed"; protected_resource = "protected_resource"; correction_limit = "correction_limit"
    repeated_failure = "repeated_failure"; ineffective_correction = "ineffective_correction"
    scope_expansion = "scope_expansion"; test_weakening = "test_weakening"; budget = "budget"
    security = "security"; environment = "environment"; prompt_injection = "prompt_injection"
    reviewer_disagreement = "reviewer_disagreement"; provider_unavailable = "provider_unavailable"

class Escalation(Strict):
    envelope: Envelope
    escalation_id: Id
    reason: EscalationReason
    summary: Short
    detail: Text
    citations: tuple[Citation, ...] = ()
    options: tuple[ClarificationOption, ...] = ()
    blocking: bool = True

class PolicyViolation(Strict):
    rule_id: Short
    path: RelPath | None = None
    detail: Short
    severity: Literal["block", "flag"]
```

## 10. Completion report

```python
class FileChangeSummary(Strict):
    path: RelPath
    change: ChangeType
    task_id: Id

class CompletionReport(Strict):
    envelope: Envelope
    request_id: Id
    outcome: Literal["completed", "partially_completed", "cancelled", "escalated", "failed"]
    summary: Text
    changes: tuple[FileChangeSummary, ...] = ()
    validation_result_ids: tuple[Id, ...] = ()
    tests: TestSummary | None = None
    findings_open: tuple[Id, ...] = ()
    findings_resolved: tuple[Id, ...] = ()
    unverified: tuple[Short, ...] = ()           # e.g. "not checked by eye in the running game"
    unresolved_decisions: tuple[Id, ...] = ()
    proposed_followups: tuple[Short, ...] = ()
    docs_to_update: tuple[RelPath, ...] = ()     # e.g. Docs/PROJECT_STATUS.md
    usage: Usage
    integrated: bool
    committed: bool = False
```

## 11. Additional role-specific payloads

```python
class TechnicalDesign(Strict):
    envelope: Envelope
    summary: Text
    layers_touched: tuple[Literal["core", "session", "presentation", "tests", "assets", "docs"], ...]
    files: tuple[RelPath, ...]
    interfaces: tuple[Short, ...] = ()
    test_plan: tuple[Short, ...]
    rule_refs: tuple[RuleRef, ...]
    blocked_on: tuple[Id, ...] = ()              # escalation IDs
    architecture_change: bool = False

class ArtBrief(Strict):
    envelope: Envelope
    gameplay_purpose: Short
    silhouette: Short
    palette: tuple[Short, ...]
    materials: Short
    wear: Short
    camera_distance: Short
    budget: Short                                # tris/texture/particles
    engine_requirements: Short
    references: tuple[RelPath, ...] = ()
    cultural_review_required: bool = False

class Measurement(Strict):
    metric: Literal["frame_ms", "draw_calls", "memory_mb", "load_s"]
    view: Short; quality: Literal["low", "medium", "high"]
    samples: int; median: float; p95: float
    hardware: Short
```

## 12. Transport mapping

| Channel | Schemas |
|---|---|
| `POST /api/jobs` (human UI) | `UserRequest` |
| `GET /api/jobs/{id}` | job state, plan, tasks |
| `POST /api/approvals/{id}/decision` (human UI, CSRF/origin-checked, loopback) | `ApprovalDecision` |
| `WS /api/jobs/{id}/events` | `ExecutionEvent`, plan/finding/approval notifications |
| Internal (no HTTP) | `AgentAssignment`, `ToolRequest`/`ToolDecision`, `ImplementationResult`, `ValidationResult`, `ReviewReport`, `CorrectionRequest` |

There is **no HTTP endpoint** through which an agent-originated message can reach registry, policy, budget, approval or project-profile mutation (consistent with Phase 1 `SECURITY.md`: "no HTTP execution or configuration endpoints").

## 13. Database mapping (proposed; see INTEGRATION_HANDOFF.md §4)

Existing Phase 1 tables carry forward: `tasks`, `agent_executions`, `execution_events`, `validation_results`, `review_findings`, `approval_requests`, `agent_configurations`. Proposed additions: `jobs`, `plans` (versioned, hashed), `task_edges`, `leases`, `workspaces`, `patches`, `correction_requests`, `escalations`, `policy_versions`, `project_profiles`, `knowledge_sources`, `knowledge_sections`, `flake_signatures`, `evaluation_runs`, `benchmark_results`, `audit_log` (hash-chained).
