import pytest
from backend.app.projects import ProjectSpec
from backend.onboard import discover


def test_discovery_is_metadata_only(tmp_path, monkeypatch):
    monkeypatch.setattr("backend.app.projects.WORKSPACES", tmp_path.parent / "reserved")
    for filename in ("AGENTS.md", "docs/roadmap.md", "docs/nested/secret.md",
                     "docs/nested/.git/HEAD", ".git/HEAD", "node_modules/test.md",
                     "package.json", "asset_registry.json", ".env.md"):
        file = tmp_path / filename
        file.parent.mkdir(exist_ok=True, parents=True)
        file.write_text("untrusted text")
    spec = ProjectSpec(name="example", root=tmp_path, marker="AGENTS.md")
    assert discover(spec, []) == {
        "instructions": ["AGENTS.md"], "documentation": ["docs/roadmap.md"],
        "build_and_test": ["package.json"], "assets": ["asset_registry.json"],
    }
    with pytest.raises(PermissionError):
        discover(spec, [spec])
