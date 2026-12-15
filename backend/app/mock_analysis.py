"""Mechanical offline demonstration only. One requirement per approved section."""
import json

from .plans import digest


def respond(payload):
    if "sections" in payload:
        items = []
        for citation, (text, _) in payload["sections"].items():
            key = "R-" + digest(citation.rsplit("@", 1)[0])[:12]
            items.append(dict(key=key, summary=" ".join(text.strip("# ").split())[:400] or "Untitled",
                              category="functional", citation=citation))
        return json.dumps(dict(items=items, recommendation="Mock suggestion · Prototype with Python and SQLite",
                               questions=[dict(kind="decision", question="Which platforms must be supported?")]))
    revision = "affected" in payload
    items = payload.get("affected", [])
    known = {r for item in items for r in item["requirements"]}
    for item in items:
        item["acceptance"] = ["Review " + payload["requirements"][r][:350] for r in item["requirements"][:12]]
    for key, summary in payload["requirements"].items():
        if key not in known:
            items.append(dict(key="item_" + digest(key)[:12], title=summary[:120],
                              kind="feature" if items or revision else "milestone",
                              requirements=[key], acceptance=["Review " + summary[:350]]))
    return json.dumps({"upsert" if revision else "items": items})
