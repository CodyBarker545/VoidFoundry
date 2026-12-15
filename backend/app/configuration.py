"""Version and approve project proposals using plan keys, patches and upstream hashes."""
from typing import Literal

from fastapi import HTTPException
from pydantic import Field
from sqlalchemy import select

from . import database as db, roadmaps
from .planning import Strict, Key
from .plans import digest, patch_items, store_version, fingerprint_state
from .requirements import Requirement, Requirements, Question, RequirementId
from .roadmaps import Roadmap, Item
from .teams import Team, Member
from .secretscan import find_secret

Part = Literal["requirements", "team", "roadmap"]
TABLES = {"requirements": (db.RequirementVersion, Requirements, db.RequirementSet),
          "roadmap": (db.RoadmapVersion, Roadmap, db.Roadmap),
          "team": (db.TeamVersion, Team, None)}


class Edit(Strict):
    part: Part
    version: int = Field(ge=0)
    upsert: tuple[Requirement | Member | Item, ...] = Field(default=(), max_length=128)
    remove: tuple[Key | RequirementId, ...] = Field(default=(), max_length=128)
    questions: tuple[Question, ...] | None = Field(default=None, max_length=64)
    recommendation: str | None = Field(default=None, min_length=1, max_length=400)


class Decision(Strict):
    target: Literal["requirements", "team", "roadmap", "configuration"]
    fingerprint: str = Field(pattern=r"^[a-f0-9]{64}$")
    decision: Literal["approved", "rejected"]


def versions(pid, table):
    return select(table).filter_by(project_id=pid).order_by(table.version.desc())


def current(s, pid, part):
    table, schema, _ = TABLES[part]
    row = s.scalar(versions(pid, table).limit(1))
    return row, schema.model_validate(row.body) if row else None


def edit(s, pid, data, profiles, spec, citations):
    row, prior = current(s, pid, data.part)
    if data.version != (row.version if row else 0):
        raise HTTPException(409, "Proposal changed. Refresh before editing.")
    body = prior.model_dump() if prior else {}
    updated = patch_items(prior.items if prior else (), data.upsert, data.remove)
    body["items"] = tuple(updated.values())
    if data.questions is not None:
        body["questions"] = data.questions
    if data.recommendation is not None:
        body["recommendation"] = data.recommendation
    parsed = TABLES[data.part][1].model_validate(body)
    if isinstance(parsed, Requirements):
        if any(i.citation not in citations and i.status != "superseded" for i in data.upsert):
            raise ValueError("unverified citation")
        _, roadmap = current(s, pid, "roadmap")
        if roadmap and any(set(i.requirements) - updated.keys() for i in roadmap.items):
            raise ValueError("remove roadmap references first")
    save(s, pid, data.part, parsed, profiles, spec)


def save(s, pid, part, body, profiles, spec):
    table, schema, head = TABLES[part]
    if not isinstance(body, schema) or find_secret(body.model_dump_json()):
        raise ValueError("invalid proposal")
    row, _ = current(s, pid, part)
    if isinstance(body, Team):
        if any(i.key not in profiles or i.key in spec.excluded_roles for i in body.items):
            raise ValueError("unknown or excluded role")
        hashes = {i.key: digest([i.model_dump(), profiles[i.key].version]) for i in body.items}
        hashes.update({"profile:" + i.key: profiles[i.key].version for i in body.items})
    elif isinstance(body, Roadmap):
        requirements, _ = current(s, pid, "requirements")
        if not requirements or any(set(i.requirements) - requirements.fingerprints.keys() for i in body.items):
            raise ValueError("unknown requirement")
        hashes = body.fingerprints(requirements.fingerprints)
    else:
        hashes = {i.key: digest(i.model_dump()) for i in body.items}
    data = body.model_dump(mode="json")
    old = row.fingerprints if row else {}
    if row and data == row.body and hashes == old:
        return row
    changes = sorted(k for k in old.keys() | hashes.keys()
                     if not k.startswith("profile:") and old.get(k) != hashes.get(k))
    parent = None
    if head:
        parent = s.scalar(select(head).filter_by(project_id=pid))
        if not parent:
            parent = head(project_id=pid)
            s.add(parent)
    new = store_version(s, table, parent, body, changes, previous=row.version if row else 0,
                        project_id=pid, fingerprints=hashes)
    if isinstance(body, Roadmap):
        for i in body.items:
            for req in i.requirements:
                s.add(db.TraceLink(project_id=pid, roadmap_version=new.id, item=i.key, requirement=req))
        if row:
            for link in s.scalars(select(db.TraceLink).filter_by(project_id=pid, roadmap_version=row.id)
                                  .where(db.TraceLink.task.is_not(None))):
                if link.item in hashes:
                    s.add(db.TraceLink(project_id=pid, roadmap_version=new.id, item=link.item,
                                       plan_version=link.plan_version, task=link.task))
    return new


def plans(s, pid):
    return s.scalars(select(db.PlanVersion).join(db.Plan).where(
        db.Plan.project_id == pid, db.Plan.current_version == db.PlanVersion.version)).all()


def trace(s, pid, data):
    row, _ = current(s, pid, "roadmap")
    if not row or data.item not in row.fingerprints or not any(
        p.id == data.plan_version and data.task in {t["key"] for t in p.body["tasks"]} for p in plans(s, pid)
    ):
        raise ValueError("invalid trace")
    if not s.scalar(select(db.TraceLink).filter_by(project_id=pid, roadmap_version=row.id, **data.model_dump())):
        s.add(db.TraceLink(project_id=pid, roadmap_version=row.id, **data.model_dump()))


def carry_traces(s, pid, version):
    """A surviving plan key keeps its links. Removed keys never transfer."""
    if version.version <= 1:
        return
    previous = s.scalar(select(db.PlanVersion.id).filter_by(
        plan_id=version.plan_id, version=version.version - 1))
    roadmap, _ = current(s, pid, "roadmap")
    if roadmap and previous:
        keys = {t["key"] for t in version.body["tasks"]}
        for link in s.scalars(select(db.TraceLink).filter_by(
                project_id=pid, roadmap_version=roadmap.id, plan_version=previous)):
            if link.task in keys:
                s.add(db.TraceLink(project_id=pid, roadmap_version=roadmap.id, item=link.item,
                                   plan_version=version.id, task=link.task))


def impact(s, pid, row, body, req):
    if not row:
        return [], [], []
    hashes = body.fingerprints(req.fingerprints)
    affected = sorted(k for k in hashes if hashes[k] != row.fingerprints[k])
    links = s.scalars(select(db.TraceLink).filter_by(project_id=pid, roadmap_version=row.id)
                      .where(db.TraceLink.task.is_not(None))).all()
    tasks = []
    active = plans(s, pid)
    links = [link for link in links if link.plan_version in {p.id for p in active}]
    for p in active:
        direct = [link.task for link in links if link.plan_version == p.id and link.item in affected]
        tasks.extend([dict(plan_version=p.id, task=k) for k in roadmaps.affected_tasks(p.body["tasks"], direct)])
    return affected, tasks, [dict(item=l.item, plan_version=l.plan_version, task=l.task) for l in links]


def review(s, pid, profiles, excluded=()):
    parts, fingerprints = {}, {}
    decisions = {r.target: r for r in s.scalars(select(db.ConfigurationApproval).filter_by(
        project_id=pid).order_by(db.ConfigurationApproval.created_at))}
    req, requirements = current(s, pid, "requirements")
    roadmap, body = current(s, pid, "roadmap")
    affected, tasks, links = impact(s, pid, roadmap, body, req)
    stale = set()
    uncovered = set()
    if requirements:
        if body:
            uncovered = {i.key for i in requirements.items if i.status != "superseded"} - {
                r for item in body.items for r in item.requirements}
        fresh = {r.anchor + "@" + r.digest for r in s.scalars(select(db.KnowledgeSection).filter_by(
            project_id=pid, stale=False))}
        stale = {i.key for i in requirements.items if i.citation not in fresh and i.status != "superseded"}
    for name, (table, _, _) in TABLES.items():
        row, parsed = current(s, pid, name)
        if not row:
            continue
        if name == "requirements":
            outdated = bool(stale)
        elif name == "roadmap":
            outdated = bool(affected or uncovered or stale)
        else:
            outdated = any(i.key in excluded or i.key not in profiles or
                           digest([i.model_dump(), profiles[i.key].version]) != row.fingerprints[i.key]
                           for i in parsed.items)
        fp = digest([pid, name, row.body, row.fingerprints])
        fingerprints[name] = fp
        parts[name] = dict(version=row.version, body=row.body, fingerprint=fp, outdated=outdated,
                           history=[dict(version=v.version, changes=v.changes, body=v.body)
                                    for v in s.scalars(versions(pid, table).limit(20))])
    if len(parts) == 3:
        parts["configuration"] = dict(fingerprint=digest(fingerprints),
                                      outdated=any(p["outdated"] for p in parts.values()))
    for name, part in parts.items():
        last = decisions.get(name)
        state = fingerprint_state(part["fingerprint"], [last.fingerprint] if last else [])
        part["state"] = "invalidated" if part["outdated"] else last.decision if state == "approved" else state
    if "configuration" in parts and any(parts[k]["state"] != "approved" for k in TABLES):
        parts["configuration"]["state"] = "pending"
    return dict(parts=parts, affected=affected, affected_tasks=tasks, links=links,
                uncovered=sorted(uncovered), stale=sorted(stale))


def references(s, pid):
    """Bounded structured context, explicitly labelled as data."""
    result = []
    for part in ("requirements", "roadmap"):
        row, body = current(s, pid, part)
        if row:
            for item in body.items[:12]:
                if part == "requirements":
                    result.append([item.key, item.status, item.summary[:100]])
                else:
                    result.append([item.key, item.title, item.requirements[:4]])
    return result


def decide(s, pid, profiles, data, excluded=()):
    parts = review(s, pid, profiles, excluded)["parts"]
    part = parts.get(data.target)
    if not part or part["fingerprint"] != data.fingerprint or part["outdated"]:
        raise HTTPException(409, "Stale proposal")
    if data.target == "configuration" and any(parts[k]["state"] != "approved" for k in TABLES):
        raise HTTPException(409, "Approve each part first")
    s.add(db.ConfigurationApproval(project_id=pid, **data.model_dump()))
