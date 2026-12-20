import os
from pathlib import Path
from datetime import UTC, datetime
from uuid import uuid4

from sqlalchemy import (
    JSON,
    Boolean,
    DateTime,
    Float,
    ForeignKey,
    Integer,
    Index,
    String,
    Text,
    text,
    UniqueConstraint,
    create_engine,
    event,
)
from sqlalchemy.orm import DeclarativeBase
from sqlalchemy.orm import mapped_column as col

from .policy import ROOT


def now():
    return datetime.now(UTC)


class Base(DeclarativeBase):
    id = col(String, primary_key=True, default=lambda: str(uuid4()))
    created_at = col(DateTime, default=now, nullable=False)
    updated_at = col(DateTime, default=now, onupdate=now, nullable=False)


class Project(Base):
    __tablename__ = "projects"
    name = col(String, nullable=False)
    path = col(String, unique=True, nullable=False)
    is_default = col(Boolean, default=False, nullable=False)


class ProjectRecord(Base):
    __abstract__ = True
    project_id = col(ForeignKey("projects.id"), nullable=False)


class ProjectDocument(ProjectRecord):
    __tablename__ = "project_documents"
    source = col(String, nullable=False)
    version = col(Integer, nullable=False)
    body = col(Text)  # null for a live, approved repository reference
    __table_args__ = (UniqueConstraint("project_id", "source", "version"),)


class KnowledgeSection(ProjectRecord):
    __tablename__ = "knowledge_sections"
    anchor = col(String, nullable=False)
    digest = col(String, nullable=False)
    analyzed = col(String)
    stale = col(Boolean, nullable=False)
    __table_args__ = (UniqueConstraint("project_id", "anchor"),)


class ProfileRevision(Base):
    __tablename__ = "profile_revisions"
    role = col(String, nullable=False)
    fingerprint = col(String, nullable=False)
    body = col(JSON, nullable=False)
    __table_args__ = (UniqueConstraint("role", "fingerprint"),)


class RequirementSet(ProjectRecord):
    __tablename__ = "requirement_sets"
    current_version = col(Integer, nullable=False)
    __table_args__ = (UniqueConstraint("project_id"),)


class Roadmap(ProjectRecord):
    __tablename__ = "roadmaps"
    current_version = col(Integer, nullable=False)
    __table_args__ = (UniqueConstraint("project_id"),)


class ConfigurationVersion(ProjectRecord):
    __abstract__ = True
    version = col(Integer, nullable=False)
    body = col(JSON, nullable=False)
    fingerprints = col(JSON, nullable=False)
    changes = col(JSON, nullable=False)


class RequirementVersion(ConfigurationVersion):
    __tablename__ = "requirement_set_versions"
    __table_args__ = (UniqueConstraint("project_id", "version"),)


class TeamVersion(ConfigurationVersion):
    __tablename__ = "project_team_versions"
    __table_args__ = (UniqueConstraint("project_id", "version"),)


class RoadmapVersion(ConfigurationVersion):
    __tablename__ = "roadmap_versions"
    __table_args__ = (UniqueConstraint("project_id", "version"),)


class TraceLink(ProjectRecord):
    __tablename__ = "trace_links"
    roadmap_version = col(ForeignKey("roadmap_versions.id"), nullable=False)
    item = col(String, nullable=False)
    requirement = col(String)
    plan_version = col(ForeignKey("plan_versions.id"))
    task = col(String)


class ConfigurationApproval(ProjectRecord):
    __tablename__ = "configuration_approvals"
    target = col(String, nullable=False)
    fingerprint = col(String, nullable=False)
    decision = col(String, nullable=False)


class AnalysisJob(ProjectRecord):
    __tablename__ = "analysis_jobs"
    report = col(JSON)
    kind = col(String, nullable=False)
    provider = col(String, nullable=False)
    state = col(String, nullable=False)
    usage = col(JSON)


class Conversation(Base):
    __tablename__ = "conversations"
    project_id = col(ForeignKey("projects.id"), nullable=False)
    title = col(String, nullable=False)
    archived = col(Boolean, default=False, nullable=False)
    revision = col(Integer, default=1, nullable=False)
    __mapper_args__ = {"version_id_col": revision}


class Message(Base):
    __tablename__ = "messages"
    conversation_id = col(ForeignKey("conversations.id"), nullable=False)
    revision = col(Integer, nullable=False)
    request = col(JSON, nullable=False)
    route = col(String, nullable=False)
    proposal = col(JSON)
    # user, assistant (model output) or system (deterministic application reply)
    role = col(String, nullable=False, default="user", server_default="user")
    content = col(Text, nullable=False, default="", server_default="")
    # complete, streaming, failed, cancelled, interrupted
    status = col(String, nullable=False, default="complete", server_default="complete")
    meta = col(JSON)
    __table_args__ = (UniqueConstraint("conversation_id", "revision"),)


class Plan(Base):
    """One development plan per conversation. Proposals only; never dispatched."""
    __tablename__ = "plans"
    project_id = col(ForeignKey("projects.id"), nullable=False)
    conversation_id = col(ForeignKey("conversations.id"), nullable=False, unique=True)
    current_version = col(Integer, nullable=False)


class PlanVersion(Base):
    __tablename__ = "plan_versions"
    plan_id = col(ForeignKey("plans.id"), nullable=False)
    version = col(Integer, nullable=False)
    message_id = col(ForeignKey("messages.id"))
    body = col(JSON, nullable=False)
    changes = col(JSON, nullable=False)
    __table_args__ = (UniqueConstraint("plan_id", "version"),)


class PlanApproval(Base):
    """Human approval bound to a content fingerprint. A changed task or upstream
    dependency yields a new fingerprint, which invalidates the approval."""
    __tablename__ = "plan_approvals"
    plan_id = col(ForeignKey("plans.id"), nullable=False)
    version = col(Integer, nullable=False)
    target = col(String, nullable=False)
    fingerprint = col(String, nullable=False)
    # Base revision, execution policy hash and role profile version at decision time.
    binding = col(JSON)
    decided_by = col(String)


class PlanRun(Base):
    """A human request to execute approved tasks of one plan version."""
    __tablename__ = "plan_runs"
    project_id = col(ForeignKey("projects.id"), nullable=False)
    plan_id = col(ForeignKey("plans.id"), nullable=False)
    plan_version = col(Integer, nullable=False)
    # active, completed, failed, cancelled, interrupted, superseded
    state = col(String, nullable=False)
    selection = col(JSON, nullable=False)
    requested_by = col(String, nullable=False)
    detail = col(String)


class TaskExecution(Base):
    __tablename__ = "task_executions"
    run_id = col(ForeignKey("plan_runs.id"), nullable=False)
    project_id = col(ForeignKey("projects.id"), nullable=False)
    plan_id = col(ForeignKey("plans.id"), nullable=False)
    plan_version = col(Integer, nullable=False)
    task_key = col(String, nullable=False)
    attempt = col(Integer, nullable=False)
    # queued, running, completed, failed, cancelled, interrupted, blocked
    state = col(String, nullable=False)
    contract = col(JSON, nullable=False)
    contract_sha = col(String, nullable=False)
    provider = col(String, nullable=False)
    model = col(String)
    workspace = col(String)
    error = col(String)
    usage = col(JSON)
    output = col(JSON)
    started_at = col(DateTime)
    finished_at = col(DateTime)
    heartbeat_at = col(DateTime)
    __table_args__ = (UniqueConstraint("plan_id", "plan_version", "task_key", "attempt"),)


class TaskEvent(Base):
    __tablename__ = "task_events"
    execution_id = col(ForeignKey("task_executions.id"), nullable=False)
    sequence = col(Integer, nullable=False)
    kind = col(String, nullable=False)
    summary = col(String)
    data = col(JSON)
    __table_args__ = (UniqueConstraint("execution_id", "sequence"),)


class Patch(Base):
    """Platform-computed change set. Proposed only: never applied to a project."""
    __tablename__ = "patches"
    execution_id = col(ForeignKey("task_executions.id"), nullable=False, unique=True)
    project_id = col(ForeignKey("projects.id"), nullable=False)
    base_revision = col(String, nullable=False)
    sha256 = col(String, nullable=False)
    manifest = col(JSON, nullable=False)
    diff = col(Text, nullable=False)
    violations = col(JSON, nullable=False)
    status = col(String, nullable=False, default="proposed")


class Lease(Base):
    __tablename__ = "leases"
    project_id = col(ForeignKey("projects.id"), nullable=False)
    resource = col(String, nullable=False)
    execution_id = col(ForeignKey("task_executions.id"), nullable=False)
    released = col(Boolean, nullable=False, default=False)
    __table_args__ = (Index("uq_active_lease", "project_id", "resource", unique=True,
                            sqlite_where=text("released = 0")),)



class ValidationBaseline(Base):
    __tablename__ = "validation_baselines"
    project_id = col(ForeignKey("projects.id"), nullable=False, index=True)
    revision = col(String, nullable=False)
    profile = col(String, nullable=False)
    checks = col(JSON, nullable=False)


class ValidationRun(Base):
    """Platform validation of one attempt of a task branch (Milestone D), or post-integration
    validation of a merge commit (integration_id set, execution_id null; session_id null for a
    run's integration branch). The (execution_id, attempt) key is unchanged: SQLite treats null
    execution ids as distinct, so post-integration runs never collide with task attempts."""
    __tablename__ = "validation_runs"
    execution_id = col(ForeignKey("task_executions.id"))
    session_id = col(ForeignKey("agent_sessions.id"))
    integration_id = col(ForeignKey("integrations.id"))
    attempt = col(Integer, nullable=False)
    revision = col(String, nullable=False)
    base_revision = col(String, nullable=False)
    profile = col(String, nullable=False)       # profile digest
    passed = col(Boolean, nullable=False)
    checks = col(JSON, nullable=False)          # per check: exit code, timing, counts, bounded evidence
    failures = col(JSON, nullable=False)        # classified failures with their routes
    integrity = col(JSON, nullable=False)       # integrity.review and count_floor findings
    gate = col(JSON, nullable=False)            # exit-gate violations of this attempt
    patch_lines = col(Integer, nullable=False)
    regression = col(JSON)
    seconds = col(Integer, nullable=False)
    __table_args__ = (UniqueConstraint("execution_id", "attempt"),)


class CorrectionRequest(Base):
    """A correction round sent into the same agent session."""
    __tablename__ = "correction_requests"
    execution_id = col(ForeignKey("task_executions.id"), nullable=False)
    session_id = col(ForeignKey("agent_sessions.id"), nullable=False)
    round = col(Integer, nullable=False)
    items = col(JSON, nullable=False)
    reason = col(String, nullable=False)
    message = col(Text, nullable=False)
    __table_args__ = (UniqueConstraint("execution_id", "round"),)


class Escalation(Base):
    """The correction loop stopped: a human decides (SELF_CORRECTION.md §5)."""
    __tablename__ = "escalations"
    execution_id = col(ForeignKey("task_executions.id"), nullable=False)
    session_id = col(ForeignKey("agent_sessions.id"), nullable=False)
    trigger = col(String, nullable=False)
    reason = col(String, nullable=False)
    package = col(JSON, nullable=False)
    resolution = col(String)                    # set when a human acts on it (escalation decision)
    note = col(Text)                            # the operator's note (resume_with_note)
    resolved_by = col(String)                   # always the operator; never provider output
    resolved_at = col(DateTime)


class ReviewRun(Base):
    """Independent review of one validated attempt of a task branch (Milestone D, review.py).
    status: passed (no findings), findings, failed (fails closed: the branch is held)."""
    __tablename__ = "review_runs"
    execution_id = col(ForeignKey("task_executions.id"), nullable=False)
    session_id = col(ForeignKey("agent_sessions.id"), nullable=False)          # the task session
    review_session_id = col(ForeignKey("agent_sessions.id"))                   # the reviewer's own session
    attempt = col(Integer, nullable=False)
    revision = col(String, nullable=False)
    provider = col(String, nullable=False)
    model = col(String)
    same_provider = col(Boolean, nullable=False)
    status = col(String, nullable=False)
    reason = col(String)
    usage = col(JSON)
    seconds = col(Integer, nullable=False)
    __table_args__ = (UniqueConstraint("execution_id", "attempt"),)


class ManualReview(Base):
    """One operator-requested review of a kept task branch (contract section 8). Separate from
    ReviewRun so it never takes or renumbers a correction-loop (execution_id, attempt) slot.
    Created in state "running" when requested; findings are the schema-checked review findings."""
    __tablename__ = "manual_reviews"
    project_id = col(ForeignKey("projects.id"), nullable=False)
    session_id = col(ForeignKey("agent_sessions.id"), nullable=False)          # the task session
    review_session_id = col(ForeignKey("agent_sessions.id"))                   # the reviewer's own session
    revision = col(String, nullable=False)
    validation_attempt = col(Integer)           # the passing validation attempt of this revision
    state = col(String, nullable=False, default="running")   # running, passed, findings, failed
    reason = col(String)
    provider = col(String)
    model = col(String)
    same_provider = col(Boolean)
    findings = col(JSON, nullable=False, default=list)
    usage = col(JSON)
    seconds = col(Integer)
    finished_at = col(DateTime)
    __table_args__ = (Index("ix_manual_reviews_session", "session_id", "revision"),)


class ReviewFinding(Base):
    """One structured finding of a review run (replaces the legacy review_findings for D)."""
    __tablename__ = "review_run_findings"
    review_id = col(ForeignKey("review_runs.id"), nullable=False)
    severity = col(String, nullable=False)      # blocking, should_fix, nit
    path = col(String, nullable=False)
    line = col(Integer)
    evidence = col(Text, nullable=False)
    rule = col(String, nullable=False)


class ChangeApproval(Base):
    """A human's approval of a kept branch, bound to what they saw (Milestone D). Stale when the
    branch tip, its patch, its base, the merge target's tip, the policy or the profile changes."""
    __tablename__ = "change_approvals"
    project_id = col(ForeignKey("projects.id"), nullable=False)
    session_id = col(ForeignKey("agent_sessions.id"), nullable=False)
    branch = col(String, nullable=False)
    revision = col(String, nullable=False)
    patch_sha256 = col(String, nullable=False)
    base_revision = col(String, nullable=False)
    target = col(String)
    target_revision = col(String)
    policy_hash = col(String, nullable=False)
    profile_version = col(String)
    decided_by = col(String, nullable=False)
    revoked_at = col(DateTime)


class ValidationOverride(Base):
    """An operator's explicit decision to merge a workbench branch without validation (T-BE-34),
    bound to one commit: it counts only while the branch tip still equals `revision`."""
    __tablename__ = "validation_overrides"
    session_id = col(ForeignKey("agent_sessions.id"), nullable=False)
    project_id = col(ForeignKey("projects.id"), nullable=False)
    revision = col(String, nullable=False)
    decided_by = col(String, nullable=False)
    reason = col(String(500), nullable=False)
    __table_args__ = (Index("ix_validation_overrides_session", "session_id", "revision"),)


class SessionBoard(Base):
    """T-DIR-3: the human's own whiteboard scene for a session (Excalidraw elements, not item cards).
    `revision` is bumped by every scene save; a save must name the stored revision."""
    __tablename__ = "session_boards"
    session_id = col(ForeignKey("agent_sessions.id"), nullable=False, unique=True)
    scene = col(JSON, nullable=False, default=list)
    viewport = col(JSON)
    revision = col(Integer, nullable=False, default=0)
    auto_checkpoint = col(Integer, nullable=False, default=0)  # T-DIR-4: last checkpoint turned into automatic items


class BoardItem(Base):
    """T-DIR-3: one item card on a session's board. Hiding is the delete: rows are never removed.
    origin: human, agent or auto."""
    __tablename__ = "board_items"
    session_id = col(ForeignKey("agent_sessions.id"), nullable=False, index=True)
    kind = col(String, nullable=False)  # model, image, code, diff, document, note
    title = col(String(200), nullable=False)
    origin = col(String, nullable=False)
    source = col(JSON, nullable=False)
    content = col(JSON, nullable=False)
    x = col(Float, nullable=False)
    y = col(Float, nullable=False)
    width = col(Float, nullable=False)
    height = col(Float, nullable=False)
    z = col(Integer, nullable=False, default=0)
    hidden = col(Boolean, nullable=False, default=False)
    closed = col(Boolean, nullable=False, default=False, server_default="0")  # T-DIR-11: out of the board until reopened
    auto_key = col(String)  # T-DIR-4: the file path of an automatic item; null for other items
    __table_args__ = (Index("ux_board_items_auto", "session_id", "auto_key", unique=True),)


class Integration(Base):
    """A merge into a project branch or a run's integration branch, and what happened to it
    afterwards (Milestone D: post-integration validation and rollback). kind: merge, integrate.
    state: merged, validated, validation_failed, reverted, revert_failed."""
    __tablename__ = "integrations"
    project_id = col(ForeignKey("projects.id"), nullable=False)
    kind = col(String, nullable=False)
    session_id = col(ForeignKey("agent_sessions.id"))   # merge of one session branch
    run_id = col(ForeignKey("plan_runs.id"))            # integration branch of a run
    target = col(String, nullable=False)                # branch merged into (or created)
    target_before = col(String, nullable=False)         # its tip before (integrate: the run base)
    merge_commit = col(String, nullable=False)
    patch_sha256 = col(String)                          # approved patch (single-branch merges)
    approval_id = col(ForeignKey("change_approvals.id"))
    members = col(JSON, nullable=False)                 # per branch: session, branch, revision, patch, approval
    state = col(String, nullable=False)
    reason = col(String)                                # fixed code for the last failure
    revert_reason = col(String)                         # outcome of the last refused revert (k570); never overwrites reason of validation_failed
    revert_commit = col(String)
    reverted_by = col(String)                           # the operator, or "platform" (revert_on_failure)
    reverted_at = col(DateTime)
    validated_at = col(DateTime)


class ValidationRequirement(Base):
    __tablename__ = "validation_requirements"
    project_id = col(ForeignKey("projects.id"), nullable=False)
    key = col(String, nullable=False)
    label = col(String, nullable=False)
    kind = col(String, nullable=False)
    state = col(String, nullable=False)
    check = col(JSON)
    decided_by = col(String)
    decided_at = col(DateTime)
    __table_args__ = (UniqueConstraint("project_id", "key"),)


class Activation(Base):
    """A human decision to turn a project on at one level (Milestone G). It records the decision
    and the hash of the settings it was taken against; it never changes a switch."""
    __tablename__ = "activations"
    project_id = col(ForeignKey("projects.id"), nullable=False)
    level = col(Integer, nullable=False)
    settings_hash = col(String, nullable=False)
    approved_by = col(String, nullable=False)
    note = col(Text)
    __table_args__ = (Index("uq_activations_project_level", "project_id", "level", unique=True),)


class CandidateDecision(Base):
    """The operator's pick between two kept attempts of one task contract (contract section 11):
    the loser's branch is already deleted when this row exists."""
    __tablename__ = "candidate_decisions"
    project_id = col(ForeignKey("projects.id"), nullable=False)
    winner_execution_id = col(ForeignKey("task_executions.id"), nullable=False)
    loser_execution_id = col(ForeignKey("task_executions.id"), nullable=False)
    winner_revision = col(String, nullable=False)
    loser_revision = col(String, nullable=False)
    decided_by = col(String, nullable=False)
    __table_args__ = (UniqueConstraint("winner_execution_id", name="uq_candidate_decisions_winner"),
                      UniqueConstraint("loser_execution_id", name="uq_candidate_decisions_loser"))


class AgentSession(Base):
    """An agent session in the worker (Milestone C runtime). driver is "task" (a task
    contract answers approval requests), "human" (the workbench, C.5) or "review" (a read-only
    Plan-mode reviewer of a task branch, Milestone D; not linked to an execution)."""
    __tablename__ = "agent_sessions"
    project_id = col(ForeignKey("projects.id"), nullable=False)
    execution_id = col(ForeignKey("task_executions.id"))
    driver = col(String, nullable=False)
    provider = col(String, nullable=False)
    model = col(String)
    effort = col(String)  # reasoning effort requested; None: provider default
    mode = col(String, nullable=False)
    # starting, active, ended, failed, interrupted
    state = col(String, nullable=False)
    outcome = col(String)  # discarded, proposed, rejected
    workspace = col(JSON)
    base_revision = col(String, nullable=False)
    start_tree = col(String)
    policy_hash = col(String, nullable=False)
    provider_session = col(String)
    turns = col(Integer, nullable=False, default=0)
    tool_calls = col(Integer, nullable=False, default=0)
    denials = col(Integer, nullable=False, default=0)
    usage = col(JSON)
    error = col(String)
    ended_at = col(DateTime)


class SessionEvent(Base):
    __tablename__ = "session_events"
    session_id = col(ForeignKey("agent_sessions.id"), nullable=False)
    sequence = col(Integer, nullable=False)
    kind = col(String, nullable=False)
    data = col(JSON, nullable=False)
    __table_args__ = (UniqueConstraint("session_id", "sequence"),)


class SessionApproval(Base):
    """An agent's request and the decision. decided_by is the operator or the task
    contract; nothing else can decide."""
    __tablename__ = "session_approvals"
    session_id = col(ForeignKey("agent_sessions.id"), nullable=False)
    request_id = col(String, nullable=False)
    kind = col(String, nullable=False)
    details = col(JSON, nullable=False)
    decision = col(String)
    decided_by = col(String)
    decided_at = col(DateTime)
    __table_args__ = (UniqueConstraint("session_id", "request_id"),)


class Agent(Base):
    __tablename__ = "agents"
    role = col(String, unique=True, nullable=False)


class Config(Base):
    __tablename__ = "agent_configurations"
    agent_id = col(ForeignKey("agents.id"), nullable=False)
    settings = col(JSON, nullable=False)


class Task(Base):
    __tablename__ = "tasks"
    project_id = col(ForeignKey("projects.id"))
    status = col(String, nullable=False)
    title = col(String, nullable=False)


class Execution(Base):
    __tablename__ = "agent_executions"
    task_id = col(ForeignKey("tasks.id"), nullable=False)
    config_id = col(ForeignKey("agent_configurations.id"), nullable=False)
    status = col(String, nullable=False)
    session = col(String)


class Record(Base):
    __tablename__ = "execution_events"
    execution_id = col(ForeignKey("agent_executions.id"), nullable=False)
    sequence = col(Integer, nullable=False)
    payload = col(JSON, nullable=False)
    __table_args__ = (UniqueConstraint("execution_id", "sequence"),)


class Validation(Base):
    __tablename__ = "validation_results"
    execution_id = col(ForeignKey("agent_executions.id"), nullable=False)
    check = col(String, nullable=False)
    status = col(String, nullable=False)


class Review(Base):
    __tablename__ = "review_findings"
    execution_id = col(ForeignKey("agent_executions.id"), nullable=False)
    severity = col(String, nullable=False)
    summary = col(String, nullable=False)


class Approval(Base):
    __tablename__ = "approval_requests"
    task_id = col(ForeignKey("tasks.id"), nullable=False)
    status = col(String, nullable=False)
    scope = col(String, nullable=False)


class AuditLog(Base):
    __tablename__ = "audit_log"
    updated_at = None
    seq = col(Integer, nullable=False, unique=True)
    project_id = col(String)
    actor = col(String, nullable=False)
    action = col(String, nullable=False)
    subject_type = col(String, nullable=False)
    subject_id = col(String, nullable=False)
    data = col(JSON, nullable=False)
    prev_hash = col(String(64), nullable=False)
    hash = col(String(64), nullable=False, unique=True)


class EvaluationRun(Base):
    """One operator-started benchmark run (Milestone F, evaluation.py). `configuration` keys the
    results: provider, model, profile revision, configuration version and strategy. Only the length
    of the operator's note is kept, never its text. human_ratings is not created yet."""
    __tablename__ = "evaluation_runs"
    finished_at = col(DateTime)
    suite = col(String, nullable=False)
    suite_hash = col(String(64), nullable=False)
    state = col(String, nullable=False, default="running")  # running, completed, stopped, failed
    stop_reason = col(String)
    budget = col(JSON, nullable=False)  # max_model_calls, max_seconds, repetitions
    used = col(JSON, nullable=False)  # model_calls, seconds
    configuration = col(JSON, nullable=False)
    note_length = col(Integer, nullable=False, default=0)


class BenchmarkResult(Base):
    """One task repetition of a run. Usage keeps only what the provider reported."""
    __tablename__ = "benchmark_results"
    run_id = col(ForeignKey("evaluation_runs.id"), nullable=False)
    task_key = col(String, nullable=False)
    repetition = col(Integer, nullable=False)
    outcome = col(String, nullable=False)  # verified, failed, error, skipped
    checks = col(JSON, nullable=False)
    seconds = col(Float, nullable=False)
    usage = col(JSON, nullable=False)
    session_id = col(ForeignKey("agent_sessions.id"))
    __table_args__ = (Index("ix_benchmark_results_run", "run_id", "task_key", "repetition"),)


# 10 s: a busy wait blocks the calling thread, and a sync Session inside an async handler blocks the
# event loop for the whole wait, so a long timeout trades fewer lock errors for a frozen server.
BUSY_SECONDS = 10


def database(path=None):
    """VF_DATABASE lets an operator point a disposable demonstration at its own file."""
    path = path or Path(os.environ.get("VF_DATABASE") or ROOT / "var/foundry.db")
    path.parent.mkdir(exist_ok=True, parents=True)
    engine = create_engine("sqlite:///" + path.as_posix(), connect_args={"timeout": BUSY_SECONDS})

    @event.listens_for(engine, "connect")
    def fk(connection, _):
        connection.execute("PRAGMA foreign_keys=ON")
        # T-BE-37: in the default rollback-journal mode, UI polling reads failed with "database is
        # locked" while the session event writer committed. WAL lets readers run beside the one
        # writer; the busy timeout makes a second writer wait instead of failing at 5 s.
        # WAL is stored in the file, so only the first connection changes it. Switching modes needs
        # exclusive access and fails at once ("database is locked", the busy timeout is not used)
        # while another connection is open, so never re-issue it on every connect.
        if connection.execute("PRAGMA journal_mode").fetchone()[0].lower() != "wal":
            connection.execute("PRAGMA journal_mode=WAL")
        connection.execute(f"PRAGMA busy_timeout={BUSY_SECONDS * 1000}")

    return engine
