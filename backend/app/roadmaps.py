from graphlib import TopologicalSorter
from typing import Literal

from pydantic import Field, model_validator

from .planning import Strict, Key, Label
from .plans import Line, Items, graph_fingerprints
from .requirements import RequirementId


class Item(Strict):
    key: Key
    kind: Literal["milestone", "feature"]
    title: Label
    acceptance: tuple[Line, ...] = Items
    requirements: tuple[RequirementId, ...] = Field(min_length=1, max_length=24)
    dependencies: tuple[Key, ...] = Field(default=(), max_length=24)


class Roadmap(Strict):
    items: tuple[Item, ...] = Field(min_length=1, max_length=96)

    @model_validator(mode="after")
    def dag(self):
        nodes = {i.key: i.dependencies for i in self.items}
        if len(nodes) != len(self.items):
            raise ValueError("duplicate item")
        if not any(i.kind == "milestone" for i in self.items):
            raise ValueError("missing milestone")
        for item in self.items:
            if (set(item.dependencies) - nodes.keys() or len(set(item.dependencies)) != len(item.dependencies)
                    or len(set(item.requirements)) != len(item.requirements)):
                raise ValueError("invalid dependency")
        TopologicalSorter(nodes).prepare()
        return self

    def fingerprints(self, requirements):
        return graph_fingerprints(self.items, lambda item: [
            item.model_dump(), {r: requirements.get(r) for r in item.requirements}])


class Revision(Strict):
    upsert: tuple[Item, ...] = Field(min_length=1, max_length=96)


class Trace(Strict):
    item: Key
    plan_version: Label
    task: Key


def affected_tasks(tasks, direct):
    affected = set(direct)
    graph = {task["key"]: task.get("dependencies", []) for task in tasks}
    for key in TopologicalSorter(graph).static_order():
        if affected.intersection(graph[key]):
            affected.add(key)
    return sorted(affected)
