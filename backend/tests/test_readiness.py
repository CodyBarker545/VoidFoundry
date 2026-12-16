import pytest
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
        assert client.post(url + "/activation", json={"level": 2}).json()["detail"]["code"] == "previous_level"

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
