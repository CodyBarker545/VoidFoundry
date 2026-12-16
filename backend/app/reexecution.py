"""Select affected work from measured paths and the approved dependency graph."""
from collections.abc import Mapping
from graphlib import TopologicalSorter


class ReexecutionError(ValueError):
    def __init__(self, code: str, detail: str, problems: list[str] | None = None):
        super().__init__(detail)
        self.code = code
        self.detail = detail
        self.problems = problems


def affected(order: tuple[str, ...], dependencies: Mapping[str, tuple[str, ...]],
             paths: Mapping[str, set[str]], failed: set[str]) -> list[str]:
    failed_paths = set().union(*(paths.get(key, set()) for key in failed))
    selected = set(failed)
    for key in TopologicalSorter(dependencies).static_order():
        if paths.get(key, set()) & failed_paths or selected.intersection(dependencies[key]):
            selected.add(key)
    return [key for key in order if key in selected]
