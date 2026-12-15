"""Per-project SQLite FTS index. Only operator-listed Markdown is eligible."""
import re
import sqlite3
import threading
from hashlib import sha256
from pathlib import Path

from .policy import checked
from .projects import verify_root

SENSITIVE = re.compile(
    r"(?i)password|passwd|secret|credential|api[ _-]?key|access[ _-]?token|"
    r"authorization:|bearer\s|private key|sk-[\w-]{12,}|gh[pousr]_|github_pat_|AKIA[A-Z0-9]{16}"
)
STATUS = re.compile(r"\b(CONFIRMED|DEV|UNRESOLVED|SUPERSEDED)\b", re.I)


def read_document(root, name):
    path = checked(root, name)
    if path.suffix.casefold() != ".md" or not path.is_file() or path.stat().st_nlink != 1:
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
    if SENSITIVE.search(body):
        return None
    return sha256(data).hexdigest(), body


class Index:
    def __init__(self, spec):
        self.spec = spec
        self.lock = threading.Lock()
        self.conn = sqlite3.connect(":memory:", check_same_thread=False)
        self.conn.row_factory = sqlite3.Row
        self.conn.execute("CREATE VIRTUAL TABLE docs USING fts5(source UNINDEXED, digest UNINDEXED, heading, body)")

    def refresh(self):
        root = verify_root(self.spec)
        skipped = 0
        with self.conn:
            for source in self.spec.knowledge:
                try:
                    doc = read_document(root, source)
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
                        authority=self.spec.knowledge[row["source"]]))
            return dict(results=results, skipped=skip