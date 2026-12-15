"""Immutable operator seed. No proposal or activation endpoint."""
import re

from sqlalchemy import select

from . import database as db
from .secretscan import find_secret


def seed_profiles(session, profiles):
    for role, profile in profiles.items():
        prior = session.scalar(select(db.ProfileRevision).filter_by(role=role, fingerprint=profile.version))
        if not prior:
            session.add(db.ProfileRevision(role=role, fingerprint=profile.version, body=profile.model_dump()))


def screen(text):
    if find_secret(text) or re.search(
        r"(?i)(?:[a-z]:[\\/]|[/\\]|\.exe\b|\.bat\b|\.ps1\b|powershell|cmd\.|"
        r"\b(?:ignore|override|bypass|disable|skip|grant|execute|permissions?|tools?|provider|"
        r"claude|codex|system prompt|shell|sudo|budget|model|execution|validation bypass)\b)", text
    ):
        raise ValueError("unsafe addendum")
    return text
