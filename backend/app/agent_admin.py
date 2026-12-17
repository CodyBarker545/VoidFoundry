"""Read-only agent management: registry, profile revision history, project team versions.

Nothing here writes. Authority fields (what an agent may do) are marked so the UI shows them
read-only; prompt text is never returned, only its length and hash."""
import re
from hashlib import sha256
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy import select
from sqlalchemy.orm import Session

from . import database as db
from .chat import guard
from .plans import digest
from .secretscan import find_secret

LIMIT = 200
# Fields of an agent configuration that decide what the agent may do or how it is run.
AUTHORITY = ("provider", "model", "tools", "scope", "access", "approval", "corrections", "timeout",
             "enabled", "knowledge")
# Fields holding prompt text: shown as length and hash only.
PROMPT = {"instructions", "mission", "prompt", "addendum", "responsibilities"}
SHORT = 80
SECRET_NAME = re.compile(r"token|key|secret|password|passwd|credential", re.I)  # as frontend settings/redact.ts
# Approvals carry no identity column: the app has one local operator behind the guard.
OPERATOR = "local-operator"
Bound = Annotated[int, Query(ge=1, le=LIMIT)]


def text_hash(value: str) -> str:
    return sha256(value.encode()).hexdigest()


def safe(name: str, value):
    """A comparable, display-safe form of one field value."""
    if SECRET_NAME.search(name):
        return "[redacted]"
    if isinstance(value, str) and (name in PROMPT or len(value) > SHORT):
        return dict(length=len(value), sha256=text_hash(value))
    if isinstance(value, str) and find_secret(value):
        return "[redacted]"
    if isinstance(value, (dict, list)):
        return dict(length=len(value), sha256=digest(value))
    return value


def summarize(before: dict | None, after: dict) -> list[dict]:
    """Field-level changes against the previous revision."""
    if before is None:
        return [dict(field=k, change="added", after=safe(k, v)) for k, v in sorted(after.items())]
    result = []
    for key in sorted(before.keys() | after.keys()):
        old, new = before.get(key), after.get(key)
        if key not in after:
            result.append(dict(field=key, change="removed", before=safe(key, old)))
        elif key not in before:
            result.append(dict(field=key, change="added", after=safe(key, new)))
        elif old != new:
            result.append(dict(field=key, change="changed", before=safe(key, old), after=safe(key, new)))
    return result


def authority(settings: dict) -> list[dict]:
    return [dict(field=k, value=safe(k, settings[k]), authority=True) for k in AUTHORITY if k in settings]


def router(engine):
    api = APIRouter(dependencies=[Depends(guard)])

    def latest_profile(s, role):
        return s.scalar(select(db.ProfileRevision).filter_by(role=role).order_by(
            db.ProfileRevision.created_at.desc(), db.ProfileRevision.id.desc()).limit(1))

    @api.get("/api/agents")
    def agents(limit: Bound = LIMIT):
        with Session(engine) as s:
            rows = list(s.scalars(select(db.Agent).order_by(db.Agent.role).limit(limit)))
            roles = []
            for agent in rows:
                config = s.scalar(select(db.Config).filter_by(agent_id=agent.id).order_by(
                    db.Config.created_at.desc(), db.Config.id.desc()).limit(1))
                settings = config.settings if config else {}
                profile = latest_profile(s, agent.role)
                roles.append(dict(
                    role=agent.role, name=settings.get("name", agent.role),
                    description=settings.get("description", ""),
                    preference=dict(provider=settings.get("provider"), model=settings.get("model"),
                                    source="agent_configurations"),
                    configuration=dict(id=config.id, hash=digest(settings)) if config else None,
                    profile=dict(id=profile.id, hash=profile.fingerprint) if profile else None,
                    instructions=safe("instructions", settings.get("instructions", "")),
                    fields=authority(settings)))
            return dict(agents=roles, read_only=True)

    @api.get("/api/agents/{role}/revisions")
    def revisions(role: str, limit: Bound = LIMIT):
        with Session(engine) as s:
            known = s.scalar(select(db.Agent.id).filter_by(role=role))
            rows = list(s.scalars(select(db.ProfileRevision).filter_by(role=role).order_by(
                db.ProfileRevision.created_at.desc(), db.ProfileRevision.id.desc()).limit(limit + 1)))
            if known is None and not rows:
                raise HTTPException(404)
            items = [dict(id=row.id, created_at=row.created_at.isoformat(), hash=row.fingerprint,
                          created_by="operator seed (backend/profiles.json)",
                          changes=summarize(rows[i + 1].body if i + 1 < len(rows) else None, row.body))
                     for i, row in enumerate(rows[:limit])]
            return dict(role=role, revisions=items, read_only=True)

    @api.get("/api/projects/{project_id}/team/versions")
    def team_versions(project_id: str, limit: Bound = LIMIT):
        with Session(engine) as s:
            if s.get(db.Project, project_id) is None:
                raise HTTPException(404)
            rows = list(s.scalars(select(db.TeamVersion).filter_by(project_id=project_id).order_by(
                db.TeamVersion.version.desc()).limit(limit)))
            decisions = list(s.scalars(select(db.ConfigurationApproval).filter_by(
                project_id=project_id, target="team").order_by(db.ConfigurationApproval.created_at)))
            by_print = {d.fingerprint: d for d in decisions}
            states, current = {}, None
            for row in rows:  # newest first
                decision = by_print.get(digest([project_id, "team", row.body, row.fingerprints]))
                states[row.version] = decision
                if current is None and decision and decision.decision == "approved":
                    current = row.version
            items = []
            for row in rows:
                decision = states[row.version]
                if decision and decision.decision == "rejected":
                    status = "rejected"
                elif row.version == current:
                    status = "current"
                elif current is None or row.version > current:
                    status = "proposed"
                else:
                    status = "superseded"
                members = [dict(role=m.get("key"), preference=m.get("preference"))
                           for m in row.body.get("items", ())]
                items.append(dict(version=row.version, created_at=row.created_at.isoformat(), status=status,
                                  decided_by=OPERATOR if decision else None,
                                  decided_at=decision.created_at.isoformat() if decision else None, members=members, changes=sorted(row.changes or ())))
            return dict(project_id=project_id, versions=items,
                        proposals=[i for i in items if i["status"] == "proposed"], read_only=True)

    return api
