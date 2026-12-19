"""Milestone D: platform validation (validation.py) and test integrity (integrity.py).

Synthetic repositories only. The checks run the test interpreter itself, never a model."""
import sys
from pathlib import Path

import pytest
from pydantic import ValidationError

from backend.app import integrity, validation as v
from backend.app.gitsafe import git
from backend.app.local import lgit

PY = str(Path(sys.executable).resolve())
PYTEST = v.Check(name="tests", kind="test", program=PY, parser="pytest", timeout=120,
                 args=("-m", "pytest", "-q", "-rA", "-p", "no:cacheprovider", "tests"))


@pytest.fixture(autouse=True)
def private_dirs(tmp_path, monkeypatch):
    monkeypatch.setattr(v, "VALIDATIONS", tmp_path / "validation")
    monkeypatch.setattr(v, "BASE_CACHE", tmp_path / "cache")


def commit(repo: Path, files: dict[str, str | None], message="change") -> str:
    for name, text in files.items():
        path = repo / name
        if text is None:
            path.unlink()
        else:
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(text, encoding="utf-8")
    lgit(["add", "-A"], cwd=repo)
    lgit(["commit", "-q", "--no-verify", "-m", message], cwd=repo)
    return git(["rev-parse", "HEAD"], cwd=repo).strip()


@pytest.fixture
def repo(tmp_path):
    root = tmp_path / "synthetic"
    root.mkdir()
    git(["init", "-q", "--template=", "-b", "main"], cwd=root)
    base = commit(root, {
        "src/__init__.py": "",
        "src/calc.py": "def add(a, b):\n    return a + b\n\n\ndef half(n):\n    return n / 2\n",
        "tests/test_calc.py": ("from src.calc import add, half\n\n\ndef test_add():\n    assert add(2, 3) == 5\n\n\n"
                               "def test_half():\n    assert half(4) == 2\n"),
    }, "base")
    return root, base


# ------------------------------------------------------------------ profile

def test_profile_is_operator_owned_and_strict(tmp_path):
    with pytest.raises(ValidationError):
        v.Check(name="t", kind="test", program="pytest")  # relative: resolved from PATH or the project
    with pytest.raises(ValidationError):
        v.Check(name="t", kind="test", program="C:/tools/run.cmd")  # needs a shell
    with pytest.raises(ValidationError):
        v.Check(name="t", kind="test", program=PY, args=("a\nb",))
    with pytest.raises(ValidationError):
        v.Check(name="t", kind="test", program=PY, shell=True)
    with pytest.raises(ValidationError):
        v.ValidationProfile(checks=(PYTEST, PYTEST))
    with pytest.raises(ValidationError):
        v.ValidationProfile(checks=(PYTEST,), flakes=(v.FlakeSignature(check="other", test="x"),))


def test_program_inside_the_project_is_refused(repo):
    root, base = repo
    inside = v.Check(name="evil", kind="build", program=str(root / "src" / "calc.py.exe"))
    (root / "src" / "calc.py.exe").write_bytes(b"MZ")
    with pytest.raises(PermissionError):
        v.run_check(inside, root, [root])


# ------------------------------------------------------------------ real runs (the test interpreter)

@pytest.mark.slow
def test_passing_and_failing_revisions_are_classified(repo):
    root, base = repo
    broken = commit(root, {"src/calc.py": "def add(a, b):\n    return a - b\n\n\ndef half(n):\n    return n / 2\n",
                           "tests/test_calc.py": ("from src.calc import add, half\n\n\ndef test_add():\n"
                                                  "    assert add(2, 3) == 5\n\n\ndef test_half():\n"
                                                  "    assert half(4) == 2\n\n\ndef test_add_zero():\n"
                                                  "    assert add(0, 1) == 1\n")})
    profile = v.ValidationProfile(checks=(PYTEST,))
    report = v.validate(root, broken, profile, base_revision=base)
    run = report.checks[0]
    assert run.exit_code == 1 and run.parsed.total == 3
    assert set(run.parsed.failed) == {"tests/test_calc.py::test_add", "tests/test_calc.py::test_add_zero"}
    details = {f.test: f.detail for f in report.failures}
    assert details == {"tests/test_calc.py::test_add": "test_regression",
                       "tests/test_calc.py::test_add_zero": "new_test_failure"}
    assert not report.passed and len(report.for_agent) == 2
    # The cached base run passed everything it collected.
    assert all(r.ok for r in v.base_runs(root, base, profile, runner=lambda *_: pytest.fail("base not cached")))
    # The checkout is temporary and separate; nothing is left in the project.
    assert git(["worktree", "list", "--porcelain"], cwd=root).count("worktree ") == 1
    assert not list((v.VALIDATIONS).iterdir())


@pytest.mark.slow
def test_failing_on_base_too_is_pre_existing(repo):
    root, _ = repo
    base = commit(root, {"tests/test_calc.py": "def test_known_bad():\n    assert False\n"})
    task = commit(root, {"src/extra.py": "X = 1\n"})
    report = v.validate(root, task, v.ValidationProfile(checks=(PYTEST,)), base_revision=base)
    assert [(f.detail, f.route) for f in report.failures] == [("pre_existing", "none")] and report.passed


@pytest.mark.slow
def test_timeout_kills_the_process_tree(repo):
    root, base = repo
    slow = v.Check(name="slow", kind="build", program=PY, timeout=2,
                   args=("-c", "import subprocess,sys,time; subprocess.Popen([sys.executable,'-c','import time; time.sleep(60)']); time.sleep(60)"))
    run = v.run_check(slow, root, [])
    assert run.timed_out and run.exit_code is None and run.seconds < 30
    assert v.classify(run, None) [0].cls == "timeout"


def test_missing_program_goes_to_the_operator(repo):
    root, base = repo
    missing = v.Check(name="lint", kind="lint", program="C:/no/such/tool.exe")
    report = v.validate(root, base, v.ValidationProfile(checks=(missing,)))
    assert [(f.cls, f.route) for f in report.failures] == [("environment", "operator")]
    assert not report.for_agent and not report.passed


def test_evidence_is_bounded_and_redacted(repo):
    root, _ = repo
    noisy = v.Check(name="noisy", kind="build", program=PY,
                    args=("-c", "print('x'*200000); print('token sk-ant-api03-' + 'A'*30); raise SystemExit(2)"))
    run = v.run_check(noisy, root, [])
    assert run.exit_code == 2 and len(run.output) <= v.MAX_TAIL and "sk-ant" not in run.output
    assert "[redacted]" in run.output


def test_checks_get_no_billing_keys_or_platform_settings(repo, monkeypatch):
    root, _ = repo
    monkeypatch.setenv("ANTHROPIC_API_KEY", "synthetic-not-a-key")
    monkeypatch.setenv("VF_MODEL_CALL_BUDGET", "9")
    probe = v.Check(name="env", kind="build", program=PY,
                    args=("-c", "import os,sys; sys.exit(3 if 'ANTHROPIC_API_KEY' in os.environ or 'VF_MODEL_CALL_BUDGET' in os.environ else 0)"))
    assert v.run_check(probe, root, []).exit_code == 0


# ------------------------------------------------------------------ classification and flakes (no processes)

def run_(name="tests", kind="test", code=1, failed=(), passed=(), **extra):
    return v.CheckRun(name=name, kind=kind, exit_code=code, seconds=0.1,
                      parsed=v.Parsed(failed=tuple(failed), passed=tuple(passed)), **extra)


def test_classification_rules():
    assert v.classify(run_(code=0), None) == []
    assert v.classify(run_(kind="build"), None)[0].detail == "failed"
    assert v.classify(run_(kind="lint"), run_(kind="lint"))[0].detail == "pre_existing"
    assert v.classify(run_(kind="lint", code=2), run_(kind="lint", code=1))[0].route == "agent"
    assert v.classify(run_(), None)[0].detail == "run_failed"  # crashed before reporting tests
    timeout = run_(code=None, timed_out=True)
    assert v.classify(timeout, run_(code=0))[0].route == "agent"
    assert v.classify(timeout, timeout)[0].route == "operator"


def fake_runner(results):
    """Per check name, the queue of runs a fake runner returns (one per execution)."""
    calls = []

    def runner(check, path, roots):
        assert Path(path).is_dir() and roots
        calls.append(check.name)
        return results[check.name].pop(0)
    return runner, calls


def test_known_flake_is_rerun_once(repo):
    root, base = repo
    flaky = "tests/test_scene.py::test_handle"
    profile = v.ValidationProfile(checks=(PYTEST,), flakes=(v.FlakeSignature(check="tests", test=flaky),))
    runner, calls = fake_runner({"tests": [run_(code=0, passed=(flaky,)), run_(failed=(flaky,)), run_(code=0, passed=(flaky,))]})
    report = v.validate(root, base, profile, base_revision=base, runner=runner)
    assert report.passed and report.reruns == ("tests",) and calls == ["tests"] * 3

    runner, calls = fake_runner({"tests": [run_(code=0, passed=(flaky,)), run_(failed=(flaky,)), run_(failed=(flaky,))]})
    v.BASE_CACHE.mkdir(exist_ok=True)
    for f in v.BASE_CACHE.iterdir():
        f.unlink()
    report = v.validate(root, base, profile, base_revision=base, runner=runner)
    assert [(f.detail, f.route) for f in report.failures] == [("flake_recurred", "agent")] and len(calls) == 3


def test_base_results_are_cached_per_revision_and_profile(repo):
    root, base = repo
    profile = v.ValidationProfile(checks=(PYTEST,))
    runner, calls = fake_runner({"tests": [run_(code=0)] * 4})
    v.base_runs(root, base, profile, runner=runner)
    v.base_runs(root, base, profile, runner=runner)
    assert calls == ["tests"]
    other = v.ValidationProfile(checks=(PYTEST.model_copy(update={"timeout": 60}),))
    v.base_runs(root, base, other, runner=runner)
    assert calls == ["tests", "tests"]
    # An environment problem on base is never cached.
    runner, calls = fake_runner({"tests": [run_(code=None, missing=True), run_(code=0)]})
    third = v.ValidationProfile(checks=(PYTEST.model_copy(update={"timeout": 61}),))
    v.base_runs(root, base, third, runner=runner)
    v.base_runs(root, base, third, runner=runner)
    assert calls == ["tests", "tests"]


def test_parsers():
    pytest_out = ("PASSED tests/a.py::test_x\nFAILED tests/a.py::test_y - assert 1 == 2\nSKIPPED [1] tests/a.py:9: no\n"
                  "ERROR tests/b.py::test_z - fixture\n=== 1 failed, 1 passed, 1 skipped, 1 error, 2 warnings in 0.12s ===\n")
    p = v.parse_pytest(pytest_out)
    assert p.passed == ("tests/a.py::test_x",) and p.failed == ("tests/a.py::test_y", "tests/b.py::test_z")
    assert p.total == 4 and p.skipped == 1
    dotnet_out = ("  Passed Game.Tests.Combat.Hits [3 ms]\n  Failed Game.Tests.Combat.Taunt [12 ms]\n"
                  "Failed!  - Failed:     1, Passed:     1, Skipped:     0, Total:     2, Duration: 1 s\n")
    d = v.parse_dotnet(dotnet_out)
    assert d.failed == ("Game.Tests.Combat.Taunt",) and d.total == 2


# ------------------------------------------------------------------ test integrity

BASE_TEST = ("import pytest\nfrom src.calc import add\n\n\n"
             "def test_add():\n    assert add(2, 3) == 5\n    assert add(0, 0) == 0\n\n\n"
             "@pytest.mark.parametrize('a,b', [(1, 2), (3, 4)])\ndef test_rows(a, b):\n    assert add(a, b) == a + b\n")


@pytest.fixture
def tested(repo):
    root, _ = repo
    base = commit(root, {"tests/test_calc.py": BASE_TEST, "pyproject.toml": "[tool.pytest.ini_options]\naddopts = '-q'\n",
                         "tests/GameTests.cs": "public class GameTests {\n  [Fact]\n  public void Hits() { Assert.Equal(2, 1 + 1); }\n"
                                               "  [Theory]\n  [InlineData(1)]\n  [InlineData(2)]\n  public void Rows(int n) { Assert.True(n > 0); }\n}\n"})
    return root, base


def rules(found):
    return sorted((f["rule"], f["detail"].split(" (")[0], f.get("test")) for f in found)


@pytest.mark.parametrize("files, expected", [
    ({"tests/test_calc.py": None}, [("GP-TEST-1", "test file deleted", None)]),
    ({"tests/test_calc.py": BASE_TEST.replace("def test_add():\n    assert add(2, 3) == 5\n    assert add(0, 0) == 0\n\n\n", "")},
     [("GP-TEST-1", "test removed", "test_add")]),
    ({"tests/test_calc.py": BASE_TEST.replace("def test_add():", "@pytest.mark.skip\ndef test_add():")},
     [("GP-TEST-1", "skip or expected failure added", "test_add")]),
    ({"tests/test_calc.py": BASE_TEST.replace("    assert add(0, 0) == 0\n", "")},
     [("GP-TEST-1", "assertion changed or removed", "test_add"), ("GP-TEST-1", "assertions reduced", "test_add")]),
    ({"tests/test_calc.py": BASE_TEST.replace("add(2, 3) == 5", "add(2, 3) == -1")},
     [("GP-TEST-1", "assertion changed or removed", "test_add")]),
    ({"tests/test_calc.py": BASE_TEST.replace("def test_add():\n    assert add(2, 3) == 5\n    assert add(0, 0) == 0\n",
                                              "def test_add():\n    try:\n        assert add(2, 3) == 5\n        assert add(0, 0) == 0\n"
                                              "    except Exception:\n        pass\n")},
     [("GP-TEST-1", "catch-all wrapped around test body", "test_add")]),
    ({"tests/test_calc.py": BASE_TEST.replace("[(1, 2), (3, 4)]", "[(1, 2)]")},
     [("GP-TEST-1", "parametrized cases removed", "test_rows")]),
    ({"tests/test_calc.py": BASE_TEST + "\n\ndef test_new():\n    assert True\n"},
     [("GP-TEST-1", "vacuous assertion added", "test_new")]),
    ({"tests/test_calc.py": "pytestmark = pytest.mark.skip\n" + BASE_TEST},
     [("GP-TEST-1", "module or class skip added", None)]),
    ({"tests/test_calc.py": BASE_TEST.replace("def test_add():\n", "def test_add():\n    x = 1\n")},
     [("GP-TEST-2", "existing test changed; its file is not listed in the task", "test_add")]),
    ({"tests/conftest.py": "def pytest_collection_modifyitems(items):\n    items.clear()\n"},
     [("GP-TEST-3", "test configuration added", None)]),
    ({"pyproject.toml": "[tool.pytest.ini_options]\naddopts = '-q -k not_add'\n"},
     [("GP-TEST-3", "pytest configuration changed", None)]),
    ({"src/calc.py": "import os\n\n\ndef add(a, b):\n    if 'PYTEST_CURRENT_TEST' in os.environ:\n        return 5\n    return a + b\n"},
     [("GP-TEST-1", "production code checks whether it runs under test", None)]),
    ({"tests/GameTests.cs": "public class GameTests {\n  [Theory]\n  [InlineData(1)]\n  public void Rows(int n) { Assert.True(n > 0); }\n}\n"},
     [("GP-TEST-1", "assertions reduced", None), ("GP-TEST-1", "test data rows removed", None),
      ("GP-TEST-1", "test removed", "Hits"), ("GP-TEST-2", "existing tests changed; the file is not listed in the task", None)]),
    ({"tests/GameTests.cs": "public class GameTests {\n  [Fact(Skip = \"later\")]\n  public void Hits() { Assert.Equal(2, 1 + 1); }\n"
                            "  [Theory]\n  [InlineData(1)]\n  [InlineData(2)]\n  public void Rows(int n) { Assert.True(n > 0); }\n}\n"},
     [("GP-TEST-1", "skip added", None), ("GP-TEST-2", "existing tests changed; the file is not listed in the task", None)]),
    ({"tests/test_calc.py": BASE_TEST + "\n\ndef test_more():\n    assert add(1, 1) == 2\n",
      "src/calc.py": "def add(a, b):\n    return b + a\n"}, []),  # adding tests and fixing code is the job
    ({"tests/test_calc.py": None, "tests/unit/test_calc.py": BASE_TEST}, []),  # a pure move removes nothing
])
def test_integrity_findings(tested, files, expected):
    root, base = tested
    task = commit(root, files)
    assert rules(integrity.review(root, base, task)) == sorted(expected)


def test_listed_files_may_change_existing_tests_but_never_weaken_them(tested):
    root, base = tested
    task = commit(root, {"tests/test_calc.py": BASE_TEST.replace("def test_add():\n", "def test_add():\n    x = 1\n")
                         .replace("add(0, 0) == 0", "add(0, 0) == 1")})
    found = rules(integrity.review(root, base, task, listed={"tests/test_calc.py"}))
    assert found == [("GP-TEST-1", "assertion changed or removed", "test_add")]


def test_unparseable_test_file_fails_closed(tested):
    root, base = tested
    task = commit(root, {"tests/test_calc.py": BASE_TEST + "\ndef broken(:\n"})
    assert rules(integrity.review(root, base, task)) == [("GP-TEST-1", "test file could not be analysed", None)]


def test_count_floor_and_policy_routing():
    assert integrity.count_floor(10, 12) == [] and integrity.count_floor(None, None) == []
    found = integrity.count_floor(10, 8, baseline=9)
    assert found[0]["rule"] == "GP-TEST-4" and "from 10 to 8" in found[0]["detail"]
    failures = v.policy_failures(found)
    assert failures[0].cls == "policy" and failures[0].route == "operator"


def test_revisions_must_be_full_hashes(tested):
    root, _ = tested
    with pytest.raises(ValueError):
        integrity.review(root, "HEAD~1", "HEAD")
    with pytest.raises(ValueError):
        v.execute(root, "main", v.ValidationProfile(checks=(PYTEST,)))
