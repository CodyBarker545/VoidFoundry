"""Select affected work from measured paths and the approved dependency graph."""
from collections.abc import Mapping
from dataclasses import dataclass
from graphlib import TopologicalSorter
from typing import Literal, overload

from .plans import digest


@dataclass(frozen=True)
class AffectedTask:
    key: str
    reason: Literal["failed", "path_overlap", "dependent"]
    because: list[str]


@dataclass(frozen=True)
class ReexecutionPreview:
    run_id: str
    plan_version: int
    base_revision: str
    selection_hash: str
    tasks: list[AffectedTask]
    retained: list[str]


class ReexecutionError(ValueError):
    def __init__(self, code: str, detail: str, problems: list[str] | None = None):
        super().__init__(detail)
        self.code = code
        self.detail = detail
        self.problems = problems


@overload
def affected(order: tuple[str, ...], dependencies: Mapping[str, tuple[str, ...]],
             paths: Mapping[str, set[str]], failed: set[str], *,
             explain: Literal[False] = False) -> list[str]: ...


@overload
def affected(order: tuple[str, ...], dependencies: Mapping[str, tuple[str, ...]],
             paths: Mapping[str, set[str]], failed: set[str], *,
             explain: Literal[True]) -> list[AffectedTask]: ...


def affected(order: tuple[str, ...], dependencies: Mapping[str, tuple[str, ...]],
             paths: Mapping[str, set[str]], failed: set[str], *,
             explain: bool = False) -> list[str] | list[AffectedTask]:
    seeds = [key for key in dependencies if key in failed]
    selected = {key: AffectedTask(key, "failed", []) for key in failed}
    for key in TopologicalSorter(dependencies).static_order():
        if key in failed:
            continue
        parents = [dep for dep in dependencies[key] if dep in selected]
        if parents:
            selected[key] = AffectedTask(key, "dependent", parents)
            continue
        task_paths = paths.get(key, set())
        overlaps = [seed for seed in seeds if task_paths & paths.get(seed, set())]
        if overlaps:
            selected[key] = AffectedTask(key, "path_overlap", overlaps)
    if explain:
        return [selected[key] for key in order if key in selected]
    return [key for key in order if key in selected]


def selection_hash(source_run_id: str, plan_version: int, base_revision: str,
                   tasks: list[str], contract_hashes: dict[str, str]) -> str:
    return digest(dict(source_run_id=source_run_id, plan_version=plan_version,
                       base_revision=base_revision, tasks=tasks, contract_hashes=contract_hashes))
