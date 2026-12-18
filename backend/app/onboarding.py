"""Operator-only registrations and versioned approved sources."""
import hashlib
import json
import os
import re
import tempfile
from collections import Counter
from pathlib import Path, PureWindowsPath
from typing import Literal

from pydantic import Field, StrictBool
from sqlalchemy import select

from . import database as db, projects
from .knowledge import Index, SENSITIVE, read_document
from .planning import Strict, Label
from .plans import digest
from .policy import checked
from .secretscan import find_secret


TEMPLATE_MAX = 65536
TEMPLATES = Path(__file__).resolve().parent.parent / "templates"
# Non-authority spec fields a template may set. Everything else is refused, and the fields that
# would grant permissions or execution are named so the error is unambiguous.
TEMPLATE_FIELDS = {"marker", "description", "technologies", "sections", "specialties", "execution"}
TEMPLATE_EXECUTION = {"max_files", "max_file_bytes", "max_prompt_chars", "timeout", "max_attempts"}
AUTHORITY = {"permissions", "providers", "agent_execution", "best_of_two", "roles", "role_write",
             "path_classes", "agent_bindings", "allow_full_access", "mode_ceiling", "task_mode",
             "validation", "assets", "preferences", "profiles", "execution_enabled", "apply_changes"}


class Template(Strict):
    name: str = Field(pattern=r"^[a-z][a-z0-9-]{0,39}$")
    description: str = Field(min_length=1, max_length=300)
    sets: dict


def refuse_authority(sets):
    unknown = set(sets) - TEMPLATE_FIELDS
    nested = set(sets.get("execution") or {}) - TEMPLATE_EXECUTION
    if unknown or nested:
        bad = sorted(unknown | nested)
        kind = "authority" if set(bad) & AUTHORITY else "unsupported"
        raise ValueError(f"template sets {kind} field(s): {', '.join(bad)}")


def relative_path(value):
    """Same rules as projects.verify_root sections and policy.checked: relative, inside the repo."""
    if not isinstance(value, str):
        raise ValueError("template path must be a string")
    name = PureWindowsPath(value)
    if (not value.strip("./\\") or name.anchor or name.drive
            or ".." in name.parts or "\0" in value or find_secret(value)):
        raise ValueError(f"template path is not a plain relative path: {value!r}")


def read_template(path):
    with Path(path).open("rb") as f:
        raw = f.read(TEMPLATE_MAX + 1)
    if len(raw) > TEMPLATE_MAX:
        raise ValueError("template file too large")
    template = Template.model_validate_json(raw)
    if template.name != Path(path).stem:
        raise ValueError("template name must match its file name")
    refuse_authority(template.sets)
    for value in (*template.sets.get("sections", ()), *([template.sets["marker"]] if "marker" in template.sets else [])):
        relative_path(value)
    # The real models decide validity; a probe spec must build from the defaults.
    projects.ProjectSpec(root=Path("."), name="probe", **{**dict(marker=None), **template.sets})
    return template, hashlib.sha256(raw).hexdigest()


def templates():
    return {t.name: (t, h) for t, h in (read_template(p) for p in sorted(TEMPLATES.glob("*.json")))}


def describe_templates():
    return [dict(name=t.name, description=t.description, sets=t.sets, hash=h) for t, h in templates().values()]


class Registration(Strict):
    name: Label
    folder: str = Field(pattern=r"^[a-zA-Z0-9][a-zA-Z0-9 _.-]{0,79}$")
    mode: Literal["create", "register"]
    marker: Label | None = None
    template: str | None = Field(default=None, pattern=r"^[a-z][a-z0-9-]{0,39}$")
    confirmed: StrictBool


def register(session, state, data):
    parent = checked(Path(os.environ.get("VF_PROJECTS_PARENT", "")))
    root = parent / data.folder
    if (not data.confirmed or os.path.isreserved(data.folder) or data.folder.endswith(".")
            or find_secret(data.name) or find_secret(data.folder) or find_secret(data.marker or "")
            or parent != parent.resolve(strict=True)):
        raise ValueError("invalid registration")
    path = projects.catalog_path()
    raw = path.read_bytes()
    if projects.catalog() != state.projects:
        raise ValueError("catalog changed")
    reserved = [projects.ROOT, projects.WORKSPACES, *(Path(p) for p in session.scalars(select(db.Project.path)))]
    if any(projects.overlaps(root, p) for p in reserved) or any(
            p.name.casefold() == data.name.casefold() for p in state.projects):
        raise ValueError("project conflict")
    create = data.mode == "create"
    chosen = None
    if data.template is not None:
        chosen = templates().get(data.template)
        if chosen is None:
            raise ValueError("unknown template")
    defaults = dict(chosen[0].sets) if chosen else {}
    marker = data.marker or defaults.pop("marker", None) or "README.md"
    defaults.pop("marker", None)
    if find_secret(marker):
        raise ValueError("invalid registration")
    spec = projects.ProjectSpec(root=root, name=data.name, marker=None if create else marker, **defaults)
    if create:
        root.mkdir()
    projects.verify_root(spec)
    row = db.Project(name=spec.name, path=str(root), is_default=False)
    session.add(row)
    session.flush()
    catalog = json.loads(raw)
    catalog.append(dict(name=spec.name, root=str(root), marker=spec.marker,
                        **spec.model_dump(mode="json", include=set(defaults))))
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as tmp:
        tmp.write(json.dumps(catalog, indent=2).encode() + b"\n")
    try:
        if path.read_bytes() != raw:
            raise ValueError("catalog changed")
        os.replace(tmp.name, path)
    finally:
        Path(tmp.name).unlink(missing_ok=True)
    pid = row.id
    session.commit()
    state.active[pid] = spec
    state.indexes[pid] = index_for(session, pid, spec)
    state.projects = [*state.projects, spec]
    # The catalog model forbids extra fields and the project table has no column for it, so the
    # template origin is reported here but not stored (it would need a migration).
    return {"id": pid, **({"template": chosen[0].name, "template_hash": chosen[1]} if chosen else {})}


def index_for(session, pid, spec):
    cache = f"{session.get_bind().url.database}.{digest(pid)}.fts"
    index = Index(spec, cache)
    docs = session.scalars(select(db.ProjectDocument).filter_by(project_id=pid).order_by(db.ProjectDocument.version))
    for doc in docs:
        index.approve(doc.source, doc.body)
    return index


class Document(Strict):
    kind: Literal["upload", "repository", "concept"]
    name: str = Field(default="concept.txt", min_length=1, max_length=220)
    text: str | None = Field(default=None, min_length=1, max_length=65536)
    approved: StrictBool


def store_document(session, pid, index, data):
    if not data.approved or SENSITIVE.search(data.name) or find_secret(data.name) or "#" in data.name:
        raise ValueError("unapproved source")
    source = data.name
    if data.kind == "repository":
        if data.text is not None or not read_document(projects.verify_root(index.spec), source):
            raise ValueError("invalid repository source")
    else:
        if not data.text or "\0" in data.text or SENSITIVE.search(data.text) or find_secret(data.text):
            raise ValueError("invalid content")
        if not re.fullmatch(r"[\w -][\w .-]{0,119}\.(md|txt)", source, re.I):
            raise ValueError("invalid file name")
        source = "concept:brief.txt" if data.kind == "concept" else "upload:" + source
    if source not in index.authority and len(index.authority) >= 64:
        raise ValueError("source limit reached")
    last = session.scalar(select(db.ProjectDocument.version).filter_by(
        project_id=pid, source=source).order_by(db.ProjectDocument.version.desc()))
    session.add(db.ProjectDocument(project_id=pid, source=source, body=data.text, version=(last or 0) + 1))
    for record in session.scalars(select(db.KnowledgeSection).filter_by(project_id=pid)):
        if record.anchor.startswith(source + "#"):
            record.stale = True
    return source


def refresh(session, pid, index):
    """Stable heading anchors. Missing sections keep stale records for old citations."""
    records = {r.anchor: r for r in session.scalars(select(db.KnowledgeSection).filter_by(project_id=pid))}
    counts = Counter()
    sections = {}
    for row in index.snapshot():
        source = row["source"]
        heading = row["heading"] if row["body"].startswith("#") else "intro"
        anchor = source + "#" + re.sub(r"[^\w-]+", "-", heading).strip("-")[:90]
        counts[anchor] += 1
        anchor += "-" + str(counts[anchor])
        body = row["body"].strip()
        for offset in range(0, len(body), 3000):
            key = f"{anchor}.{offset // 3000}"
            part = body[offset:offset + 3000]
            record = records.pop(key, None)
            if record is None:
                record = db.KnowledgeSection(project_id=pid, anchor=key)
                session.add(record)
            record.digest = digest(part)
            record.stale = record.analyzed != record.digest
            sections[key + "@" + record.digest] = (record, part, index.authority[source])
    for record in records.values():
        record.stale = True
    session.flush()
    return sections
