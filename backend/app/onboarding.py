"""Operator-only registrations and versioned approved sources."""
import json
import os
import re
import tempfile
from collections import Counter
from pathlib import Path
from typing import Literal

from pydantic import Field, StrictBool
from sqlalchemy import select

from . import database as db, projects
from .knowledge import Index, SENSITIVE, read_document
from .planning import Strict, Label
from .plans import digest
from .policy import checked
from .secretscan import find_secret


class Registration(Strict):
    name: Label
    folder: str = Field(pattern=r"^[a-zA-Z0-9][a-zA-Z0-9 _.-]{0,79}$")
    mode: Literal["create", "register"]
    marker: Label = "README.md"
    confirmed: StrictBool


def register(session, state, data):
    parent = checked(Path(os.environ.get("VF_PROJECTS_PARENT", "")))
    root = parent / data.folder
    if (not data.confirmed or os.path.isreserved(data.folder) or data.folder.endswith(".")
            or find_secret(data.name) or find_secret(data.folder) or find_secret(data.marker)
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
    spec = projects.ProjectSpec(root=root, name=data.name, marker=None if create else data.marker)
    if create:
        root.mkdir()
    projects.verify_root(spec)
    row = db.Project(name=spec.name, path=str(root), is_default=False)
    session.add(row)
    session.flush()
    catalog = json.loads(raw)
    catalog.append(dict(name=spec.name, root=str(root), marker=spec.marker))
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
    return {"id": pid}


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
