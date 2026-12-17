"""Repository-state checks ignore line-ending-only differences (synthetic repos in tmp_path only)."""
import os
import time

import pytest

from backend.app import local as lm
from backend.app import readiness
from backend.app.gitsafe import git

IDENT = ["-c", "user.name=t", "-c", "user.email=t@example.test"]


def sh(root, *args):
    return git([*IDENT, *args], cwd=root)


@pytest.fixture
def repo(tmp_path):
    root = tmp_path / "repo"
    root.mkdir()
    sh(root, "init", "-q")
    (root / "src").mkdir()
    (root / "src/calc.py").write_bytes(b"def add(a, b):\n    return a + b\n")
    (root / "other.txt").write_bytes(b"one\ntwo\n")
    sh(root, "add", "-A")
    sh(root, "commit", "-q", "-m", "init")
    return root


def crlf(root, name="src/calc.py"):
    """Rewrite as CRLF (what a Windows autocrlf checkout looks like) and bump the timestamp."""
    path = root / name
    path.write_bytes(path.read_bytes().replace(b"\r\n", b"\n").replace(b"\n", b"\r\n"))
    later = time.time() + 5
    os.utime(path, (later, later))


def test_crlf_checkout_of_lf_commit_is_clean(repo):
    crlf(repo)
    # The raw porcelain status really does list the file (the original false positive) ...
    assert "src/calc.py" in git(["status", "--porcelain", "--untracked-files=no"], cwd=repo)
    # ... but neither check reports it.
    assert lm.dirty(repo) is False
    assert readiness.uncommitted(repo) == []


def test_real_content_edit_is_reported_with_crlf(repo):
    crlf(repo)
    path = repo / "src/calc.py"
    path.write_bytes(path.read_bytes().replace(b"a + b", b"a - b"))
    assert lm.dirty(repo) is True
    assert readiness.uncommitted(repo) == ["src/calc.py"]


def test_only_the_real_edit_is_listed_among_eol_noise(repo):
    crlf(repo, "src/calc.py")
    (repo / "other.txt").write_bytes(b"one\ntwo\nthree\n")
    assert readiness.uncommitted(repo) == ["other.txt"]


def test_staged_change_is_reported_even_if_eol_only(repo):
    crlf(repo)
    sh(repo, "add", "src/calc.py")
    (repo / "other.txt").write_bytes(b"changed\n")
    sh(repo, "add", "other.txt")
    assert lm.dirty(repo) is True
    assert "src/calc.py" in readiness.uncommitted(repo)
    assert "other.txt" in readiness.uncommitted(repo)


def test_staged_eol_only_change_alone_is_reported(repo):
    crlf(repo)
    sh(repo, "add", "src/calc.py")
    assert lm.dirty(repo) is True
    assert readiness.uncommitted(repo) == ["src/calc.py"]


def test_staged_real_change_is_reported(repo):
    (repo / "src/calc.py").write_bytes(b"x = 1\n")
    sh(repo, "add", "src/calc.py")
    assert lm.dirty(repo) is True
    assert readiness.uncommitted(repo) == ["src/calc.py"]


def test_deletion_is_reported(repo):
    (repo / "other.txt").unlink()
    assert lm.dirty(repo) is True
    assert readiness.uncommitted(repo) == ["other.txt"]


def test_untracked_file_is_reported_by_readiness_only(repo):
    crlf(repo)
    (repo / "new.txt").write_bytes(b"new\n")
    assert lm.dirty(repo) is False  # dirty() has never counted untracked files
    assert readiness.uncommitted(repo) == ["new.txt"]


def test_line_ending_changes_are_not_uncommitted_work(repo):
    """Decision: an edit that only converts line endings is ignored in either direction; once it
    is committed (LF -> CRLF) the tree is simply clean."""
    crlf(repo)
    sh(repo, "add", "--renormalize", ".")  # no-op with autocrlf off: the CRLF content is staged as is
    sh(repo, "add", "src/calc.py")
    sh(repo, "commit", "-q", "-m", "crlf")
    assert lm.dirty(repo) is False and readiness.uncommitted(repo) == []
    path = repo / "src/calc.py"  # now committed as CRLF; an LF working copy is again eol-only
    path.write_bytes(path.read_bytes().replace(b"\r\n", b"\n"))
    later = time.time() + 10
    os.utime(path, (later, later))
    assert lm.dirty(repo) is False and readiness.uncommitted(repo) == []


def test_final_newline_change_is_reported(repo):
    path = repo / "other.txt"
    path.write_bytes(b"a\nb")
    sh(repo, "add", "other.txt")
    sh(repo, "commit", "-q", "-m", "no final newline")
    path.write_bytes(b"a\nb\n")
    assert lm.dirty(repo) is True and readiness.uncommitted(repo) == ["other.txt"]
    path.write_bytes(b"a\r\nb")  # CRLF only: clean
    assert lm.dirty(repo) is False and readiness.uncommitted(repo) == []
    path.write_bytes(b"a\nb\n")
    sh(repo, "add", "other.txt")
    sh(repo, "commit", "-q", "-m", "final newline")
    path.write_bytes(b"a\nb")  # newline removed
    assert lm.dirty(repo) is True and readiness.uncommitted(repo) == ["other.txt"]


def test_failed_content_read_keeps_the_file_dirty(repo, monkeypatch):
    crlf(repo)
    assert lm.dirty(repo) is False
    from backend.app import repo_state

    def boom(*args, **kwargs):
        raise OSError("unreadable")

    monkeypatch.setattr(repo_state, "git_bytes", boom)
    assert lm.dirty(repo) is True
    assert readiness.uncommitted(repo) == ["src/calc.py"]


def test_failed_diff_comparison_reports_dirty(repo, monkeypatch):
    crlf(repo)
    monkeypatch.setattr(lm, "DIFF_ARGS", ["diff", "--no-such-option"])
    monkeypatch.setattr(readiness, "DIFF_ARGS", ["diff", "--no-such-option"])
    assert lm.dirty(repo) is True
    assert readiness.uncommitted(repo) is None  # unchanged contract: unknown, not clean
