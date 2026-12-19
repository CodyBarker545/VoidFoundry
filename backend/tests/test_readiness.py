import pytest
from alembic import command
from alembic.config import Config
from sqlalchemy import inspect
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from backend.app import database as db, projects, readiness
from backend.app.gitsafe import git, head
from backend.tests.test_execution import commit
from backend.tests.test_execution_core import Fake, rig  # noqa: F401
from backend.tests.test_validation_loop import TESTS
from backend.app.validation import ValidationProfile


def report(client, url):
    response = client.get(url + "/readiness")
    assert response.status_code == 200
    body = response.json()
    return body, {item["id"]: item for item in body["items"]}


@pytest.mark.slow
def test_readiness_and_human_activation(rig):
    git(["branch", "-M", "main"], cwd=rig.root)
    with rig.client(Fake()) as client:
        pid, = client.app.state.active
        url = f"/api/projects/{pid}"
        body, items = report(client, url)
        assert list(items) == ["repository", "remote", "instructions", "assets", "validation", "switches", "first_task"]
        assert body["state"] == "ready" and body["next_level"] == 1
        assert [item["status"] for item in items.values()] == [
            "ok", "warning", "warning", "ok", "warning", "ok", "warning"]
        assert client.get(url + "/readiness", headers={"X-Void-Foundry": "bad"}).status_code == 403
        assert client.post(url + "/activation", json={"level": 1}, headers={"Origin": "https://example.test"}).status_code == 403
        assert client.post(url + "/activation", json={"level": 5}).status_code == 422
        assert client.post(url + "/activation", json={"level": 2}).json()["detail"]["code"] == "not_next_level"

        spec = client.app.state.active[pid]
        client.app.state.active[pid] = spec.model_copy(update=dict(permissions=projects.Permissions()))
        assert client.post(url + "/activation", json={"level": 1}).json()["detail"]["items"] == ["switches"]
        client.app.state.active[pid] = spec

        def integration(state):
            with Session(rig.engine) as session, session.begin():
                session.add(db.Integration(project_id=pid, kind="merge", target="main", target_before="a",
                                           merge_commit="b", members=[], state=state))

        integration("merged")
        response = client.post(url + "/activation", json={"level": 1, "note": "supervised"})
        assert response.status_code == 201
        activation = response.json()
        assert activation["settings_hash"] == body["settings_hash"]
        assert activation["approved_by"] == "local-operator"
        assert client.get(url + "/activation").json() == {"activations": [activation]}
        assert client.app.state.active[pid] is spec
        integration("validation_failed")
        assert report(client, url)[0]["state"] == "activated"
        integration("validated")
        assert report(client, url)[0]["state"] == "active"
        for level in range(2, 5):
            assert client.post(url + "/activation", json={"level": level}).status_code == 201
        assert report(client, url)[0]["next_level"] is None


@pytest.mark.slow
def test_readiness_git_and_catalog_checks(rig):
    root = rig.root
    git(["branch", "-M", "main"], cwd=root)
    git(["remote", "add", "origin", "https://example.invalid/synthetic.git"], cwd=root)
    git(["update-ref", "refs/remotes/origin/main", head(root)], cwd=root)
    assert readiness.check_remote(root).status == "ok"
    (root / "CLAUDE.md").write_text("# Instructions\n")
    (root / ".gitattributes").write_text("*.blend filter=lfs\n")
    (root / ".gitignore").write_text("Asset Folder/\n")
    commit(root)
    assert readiness.check_instructions(root).status == "ok"
    assert readiness.check_remote(root).status == "warning"
    (root / "untracked").mkdir()
    (root / "untracked" / "edit.txt").touch()
    repo = readiness.check_repository(root)
    assert repo.status == "warning" and repo.files == ["untracked/edit.txt"]
    assert readiness.check_repository(root / "untracked").status == "blocked"

    assets = root / "Asset Folder"
    assets.mkdir()
    (assets / "plain.txt").touch()
    spec = rig.make()
    item = readiness.check_assets(root, spec)
    assert item.status == "warning" and item.files == ["Asset Folder"] and "Git LFS" in item.detail
    unsafe = projects.Assets.model_construct(mode="link", backup_confirmed=False, folders=("Asset Folder",))
    assert readiness.check_assets(root, spec.model_copy(update=dict(assets=unsafe))).status == "blocked"
    setup = projects.ValidationSetup(profile=ValidationProfile(checks=(TESTS,)))
    assert readiness.check_validation(spec.model_copy(update=dict(validation=setup))).status == "ok"
    (root / "AGENTS.md").unlink()
    commit(root)
    assert readiness.check_instructions(root).status == "missing"


@pytest.mark.parametrize("initialized", [False, True])
def test_readiness_needs_a_committed_repository(tmp_path, initialized):
    if initialized:
        git(["init", "-q", "--template="], cwd=tmp_path)
    assert readiness.check_repository(tmp_path).status == "blocked"


def ready(rig, client):
    git(["branch", "-M", "main"], cwd=rig.root)
    pid, = client.app.state.active
    with Session(rig.engine) as session, session.begin():
        session.add(db.Integration(project_id=pid, kind="merge", target="main", target_before="a",
                                   merge_commit="b", members=[], state="merged"))
    return pid, f"/api/projects/{pid}/activation"


def levels(rig, pid):
    with Session(rig.engine) as session:
        return sorted(r.level for r in session.query(db.Activation).filter_by(project_id=pid))


def refused(response, expected):
    body = response.json()["detail"]
    assert response.status_code == 409 and body["code"] == "not_next_level" and body["expected_level"] == expected
    assert str(expected) in body["detail"]


@pytest.mark.slow
def test_activation_accepts_only_the_next_level_once(rig):
    with rig.client(Fake()) as client:
        pid, url = ready(rig, client)
        refused(client.post(url, json={"level": 3}), 1)
        assert client.post(url, json={"level": 1}).status_code == 201
        refused(client.post(url, json={"level": 1}), 2)
        refused(client.post(url, json={"level": 3}), 2)
        assert client.post(url, json={"level": 2}).status_code == 201
        refused(client.post(url, json={"level": 1}), 3)
        refused(client.post(url, json={"level": 2}), 3)
        assert levels(rig, pid) == [1, 2]


@pytest.mark.slow
def test_concurrent_duplicate_activation_leaves_one_row(rig, monkeypatch):
    original = readiness.next_level

    def racing(session, project_id):
        level = original(session, project_id)
        if level == 1:
            with Session(rig.engine) as other, other.begin():
                other.add(db.Activation(project_id=project_id, level=1, settings_hash="x", approved_by="rival"))
        return level

    with rig.client(Fake()) as client:
        pid, url = ready(rig, client)
        monkeypatch.setattr(readiness, "next_level", racing)
        refused(client.post(url, json={"level": 1}), 2)
        assert levels(rig, pid) == [1]
        with pytest.raises(IntegrityError), Session(rig.engine) as session, session.begin():
            session.add(db.Activation(project_id=pid, level=1, settings_hash="y", approved_by="z"))


def test_activation_unique_migration_keeps_earliest_row(empty_engine):
    engine = empty_engine
    config = Config(str(db.ROOT / "alembic.ini"))
    config.attributes["engine"] = engine
    command.upgrade(config, "n600")
    stamp = "2026-01-0{}T00:00:00"
    with engine.begin() as conn:
        conn.exec_driver_sql("INSERT INTO projects (id, created_at, updated_at, name, path, is_default) "
                             "VALUES ('p', '2026-01-01', '2026-01-01', 'p', 'p', 0)")
        for row_id, level, day in (("a1", 1, 3), ("z1", 1, 1), ("m1", 1, 2), ("b2", 2, 2), ("a2", 2, 2)):
            conn.exec_driver_sql(
                "INSERT INTO activations (id, created_at, updated_at, project_id, level, settings_hash, approved_by) "
                f"VALUES ('{row_id}', '{stamp.format(day)}', '{stamp.format(day)}', 'p', {level}, 'h', 'a')")
    command.upgrade(config, "head")
    with engine.connect() as conn:
        assert [r[0] for r in conn.exec_driver_sql("SELECT id FROM activations ORDER BY id")] == ["a2", "z1"]
    indexes = {i["name"]: i for i in inspect(engine).get_indexes("activations")}
    assert indexes["uq_activations_project_level"]["unique"] and "ix_activations_project_level" not in indexes
    with pytest.raises(IntegrityError), engine.begin() as conn:
        conn.exec_driver_sql(
            "INSERT INTO activations (id, created_at, updated_at, project_id, level, settings_hash, approved_by) "
            "VALUES ('dup', '2026-01-09', '2026-01-09', 'p', 1, 'h', 'a')")
    command.downgrade(config, "n600")
    indexes = {i["name"]: i for i in inspect(engine).get_indexes("activations")}
    assert "uq_activations_project_level" not in indexes and not indexes["ix_activations_project_level"]["unique"]
    command.downgrade(config, "base")
