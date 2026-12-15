"""Single approved diagnostic only. No model-selected actions."""

import threading
from typing import Literal, TypedDict

from langgraph.graph import END, START, StateGraph
from pydantic import BaseModel, ConfigDict
from sqlalchemy.orm import Session

from . import database as db
from .agents import Agent
from .policy import ROOT
from .providers import Provider, Request


class TaskSpec(BaseModel):
    model_config = ConfigDict(extra="forbid")
    action: Literal["diagnostic"]
    approved: bool = False


class State(TypedDict):
    status: str
    kind: str


def transition(state):
    status, kind = state["status"], state["kind"]
    if status == "queued" and kind in {"started", "failed", "cancelled"}:
        return {"status": "running" if kind == "started" else kind}
    if status == "running" and kind in {
        "session",
        "message",
        "completed",
        "failed",
        "cancelled",
        "timed_out",
    }:
        return {"status": status if kind in {"session", "message"} else kind}
    raise ValueError("invalid execution transition")


builder = StateGraph(State)
builder.add_node("transition", transition)
builder.add_edge(START, "transition")
builder.add_edge("transition", END)
graph = builder.compile()


def diagnostic(
    engine, config_id, spec: TaskSpec, provider: Provider, cancel: threading.Event
):
    with Session(engine, expire_on_commit=False) as s:
        agent = Agent.model_validate(s.get(db.Config, config_id).settings)
        if (
            not spec.approved
            or not agent.enabled
            or agent.provider != "mock"
            or provider.status().name != "mock"
        ):
            raise PermissionError
        request = Request(prompt=spec.action, cwd=ROOT, timeout=agent.timeout)
        return record_diagnostic(
            s, config_id, "mock diagnostic", provider.stream(request, cancel)
        )


def record_diagnostic(s, config_id, scope, events):
    """Persist a pre-authorized diagnostic stream without dispatching any actions."""
    task = db.Task(title="diagnostic", status="queued")
    s.add(task)
    s.flush()
    s.add(db.Approval(task_id=task.id, status="approved", scope=scope))
    run = db.Execution(task_id=task.id, config_id=config_id, status="queued")
    s.add(run)
    s.commit()
    for i, event in enumerate(events):
        task.status = run.status = graph.invoke(
            {"status": run.status, "kind": event.kind}
        )["status"]
        if event.session:
            run.session = str(event.session)
        payload = event.model_dump(mode="json", exclude={"text"}, exclude_none=True)
        s.add(db.Record(execution_id=run.id, sequence=i, payload=payload))
        s.commit()
    return run.id
