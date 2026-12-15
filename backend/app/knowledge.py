"""Per-project SQLite FTS index of approved text, refreshed by source hash."""
import re
import sqlite3
import threading
from hashlib import sha256
from pathlib import Path

from .policy import checked
from .secretscan import find_secret
from .projects import verify_root

SENSITIVE = re.compile(
    r"(?i)password|passwd|secret|credential|api[ _-]?key|access[ _-]?token|"
    r"authorization:|bearer\s|private key|sk-[\w-]{12,}|gh[pousr]_|github_pat_|AKIA[A-Z0-9]{16}"
)
STATUS = re.compile(r"\b(CONFIRMED|DEV|UNRESOLVED|SUPERSEDED)\b", re.I)


def read_document(root, name):
    path = checked(root, name)
    if path.suffix.casefold() not in {".md", ".txt"} or not path.is_file() or path.stat().st_nlink != 1:
        return None
    for part in path.relative_to(root).parts:
        if part.startswith(".") or part.casefold() in {"node_modules", "bin", "obj", "artifacts"}:
            return None
    for parent in path.parents:
        if parent == root:
            break
        if (parent / ".git").exists():
            return None
    with path.open("rb") as f:
        data = f.read(262145)
    if len(data) > 262144 or b"\0" in data:
        return None
    body = data.decode("utf-8-sig").replace("\r\n", "\n").replace("\r", "\n")
    if SENSITIVE.search(body) or find_secret(body):
        return None
    return sha256(data).hexdigest(), body


class Index:
    def __init__(self, spec, cache=":memory:"):
        self.spec = spec
        self.inline = {}
        self.authority = dict(spec.knowledge)
        self.lock = threading.Lock()
        self.conn = sqlite3.connect(cache, check_same_thread=False)
        self.conn.row_factory = sqlite3.Row
        self.conn.execute("CREATE VIRTUAL TABLE IF NOT EXISTS docs USING fts5(source UNINDEXED, digest UNINDEXED, heading, body)")

    def approve(self, source, body):
        with self.lock:
            self.authority.setdefault(source, "untrusted")
            if body is not None:
                self.inline[source] = (sha256(body.encode()).hexdigest(), body)

    def snapshot(self):
        with self.lock:
            self.refresh()
            return self.conn.execute("SELECT source,heading,body FROM docs ORDER BY rowid").fetchall()

    def refresh(self):
        root = verify_root(self.spec)
        skipped = 0
        with self.conn:
            for row in self.conn.execute("SELECT DISTINCT source FROM docs").fetchall():
                if row[0] not in self.authority:
                    self.conn.execute("DELETE FROM docs WHERE source=?", (row[0],))
            for source in self.authority:
                try:
                    doc = self.inline.get(source) or read_document(root, source)
                except (OSError, UnicodeError, ValueError):
                    doc = None
                if doc and self.conn.execute(
                    "SELECT 1 FROM docs WHERE source=? AND digest=? LIMIT 1", (source, doc[0])
                ).fetchone():
                    continue
                self.conn.execute("DELETE FROM docs WHERE source=?", (source,))
                if not doc:
                    skipped += 1
                    continue
                digest, body = doc
                for section in re.split(r"(?m)(?=^#{1,6} )", body):
                    if section.strip():
                        self.conn.execute("INSERT INTO docs VALUES(?,?,?,?)",
                            (source, digest, section.partition("\n")[0][:160] if section.startswith("#")
                             else Path(source).name, section))
        return skipped

    def search(self, query):
        terms = re.findall(r"\w+", query)[:8]
        with self.lock:
            skipped = self.refresh()
            results = []
            if terms:
                rows = self.conn.execute(
                    "SELECT source,digest,heading,snippet(docs,3,'','','…',40) AS excerpt,"
                    "body FROM docs WHERE docs MATCH ? ORDER BY rank LIMIT 5",
                    (" OR ".join('"' + t + '"' for t in terms),))
                for row in rows:
                    results.append(dict(source=row["source"], digest=row["digest"],
                        heading=row["heading"], excerpt=row["excerpt"][:640],
                        labels=sorted({v.upper() for v in STATUS.findall(row["body"])}),
                        authority=self.authority[row["source"]]))
            return dict(results=results, skipped=skipped, configured=len(self.authority))

    def retrieve(self, terms, limit=5, chars=1200, sources=None):
        """Ranked section bodies for context building, optionally limited to sources."""
        terms = list(dict.fromkeys(terms))[:12]
        if not terms:
            return []
        query = " OR ".join('"' + t + '"' for t in terms)
        with self.lock:
            self.refresh()
            rows = self.conn.execute(
                "SELECT source,digest,heading,body FROM docs WHERE docs MATCH ? ORDER BY rank LIMIT ?",
                (query, limit * 4)).fetchall()
        hits = []
        for row in rows:
            if sources is not None and row["source"] not in sources:
                continue
            hits.append(dict(source=row["source"], digest=row["digest"], heading=row["heading"],
                             body=row["body"][:chars], authority=self.authority[row["source"]],
                             labels=sorted({v.upper() for v in STATUS.findall(row["body"])})))
            if len(hits) == limit:
                break
        return hits

    def section(self, source, heading, chars=1200):
        """One indexed section, used to carry forward sources cited in earlier turns."""
        if source not in self.authority:
            return None
        with self.lock:
            self.refresh()
            row = self.conn.execute("SELECT source,digest,heading,body FROM docs WHERE source=? AND heading=? LIMIT 1",
                                    (source, heading)).fetchone()
        if row is None:
            return None
        return dict(source=row["source"], digest=row["digest"], heading=row["heading"], body=row["body"][:chars],
                    authority=self.authority[row["source"]],
                    labels=sorted({v.upper() for v in STATUS.findall(row["body"])}))
