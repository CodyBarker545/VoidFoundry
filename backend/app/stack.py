"""Bounded inventory. Only fixed metadata labels leave the scanner."""
import re
from itertools import islice

from .knowledge import SENSITIVE
from .policy import checked
from .projects import verify_root
from .secretscan import find_secret

MANIFESTS = {"project.godot": "Godot", "pyproject.toml": "Python", "package.json": "Node",
             "cargo.toml": "Rust", "go.mod": "Go", "pom.xml": "Java", "requirements.txt": "Python"}
FOLDERS = {"src": "source", "tests": "tests", "test": "tests", "frontend": "client",
           "backend": "server", "assets": "assets", "docs": "documentation", "scenes": "scenes"}


def detect(spec):
    root = verify_root(spec)
    stack, folders, tests = set(), set(), set()
    count = 0
    pending = [(root, 0)]
    while pending and count < 1500:
        directory, depth = pending.pop(0)
        for entry in islice(directory.iterdir(), 1500 - count):
            count += 1
            name = entry.name.lower()
            if name.startswith(".") or name in {"node_modules", "bin", "obj", "dist", "vendor", "artifacts"}:
                continue
            try:
                path = checked(root, str(entry.relative_to(root)))
                if path.is_dir():
                    if depth < 3 and not (path / ".git").exists():
                        pending.append((path, depth + 1))
                        if name in FOLDERS:
                            folders.add(FOLDERS[name])
                    continue
                label = ".NET" if name.endswith(".csproj") else MANIFESTS.get(name)
                if not label or not path.is_file() or path.stat().st_nlink != 1:
                    continue
                stack.add(label)
                with path.open("rb") as stream:
                    text = stream.read(65536).decode("utf-8")
                if SENSITIVE.search(text) or find_secret(text):
                    continue
                for tag in ("React", "Vue", "Django", "FastAPI", "pytest", "Vitest", "Jest", "xUnit", "NUnit"):
                    if re.search(r"\b" + tag + r"\b", text, re.I):
                        (tests if tag in ("pytest", "Vitest", "Jest", "xUnit", "NUnit") else stack).add(tag)
            except (OSError, UnicodeError):
                continue
    return dict(stack=sorted(stack), folders=sorted(folders), tests=sorted(tests), entries=count)


def advice(kind, inventory, items):
    game = kind == "game"
    tools = ["Godot editor", "Blender integration"] if game else (
        ["OpenAPI integration", "Browser developer tools"] if kind == "analytics" else ["Git", "CI integration"])
    risks = [i.key for i in items if i.category in ("constraint", "nonfunctional") or i.status == "unresolved"]
    return dict(size="large" if len(items) > 40 or inventory["entries"] >= 1000 else
                "medium" if len(items) > 10 or inventory["entries"] > 100 else "small",
                disciplines=sorted({i.category for i in items}), risks=risks, tools=tools,
                validation=inventory["tests"] + ["Independent review",
                    "Scene smoke and frame pacing" if game else "Contract and regression tests"])
