"""Milestone D in task runs: validate, correct within the same session, or escalate.

After a local task session's turn completes, and only when the project has a validation profile:

  1. checkpoint: the attempt is committed to the session branch and the exit gate re-runs;
  2. validation.validate runs the operator's checks on a fresh checkout of that commit (never the
     agent's worktree) and classifies failures against the base revision; integrity.review and
     count_floor look for weakened tests;
  3. correction.decide answers pass, correct or escalate. `correct` sends correction.request into
     the same agent session as one more turn, inside the contract: the session's turn, time and
     model-call limits apply. `escalate` holds the branch for a human, like review-gate findings.

Every attempt, request and escalation is recorded (validation_runs, correction_requests,
escalations) and shown in the run view. No provider text is stored: only platform evidence
and the request the platform itself wrote.
"""
from __future__ import annotations

import threading
from pathlib import Path

from sqlalchemy.orm import Session

from . import correction, integrity, validation
from . import database as db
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
    while True:
        if cancel.is_set():
            raise Cancelled
        number = len(history) + 1
        point = manager.checkpoint(sid)
        report = validation.validate(root, point["revision"], setup.profile, base_revision=point["base_revision"])
        findings = integrity.review(root, point["base_revision"], point["revision"], listed=set(listed))
        findings += integrity.count_floor(_base_count(root, point["base_revision"], setup.profile),
                                          report.test_count())
        attempt = correction.Attempt(
            number=number, patch=point["patch_sha256"], patch_lines=point["patch_lines"], failures=report.failures,
            integrity=tuple(findings), gate=tuple(point["violations"]), denied=point["denials"] - denials,
            corrected=corrected)
        denials = point["denials"]
        history.append(attempt)
        _record(executor.engine, db.ValidationRun(
            execution_id=execution_id, session_id=sid, attempt=number, revision=point["revision"],
            base_revision=point["base_revision"], profile=report.profile,
            passed=report.passed and not findings and not point["violations"], checks=_checks(report),
            failures=[dict(f.model_dump(), signature=f.signature) for f in report.failures],
            integrity=findings, gate=point["violations"][:50], patch_lines=point["patch_lines"],
            seconds=round(report.seconds)))
        decision = correction.decide(history, setup.correction)
        summary = (f"Validation attempt {number}: " + ("passed" if decision.action == "pass" else
                   f"{len(attempt.open)} failure(s) for the agent, {len(findings)} integrity finding(s)"))
        executor.event(execution_id, "validation", summary,
                       dict(attempt=number, action=decision.action, failures=len(report.failures),
                            integrity=len(findings), seconds=report.seconds))
        if decision.action == "pass":
            return dict(status="passed", attempts=number, rounds=decision.rounds_used)
        if decision.action == "escalate":
            return _escalate(executor, execution_id, sid, history, decision)
        message = correction.request(decision, report, integrity=tuple(findings), listed=listed)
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


def _escalate(executor, execution_id, sid, history, decision) -> dict:
    package = correction.escalation(history, decision)
    _record(executor.engine, db.Escalation(execution_id=execution_id, session_id=sid, trigger=decision.trigger,
                                           reason=decision.reason, package=package))
    executor.event(execution_id, "escalated", f"Escalated: {decision.reason}",
                   dict(trigger=decision.trigger, rounds=decision.rounds_used))
    return dict(status="escalated", attempts=len(history), rounds=decision.rounds_used,
                escalation=dict(trigger=decision.trigger, reason=decision.reason, options=package["options"]))
