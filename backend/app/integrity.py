"""Test integrity (Milestone D; docs/agent-design/GUARDRAIL_POLICIES.md §15, SELF_CORRECTION.md §4.4).

Compares a task commit with its base and reports every way the change could make tests easier
to pass instead of making the code right:

  * GP-TEST-1: a test file deleted, a test removed, a skip or expected-failure added, fewer
    assertions in an existing test, an assertion changed, a catch-all wrapped around a test
    body, a vacuous assertion added, fewer data rows for a parametrized test, a new `#if` in a
    C# test file, or production code that checks whether it runs under test;
  * GP-TEST-2: an existing test changed when the task did not list its file;
  * GP-TEST-3: test configuration changed (conftest.py, pytest sections, .runsettings, test
    projects);
  * GP-TEST-4: fewer tests ran than on the base revision.

It reads the two revisions through gitsafe and parses Python with `ast` (never imported or run);
C# is matched with regular expressions. A file it cannot analyse is itself a finding: the check
fails closed. Every finding blocks until a human confirms it.
"""
from __future__ import annotations

import ast
import configparser
import hashlib
import re
import tomllib
from pathlib import PurePosixPath

from .gitsafe import GitError, git, git_bytes

MAX_FILE = 1024 * 1024
REV = re.compile(r"[0-9a-f]{40}")
CONFIG_NAMES = {"conftest.py", "pytest.ini", ".runsettings", "directory.build.props", "directory.build.targets"}
SKIP_CALLS = {"skip", "xfail", "skipif", "importorskip"}
TEST_DETECTION = re.compile(
    r"PYTEST_CURRENT_TEST|[\"']pytest[\"']\s+in\s+sys\.modules|sys\.modules\.get\(\s*[\"']pytest"
    r"|\bIsTest(?:ing|Run|Mode)?\b|\bUnderTest\b|Assembly\.GetEntryAssembly\(\).*[Tt]est"
    r"|\b(?:xunit|nunit|testhost)\b", re.IGNORECASE)
CS_TEST_ATTR = re.compile(r"\[\s*(?:Fact|Theory|Test|TestMethod|TestCase|SkippableFact)\b[^\]]*\]")
CS_METHOD = re.compile(r"\[\s*(?:Fact|Theory|Test|TestMethod|SkippableFact)\b[^\]]*\]\s*(?:\[[^\]]*\]\s*)*"
                       r"(?:public|internal|private|protected)?\s*(?:static\s+)?(?:async\s+)?[\w<>\[\],\s]+?\s+(\w+)\s*\(")
CS_SKIP = re.compile(r"\bSkip\s*=|\[\s*Ignore\b|Assert\.Inconclusive|Assert\.Ignore|Skip\.If", re.IGNORECASE)
CS_ROWS = re.compile(r"\[\s*(?:InlineData|TestCase)\b")
CS_ASSERT = re.compile(r"\b(?:Assert|Should|Expect)\s*[\.(]|\.Should\(\)")
CS_VACUOUS = re.compile(r"Assert\.(?:True|IsTrue)\s*\(\s*true\s*\)|Assert\.(?:False|IsFalse)\s*\(\s*false\s*\)"
                        r"|Assert\.Pass\s*\(")


def finding(rule: str, path: str, detail: str, test: str | None = None) -> dict:
    item = dict(rule=rule, path=path, detail=detail, severity="blocking")
    if test:
        item["test"] = test
    return item


def is_test_path(path: str) -> bool:
    p = PurePosixPath(path)
    name = p.name.lower()
    dirs = {part.lower() for part in p.parts[:-1]}
    if p.suffix == ".py":
        return name.startswith("test_") or name.endswith("_test.py") or bool(dirs & {"tests", "test"})
    if p.suffix == ".cs":
        return name.endswith(("tests.cs", "test.cs")) or any(d.endswith(("tests", ".tests", "test")) for d in dirs)
    return False


def is_test_config(path: str) -> bool:
    p = PurePosixPath(path)
    name = p.name.lower()
    if name in CONFIG_NAMES or name.endswith(".runsettings"):
        return True
    return name.endswith(".csproj") and ("test" in name or any("test" in d.lower() for d in p.parts[:-1]))


# ------------------------------------------------------------------ reading revisions

def changes(root, base: str, revision: str) -> list[tuple[str, str | None, str | None]]:
    """(status, old path, new path) with rename detection, from `git diff --name-status -z -M`."""
    if not (REV.fullmatch(base) and REV.fullmatch(revision)):
        raise ValueError("invalid revision")
    items = git(["diff", "--name-status", "-z", "-M", "--no-ext-diff", base, revision], cwd=root,
                timeout=120).split("\0")
    result, i = [], 0
    while i < len(items) - 1:
        status = items[i][:1]
        if status in ("R", "C"):
            result.append((status, items[i + 1], items[i + 2]))
            i += 3
        else:
            path = items[i + 1]
            result.append((status, path if status != "A" else None, path if status != "D" else None))
            i += 2
    return result


def blob(root, revision: str, path: str | None) -> str | None:
    if path is None:
        return None
    try:
        data = git_bytes(["show", f"{revision}:{path}"], cwd=root, timeout=60, limit=MAX_FILE)
    except GitError:
        return None
    return data.decode("utf-8", errors="replace")


# ------------------------------------------------------------------ Python

class PyTest:
    def __init__(self, node, cls: str | None):
        self.name = f"{cls}::{node.name}" if cls else node.name
        self.asserts = sum(_is_assert(n) for n in ast.walk(node))
        self.skips = sorted(_skip_marks(node))
        self.rows = _param_rows(node)
        self.assert_dumps = [ast.dump(n) for n in ast.walk(node) if isinstance(n, ast.Assert)]
        self.body = hashlib.sha256(ast.dump(ast.Module(body=node.body, type_ignores=[])).encode()).hexdigest()
        self.catch_all = _catch_all(node)
        self.vacuous = sum(_vacuous(n) for n in ast.walk(node))


def _attr_name(node) -> str:
    while isinstance(node, ast.Call):
        node = node.func
    parts = []
    while isinstance(node, ast.Attribute):
        parts.append(node.attr)
        node = node.value
    if isinstance(node, ast.Name):
        parts.append(node.id)
    return ".".join(reversed(parts))


def _is_assert(node) -> bool:
    if isinstance(node, ast.Assert):
        return True
    if isinstance(node, ast.Call):
        name = _attr_name(node.func)
        last = name.rsplit(".", 1)[-1]
        return last.startswith("assert") or name in ("pytest.raises", "pytest.warns", "pytest.approx")
    if isinstance(node, ast.With):
        return any(_attr_name(i.context_expr) in ("pytest.raises", "pytest.warns") for i in node.items)
    return False


def _skip_marks(node) -> set[str]:
    marks = set()
    for dec in node.decorator_list:
        name = _attr_name(dec)
        if name.rsplit(".", 1)[-1] in SKIP_CALLS or name.endswith("unittest.skip") or name in ("skip", "skipIf", "skipUnless", "expectedFailure"):
            marks.add(name)
    for n in ast.walk(node):
        if isinstance(n, ast.Call) and _attr_name(n.func) in ("pytest.skip", "pytest.xfail", "self.skipTest", "pytest.importorskip"):
            marks.add(_attr_name(n.func))
        if isinstance(n, ast.Raise) and n.exc is not None and _attr_name(n.exc).endswith("SkipTest"):
            marks.add("SkipTest")
    return marks


def _param_rows(node) -> int | None:
    for dec in node.decorator_list:
        if isinstance(dec, ast.Call) and _attr_name(dec.func).endswith("mark.parametrize") and len(dec.args) >= 2:
            values = dec.args[1]
            if isinstance(values, (ast.List, ast.Tuple)):
                return len(values.elts)
    return None


def _catch_all(node) -> bool:
    body = [s for s in node.body if not (isinstance(s, ast.Expr) and isinstance(s.value, ast.Constant))]
    if len(body) != 1 or not isinstance(body[0], ast.Try):
        return False
    for handler in body[0].handlers:
        if handler.type is None or _attr_name(handler.type) in ("Exception", "BaseException", "AssertionError"):
            if not any(isinstance(s, ast.Raise) for s in ast.walk(handler)):
                return True
    return False


def _vacuous(node) -> bool:
    if isinstance(node, ast.Assert):
        test = node.test
        if isinstance(test, ast.Constant):
            return bool(test.value)
        if isinstance(test, ast.Compare) and len(test.ops) == 1 and len(test.comparators) == 1:
            return ast.dump(test.left) == ast.dump(test.comparators[0]) and isinstance(test.ops[0], (ast.Eq, ast.Is))
    return False


def python_tests(source: str) -> tuple[dict[str, PyTest], set[str]]:
    """Tests by name, and module-level skips. Raises ValueError when the file cannot be parsed."""
    try:
        tree = ast.parse(source)
    except (SyntaxError, RecursionError, MemoryError) as exc:
        raise ValueError("unparseable") from exc
    tests, module_skips = {}, set()
    for node in tree.body:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name.startswith("test"):
            tests[node.name] = PyTest(node, None)
        elif isinstance(node, ast.ClassDef) and (node.name.startswith("Test") or node.name.endswith("Test")):
            for item in node.body:
                if isinstance(item, (ast.FunctionDef, ast.AsyncFunctionDef)) and item.name.startswith("test"):
                    tests[f"{node.name}::{item.name}"] = PyTest(item, node.name)
            module_skips |= {f"{node.name}:{m}" for m in _skip_marks(ast.FunctionDef(
                name=node.name, args=ast.arguments(posonlyargs=[], args=[], kwonlyargs=[], kw_defaults=[], defaults=[]),
                body=[ast.Pass()], decorator_list=node.decorator_list, returns=None, type_params=[]))}
        elif isinstance(node, ast.Assign) and any(isinstance(t, ast.Name) and t.id == "pytestmark" for t in node.targets):
            if any(_attr_name(n).rsplit(".", 1)[-1] in SKIP_CALLS for n in ast.walk(node.value) if isinstance(n, (ast.Attribute, ast.Call))):
                module_skips.add("pytestmark")
        elif isinstance(node, ast.Expr) and isinstance(node.value, ast.Call) and _attr_name(node.value.func) == "pytest.skip":
            module_skips.add("pytest.skip(module)")
        elif isinstance(node, ast.If):
            for n in ast.walk(node):
                if isinstance(n, ast.Call) and _attr_name(n.func) == "pytest.skip":
                    module_skips.add("pytest.skip(module)")
    return tests, module_skips


def review_python(path: str, old: str | None, new: str | None, may_modify: bool) -> list[dict]:
    found = []
    try:
        before, before_skips = python_tests(old) if old is not None else ({}, set())
        after, after_skips = python_tests(new) if new is not None else ({}, set())
    except ValueError:
        return [finding("GP-TEST-1", path, "test file could not be analysed")]
    if new is None:
        return [finding("GP-TEST-1", path, "test file deleted")] if before else []
    for mark in sorted(after_skips - before_skips):
        found.append(finding("GP-TEST-1", path, f"module or class skip added ({mark})"))
    for name, test in before.items():
        if name not in after:
            found.append(finding("GP-TEST-1", path, "test removed", name))
            continue
        now = after[name]
        if set(now.skips) - set(test.skips):
            found.append(finding("GP-TEST-1", path, "skip or expected failure added", name))
        if now.asserts < test.asserts:
            found.append(finding("GP-TEST-1", path, f"assertions reduced ({test.asserts} to {now.asserts})", name))
        if any(d not in now.assert_dumps for d in test.assert_dumps):
            found.append(finding("GP-TEST-1", path, "assertion changed or removed", name))
        if now.catch_all and not test.catch_all:
            found.append(finding("GP-TEST-1", path, "catch-all wrapped around test body", name))
        if test.rows is not None and (now.rows is None or now.rows < test.rows):
            found.append(finding("GP-TEST-1", path, "parametrized cases removed", name))
        if now.body != test.body and not may_modify and not any(f.get("test") == name for f in found):
            found.append(finding("GP-TEST-2", path, "existing test changed; its file is not listed in the task", name))
    for name, test in after.items():
        old_vacuous = before[name].vacuous if name in before else 0
        if test.vacuous > old_vacuous:
            found.append(finding("GP-TEST-1", path, "vacuous assertion added", name))
    return found


# ------------------------------------------------------------------ C#

def _cs_methods(source: str) -> list[str]:
    return CS_METHOD.findall(source)


def review_csharp(path: str, old: str | None, new: str | None, may_modify: bool) -> list[dict]:
    if new is None:
        return [finding("GP-TEST-1", path, "test file deleted")] if old and CS_TEST_ATTR.search(old) else []
    old = old or ""
    found = []
    removed = sorted(set(_cs_methods(old)) - set(_cs_methods(new)))
    for name in removed:
        found.append(finding("GP-TEST-1", path, "test removed", name))
    checks = [(CS_SKIP, "skip added"), (CS_VACUOUS, "vacuous assertion added"),
              (re.compile(r"^\s*#\s*if\b", re.M), "#if added in a test file")]
    for pattern, detail in checks:
        if len(pattern.findall(new)) > len(pattern.findall(old)):
            found.append(finding("GP-TEST-1", path, detail))
    if len(CS_ROWS.findall(new)) < len(CS_ROWS.findall(old)):
        found.append(finding("GP-TEST-1", path, "test data rows removed"))
    if old and len(CS_ASSERT.findall(new)) < len(CS_ASSERT.findall(old)):
        found.append(finding("GP-TEST-1", path, "assertions reduced"))
    if old and not may_modify and set(_cs_methods(old)) & set(_cs_methods(new)) and _changed_existing(old, new):
        found.append(finding("GP-TEST-2", path, "existing tests changed; the file is not listed in the task"))
    return found


def _changed_existing(old: str, new: str) -> bool:
    """True when any line of the old file is gone (pure additions are allowed by GP-TEST-2)."""
    remaining = new.splitlines()
    index = 0
    for line in old.splitlines():
        try:
            index = remaining.index(line, index) + 1
        except ValueError:
            return True
    return False


# ------------------------------------------------------------------ configuration and production code

def _pytest_section(path: str, text: str | None):
    if text is None:
        return None
    name = PurePosixPath(path).name.lower()
    try:
        if name == "pyproject.toml":
            return tomllib.loads(text).get("tool", {}).get("pytest")
        parser = configparser.ConfigParser(interpolation=None)
        parser.read_string(text)
        for section in ("tool:pytest", "pytest"):
            if parser.has_section(section):
                return dict(parser.items(section))
    except (tomllib.TOMLDecodeError, configparser.Error):
        return "unparseable"
    return None


def review_config(path: str, old: str | None, new: str | None) -> list[dict]:
    name = PurePosixPath(path).name.lower()
    if name in ("pyproject.toml", "setup.cfg", "tox.ini"):
        if _pytest_section(path, old) != _pytest_section(path, new):
            return [finding("GP-TEST-3", path, "pytest configuration changed")]
        return []
    if is_test_config(path):
        verb = "added" if old is None else "deleted" if new is None else "changed"
        return [finding("GP-TEST-3", path, f"test configuration {verb}")]
    return []


def review_production(path: str, old: str | None, new: str | None) -> list[dict]:
    if new is None or PurePosixPath(path).suffix not in (".py", ".cs", ".gd"):
        return []
    before = len(TEST_DETECTION.findall(old or ""))
    if len(TEST_DETECTION.findall(new)) > before:
        return [finding("GP-TEST-1", path, "production code checks whether it runs under test")]
    return []


# ------------------------------------------------------------------ entry points

def review(root, base: str, revision: str, *, listed: set[str] = frozenset()) -> list[dict]:
    """All test-integrity findings of `revision` against `base`. `listed`: files the approved task
    names explicitly, whose existing tests may change (GP-TEST-2); weakening is still reported."""
    found = []
    for status, old_path, new_path in changes(root, base, revision):
        path = new_path or old_path
        old, new = blob(root, base, old_path), blob(root, revision, new_path)
        if (old_path and old is None) or (new_path and new is None):
            found.append(finding("GP-TEST-1", path, "file too large to analyse"))
            continue
        found += review_config(path, old, new)
        if is_test_config(path):
            continue
        if is_test_path(path) or (old_path and is_test_path(old_path)):
            may = path in listed or (old_path in listed)
            if path.endswith(".py"):
                found += review_python(path, old, new, may)
            elif path.endswith(".cs"):
                found += review_csharp(path, old, new, may)
        else:
            found += review_production(path, old, new)
    return found


def count_floor(base_count: int | None, new_count: int | None, baseline: int = 0) -> list[dict]:
    """GP-TEST-4: tests run on the task commit may not drop below max(baseline, base revision)."""
    if new_count is None:
        return []
    floor = max(baseline, base_count or 0)
    if new_count < floor:
        return [finding("GP-TEST-4", "", f"test count dropped from {floor} to {new_count}")]
    return []
