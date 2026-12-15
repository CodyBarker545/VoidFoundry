"""Proposals have no execution authority."""
from graphlib import TopologicalSorter, CycleError
from typing import Annotated, Literal
from pydantic import BaseModel, ConfigDict, Field, StringConstraints, model_validator

Label = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=120)]
Key = Annotated[str, StringConstraints(pattern=r"^[a-z][a-z0-9_]{0,63}$")]


class Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, str_strip_whitespace=True)


class Proposal(Strict):
    key: Key
    role: Key
    objective: str = Field(min_length=1, max_length=8000)
    acceptance: tuple[Label, ...] = Field(min_length=1, max_length=12)
    dependencies: tuple[Key, ...] = Field(default=(), max_length=32)
    validation: Literal["human_review"] = "human_review"


class DevelopmentPlan(Strict):
    schema_version: Literal["1"]
    project_id: Label
    conversation_id: Label
    tasks: tuple[Proposal, ...] = Field(min_length=1, max_length=32)

    @model_validator(mode="after")
    def graph(self):
        nodes = {t.key: t.dependencies for t in self.tasks}
        if len(nodes) != len(self.tasks) or any(
            len(set(edges)) != len(edges) or set(edges) - nodes.keys()
            for edges in nodes.values()
        ):
            raise ValueError("invalid task references")
        try:
            TopologicalSorter(nodes).prepare()
        except CycleError as exc:
            raise ValueError("cyclic dependency") from exc
        return self

    def check_scope(self, project_id, conversation_id, roles):
        if (self.project_id, self.conversation_id) != (project_id, conversation_id):
            raise ValueError("wrong project or conversation")
        if any(t.role not in roles for t in self.tasks):
            raise ValueError("unassigned role")


class Turn(Strict):
    text: str = Field(min_length=1, max_length=8000)
    mode: Literal["Auto", "Direct Agent", "Direct Codex", "Direct Claude",
                  "Planning Only", "Review Only"] = "Auto"
    agent: Key | None = None
    workflow: Literal["Feature", "Bug fix", "Refactor", "Independent review"] | None = None

    def route(self, project_id, conversation_id, roles):
        if (self.mode == "Direct Agent") != bool(self.agent) or (
            self.agent and self.agent not in roles
        ):
            raise ValueError("invalid assignment")
        if self.workflow:
            if self.mode != "Auto":
                raise ValueError("ambiguous routing")
            tasks = []
            if self.workflow != "Independent review":
                tasks.append(Proposal(
                    key="design", role="engineering_lead", objective=self.text,
                    acceptance=("Document scope, affected components and validation steps",),
                ))
            tasks.append(Proposal(
                key="review", role="code_reviewer", objective=self.text,
                dependencies=("design",) if tasks else (),
                acceptance=("Report risks and missing tests with evidence",),
            ))
            plan = DevelopmentPlan(schema_version="1", project_id=project_id,
                                   conversation_id=conversation_id, tasks=tuple(tasks))
            plan.check_scope(project_id, conversation_id, roles)
            return "template", plan.model_dump(mode="json")
        if self.mode == "Auto":
            return "conversation", None
        if self.mode == "Planning Only":
            return "planning requested", None
        return "direct request", None
