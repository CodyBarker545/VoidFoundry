"""Provider candidates cannot assert human decisions."""
import re
from typing import Annotated, Literal

from pydantic import Field, StringConstraints, model_validator

from .planning import Label, Strict
from .plans import Line, patch_items

RequirementId = Annotated[str, StringConstraints(pattern=r"^R-[a-z0-9][a-z0-9_-]{0,60}$")]
Citation = Annotated[str, StringConstraints(max_length=640, pattern=r"^.+#.+@[0-9a-f]{64}$")]


class Candidate(Strict):
    key: RequirementId
    summary: Line
    category: Literal["functional", "nonfunctional", "creative", "technical", "constraint"]
    citation: Citation


class Requirement(Candidate):
    owner: Label = "operator"
    status: Literal["proposed", "confirmed", "unresolved", "superseded"] = "proposed"


class Question(Strict):
    kind: Literal["missing", "contradiction", "ambiguity", "decision"]
    question: Line
    references: tuple[RequirementId, ...] = Field(default=(), max_length=8)

    @model_validator(mode="after")
    def conflict(self):
        if self.kind == "contradiction" and len(set(self.references)) < 2:
            raise ValueError("conflict needs two requirements")
        return self


class Requirements(Strict):
    items: tuple[Requirement, ...] = Field(min_length=1, max_length=128)
    questions: tuple[Question, ...] = Field(default=(), max_length=64)
    recommendation: Line

    @model_validator(mode="after")
    def links(self):
        keys = {i.key for i in self.items}
        if len(keys) != len(self.items) or any(set(q.references) - keys for q in self.questions):
            raise ValueError("invalid requirement links")
        return self


class Extraction(Strict):
    items: tuple[Candidate, ...] = Field(max_length=64)
    questions: tuple[Question, ...] = Field(default=(), max_length=32)
    recommendation: Line


def merge(previous, draft, citations):
    prior = {i.key: i for i in previous.items} if previous else {}
    questions = list(previous.questions) if previous else []
    for item in draft.items:
        if item.citation not in citations:
            raise ValueError("unknown or stale citation")
        old = prior.get(item.key)
        if old and (old.status in ("confirmed", "superseded") or
                    old.citation.rsplit("@", 1)[0] != item.citation.rsplit("@", 1)[0]):
            raise ValueError("protected requirement")
    items = patch_items(prior.values(), [
        Requirement(**c.model_dump(), owner=prior[c.key].owner, status=prior[c.key].status)
        if c.key in prior else Requirement(**c.model_dump()) for c in draft.items], ())
    return Requirements(items=tuple(items.values()), questions=tuple(dict.fromkeys(questions + list(draft.questions))),
                        recommendation=draft.recommendation)


def questions(body, checklist):
    active = [i for i in body.items if i.status != "superseded"]
    text = " ".join(i.summary.lower() for i in active)
    result = list(body.questions)
    for topic in checklist:
        if topic not in text:
            result.append(Question(kind="missing", question=f"What are the requirements for {topic}?"))
    seen = {}
    for item in active:
        summary = item.summary.lower()
        if item.status == "unresolved" or re.search(r"\b(fast|soon|easy|tbd|maybe|scalable)\b", summary):
            result.append(Question(kind="ambiguity", question=f"How should we verify {item.key}?",
                                   references=(item.key,)))
        key = re.sub(r"\b(?:not|never)\s+", "", summary)
        if key in seen and (key == summary) != (seen[key].summary.lower() == key):
            result.append(Question(kind="contradiction", question="Which requirement should govern?",
                                   references=(seen[key].key, item.key)))
        seen[key] = item
    return result
