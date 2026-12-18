"""The preflight (backend/app/doctor.py) with resolvers, ports and paths pointed at temp folders, and the
optional static mount of the built frontend in backend/app/main.py. No model runs, nothing installed."""
import json
import os
import socket
import sqlite3
import subprocess

import pytest
from fastapi.testclient import TestClient

from backend.app import doctor, main
from backend.tests.test_orchestration import HEADERS


def by_name(checks):
    return {c.name: c for c in checks}


# ------------------------------------------------------------------ doctor

def test_database_states(tmp_path, monkeypatch):
    path = tmp_path / "foundry.db"
    monkeypatch.setenv("VF_DATABASE", str(path))
    monkeypatch.setattr(doctor, "alembic_head", lambda: "head1")
    assert doctor.check_database()[0].status == doctor.OK and not path.exists()  # never created

    conn = sqlite3.connect(path)
    conn.execute("CREATE TABLE t (x)")
    conn.commit()
    conn.close()
    assert doctor.check_database()[0].status == doctor.WARN  # no alembic_version

    conn = sqlite3.connect(path)
    conn.execute("CREATE TABLE alembic_version (version_num TEXT)")
    conn.execute("INSERT INTO alembic_version VALUES ('old1')")
    conn.commit()
    conn.close()
    behind = doctor.check_database()[0]
    assert behind.status == doctor.WARN and "old1" in behind.detail and "alembic upgrade head" in behind.fix
    assert doctor.alembic_current(path) == "old1"  # read-only: still the old revision

    monkeypatch.setattr(doctor, "alembic_head", lambda: "old1")
    assert doctor.check_database()[0].status == doctor.OK

    path.write_bytes(b"not a database" * 100)
    assert doctor.check_database()[0].status == doctor.FAIL


def test_real_head_is_readable():
    assert doctor.alembic_head()


def test_providers_missing_mismatch_and_verified(monkeypatch):
    verified = doctor.verified_versions()
    monkeypatch.setattr("backend.app.local.resolve_cli", lambda name: (_ for _ in ()).throw(FileNotFoundError(name)))
    assert {c.status for c in doctor.check_providers()} == {doctor.WARN}

    monkeypatch.setattr("backend.app.local.resolve_cli", lambda name: [f"{name}.exe"])
    calls = []

    def version(argv):
        calls.append(argv)
        return "9.9.9" if argv[0] == "claude.exe" else verified["codex"]

    monkeypatch.setattr(doctor, "run_version", version)
    result = by_name(doctor.check_providers())
    assert result["claude cli"].status == doctor.WARN and "9.9.9" in result["claude cli"].detail
    assert result["codex cli"].status == doctor.OK
    assert calls == [["claude.exe"], ["codex.exe"]]  # run_version appends only --version


def test_run_version_only_asks_for_the_version(monkeypatch):
    seen = {}

    def fake(argv, **kw):
        seen["argv"] = argv
        return subprocess.CompletedProcess(argv, 0, stdout=b"codex-cli 0.130.0\n", stderr=b"")

    monkeypatch.setattr(subprocess, "run", fake)
    assert doctor.run_version(["x.exe"]) == "0.130.0"
    assert seen["argv"] == ["x.exe", "--version"]


def test_workspaces_guarded_probe(tmp_path):
    root = tmp_path / "ws"
    assert doctor.check_workspaces(root)[0].status == doctor.FAIL  # missing: doctor does not create the root
    root.mkdir()
    result = by_name(doctor.check_workspaces(root))
    assert result["workspaces"].status == doctor.OK and result["disk"].status in (doctor.OK, doctor.WARN)
    assert list(root.iterdir()) == []  # its own folder and file are gone
    (root / doctor.SCRATCH_FOLDER).write_text("a file, not a folder")
    assert doctor.check_workspaces(root)[0].status == doctor.FAIL
    assert (root / doctor.SCRATCH_FOLDER).read_text() == "a file, not a folder"  # left alone


def test_disk_thresholds(tmp_path, monkeypatch):
    for free, status in ((doctor.FAIL_FREE_BYTES - 1, doctor.FAIL), (doctor.WARN_FREE_BYTES - 1, doctor.WARN),
                         (doctor.WARN_FREE_BYTES, doctor.OK)):
        monkeypatch.setattr(doctor.shutil, "disk_usage", lambda p, free=free: type("U", (), {"free": free})())
        assert by_name(doctor.check_workspaces(tmp_path))["disk"].status == status


def test_ports(monkeypatch):
    held = socket.socket()
    held.bind(("127.0.0.1", 0))
    held.listen()
    busy = held.getsockname()[1]
    try:
        assert not doctor.port_free(busy)
        monkeypatch.setattr(doctor, "PORTS", {"backend": busy, "frontend": 1})
        monkeypatch.setattr(doctor, "port_free", lambda p: p != busy)
        result = doctor.check_ports(production=False)
        assert [c.status for c in result] == [doctor.FAIL, doctor.OK]
        assert [c.name for c in doctor.check_ports(production=True)] == [f"port {busy}"]
    finally:
        held.close()
    monkeypatch.undo()
    assert doctor.port_free(busy)  # the bind test released its port


def test_budget(monkeypatch):
    monkeypatch.delenv("VF_MODEL_CALL_BUDGET", raising=False)
    assert doctor.check_budget()[0].status == doctor.OK
    monkeypatch.setenv("VF_MODEL_CALL_BUDGET", "3")
    assert doctor.check_budget()[0].status == doctor.WARN
    monkeypatch.setenv("VF_MODEL_CALL_BUDGET", "lots")
    assert doctor.check_budget()[0].status == doctor.WARN


def test_projects_listed_without_touching_project_roots(tmp_path, monkeypatch):
    catalog = tmp_path / "projects.json"
    spec = {"root": str(tmp_path / "does-not-exist"), "name": "Demo", "marker": None, "default": True}
    catalog.write_text(json.dumps([spec]))
    monkeypatch.setenv("VF_PROJECTS_FILE", str(catalog))
    result = doctor.check_projects()[0]
    assert result.status == doctor.OK and "Demo: execution disabled" in result.detail
    catalog.write_text("{")
    assert doctor.check_projects()[0].status == doctor.FAIL


def test_frontend_dist_staleness(tmp_path, monkeypatch):
    monkeypatch.setattr(doctor, "ROOT", tmp_path)
    monkeypatch.setattr(doctor.shutil, "which", lambda tool: None)
    (tmp_path / "frontend/src").mkdir(parents=True)
    (tmp_path / "frontend/src/a.ts").write_text("x")
    result = by_name(doctor.check_frontend(production=False))
    assert result["node"].status == result["npm"].status == result["node_modules"].status == doctor.FAIL
    assert result["frontend dist"].status == doctor.WARN
    dist = tmp_path / "frontend/dist"
    dist.mkdir()
    (dist / "index.html").write_text("x")
    os.utime(dist / "index.html", (1, 1))
    assert by_name(doctor.check_frontend(False))["frontend dist"].status == doctor.WARN  # older than src
    os.utime(dist / "index.html", None)
    os.utime(tmp_path / "frontend/src/a.ts", (1, 1))
    assert by_name(doctor.check_frontend(False))["frontend dist"].status == doctor.OK
    assert by_name(doctor.check_frontend(True))["node_modules"].status == doctor.WARN  # dist exists


def test_exit_code_and_output(monkeypatch, capsys):
    monkeypatch.setattr(doctor, "run_checks", lambda production=False: [doctor.check("a", doctor.OK, "fine"),
                                                                       doctor.check("b", doctor.WARN, "hmm", "do x")])
    assert doctor.main([]) == 0
    assert "[WARN] b: hmm" in capsys.readouterr().out
    monkeypatch.setattr(doctor, "run_checks", lambda production=False: [doctor.check("c", doctor.FAIL, "bad", "fix c")])
    assert doctor.main(["--json"]) == 1
    assert json.loads(capsys.readouterr().out)[0]["fix"] == "fix c"


def test_secrets_never_printed(monkeypatch, capsys):
    secret = "sk-ant-" + "a1b2c3d4e5f6g7h8i9j0k1l2"
    monkeypatch.setattr(doctor, "run_checks", lambda production=False: [doctor.check("a", doctor.OK, secret)])
    doctor.main([])
    out = capsys.readouterr().out
    assert secret not in out and "withheld" in out


def test_a_crashing_check_is_a_failure_not_a_traceback(monkeypatch):
    monkeypatch.setattr(doctor, "check_budget", lambda: 1 / 0)
    assert any(c.status == doctor.FAIL and c.name == "doctor" for c in doctor.run_checks())


# ------------------------------------------------------------------ static mount

def open_app(engine, tmp_path):
    from backend.app import local as lm
    from backend.app.adapters.mock import MockAdapter
    from backend.tests.dirworker import DirWorker
    app = main.create(engine, {}, chat_providers={}, adapters={"mock": lambda: MockAdapter([])},
                      worker=DirWorker(tmp_path / "dirworker", ready=False), local_worker=lm.LocalWorker())
    return TestClient(app, base_url="http://127.0.0.1:8000")


@pytest.fixture
def dist(tmp_path, monkeypatch):
    folder = tmp_path / "site/frontend/dist"
    folder.mkdir(parents=True)
    (folder / "index.html").write_text("<html>built ui</html>")
    monkeypatch.setenv("VF_UI_PORT", "5173")  # create() sets it in production mode; the test restores it
    return folder


def test_frontend_dist_needs_the_switch_and_a_build(dist, monkeypatch):
    monkeypatch.setattr(main, "ROOT", dist.parent.parent)
    monkeypatch.delenv("VF_SERVE_FRONTEND", raising=False)
    assert main.frontend_dist() is None
    monkeypatch.setenv("VF_SERVE_FRONTEND", "1")
    assert main.frontend_dist() == dist
    (dist / "index.html").unlink()
    assert main.frontend_dist() is None


def test_static_mount_off_by_default(schema_engine, tmp_path, monkeypatch):
    monkeypatch.delenv("VF_SERVE_FRONTEND", raising=False)
    with open_app(schema_engine, tmp_path) as c:
        assert c.get("/").status_code == 404
        assert c.get("/api/health").json()["status"] == "online"


def test_static_mount_on_keeps_api_priority_and_origin_rules(schema_engine, tmp_path, monkeypatch, dist):
    monkeypatch.setenv("VF_SERVE_FRONTEND", "1")
    monkeypatch.setattr(main, "frontend_dist", lambda: dist)
    with open_app(schema_engine, tmp_path) as c:
        assert "built ui" in c.get("/").text
        assert c.get("/api/health").json()["status"] == "online"  # /api wins over the catch-all
        assert c.get("/api/no-such-route").status_code == 404
        assert c.get("/api/no-such-route").headers["content-type"].startswith("application/json")
        assert c.get("/", headers={"host": "evil.test"}).status_code == 400  # host rule still applies
        pid = next(iter(c.app.state.active))
        url = f"/api/projects/{pid}/chat"
        same = {"origin": "http://127.0.0.1:8000", "x-void-foundry": "local"}
        other = {"origin": "http://127.0.0.1:9999", "x-void-foundry": "local"}
        assert c.get(url, headers=same).status_code != 403  # same-origin from port 8000 is allowed
        assert c.get(url, headers=other).status_code == 403
        assert c.get(url, headers={"origin": "http://127.0.0.1:5173", "x-void-foundry": "local"}).status_code != 403
        assert c.get(url, headers={"origin": same["origin"]}).status_code == 403  # header still required


def test_origin_not_widened_when_off(schema_engine, tmp_path, monkeypatch):
    monkeypatch.delenv("VF_SERVE_FRONTEND", raising=False)
    monkeypatch.delenv("VF_UI_PORT", raising=False)
    with open_app(schema_engine, tmp_path) as c:
        pid = next(iter(c.app.state.active))
        headers = {"origin": "http://127.0.0.1:8000", "x-void-foundry": "local"}
        assert c.get(f"/api/projects/{pid}/chat", headers=headers).status_code == 403


# ---- T-BE-37: node_modules must match package-lock.json

def lock_tree(root, lock, installed=None, older=False, version=None):
    """lock/installed: {key: entry}. installed None: no hidden lockfile."""
    front = root / "frontend"
    (front / "node_modules").mkdir(parents=True)
    body = {"lockfileVersion": 3} if version is None else {"lockfileVersion": version}
    if lock is not None:
        body["packages"] = lock
    (front / "package-lock.json").write_text(json.dumps(body))
    if installed is not None:
        hidden = front / "node_modules/.package-lock.json"
        hidden.write_text(json.dumps({"packages": installed}))
        if older:
            os.utime(hidden, (1, 1))


THREE = {"node_modules/three": {"version": "1.0.0"}}


def node_modules_check(tmp_path, monkeypatch, **kw):
    monkeypatch.setattr(doctor, "ROOT", tmp_path)
    monkeypatch.setattr(doctor.shutil, "which", lambda tool: None)
    lock_tree(tmp_path, **kw)
    return by_name(doctor.check_frontend(production=False))["node_modules"]


@pytest.mark.parametrize("kw,status", [
    (dict(lock={"": {}, **THREE}, installed=THREE), doctor.OK),
    (dict(lock={"": {}, **THREE}, installed={}), doctor.WARN),  # three missing
    (dict(lock={"": {}, **THREE}), doctor.WARN),  # no hidden lockfile
    (dict(lock={"": {}, **THREE}, installed=THREE, older=True), doctor.WARN),  # older than the lockfile
    (dict(lock=THREE, installed={"node_modules/three": {"version": "2.0.0"}}), doctor.WARN),  # version differs
    # platform packages npm skips here are not "missing"
    (dict(lock={**THREE, "node_modules/@esbuild/x": {"version": "1", "optional": True},
                "node_modules/fsevents": {"version": "1", "os": ["aix"]},
                "node_modules/winonly": {"version": "1", "os": ["!win32", "!linux", "!darwin"]}}, installed=THREE), doctor.OK),
    (dict(lock={"node_modules/lib": {"version": "1"}}, installed={}, version=3), doctor.WARN),
    (dict(lock=None, installed={}, version=1), doctor.OK),  # lockfileVersion 1: not checked
])
def test_node_modules_must_match_the_lockfile(tmp_path, monkeypatch, kw, status):
    result = node_modules_check(tmp_path, monkeypatch, **kw)
    assert result.status == status
    if status == doctor.WARN:
        assert "does not match package-lock.json" in result.detail and "npm ci --prefix frontend" in result.fix
    if kw.get("version") == 1:
        assert "not checked" in result.detail
