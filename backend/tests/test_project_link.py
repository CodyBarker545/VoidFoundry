"""T-DIR-10a: link an existing folder or create a new project from the session screen.

Synthetic folders under the test's temporary folder only. No model call, no real user folder: the
protected locations are checked as strings and are never created.
"""
import hashlib
import json
import os
import subprocess

import pytest
from fastapi.testclient import TestClient

from backend.app import main, onboarding, projects
from backend.app.adapters.mock import MockAdapter
from backend.app.gitsafe import git
from backend.tests.test_intelligence import HEADERS, fixture  # noqa: F401 - fixture
from backend.tests.conftest import schema_engine  # noqa: F401 - fixture


def run_git(args, cwd):
    return git(["-c", "user.name=t", "-c", "user.email=t@example.invalid", *args], cwd=cwd)


def repo_at(path, files=("README.md",)):
    path.mkdir(parents=True)
    for name in files:
        # Unique per repository, so two synthetic repositories never share a first commit.
        (path / name).write_text(f"synthetic {path}\n")
    run_git(["init", "-q", "--template=", "-b", "main"], path)
    run_git(["add", "-A"], path)
    run_git(["commit", "-q", "-m", "seed"], path)
    return path


def plain(path, files):
    path.mkdir(parents=True)
    for name, text in files.items():
        target = path / name
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(text)
    return path


def tree(root):
    return sorted((str(p.relative_to(root)), p.stat().st_size, p.stat().st_mtime_ns) for p in root.rglob("*"))


def digest(root):
    return {str(p.relative_to(root)): hashlib.sha256(p.read_bytes()).hexdigest()
            for p in sorted(root.rglob("*")) if p.is_file()}


def link(path, **extra):
    return dict(name="Linked", mode="link", path=str(path), confirmed=True, **extra)


def fresh(parent, folder="fresh", **extra):
    return dict(name="Fresh Game", mode="new", parent=str(parent), folder=folder, confirmed=True, **extra)


def error(response):
    detail = response.json()["detail"]
    return detail["code"] if isinstance(detail, dict) else detail


@pytest.fixture
def app(fixture, schema_engine, monkeypatch):  # noqa: F811
    root, catalog, client = fixture
    monkeypatch.setattr(onboarding, "BIG_FILE", 2048)

    class Scripted(MockAdapter):
        def __init__(self):
            super().__init__(())

    class Client(TestClient):
        """Register now needs the token its preview returned. Tests that are not about the token get
        one by previewing the same request first; `raw=True` or an explicit `preview_token` skips it."""

        def post(self, url, *args, json=None, raw=False, **kwargs):
            if (not raw and url == "/api/projects/register" and isinstance(json, dict)
                    and json.get("mode") in ("link", "new") and "preview_token" not in json):
                made = super().post("/api/projects/register/preview", json=json, headers=kwargs.get("headers"))
                if made.status_code == 200 and "token" in made.json():
                    json = {**json, "preview_token": made.json()["token"]}
            return super().post(url, *args, json=json, **kwargs)

    def build():
        application = main.create(schema_engine, {}, {"mock": None}, adapters={"claude": Scripted, "codex": Scripted})
        return Client(application, headers=HEADERS, base_url="http://localhost")

    return root.parent, catalog, build, root


def ok(c, **data):
    r = c.post("/api/projects/register", json=data)
    assert r.status_code == 200, (r.status_code, r.json())
    return r.json()


def catalog_entry(catalog, name):
    return next(e for e in json.loads(catalog.read_bytes()) if e["name"] == name)


def project_ids(c):
    return {p["name"]: p for p in c.get("/api/workspace").json()["projects"]}


# ---------------------------------------------------------------- link an existing repository

def test_link_existing_repository_without_touching_it(app):
    base, catalog, build, _ = app
    repo = repo_at(base / "mine")
    before = digest(repo / ".git")
    with build() as c:
        # init_git is harmless on an existing repository: it is never written to.
        pid = ok(c, **link(repo, init_git=True))["id"]
        assert digest(repo / ".git") == before
        assert not (repo / ".gitignore").exists()
        # the switcher list shows it without a restart, with the work switch on and both providers
        project = project_ids(c)["Linked"]
        assert project["id"] == pid and project["path"] == str(repo)
        assert project["permissions"] == dict(conversation=True, planning=True, agent_execution=True,
                                              apply_changes=False, providers=["claude", "codex"])
        assert project["execution"]["mode_ceiling"] == "auto"
        assert project["profiles"] == ["engineering_lead"]
    entry = catalog_entry(catalog, "Linked")
    assert entry["marker"] == "README.md" and entry["root"] == str(repo)
    assert entry["execution"]["roles"] == ["engineering_lead"]
    assert entry["execution"]["role_write"] == {"engineering_lead": ["project"]}
    assert entry["execution"]["path_classes"]["project"] == dict(globs=["**"], protection="writable")
    # the catalog still loads, so the next start accepts it
    assert {s.name for s in projects.catalog()} == {"Sample", "Linked"}


def test_link_applies_template_limits_and_work_switch_off(app):
    base, catalog, build, _ = app
    repo = repo_at(base / "lib", ("pyproject.toml", "README.md"))
    with build() as c:
        ok(c, **link(repo, template="python-library", execution=False))
        project = project_ids(c)["Linked"]
        assert project["permissions"]["agent_execution"] is False
        assert project["permissions"]["providers"] == []
        assert project["execution"]["max_files"] == 15 and project["execution"]["roles"] == []
    entry = catalog_entry(catalog, "Linked")
    assert entry["marker"] == "README.md" and "profiles" not in entry or entry["profiles"] == []


def test_template_limits_merge_when_work_switch_on(app):
    base, catalog, build, _ = app
    repo = repo_at(base / "lib", ("README.md",))
    with build() as c:
        ok(c, **link(repo, template="python-library", providers=["codex"]))
        project = project_ids(c)["Linked"]
        assert project["execution"]["max_files"] == 15 and project["execution"]["mode_ceiling"] == "auto"
        assert project["permissions"]["providers"] == ["codex"]


# ---------------------------------------------------------------- git setup

def test_link_without_git_initialises_and_commits(app):
    base, catalog, build, _ = app
    folder = plain(base / "plain", {"README.md": "# plain\n", "src/a.py": "x = 1\n", "debug.log": "noise",
                                    "node_modules/pkg/index.js": "x", ".env": "TOKEN_VALUE=1"})
    with build() as c:
        ok(c, **link(folder, init_git=True))
    assert run_git(["symbolic-ref", "--short", "HEAD"], folder).strip() == "main"
    assert run_git(["log", "--format=%an <%ae>|%cn <%ce>|%s"], folder).strip() == (
        "Void Foundry <foundry@localhost>|Void Foundry <foundry@localhost>|Initial commit (Void Foundry)")
    tracked = set(run_git(["ls-files"], folder).split())
    assert tracked == {".gitignore", "README.md", "src/a.py"}
    assert (folder / ".gitignore").read_text() == onboarding.GITIGNORE
    assert (folder / ".env").exists() and run_git(["status", "--porcelain"], folder).strip() == ""
    assert catalog_entry(catalog, "Linked")["marker"] == "README.md"


def test_existing_gitignore_is_kept_byte_for_byte(app):
    base, _, build, _ = app
    folder = plain(base / "plain", {"README.md": "x", ".gitignore": "custom/\n"})
    with build() as c:
        ok(c, **link(folder, init_git=True))
    assert (folder / ".gitignore").read_text() == "custom/\n"


def test_no_git_is_refused_until_init_git(app):
    base, catalog, build, _ = app
    folder = plain(base / "plain", {"README.md": "x"})
    before, text = tree(folder), catalog.read_bytes()
    with build() as c:
        r = c.post("/api/projects/register", json=link(folder))
        assert (r.status_code, error(r)) == (409, "no_git")
        assert "no_git" in c.post("/api/projects/register/preview", json=link(folder)).json()["problems"]
    assert tree(folder) == before and not (folder / ".git").exists() and catalog.read_bytes() == text


def test_no_marker_is_refused_and_nothing_written(app):
    base, catalog, build, _ = app
    folder = plain(base / "plain", {"notes.txt": "x"})
    before = tree(folder)
    with build() as c:
        r = c.post("/api/projects/register", json=link(folder, init_git=True))
        assert (r.status_code, error(r)) == (409, "no_marker")
    assert tree(folder) == before


def test_marker_order_without_readme(app):
    base, catalog, build, _ = app
    folder = plain(base / "plain", {"pyproject.toml": "[project]\n", "package.json": "{}"})
    with build() as c:
        ok(c, **link(folder, init_git=True))
    assert catalog_entry(catalog, "Linked")["marker"] == "package.json"


@pytest.mark.parametrize("bad", [".env.local", "deploy/server.pem", "keys/id_rsa", "cert.key", "big.bin"])
def test_refused_file_removes_what_this_request_created(app, bad):
    base, catalog, build, _ = app
    files = {"README.md": "x", bad: "A" * (4096 if bad == "big.bin" else 3)}
    folder = plain(base / "plain", files)
    before, text = tree(folder), catalog.read_bytes()
    with build() as c:
        r = c.post("/api/projects/register", json=link(folder, init_git=True))
        assert (r.status_code, error(r)) == (409, "refused_files")
        assert r.json()["detail"]["files"] == [bad]
    assert tree(folder) == before, "the new .git and .gitignore are removed again"
    assert not (folder / ".git").exists() and catalog.read_bytes() == text


def test_failure_after_git_setup_undoes_it(app, monkeypatch):
    base, catalog, build, _ = app
    folder = plain(base / "plain", {"README.md": "x"})
    before = tree(folder)

    def broken(*args, **kwargs):
        raise onboarding.Refusal("catalog_changed")

    monkeypatch.setattr(onboarding, "finish", broken)
    with build() as c:
        r = c.post("/api/projects/register", json=link(folder, init_git=True))
        assert (r.status_code, error(r)) == (409, "catalog_changed")
    assert tree(folder) == before


# ---------------------------------------------------------------- new project

def test_new_project_is_created_with_readme_and_first_commit(app):
    base, catalog, build, _ = app
    parent = base / "parent"
    parent.mkdir()
    with build() as c:
        pid = ok(c, **fresh(parent))["id"]
        assert project_ids(c)["Fresh Game"]["id"] == pid
    root = parent / "fresh"
    assert (root / "README.md").read_text() == "# Fresh Game\n"
    assert run_git(["log", "--format=%an|%s"], root).strip() == "Void Foundry|Initial commit (Void Foundry)"
    assert set(run_git(["ls-files"], root).split()) == {".gitignore", "README.md"}
    entry = catalog_entry(catalog, "Fresh Game")
    assert entry["marker"] == "README.md" and entry["permissions"]["agent_execution"] is True


def test_new_refuses_existing_folder_and_bad_parents(app):
    base, _, build, _ = app
    parent = base / "parent"
    (parent / "taken").mkdir(parents=True)
    with build() as c:
        r = c.post("/api/projects/register", json=fresh(parent, "taken"))
        assert (r.status_code, error(r)) == (409, "exists")
        r = c.post("/api/projects/register", json=fresh(base / "missing"))
        assert (r.status_code, error(r)) == (422, "not_found")
        r = c.post("/api/projects/register", json=fresh(parent, "a.b."))
        assert r.status_code == 422
        r = c.post("/api/projects/register", json=fresh("relative"))
        assert (r.status_code, error(r)) == (422, "invalid_path")


# ---------------------------------------------------------------- refusals

def test_overlaps_are_refused_in_both_directions(app, monkeypatch):
    base, _, build, sample = app
    reserved = base / "reserved"
    (reserved / "inside").mkdir(parents=True)
    monkeypatch.setattr(projects, "WORKSPACES", reserved)
    (sample / "sub").mkdir()
    with build() as c:
        for target in (projects.ROOT, reserved / "inside", reserved, sample / "sub", sample, base):
            r = c.post("/api/projects/register", json=link(target, init_git=True))
            assert (r.status_code, error(r)) == (409, "overlap"), target
        # other projects and Foundry's own folders are named, never shown as absolute paths
        assert c.post("/api/projects/register/preview", json=link(reserved)).json()["overlaps"] == ["Void Foundry workspaces"]


def test_junction_and_path_through_junction_are_refused(app):
    base, _, build, _ = app
    real = repo_at(base / "real")
    junction = base / "jn"
    made = subprocess.run(["cmd", "/c", "mklink", "/J", str(junction), str(real)], capture_output=True)
    if made.returncode != 0:
        pytest.skip("junctions cannot be created here")
    with build() as c:
        for target in (junction, junction / "sub"):
            r = c.post("/api/projects/register", json=link(target))
            assert r.status_code == 422 and error(r) in {"link", "not_found"}, target
        assert error(c.post("/api/projects/register", json=link(junction))) == "link"
    # a differently cased spelling of a real folder is the same folder, not a link
    with build() as c:
        ok(c, **link(real))


def test_drive_root_and_non_directories_and_missing(app):
    base, _, build, _ = app
    file = base / "file.txt"
    file.write_text("x")
    with build() as c:
        r = c.post("/api/projects/register", json=link("C:\\"))
        assert (r.status_code, error(r)) == (422, "drive_root")
        assert error(c.post("/api/projects/register", json=link(file))) == "not_directory"
        assert error(c.post("/api/projects/register", json=link(base / "nope"))) == "not_found"
        for text in ("relative\\dir", "\\\\server\\share\\x", "C:folder", f"{base}\\..\\x", "\\\\?\\C:\\x"):
            assert error(c.post("/api/projects/register", json=link(text))) == "invalid_path", text


@pytest.mark.parametrize("text", [
    "D:\\SoftwareEng\\Game", "d:/softwareeng/GAME/sub/deep", "D:\\SoftwareEng\\Game.\\x",
    "E:\\anything\\ChampionsInsight", "D:\\x\\championsinsight\\y", "D:\\SoftwareEng", "D:\\",
])
def test_protected_locations_are_refused_without_touching_the_disk(app, text):
    _, _, build, _ = app
    with build() as c:
        r = c.post("/api/projects/register", json=link(text, init_git=True))
        assert (r.status_code, error(r)) == (422, "protected_location"), text
        facts = c.post("/api/projects/register/preview", json=link(text)).json()
        assert facts["protected"] is True and facts["problems"] == ["protected_location"]
        assert (facts["exists"], facts["files"], facts["git"]) == (False, 0, None)


def test_protected_parent_for_new(app):
    _, _, build, _ = app
    with build() as c:
        r = c.post("/api/projects/register", json=fresh("D:\\SoftwareEng\\Game"))
        assert (r.status_code, error(r)) == (422, "protected_location")
        r = c.post("/api/projects/register", json=fresh("D:\\SoftwareEng\\ChampionsInsight\\x"))
        assert (r.status_code, error(r)) == (422, "protected_location")


def test_secret_in_name_and_other_request_shape_errors(app):
    base, _, build, _ = app
    repo = repo_at(base / "mine")
    with build() as c:
        r = c.post("/api/projects/register", json={**link(repo), "name": "password=hunter22x"})
        assert (r.status_code, error(r)) == (422, "secret_name")
        assert error(c.post("/api/projects/register", json={**link(repo), "confirmed": False})) == "not_confirmed"
        for bad in (dict(marker="README.md"), dict(providers=["claude", "claude"]), dict(providers=[]),
                    dict(providers=["mock"]), dict(execution="yes"), dict(init_git=1), dict(folder="x"),
                    dict(parent=str(base))):
            assert c.post("/api/projects/register", json={**link(repo), **bad}).status_code == 422, bad
        # the old modes take no link/new fields
        old = dict(name="Old", folder="mine", mode="register", confirmed=True)
        for extra in (dict(path=str(repo)), dict(init_git=False), dict(execution=True), dict(providers=["claude"])):
            assert c.post("/api/projects/register", json={**old, **extra}).status_code == 422, extra
        assert c.post("/api/projects/register", json={**fresh(base), "path": str(repo)}).status_code == 422
        assert c.post("/api/projects/register", json={**link(repo), "template": "nope"}).status_code == 422


def test_duplicate_name_is_refused(app):
    base, _, build, _ = app
    repo = repo_at(base / "mine")
    with build() as c:
        r = c.post("/api/projects/register", json={**link(repo), "name": "sample"})
        assert (r.status_code, error(r)) == (409, "name_conflict")


def test_git_directory_that_is_not_a_directory_is_refused(app):
    base, _, build, _ = app
    folder = plain(base / "odd", {"README.md": "x", ".git": "gitdir: elsewhere\n"})
    with build() as c:
        r = c.post("/api/projects/register", json=link(folder, init_git=True))
        assert (r.status_code, error(r)) == (422, "git_invalid")
    assert (folder / ".git").read_text() == "gitdir: elsewhere\n"


def test_catalog_changed_on_disk_is_409_and_writes_nothing(app):
    base, catalog, build, _ = app
    repo = repo_at(base / "mine")
    other = repo_at(base / "other")
    with build() as c:
        entries = json.loads(catalog.read_bytes())
        entries.append(dict(name="Other", root=str(other), marker="README.md"))
        catalog.write_text(json.dumps(entries))
        text = catalog.read_bytes()
        r = c.post("/api/projects/register", json=link(repo))
        assert (r.status_code, error(r)) == (409, "catalog_changed")
    assert catalog.read_bytes() == text


# ---------------------------------------------------------------- preview

def test_preview_reports_facts_and_writes_nothing(app):
    base, catalog, build, _ = app
    plain_dir = plain(base / "plain", {"README.md": "x", "src/a.py": "1", ".env.local": "z", "node_modules/q": "1"})
    repo = repo_at(base / "mine")
    (repo / "dirty.txt").write_text("untracked")
    parent = base / "parent"
    parent.mkdir()
    watched = [(plain_dir, tree(plain_dir)), (repo, tree(repo)), (parent, tree(parent))]
    text = catalog.read_bytes()
    with build() as c:
        facts = c.post("/api/projects/register/preview", json=link(plain_dir)).json()
        assert facts["exists"] and facts["is_dir"] and facts["git"] is None and facts["marker"] == "README.md"
        assert facts["files"] == 3 and facts["problems"] == ["no_git"] and facts["refused_files"] == []
        with_init = c.post("/api/projects/register/preview", json=link(plain_dir, init_git=True)).json()
        assert with_init["refused_files"] == [".env.local"] and with_init["problems"] == ["refused_files"]

        git_facts = c.post("/api/projects/register/preview", json=link(repo)).json()
        assert git_facts["git"] == dict(present=True, branch="main", clean=False)
        assert git_facts["files"] == 2 and git_facts["problems"] == [] and git_facts["marker"] == "README.md"
        assert set(git_facts) == {"path", "exists", "is_dir", "git", "files", "refused_files", "marker",
                                  "overlaps", "protected", "problems", "token"}

        new = c.post("/api/projects/register/preview", json=fresh(parent)).json()
        assert (new["exists"], new["marker"], new["problems"]) == (False, "README.md", [])
        # preview ignores `confirmed`
        assert c.post("/api/projects/register/preview", json={**link(repo), "confirmed": False}).status_code == 200
        # and only previews link/new
        old = dict(name="Old", folder="mine", mode="register", confirmed=True)
        assert c.post("/api/projects/register/preview", json=old).status_code == 422
    for folder, snapshot in watched:
        assert tree(folder) == snapshot, folder
    assert catalog.read_bytes() == text and not (plain_dir / ".git").exists()


# ---------------------------------------------------------------- sessions

def test_session_starts_in_a_linked_project_when_the_work_switch_is_on(app):
    base, _, build, _ = app
    folder = plain(base / "plain", {"README.md": "x"})
    with build() as c:
        pid = ok(c, **link(folder, init_git=True, providers=["claude"]))["id"]
        sessions = f"/api/projects/{pid}/sessions"
        listing = c.get(sessions).json()
        assert listing["enabled"] is True and [p["id"] for p in listing["providers"]] == ["claude"]
        r = c.post(sessions, json=dict(provider="claude", mode="auto"))
        assert r.status_code == 201, r.text
        assert r.json()["branch"]
        # a provider that was not chosen is refused,
        assert c.post(sessions, json=dict(provider="codex", mode="auto")).status_code == 409


def test_session_is_refused_when_the_work_switch_is_off(app):
    base, _, build, _ = app
    repo = repo_at(base / "mine")
    with build() as c:
        pid = ok(c, **link(repo, execution=False))["id"]
        sessions = f"/api/projects/{pid}/sessions"
        assert c.get(sessions).json()["enabled"] is False
        r = c.post(sessions, json=dict(provider="claude", mode="ask"))
        assert (r.status_code, r.json()["detail"]["code"]) == (409, "disabled")


# ---------------------------------------------------------------- review fixes

def test_failure_after_the_catalog_is_replaced_keeps_the_folder(app, monkeypatch):
    base, catalog, build, _ = app
    folder = plain(base / "plain", {"README.md": "x"})

    def broken(*args, **kwargs):
        raise RuntimeError("index failed")

    with build() as c:
        monkeypatch.setattr(onboarding, "index_for", broken)
        with pytest.raises(RuntimeError, match="index failed"):
            c.post("/api/projects/register", json=link(folder, init_git=True))
    assert (folder / ".git").is_dir() and (folder / "README.md").exists()
    assert catalog_entry(catalog, "Linked")["root"] == str(folder)


def test_failure_after_the_catalog_is_replaced_keeps_a_new_folder(app, monkeypatch):
    base, catalog, build, _ = app
    parent = base / "parent"
    parent.mkdir()
    with build() as c:
        monkeypatch.setattr(onboarding, "index_for", lambda *a, **k: (_ for _ in ()).throw(RuntimeError("x")))
        with pytest.raises(RuntimeError):
            c.post("/api/projects/register", json=fresh(parent))
    assert (parent / "fresh" / ".git").is_dir()
    assert catalog_entry(catalog, "Fresh Game")["marker"] == "README.md"


def test_only_the_last_path_component_is_scanned_for_secrets(app):
    base, _, build, _ = app
    repo = repo_at(base / "password=hunter22x" / "proj")
    with build() as c:
        ok(c, **link(repo))
        r = c.post("/api/projects/register", json={**link(repo), "name": "Two"})
        assert error(r) == "overlap"
    bad = repo_at(base / "other" / "password=hunter22x")
    with build() as c:
        r = c.post("/api/projects/register", json={**link(bad), "name": "Three"})
        assert (r.status_code, error(r)) == (422, "secret_name")


@pytest.mark.parametrize("failure", ["error", "timeout"])
def test_git_failure_is_a_coded_refusal_after_undo(app, monkeypatch, failure):
    base, catalog, build, _ = app
    folder = plain(base / "plain", {"README.md": "x"})
    before, text = tree(folder), catalog.read_bytes()
    real = onboarding.git

    def flaky(args, **kwargs):
        if "commit-tree" in args:
            if failure == "timeout":
                raise subprocess.TimeoutExpired("git", 1)
            raise onboarding.GitError("git commit failed")
        return real(args, **kwargs)

    monkeypatch.setattr(onboarding, "git", flaky)
    with build() as c:
        r = c.post("/api/projects/register", json=link(folder, init_git=True))
        assert (r.status_code, error(r)) == (422, "git_failed")
        assert r.json()["detail"]["detail"] == "Git could not save the first commit."
    assert tree(folder) == before and catalog.read_bytes() == text


def test_target_is_rechecked_right_before_the_first_write(app, monkeypatch):
    base, catalog, build, _ = app
    folder = plain(base / "plain", {"README.md": "x"})
    elsewhere = plain(base / "elsewhere", {"README.md": "y"})
    real = onboarding.examine

    def swapped(*args, **kwargs):
        facts = real(*args, **kwargs)
        (folder / "README.md").unlink()
        folder.rmdir()
        made = subprocess.run(["cmd", "/c", "mklink", "/J", str(folder), str(elsewhere)], capture_output=True)
        if made.returncode != 0:
            pytest.skip("junctions cannot be created here")
        return facts

    with build() as c:
        token = c.post("/api/projects/register/preview", json=link(folder, init_git=True)).json()["token"]
        monkeypatch.setattr(onboarding, "examine", swapped)
        r = c.post("/api/projects/register", json=link(folder, init_git=True, preview_token=token))
        assert (r.status_code, error(r)) == (422, "link")
    assert not (elsewhere / ".git").exists()


def test_foundry_own_checkouts_are_refused_wherever_it_runs(app, monkeypatch):
    base, catalog, build, _ = app
    main_checkout = repo_at(base / "foundry")
    run_git(["worktree", "add", "-q", "-b", "run-a", str(base / "wt")], main_checkout)
    run_git(["worktree", "add", "-q", "-b", "other", str(base / "wt2")], main_checkout)
    monkeypatch.setattr(projects, "ROOT", base / "wt")
    unrelated = repo_at(base / "unrelated")
    text = catalog.read_bytes()
    with build() as c:
        for target in (main_checkout, base / "wt2"):
            r = c.post("/api/projects/register", json=link(target, init_git=True))
            assert (r.status_code, error(r)) == (409, "foundry_checkout"), target
            assert "foundry_checkout" in c.post("/api/projects/register/preview", json=link(target)).json()["problems"]
        # the running worktree itself is still an overlap
        assert error(c.post("/api/projects/register", json=link(base / "wt"))) == "overlap"
        ok(c, **link(unrelated))
    assert catalog_entry(catalog, "Linked")["root"] == str(unrelated)
    assert (main_checkout / ".git").is_dir() and catalog.read_bytes() != text


# ---------------------------------------------------------------- T-FIX-1: review fixes (dir10)

def spy_filter(repo, mark):
    """A repository-local clean filter that records every run, on a file whose stat data is stale so
    that an unrestricted `git status` has to re-hash it."""
    (repo / ".gitattributes").write_text("* filter=spy\n")
    run_git(["config", "filter.spy.clean", f"echo ran >> {mark.as_posix()}; cat"], repo)
    run_git(["config", "filter.spy.required", "false"], repo)
    (repo / "README.md").write_text(f"synthetic {repo}\n")


def test_probes_on_an_existing_repository_run_no_filter_and_change_nothing(app):
    base, catalog, build, _ = app
    repo = repo_at(base / "mine")
    mark = base / "filter-ran.txt"
    spy_filter(repo, mark)
    before = digest(repo / ".git")
    with build() as c:
        facts = c.post("/api/projects/register/preview", json=link(repo)).json()
        assert facts["problems"] == []
        ok(c, **link(repo))
    assert not mark.exists(), "a repository filter ran during preview or register"
    assert digest(repo / ".git") == before


@pytest.mark.parametrize("change_file", ["add", "rewrite"])
def test_register_needs_the_token_of_its_own_preview(app, change_file):
    base, catalog, build, _ = app
    folder = plain(base / "plain", {"README.md": "x"})
    text = catalog.read_bytes()
    with build() as c:
        r = c.post("/api/projects/register", json=link(folder, init_git=True), raw=True)
        assert (r.status_code, error(r)) == (422, "preview_required")
        token = c.post("/api/projects/register/preview", json=link(folder, init_git=True)).json()["token"]
        assert len(token) == 64
        # a different setting, name, folder or file set each change what was previewed
        for change in (dict(execution=False), dict(providers=["codex"]), dict(name="Other"), dict(template="python-library")):
            r = c.post("/api/projects/register", json={**link(folder, init_git=True, preview_token=token), **change})
            assert (r.status_code, error(r)) == (409, "preview_changed"), change
        if change_file == "add":
            (folder / "extra.txt").write_text("added after the preview")
        else:
            readme = folder / "README.md"
            info = readme.stat()
            readme.write_bytes(b"y")
            os.utime(readme, ns=(info.st_atime_ns, info.st_mtime_ns))
        r = c.post("/api/projects/register", json=link(folder, init_git=True, preview_token=token))
        assert (r.status_code, error(r)) == (409, "preview_changed")
        for bad in ("nothex", "A" * 64, "a" * 63):
            assert c.post("/api/projects/register", json=link(folder, init_git=True, preview_token=bad)).status_code in (409, 422)
        # the legacy modes take no token
        old = dict(name="Old", folder="mine", mode="register", confirmed=True, preview_token=token)
        assert c.post("/api/projects/register", json=old).status_code == 422
    assert not (folder / ".git").exists() and not (folder / ".gitignore").exists() and catalog.read_bytes() == text


def test_a_token_from_another_folder_or_mode_is_refused(app):
    base, _, build, _ = app
    one = plain(base / "one", {"README.md": "x"})
    two = plain(base / "two", {"README.md": "x"})
    parent = base / "parent"
    parent.mkdir()
    with build() as c:
        token = c.post("/api/projects/register/preview", json=link(one, init_git=True)).json()["token"]
        r = c.post("/api/projects/register", json=link(two, init_git=True, preview_token=token))
        assert (r.status_code, error(r)) == (409, "preview_changed")
        r = c.post("/api/projects/register", json=fresh(parent, preview_token=token))
        assert (r.status_code, error(r)) == (409, "preview_changed")
        fresh_token = c.post("/api/projects/register/preview", json=fresh(parent)).json()["token"]
        ok(c, **fresh(parent, preview_token=fresh_token))


def test_staged_blob_size_decides_not_the_working_tree(app, monkeypatch):
    base, catalog, build, _ = app
    folder = plain(base / "plain", {"README.md": "x", "big.bin": "A" * 4096})
    text = catalog.read_bytes()
    real = onboarding.git

    def shrink_after_add(args, **kwargs):
        out = real(args, **kwargs)
        if "add" in args:
            (folder / "big.bin").write_bytes(b"x")
        return out

    monkeypatch.setattr(onboarding, "git", shrink_after_add)
    with build() as c:
        r = c.post("/api/projects/register", json=link(folder, init_git=True))
        assert (r.status_code, error(r)) == (409, "refused_files")
        assert r.json()["detail"]["files"] == ["big.bin"]
    assert not (folder / ".git").exists() and not (folder / ".gitignore").exists()
    assert catalog.read_bytes() == text


@pytest.mark.parametrize("change_file", ["add", "rewrite", "new"])
def test_a_change_between_preview_and_staging_is_refused(app, monkeypatch, change_file):
    base, catalog, build, _ = app
    if change_file == "new":
        base.mkdir(exist_ok=True)
        data = fresh(base)
        folder = base / data["folder"]
    else:
        folder = plain(base / "plain", {"README.md": "x"})
        data = link(folder, init_git=True)
    previous = catalog.read_bytes()
    real = onboarding.git

    def change_before_add(args, **kwargs):
        if "add" in args:
            if change_file == "rewrite":
                (folder / "README.md").write_bytes(b"y")
            else:
                (folder / "late.txt").write_bytes(b"late")
        return real(args, **kwargs)

    with build() as c:
        token = c.post("/api/projects/register/preview", json=data).json()["token"]
        monkeypatch.setattr(onboarding, "git", change_before_add)
        r = c.post("/api/projects/register", json={**data, "preview_token": token})
        assert (r.status_code, error(r)) == (409, "preview_changed")
    assert not (folder / ".git").exists() and not (folder / ".gitignore").exists()
    assert catalog.read_bytes() == previous


def test_first_commit_accepts_git_crlf_normalization(app):
    base, _, build, _ = app
    folder = plain(base / "plain", {".gitattributes": "*.md text\n"})
    (folder / "README.md").write_bytes(b"# Test\r\n")
    with build() as c:
        ok(c, **link(folder, init_git=True))
    assert git(["show", "HEAD:README.md"], cwd=folder) == "# Test\n"


def test_first_commit_uses_the_validated_tree_when_the_index_changes(app, monkeypatch):
    base, _, build, _ = app
    folder = plain(base / "plain", {"README.md": "x"})
    real = onboarding.git

    def change_after_validation(args, **kwargs):
        if "commit" in args or "commit-tree" in args:
            (folder / "README.md").write_bytes(b"y")
            real(["add", "-A"], cwd=folder)
        return real(args, **kwargs)

    monkeypatch.setattr(onboarding, "git", change_after_validation)
    with build() as c:
        ok(c, **link(folder, init_git=True))
    assert git(["show", "HEAD:README.md"], cwd=folder) == "x"


def test_a_git_directory_that_appears_before_setup_is_left_untouched(app, monkeypatch):
    base, catalog, build, _ = app
    folder = plain(base / "plain", {"README.md": "x"})
    text = catalog.read_bytes()
    real = onboarding.recheck

    def intruder(root, new):
        real(root, new)
        run_git(["init", "-q", "--template=", "-b", "other"], root)

    monkeypatch.setattr(onboarding, "recheck", intruder)
    with build() as c:
        r = c.post("/api/projects/register", json=link(folder, init_git=True))
        assert (r.status_code, error(r)) == (409, "git_appeared")
    kept = digest(folder / ".git")
    assert kept and not (folder / ".gitignore").exists() and catalog.read_bytes() == text
    assert run_git(["symbolic-ref", "--short", "HEAD"], folder).strip() == "other"
    assert (folder / "README.md").read_text() == "x"
    assert run_git(["ls-files"], folder).strip() == "", "nothing was staged into the other repository"


def test_a_new_folder_that_appears_before_setup_is_not_removed(app, monkeypatch):
    base, _, build, _ = app
    parent = base / "parent"
    parent.mkdir()
    real = onboarding.recheck

    def intruder(root, new):
        real(root, new)
        root.mkdir()
        (root / "theirs.txt").write_text("not ours")

    with build() as c:
        token = c.post("/api/projects/register/preview", json=fresh(parent)).json()["token"]
        monkeypatch.setattr(onboarding, "recheck", intruder)
        r = c.post("/api/projects/register", json=fresh(parent, preview_token=token))
        assert (r.status_code, error(r)) == (409, "exists")
    assert (parent / "fresh" / "theirs.txt").read_text() == "not ours"


def test_a_partial_gitignore_write_is_removed_and_nothing_else_is(app, monkeypatch):
    base, catalog, build, _ = app
    folder = plain(base / "plain", {"README.md": "x"})
    before = tree(folder)

    # The file is created and then the write fails (a lone surrogate cannot be encoded as UTF-8).
    monkeypatch.setattr(onboarding, "GITIGNORE", "node_modules/\n\udc80")
    with build() as c:
        assert c.post("/api/projects/register/preview", json=link(folder, init_git=True)).status_code == 200
        r = c.post("/api/projects/register", json=link(folder, init_git=True))
        assert r.status_code == 422, "the write failure is reported, not swallowed"
    assert tree(folder) == before


def test_new_project_failure_removes_only_what_it_made(app, monkeypatch):
    base, _, build, _ = app
    parent = base / "parent"
    parent.mkdir()

    def broken(*args, **kwargs):
        raise onboarding.Refusal("catalog_changed")

    monkeypatch.setattr(onboarding, "finish", broken)
    with build() as c:
        r = c.post("/api/projects/register", json=fresh(parent))
        assert (r.status_code, error(r)) == (409, "catalog_changed")
    assert list(parent.iterdir()) == []


def test_an_independent_clone_of_foundry_and_an_empty_git_folder_are_refused(app, monkeypatch):
    base, _, build, _ = app
    foundry = repo_at(base / "foundry")
    monkeypatch.setattr(projects, "ROOT", foundry)
    clone = base / "clone"
    run_git(["clone", "-q", str(foundry), str(clone)], base)
    empty = plain(base / "emptygit", {"README.md": "x"})
    (empty / ".git").mkdir()
    unrelated = repo_at(base / "unrelated")
    with build() as c:
        r = c.post("/api/projects/register", json=link(clone))
        assert (r.status_code, error(r)) == (409, "foundry_checkout")
        assert "foundry_checkout" in c.post("/api/projects/register/preview", json=link(clone)).json()["problems"]
        r = c.post("/api/projects/register", json=link(empty, init_git=True))
        assert (r.status_code, error(r)) == (422, "git_invalid")
        assert "git_invalid" in c.post("/api/projects/register/preview", json=link(empty)).json()["problems"]
        ok(c, **link(unrelated))
    assert list((empty / ".git").iterdir()) == []


def test_refusals_do_not_echo_credential_names_or_other_projects_roots(app):
    base, catalog, build, sample = app
    secret = "api_key=abcdef123456.txt"
    folder = plain(base / "plain", {"README.md": "x", secret: "z", ".env.local": "z"})
    other = repo_at(base / "other" / "inner")
    with build() as c:
        ok(c, **{**link(other), "name": "Inner"})
        facts = c.post("/api/projects/register/preview", json=link(folder, init_git=True)).json()
        assert facts["problems"] == ["refused_files"]
        assert len(facts["refused_files"]) == 2 and ".env.local" in facts["refused_files"]
        assert secret not in json.dumps(facts) and "abcdef123456" not in json.dumps(facts)
        r = c.post("/api/projects/register", json=link(folder, init_git=True))
        assert (r.status_code, error(r)) == (409, "refused_files")
        assert "abcdef123456" not in json.dumps(r.json())
        assert len(r.json()["detail"]["files"]) == 2
        # overlap names the other project, not its folder
        facts = c.post("/api/projects/register/preview", json={**link(base / "other"), "name": "Outer"}).json()
        assert facts["overlaps"] == ["Inner"] and str(other) not in json.dumps(facts)
        facts = c.post("/api/projects/register/preview", json=link(sample)).json()
        assert facts["overlaps"] == ["Sample"] and str(sample.parent) not in facts["overlaps"][0]
        # a credential-shaped folder name is refused without being echoed back
        bad = repo_at(base / "elsewhere" / "password=hunter22x")
        facts = c.post("/api/projects/register/preview", json=link(bad)).json()
        assert facts["problems"] == ["secret_name"] and "hunter22x" not in json.dumps(facts)


def test_preview_applies_the_folders_own_gitignore_rules(app):
    base, catalog, build, _ = app
    folder = plain(base / "plain", {"README.md": "x", ".env.local": "z", ".gitignore": ".env.local\nbuild/\n",
                                    "build/out.bin": "q", "src/.gitignore": "*.tmp\n", "src/a.tmp": "1", "src/a.py": "2"})
    with build() as c:
        facts = c.post("/api/projects/register/preview", json=link(folder, init_git=True)).json()
        assert facts["problems"] == [] and facts["refused_files"] == []
        assert facts["files"] == 4, "README.md, .gitignore, src/.gitignore, src/a.py"
        ok(c, **link(folder, init_git=True))
    assert set(run_git(["ls-files"], folder).split()) == {"README.md", ".gitignore", "src/.gitignore", "src/a.py"}


def test_a_temp_file_write_failure_leaves_no_temp_file(app, monkeypatch):
    base, catalog, build, _ = app
    folder = plain(base / "plain", {"README.md": "x"})
    text = catalog.read_bytes()
    real = onboarding.tempfile.NamedTemporaryFile

    class Failing:
        def __init__(self, *args, **kwargs):
            self.file = real(*args, **kwargs)
            self.name = self.file.name

        def __enter__(self):
            return self

        def __exit__(self, *exc):
            self.file.close()

        def write(self, data):
            raise OSError("disk full")

    monkeypatch.setattr(onboarding.tempfile, "NamedTemporaryFile", Failing)
    with build() as c:
        names = sorted(p.name for p in catalog.parent.iterdir())
        r = c.post("/api/projects/register", json=link(folder, init_git=True))
        assert r.status_code >= 400, "the failure is reported"
        assert sorted(p.name for p in catalog.parent.iterdir()) == names, "no temp file is left beside the catalog"
    assert catalog.read_bytes() == text
    assert not (folder / ".git").exists()


def test_an_index_failure_after_the_catalog_is_replaced_leaves_live_state_coherent(app, monkeypatch):
    base, catalog, build, _ = app
    folder = plain(base / "plain", {"README.md": "x"})
    with build() as c:
        state = c.app.state
        before = (dict(state.active), dict(state.indexes), list(state.projects))
        monkeypatch.setattr(onboarding, "index_for", lambda *a, **k: (_ for _ in ()).throw(RuntimeError("x")))
        with pytest.raises(RuntimeError):
            c.post("/api/projects/register", json=link(folder, init_git=True))
        assert (dict(state.active), dict(state.indexes), list(state.projects)) == before
    assert catalog_entry(catalog, "Linked")["root"] == str(folder) and (folder / ".git").is_dir()


# ---------------------------------------------------------------- T-FIX-3: review fixes (cand10)

def foundry_with_history(base):
    foundry = repo_at(base / "foundry")
    (foundry / "second.txt").write_text("second\n")
    run_git(["add", "-A"], foundry)
    run_git(["commit", "-q", "-m", "second"], foundry)
    return foundry


def test_a_shallow_clone_of_foundry_is_refused(app, monkeypatch):
    """T-FIX-3 S1: a --depth 1 clone reports its boundary commit as a root, so it shares no root
    with Foundry; a shallow repository's identity cannot be established, so it is refused."""
    base, _, build, _ = app
    foundry = foundry_with_history(base)
    monkeypatch.setattr(projects, "ROOT", foundry)
    shallow = base / "shallow"
    run_git(["clone", "-q", "--depth", "1", foundry.as_uri(), str(shallow)], base)
    assert run_git(["rev-parse", "--is-shallow-repository"], shallow).strip() == "true"
    unrelated = repo_at(base / "unrelated")
    with build() as c:
        r = c.post("/api/projects/register", json=link(shallow))
        assert (r.status_code, error(r)) == (409, "foundry_checkout")
        assert "foundry_checkout" in c.post("/api/projects/register/preview", json=link(shallow)).json()["problems"]
        ok(c, **link(unrelated))


@pytest.mark.parametrize("blocked", ["rev-list", "--is-shallow-repository"])
def test_a_probe_that_times_out_refuses_instead_of_allowing(app, monkeypatch, blocked):
    """T-FIX-3 S1: a timed-out identity probe (readiness.run answers -1) fails closed."""
    base, _, build, _ = app
    foundry = foundry_with_history(base)
    monkeypatch.setattr(projects, "ROOT", foundry)
    clone = base / "clone"
    run_git(["clone", "-q", str(foundry), str(clone)], base)
    real = onboarding.readiness.run

    def flaky(root, args, config=None):
        if blocked in args and os.path.samefile(root, clone):
            return -1, ""
        return real(root, args, config)

    monkeypatch.setattr(onboarding.readiness, "run", flaky)
    with build() as c:
        assert "foundry_checkout" in c.post("/api/projects/register/preview", json=link(clone)).json()["problems"]
        r = c.post("/api/projects/register", json=link(clone))
        assert (r.status_code, error(r)) == (409, "foundry_checkout")


@pytest.mark.parametrize("limit", ["bytes", "seconds"])
def test_the_hashing_pass_has_a_total_byte_cap_and_a_time_budget(app, monkeypatch, limit):
    """T-FIX-3 S2: preview and register stop hashing a folder that is big in total or slow to read."""
    base, _, build, _ = app
    folder = plain(base / "plain", {f"f{i}.txt": "x" * 100 for i in range(10)})
    before = tree(folder)
    monkeypatch.setattr(onboarding, "HASH_TOTAL" if limit == "bytes" else "HASH_SECONDS", 350 if limit == "bytes" else -1)
    with build() as c:
        p = c.post("/api/projects/register/preview", json=link(folder, init_git=True)).json()
        assert "too_large" in p["problems"]
        r = c.post("/api/projects/register", json=link(folder, init_git=True, preview_token=p["token"]))
        assert (r.status_code, error(r)) == (422, "too_large")
        # the cap is a ceiling, not a rule against ordinary folders
        monkeypatch.setattr(onboarding, "HASH_TOTAL", 4096)
        monkeypatch.setattr(onboarding, "HASH_SECONDS", 60)
        assert "too_large" not in c.post("/api/projects/register/preview", json=link(folder, init_git=True)).json()["problems"]
    assert tree(folder) == before

@pytest.mark.parametrize("platform_probe", ["--git-common-dir", "--is-shallow-repository", "rev-list"])
def test_confirmation_refuses_when_platform_git_identity_is_incomplete(app, monkeypatch, platform_probe):
    base, catalog, build, _ = app
    foundry = repo_at(base / "foundry")
    monkeypatch.setattr(projects, "ROOT", foundry)
    candidate = repo_at(base / "candidate")
    real = onboarding.readiness.run

    def incomplete(root, args, config=None):
        if root == foundry and platform_probe in args:
            if platform_probe == "--is-shallow-repository":
                return 0, "true\n"
            return -1, ""
        return real(root, args, config)

    before = catalog.read_bytes()
    with build() as c:
        preview = c.post("/api/projects/register/preview", json=link(candidate)).json()
        assert "foundry_checkout" not in preview["problems"]
        with monkeypatch.context() as patch:
            patch.setattr(onboarding.readiness, "run", incomplete)
            stale = c.post("/api/projects/register", json=link(candidate, preview_token=preview["token"]))
            assert (stale.status_code, error(stale)) == (409, "preview_changed")
            blocked = c.post("/api/projects/register/preview", json=link(candidate)).json()
            assert "foundry_checkout" in blocked["problems"]
            rejected = c.post("/api/projects/register", json=link(candidate, preview_token=blocked["token"]))
            assert (rejected.status_code, error(rejected)) == (409, "foundry_checkout")
        assert catalog.read_bytes() == before
        ok(c, **link(candidate))


@pytest.mark.parametrize("fault", ["size_drift", "read_finishes_late", "hash_finishes_late", "short_reads"])
def test_first_commit_hash_checks_the_actual_read_budget(tmp_path, monkeypatch, fault):
    path = tmp_path / "data.txt"
    path.write_bytes(b"abc")
    monkeypatch.setattr(onboarding, "HASH_TOTAL", 4)
    now = 0
    monkeypatch.setattr(onboarding, "time", type("Clock", (), {"monotonic": lambda: now}))
    budget = onboarding.HashBudget()
    real = type(path).open
    read_sizes: list[int] = []

    class ReadFault:
        def __init__(self, source):
            self.source = source

        def __enter__(self):
            return self

        def __exit__(self, *exc):
            self.source.close()

        def fileno(self):
            return self.source.fileno()

        def read(self, size):
            nonlocal now
            raw = self.source.read(min(size, 2))
            read_sizes.append(len(raw))
            if fault == "read_finishes_late":
                now = budget.deadline + 1
            return raw

    def open_with_fault(target, *args, **kwargs):
        if target != path or args != ("rb",):
            return real(target, *args, **kwargs)
        if fault == "size_drift":
            with real(target, "ab") as out:
                out.write(b"grown")
        return ReadFault(real(target, *args, **kwargs))

    real_hash = onboarding.blob_ids

    def hash_with_fault(raw):
        nonlocal now
        result = real_hash(raw)
        if fault == "hash_finishes_late":
            now = budget.deadline + 1
        return result

    with monkeypatch.context() as patch:
        patch.setattr(type(path), "open", open_with_fault)
        patch.setattr(onboarding, "blob_ids", hash_with_fault)
        if fault == "short_reads":
            entry = onboarding.first_commit_file(tmp_path, path.name, True, budget)
            assert entry.blobs == real_hash(b"abc")
        else:
            with pytest.raises(onboarding.Refusal) as refused:
                onboarding.first_commit_file(tmp_path, path.name, True, budget)
            assert refused.value.code == "too_large"
    assert read_sizes == {
        "size_drift": [2, 2],
        "read_finishes_late": [2],
        "hash_finishes_late": [2, 1, 0],
        "short_reads": [2, 1, 0],
    }[fault]
    assert budget.left == 4 - sum(read_sizes)
