"""Manual fixed diagnostic. Audit evidence is verified in a disposable database."""

import argparse
import subprocess
import tempfile
import threading
from pathlib import Path
from uuid import UUID

from alembic import command
from alembic.config import Config
from sqlalchemy import select
from sqlalchemy.orm import Session

from .app import database as db
from .app.main import seed
from .app.orchestrator import record_diagnostic
from .app.policy import ROOT, WORKSPACES, approve_scratch, checked
from .app.providers import PROVIDERS, Request


def verify(engine, name, stream):
    events = []

    def observe():
        for event in stream:
            events.append(event)
            yield event

    with Session(engine, expire_on_commit=False) as s:
        config = next(
            c for c in s.scalars(select(db.Config)) if c.settings["provider"] == name
        )
        key = record_diagnostic(s, config.id, name + " smoke", observe())
    with Session(engine) as s:
        run = s.get(db.Execution, key)
        task = s.get(db.Task, run.task_id)
        approval = s.scalar(select(db.Approval).filter_by(task_id=task.id))
        rows = s.scalars(
            select(db.Record).filter_by(execution_id=key).order_by(db.Record.sequence)
        ).all()
        expected = [
            (i, e.model_dump(mode="json", exclude={"text"}, exclude_none=True))
            for i, e in enumerate(events)
        ]
        if (
            [(r.sequence, r.payload) for r in rows] != expected
            or not approval
            or approval.status != "approved"
            or task.project_id is not None
            or not events
            or run.status != task.status
            or run.status != events[-1].kind
            or any("text" in r.payload for r in rows)
        ):
            raise RuntimeError("Audit mismatch")
        sessions = [e.session for e in events if e.kind == "session"]
        valid = (
            len(sessions) == 1
            and isinstance(sessions[0], UUID)
            and str(sessions[0]) == run.session
        )
        print(
            name,
            [e.kind for e in events],
            "status",
            run.status,
            "error",
            events[-1].error,
            "session verified",
            valid,
            "audit rows",
            len(rows),
            "usage",
            events[-1].usage,
        )
        return (
            valid
            and run.status == "completed"
            and any(e.kind == "message" for e in events)
            and (events[-1].text or "").strip() == "OK"
        )


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("name", choices=("codex", "claude"))
    parser.add_argument("--approve-model-use", action="store_true", required=True)
    name = parser.parse_args().name
    provider = PROVIDERS[name]
    if provider.status().auth != "signed in":
        raise SystemExit("Manual CLI login required")
    checked(ROOT)
    checked(WORKSPACES)
    base = WORKSPACES / "scratch"
    base.mkdir(parents=True, exist_ok=True)
    checked(base)
    with tempfile.TemporaryDirectory(dir=base, prefix="run-") as directory:
        subprocess.run(["git", "init", "-q"], cwd=directory, check=True, timeout=8)
        cwd = Path(directory)
        approve_scratch(cwd)
        engine = db.database(cwd / ".git" / "audit.db")
        try:
            config = Config(str(ROOT / "alembic.ini"))
            config.attributes["engine"] = engine
            command.upgrade(config, "head")
            agents = seed(engine)
            if not any(a.provider == name and a.enabled for a in agents.values()):
                raise SystemExit("No enabled diagnostic agent")
            req = Request(
                prompt="Respond only with OK. Do not use tools.",
                cwd=cwd,
                timeout=30,
                ephemeral=True,
            )
            events = provider.stream(req, threading.Event(), approved=True)
            if not verify(engine, name, events):
                raise SystemExit("Smoke check failed")
            approve_scratch(cwd)
            print("Fixed response verified. Working tree empty.")
        finally:
            engine.dispose()


if __name__ == "__main__":
    main()
