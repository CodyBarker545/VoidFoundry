"""Read-only discovery for an operator-selected checkout. Print names only."""
import argparse
import json
from pathlib import Path

from .app.projects import ProjectSpec, catalog, overlaps, section_names, verify_root
from .app.policy import checked

MANIFESTS = {
    "package.json", "pyproject.toml", "requirements.txt", "project.godot",
    "cargo.toml", "go.mod", "pom.xml", "cmakelists.txt", "makefile",
    "pytest.ini", "tox.ini", "vite.config.ts", "vitest.config.ts", "tsconfig.json",
}


def discover(spec: ProjectSpec, existing):
    root = verify_root(spec)
    if any(overlaps(root, item.root) for item in existing):
        raise PermissionError("already registered or overlapping")
    sections = []
    for entry in root.iterdir():
        if entry.name.startswith(".") or entry.name.lower() in {
            "node_modules", "bin", "obj", "__pycache__", "dist", "artifacts", "vendor"
        }:
            continue
        try:
            path = checked(root, entry.name)
            if not (path / ".git").exists():
                sections.append(entry.name)
        except OSError:
            continue
        if len(sections) > 1000:
            raise ValueError("too many top-level entries")
    found = {"instructions": [], "documentation": [], "build_and_test": [], "assets": []}
    for count, name in enumerate(section_names(spec.model_copy(update={"sections": tuple(sections)}))):
        if count >= 20000:
            raise ValueError("scan limit reached")
        filename = Path(name).name.casefold()
        if filename in {"agents.md", "claude.md"}:
            group = "instructions"
        elif filename.endswith(".md") or filename.startswith("readme"):
            group = "documentation"
        elif filename in MANIFESTS or filename.endswith((".sln", ".csproj", ".slnx")):
            group = "build_and_test"
        elif "asset" in filename and "registr" in filename:
            group = "assets"
        else:
            continue
        found[group].append(Path(name).as_posix())
    return {key: sorted(values) for key, values in found.items()}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("root", type=Path)
    parser.add_argument("marker")
    parser.add_argument("name")
    args = parser.parse_args()
    spec = ProjectSpec(**vars(args))
    print(json.dumps({"discovered": discover(spec, catalog()),
                      "candidate": spec.model_dump(mode="json")}, indent=2))


if __name__ == "__main__":
    main()
