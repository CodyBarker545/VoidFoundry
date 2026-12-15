"""Operator-owned, disabled design profile snapshots."""
from hashlib import sha256
from pydantic import TypeAdapter
from .policy import ROOT
from .planning import Key, Label, Strict


class Profile(Strict):
    name: Label
    mission: str
    instructions: str
    version: str


def profiles():
    items = TypeAdapter(dict[Key, Profile]).validate_json((ROOT / "backend/profiles.json").read_bytes())
    for item in items.values():
        if sha256(item.instructions.encode()).hexdigest() != item.version:
            raise ValueError("profile checksum mismatch")
    return items
