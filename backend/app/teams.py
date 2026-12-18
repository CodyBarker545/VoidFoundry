import json
import re
from typing import Literal

from pydantic import Field, field_validator, model_validator
from sqlalchemy import select

from . import database as db
from .planning import Key, Strict
from .plans import digest
from .policy import ROOT
from .registry import screen


class Addendum(Strict):
    key: Key
    responsibilities: str = Field(default="", max_length=500)
    addendum: str = Field(default="", max_length=1000)
    _screen = field_validator("responsibilities", "addendum")(screen)


class Member(Addendum):
    preference: Literal["coding", "reviewing", "reasoning", "vision", "mock"] | None = None


class Team(Strict):
    items: tuple[Member, ...] = Field(min_length=1, max_length=32)

    @model_validator(mode="after")
    def roles(self):
        roles = {i.key for i in self.items}
        if len(roles) != len(self.items) or "orchestrator" not in roles:
            raise ValueError("invalid team")
        return self


def rules():
    return json.loads((ROOT / "backend/intelligence.json").read_text(encoding="utf8"))


def classify(stack, items):
    text = " ".join(i.summary.lower() for i in items)
    if "Godot" in stack or re.search(r"\b(game|gameplay|combat)\b", text):
        return "game"
    if re.search(r"\b(analytics|metrics|dashboards?|ingestion)\b", text):
        return "analytics"
    return "software"


def suggest(spec, stack, items):
    data = rules()
    active = [i for i in items if i.status != "superseded"]
    kind = classify(stack, active)
    roles = list(data["base"])
    for tag in [kind, *stack, *(i.category for i in active)]:
        roles.extend(data["roles"].get(tag, []))
    return kind, [role for role in dict.fromkeys(roles) if role not in spec.excluded_roles]


def impact(items, changed, kind):
    mapping = rules()["roles"]
    roles = {"engineering_lead"} if changed else set()
    for item in items:
        if item.key in changed:
            roles.update(mapping.get(item.category, []))
            if item.category == "functional":
                roles.update(mapping.get(kind, ["qa_engineer"]))
    return sorted(roles)


def approved_team_version(session, project_id) -> int | None:
    """Newest team version the operator approved (the same rule the team versions API shows as
    current), or None when no team version has been approved. Read only."""
    # The latest decision per fingerprint wins, as in the team versions API: a version approved
    # and later rejected does not count.
    latest = {d.fingerprint: d.decision for d in session.scalars(select(db.ConfigurationApproval).filter_by(
        project_id=project_id, target="team").order_by(db.ConfigurationApproval.created_at,
                                                       db.ConfigurationApproval.id))}
    for row in session.scalars(select(db.TeamVersion).filter_by(project_id=project_id).order_by(
            db.TeamVersion.version.desc())):
        if latest.get(digest([project_id, "team", row.body, row.fingerprints])) == "approved":
            return row.version
    return None
