"""TEST-ONLY worker: host directories in the pytest temp folder stand in for vf-worker.

It mirrors scripts/worker semantics (bundle in, separate gate Git directory, diff computed
against the gate index with a throwaway copy) so the session manager and exit gate can be
tested without WSL. It is never imported by the application: production sessions require
worker.WslWorker and a passing vf-check.
"""
import re
import shutil
from pathlib import Path

from backend.app.gitsafe import git
from backend.app.worker import (REQUIRED_CHECKS, WorkerStatus, WorkspaceRef, make_bundle, project_user,
                                remove_tree, workspace_path)

REL = re.compile(r"^[A-Za-z0-9_.\- /()+@,]{1,300}$")


class DirWorker:
    def __init__(self, root: Path, ready: bool = True):
        self.root, self.ready = root, ready

    def status(self):
        return WorkerStatus(installed=True, ready=self.ready, checks={k: self.ready for k in REQUIRED_CHECKS},
                            problems=() if self.ready else ("isolation check failed: test",))

    def _paths(self, ref):
        return self.root / "work" / ref.user / ref.session_id, self.root / "gate" / ref.user / ref.session_id

    def _gate(self, gate, ws, *args, **kw):
        return git(["--git-dir", str(gate), "--work-tree", str(ws), *args], cwd=self.root, **kw)

    def create_workspace(self, project_root, project_id, session_id, base):
        ref = WorkspaceRef(project_id=project_id, session_id=session_id, user=project_user(project_id),
                           path=workspace_path(project_id, session_id), base_revision=base)
        ws, gate = self._paths(ref)
        if ws.exists() or gate.exists():
            raise OSError("exists")
        bundle = self.root / f"{session_id}.bundle"
        bundle.parent.mkdir(parents=True, exist_ok=True)
        bundle.write_bytes(make_bundle(project_root, base))
        try:
            gate.mkdir(parents=True)
            git(["init", "-q", "--bare", "--template=", str(gate)], cwd=self.root)
            git(["--git-dir", str(gate), "fetch", "-q", "--no-tags", str(bundle), "refs/vf/base:refs/vf/base"],
                cwd=self.root)
            git(["--git-dir", str(gate), "read-tree", "refs/vf/base"], cwd=self.root)
            ws.mkdir(parents=True)
            git(["init", "-q", "--template="], cwd=ws)
            git(["fetch", "-q", "--no-tags", str(bundle), "refs/vf/base:refs/vf/base"], cwd=ws)
            git(["checkout", "-q", "--detach", "refs/vf/base"], cwd=ws)
        finally:
            bundle.unlink(missing_ok=True)
        return ref

    def apply_patch(self, ref, diff):
        ws, gate = self._paths(ref)
        self._gate(gate, ws, "apply", "--cached", "--whitespace=nowarn", "-", input=diff.encode())
        git(["apply", "--index", "--whitespace=nowarn", "-"], cwd=ws, input=diff.encode())

    def start_tree(self, ref):
        ws, gate = self._paths(ref)
        return self._gate(gate, ws, "write-tree").strip()

    def changes(self, ref, start_tree):
        ws, gate = self._paths(ref)
        index, saved = gate / "index", gate / "index.vf-saved"
        shutil.copyfile(index, saved)
        try:
            self._gate(gate, ws, "add", "-A", "--", ".")
            common = ["--cached", "--no-renames", start_tree]
            return (self._gate(gate, ws, "diff", "--raw", "--no-abbrev", "-z", *common),
                    self._gate(gate, ws, "diff", "--numstat", "-z", *common),
                    self._gate(gate, ws, "diff", "--binary", "--no-color", "--no-ext-diff", "--no-textconv", *common))
        finally:
            shutil.move(saved, index)

    def agent_write(self, ref, rel, text):
        if not REL.fullmatch(rel) or rel.startswith("/") or ".." in rel.split("/"):
            raise OSError("path")
        target = self._paths(ref)[0] / rel
        if text is None:
            target.unlink(missing_ok=True)
        else:
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(text.encode("utf-8"))

    def spawn(self, ref, argv):
        raise NotImplementedError("the test worker runs no programs")

    def discard(self, ref):
        for path in self._paths(ref):
            remove_tree(path)

    def workspaces(self, project_id):
        base = self.root / "work" / project_user(project_id)
        return sorted(p.name for p in base.iterdir()) if base.exists() else []
