"""Onboarding templates: non-authority defaults only. Synthetic folders, no provider service."""
import json

import pytest

from backend.app import onboarding
from backend.tests.test_intelligence import Script, fixture, post  # noqa: F401  (shared synthetic fixture)


def make_repo(root, marker="README.md"):
    other = root.parent / "existing"
    (other / ".git").mkdir(parents=True)
    (other / marker).touch()
    return other


def test_templates_load_and_validate():
    found = onboarding.templates()
    assert {"python-library", "web-frontend", "godot-game"} <= set(found)
    for template, digest in found.values():
        assert len(digest) == 64 and not set(template.sets) & onboarding.AUTHORITY


@pytest.mark.parametrize("sets", [
    {"permissions": {"conversation": True}},
    {"execution": {"best_of_two": True}},
    {"execution": {"role_write": {}}},
    {"permissions": {"providers": ["claude"]}},
    {"validation": {"profile": {}}},
])
def test_authority_template_rejected(tmp_path, sets):
    path = tmp_path / "bad.json"
    path.write_text(json.dumps(dict(name="bad", description="x", sets=sets)))
    with pytest.raises(ValueError, match="authority field"):
        onboarding.read_template(path)


def test_unsupported_and_invalid_values_rejected(tmp_path):
    path = tmp_path / "bad.json"
    path.write_text(json.dumps(dict(name="bad", description="x", sets={"nonsense": 1})))
    with pytest.raises(ValueError, match="unsupported"):
        onboarding.read_template(path)
    path.write_text(json.dumps(dict(name="bad", description="x", sets={"execution": {"max_files": 9999}})))
    with pytest.raises(ValueError):
        onboarding.read_template(path)


def test_register_applies_template_and_operator_wins(fixture):
    root, catalog, client = fixture
    other = make_repo(root, "pyproject.toml")
    with client(Script([])) as c:
        data = dict(name="New", folder="existing", confirmed=True, mode="register", template="python-library")
        result = post(c, "/api/projects/register", **data)
        assert result["template"] == "python-library" and len(result["template_hash"]) == 64
    row = json.loads(catalog.read_text())[-1]
    assert row["marker"] == "pyproject.toml" and "pytest" in row["technologies"]
    assert row["execution"]["max_files"] == 15
    assert "permissions" not in row and "validation" not in row
    (other.parent / "second" / ".git").mkdir(parents=True)
    (other.parent / "second" / "setup.py").touch()
    with client(Script([])) as c:
        post(c, "/api/projects/register", name="Two", folder="second", confirmed=True, mode="register",
             template="python-library", marker="setup.py")
    assert json.loads(catalog.read_text())[-1]["marker"] == "setup.py"


def test_unknown_template_and_no_template(fixture):
    root, catalog, client = fixture
    make_repo(root)
    with client(Script([])) as c:
        data = dict(name="New", folder="existing", confirmed=True, mode="register")
        assert c.post("/api/projects/register", json={**data, "template": "nope"}).status_code == 422
        assert c.post("/api/projects/register", json={**data, "template": "BAD name"}).status_code == 422
        assert "template" not in post(c, "/api/projects/register", **data)
    assert json.loads(catalog.read_text())[-1] == dict(name="New", root=str(root.parent / "existing"), marker="README.md")


def test_list_route_and_guard(fixture):
    _, _, client = fixture
    with client(Script([])) as c:
        listed = c.get("/api/projects/templates")
        assert listed.status_code == 200
        item = next(t for t in listed.json() if t["name"] == "godot-game")
        assert item["description"] and item["sets"]["marker"] == "project.godot" and len(item["hash"]) == 64
        assert c.get("/api/projects/templates", headers={"origin": "http://evil"}).status_code == 403


@pytest.mark.parametrize("sets", [
    {"sections": ["../x"]}, {"marker": "../x"}, {"sections": ["C:/x"]}, {"marker": "/etc/x"},
    {"sections": ["a/../../x"]}, {"marker": "ghp_" + "a" * 30},
])
def test_unsafe_paths_and_secret_markers_refused_at_load(tmp_path, sets):
    path = tmp_path / "bad.json"
    path.write_text(json.dumps(dict(name="bad", description="x", sets=sets)))
    with pytest.raises(ValueError, match="relative path"):
        onboarding.read_template(path)


def test_oversized_template_refused(tmp_path):
    path = tmp_path / "big.json"
    path.write_text(json.dumps(dict(name="big", description="x", sets={"description": "y" * 70000})))
    with pytest.raises(ValueError, match="too large"):
        onboarding.read_template(path)


def test_effective_secret_marker_refused(fixture):
    root, _, client = fixture
    make_repo(root)
    with client(Script([])) as c:
        data = dict(name="New", folder="existing", confirmed=True, mode="register", template="godot-game")
        assert c.post("/api/projects/register", json={**data, "marker": "ghp_" + "a" * 30}).status_code == 422


def test_template_name_traversal_is_422(fixture):
    root, _, client = fixture
    make_repo(root)
    with client(Script([])) as c:
        data = dict(name="New", folder="existing", confirmed=True, mode="register")
        assert c.post("/api/projects/register", json={**data, "template": "../x"}).status_code == 422


def test_list_route_malformed_template_is_422(fixture, tmp_path, monkeypatch):
    _, _, client = fixture
    broken = tmp_path / "templates"
    broken.mkdir()
    (broken / "bad.json").write_text("{not json")
    monkeypatch.setattr(onboarding, "TEMPLATES", broken)
    with client(Script([])) as c:
        r = c.get("/api/projects/templates")
        assert r.status_code == 422 and "template" in r.json()["detail"]
