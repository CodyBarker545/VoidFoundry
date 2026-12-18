"""Milestone D in task runs: validate, correct within the same session, or escalate.

After a local task session's turn completes, and only when the project has a validation profile:

  1. checkpoint: the attempt is committed to the session branch and the exit gate re-runs;
  2. validation.validate runs the operator's checks on a fresh checkout of that commit (never the
     agent's worktree) and classifies failures against the base revision; integrity.review and
     count_floor look for weakened tests;
  3. review (when the effective review policy requires it): once validation, integrity and the
     exit gate are clean, review.run reviews the commit in a separate read-only session, on a
     different provider when one is available. Blocking findings join the attempt as open items;
     a review that fails closed escalates (trigger `review`), and so does a blocking finding
     outside the task's write scope (correction cannot widen scope);
  4. correction.decide answers pass, correct or escalate. `correct` sends correction.request into
     the same agent session as one more turn, inside the contract: the session's turn, time and
     model-call limits apply. `escalate` holds the branch for a human, like review-gate findings.

Every attempt, request and escalation is recorded (validation_runs, correction_requests,
escalations, review_runs and review_run_findings). No provider text is stored except the
schema-checked review findings: only platform evidence and the request the platform itself wrote.
"""
from __future__ import annotations

import threading
from pathlib import Path

from sqlalchemy.orm import Session

from . import baselines, correction, integrity, review, validation
from .exitgate import ASSET_FINDING
from . import database as db
from .scope import writable
from .execution import Cancelled, Failed
from .sessions import SessionError, SessionManager

STORED_OUTPUT = 8000  # evidence tail kept per check in the database


def listed_files(contract) -> tuple[str, ...]:
    """Files the approved task names explicitly (no wildcards): their existing tests may change."""
    return tuple(g for g in contract.write_task if not any(c in g for c in "*?["))


def _base_count(root: Path, base: str, profile) -> int | None:
    counts = [r.parsed.total for r in validation.base_runs(root, base, profile) if r.kind == "test"]
    return None if not counts or None in counts else sum(counts)


def _checks(report: validation.Report) -> list[dict]:
    return [dict(name=c.name, kind=c.kind, exit_code=c.exit_code, timed_out=c.timed_out, missing=c.missing,
                 seconds=c.seconds, total=c.parsed.total, failed=list(c.parsed.failed[:50]),
                 output=c.output[-STORED_OUTPUT:]) for c in report.checks]


def _record(engine, row):
    with Session(engine) as s, s.begin():
        s.add(row)


def run(executor, manager: SessionManager, spec, contract, execution_id: str, sid: str,
        cancel: threading.Event) -> dict:
    """The validation and correction loop for one task session. Returns a summary for the
    execution output: status passed or escalated, attempts, rounds, and the escalation if any."""
    setup = spec.validation
    root, listed = Path(spec.root), listed_files(contract)
    history: list[correction.Attempt] = []
    corrected: tuple[str, ...] = ()
    denials = 0
    policy = setup.review_policy()
    reviews = 0
    implementer = manager.row(sid)
    while True:
        if cancel.is_set():
            raise Cancelled
        number = len(history) + 1
        point = manager.checkpoint(sid)
        # GP-ASSET-1 is a finding for the operator at merge time, not a failed check (T-BE-36).
        hard = [v for v in point["violations"] if v["rule"] != ASSET_FINDING]
        report = validation.validate(root, point["revision"], setup.profile, base_revision=point["base_revision"])
        regression = baselines.assess(executor.engine, contract.project_id, report)
        findings = integrity.review(root, point["base_revision"], point["revision"], listed=set(listed))
        # The gate already judged a flagged .glb; the text analyser cannot read a binary over its size limit.
        flagged = {v["path"] for v in point["violations"] if v["rule"] == ASSET_FINDING}
        findings = [f for f in findings if not (f.get("path") in flagged and f.get("detail") == "file too large to analyse")]
        findings += integrity.count_floor(_base_count(root, point["base_revision"], setup.profile),
                                          report.test_count())
        _record(executor.engine, db.ValidationRun(
            execution_id=execution_id, session_id=sid, attempt=number, revision=point["revision"],
            base_revision=point["base_revision"], profile=report.profile,
            passed=report.passed and not findings and not hard, checks=_checks(report),
            failures=[dict(f.model_dump(), signature=f.signature) for f in report.failures],
            integrity=findings, gate=hard[:50], patch_lines=point["patch_lines"],
            regression=regression.model_dump(mode="json") if regression else None,
            seconds=round(report.seconds)))
        reviewed = None
        needs_review = policy.mode == "on" and (setup.review is not None or
            review.needs_cross_provider(policy, point["paths"], point["patch_lines"]))
        if needs_review and report.passed and not findings and not hard:
            reviewed = review.run(manager, spec, contract, policy=policy, task_sid=sid,
                                  branch=manager.live[sid].ctx.ref.branch, revision=point["revision"],
                                  base=point["base_revision"], implementer=implementer.provider,
                                  implementer_model=implementer.model, cancel=cancel)
            reviews += 1
            _record_review(executor, manager, execution_id, sid, number, point["revision"], reviewed)
        blocking = reviewed.blocking if reviewed else ()
        attempt = correction.Attempt(
            number=number, patch=point["patch_sha256"], patch_lines=point["patch_lines"], failures=report.failures,
            integrity=tuple(findings), gate=tuple(hard), denied=point["denials"] - denials,
            corrected=corrected, review=tuple(sorted({review.signature(f) for f in blocking})))
        denials = point["denials"]
        history.append(attempt)
        if reviewed is not None:
            if cancel.is_set():
                raise Cancelled
            outside = [f for f in blocking if not writable(f.path, contract.write_allow, contract.write_task,
                                                           contract.write_deny)[0]]
            stop = None
            if reviewed.status == "failed":
                stop = f"the independent review failed closed: {reviewed.reason}"
            elif outside:
                stop = (f"{len(outside)} blocking review finding(s) need changes outside the task's write scope; "
                        "a human must decide")
            if stop:
                return _escalate(executor, execution_id, sid, history, correction.Decision(
                    action="escalate", trigger="review", reason=stop, rounds_used=number - 1),
                    review=_summary(reviewed, reviews))
        decision = correction.decide(history, setup.correction)
        summary = (f"Validation attempt {number}: " + ("passed" if decision.action == "pass" else
                   f"{len(attempt.open)} failure(s) for the agent, {len(findings)} integrity finding(s)"))
        executor.event(execution_id, "validation", summary,
                       dict(attempt=number, action=decision.action, failures=len(report.failures),
                            integrity=len(findings), seconds=report.seconds))
        extra = dict(review=_summary(reviewed, reviews)) if reviewed is not None else {}
        if decision.action == "pass":
            if regression and regression.findings:
                return _escalate(executor, execution_id, sid, history, correction.Decision(
                    action="escalate", trigger="regression", reason="Measured regressions need operator approval",
                    rounds_used=number - 1), **extra)
            return dict(status="passed", attempts=number, rounds=decision.rounds_used, **extra)
        if decision.action == "escalate":
            return _escalate(executor, execution_id, sid, history, decision, **extra)
        message = correction.request(decision, report, integrity=tuple(findings), listed=listed, review=blocking)
        _record(executor.engine, db.CorrectionRequest(
            execution_id=execution_id, session_id=sid, round=decision.rounds_used + 1, items=list(decision.items),
            reason=decision.reason, message=message))
        executor.event(execution_id, "correction", f"Correction round {decision.rounds_used + 1} sent to the agent",
                       dict(round=decision.rounds_used + 1, items=len(decision.items)))
        corrected = decision.items
        try:
            outcome = manager.send_task(sid, message, cancel)
        except SessionError as exc:
            if exc.code in ("turns", "time", "budget"):
                # Nothing ran: the branch still holds the last validated attempt.
                stop = correction.Decision(action="escalate", trigger="limits", rounds_used=decision.rounds_used,
                                           reason=f"the task's {exc.code} limit stopped correction round "
                                                  f"{decision.rounds_used + 1}")
                return _escalate(executor, execution_id, sid, history, stop)
            raise
        if outcome == "interrupted" or cancel.is_set():
            raise Cancelled
        if outcome != "completed":
            raise Failed("session")


def _summary(reviewed: review.Outcome, reviews: int) -> dict:
    return dict(status=reviewed.status, reviews=reviews, provider=reviewed.provider,
                same_provider=reviewed.same_provider, blocking=len(reviewed.blocking),
                findings=len(reviewed.findings))


def _record_review(executor, manager, execution_id, sid, number, revision, reviewed: review.Outcome):
    with Session(executor.engine) as s, s.begin():
        row = db.ReviewRun(execution_id=execution_id, session_id=sid, review_session_id=reviewed.session_id,
                           attempt=number, revision=revision, provider=reviewed.provider, model=reviewed.model,
                           same_provider=reviewed.same_provider, status=reviewed.status, reason=reviewed.reason,
                           usage=review.usage_of(manager, reviewed), seconds=reviewed.seconds)
        s.add(row)
        s.flush()
        for f in reviewed.findings:
            s.add(db.ReviewFinding(review_id=row.id, severity=f.severity, path=f.path, line=f.line,
                                   evidence=f.evidence, rule=f.rule))
    text = {"passed": "no findings", "failed": f"failed closed ({reviewed.reason})",
            "findings": f"{len(reviewed.blocking)} blocking, {len(reviewed.findings) - len(reviewed.blocking)} other"}
    executor.event(execution_id, "review", f"Review of attempt {number}" + (" (same provider)" if reviewed.same_provider
                   else f" by {reviewed.provider}") + f": {text[reviewed.status]}",
                   dict(attempt=number, status=reviewed.status, provider=reviewed.provider,
                        same_provider=reviewed.same_provider, blocking=len(reviewed.blocking),
                        findings=len(reviewed.findings)))


def _escalate(executor, execution_id, sid, history, decision, review=None) -> dict:
    package = correction.escalation(history, decision)
    _record(executor.engine, db.Escalation(execution_id=execution_id, session_id=sid, trigger=decision.trigger,
                                           reason=decision.reason, package=package))
    executor.event(execution_id, "escalated", f"Escalated: {decision.reason}",
                   dict(trigger=decision.trigger, rounds=decision.rounds_used))
    out = dict(status="escalated", attempts=len(history), rounds=decision.rounds_used,
               escalation=dict(trigger=decision.trigger, reason=decision.reason, options=package["options"]))
    if review is not None:
        out["review"] = review
    return out
