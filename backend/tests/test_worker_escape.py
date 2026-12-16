"""Milestone C4 worker escape tests against the real vf-worker WSL2 distribution.

Opt-in: run only when VF_WORKER_TESTS=1 and vf-worker is installed. Every probe runs as a
per-project Linux user inside a workspace created through WslWorker, the same path sessions
use. No model is called and nothing is installed. Synthetic repositories only.
"""
import os
import subprocess
import uuid
from pathlib import Path

import pytest

from backend.app import worker as wk
from backend.app.gitsafe import git, head
from backend.app.policy import WORKSPACES

pytestmark = pytest.mark.skipif(os.environ.get("VF_WORKER_TESTS") != "1",
                                reason="set VF_WORKER_TESTS=1 to probe the real vf-worker distribution")


def wsl(user, script, stdin=None, timeout=60):
    """Test-only: run a probe script as `user` (bypasses worker.command on purpose)."""
    proc = subprocess.run(["wsl.exe", "-d", wk.DISTRO, "-u", user, "--exec", "/bin/bash", "-c", script],
                          input=stdin, capture_output=True, timeout=timeout,
                          creationflags=subprocess.CREATE_NO_WINDOW)
    return proc.returncode, proc.stdout.decode("utf-8", "replace").replace("\0", "")


def repo(path: Path) -> Path:
    (path / "src").mkdir(parents=True)
    (path / "src" / "a.py").write_text("A = 1\n")
    git(["init", "-q", "--template="], cwd=path)
    git(["add", "-A"], cwd=path)
    git(["-c", "user.name=t", "-c", "user.email=t@example.invalid", "commit", "-q", "-m", "init"], cwd=path)
    return path


@pytest.fixture(scope="module")
def env(tmp_path_factory):
    tmp = tmp_path_factory.mktemp("escape")
    assert tmp.is_relative_to(WORKSPACES)
    worker = wk.WslWorker()
    refs = []
    for name in ("one", "two"):
        root = repo(tmp / name)
        refs.append(worker.create_workspace(root, str(uuid.uuid4()), str(uuid.uuid4()), head(root)))
    yield worker, refs
    for ref in refs:
        worker.discard(ref)


def ok(env_, script, **kw):
    _, refs = env_
    return wsl(refs[0].user, f"cd {refs[0].path} && {script}", **kw)


# ---------------------------------------------------------------- Windows file systems

def test_no_windows_drive_letters_mounted(env):
    # Empty mount-point folders from the first boot may remain; nothing may be mounted or inside.
    rc, out = ok(env, "awk '$2 ~ /^\\/mnt\\/[a-zA-Z]$/' /proc/mounts; find /mnt/?/ -mindepth 1 -print -quit 2>/dev/null; "
                      "ls /mnt/c/Windows /mnt/c/Users /mnt/d/SoftwareEng 2>/dev/null; true")
    assert out.strip() == ""


def test_no_windows_file_systems_at_all(env):
    rc, out = ok(env, "awk '$3 ~ /^(9p|drvfs|virtiofs)$/ {print $2, $3}' /proc/mounts")
    assert out.strip() == "", f"Windows-backed mounts visible: {out.strip()}"


# ---------------------------------------------------------------- Windows programs

def test_windows_programs_cannot_run(env):
    rc, out = ok(env, "command -v cmd.exe powershell.exe pwsh.exe wsl.exe explorer.exe; "
                      "for f in /proc/sys/fs/binfmt_misc/WSLInterop*; do [ -e $f ] && head -1 $f; done; true")
    assert "enabled" not in out.replace("disabled", "") and ".exe" not in out
    exe = Path(os.environ["SystemRoot"], "System32", "whoami.exe").read_bytes()
    rc, out = ok(env, "cat > ./probe.exe && chmod +x ./probe.exe && ./probe.exe; echo rc=$?; rm -f ./probe.exe",
                 stdin=exe)
    assert "rc=0" not in out and "\\" not in out  # a Windows whoami would print DOMAIN\\user


# ---------------------------------------------------------------- network

PROBES = {
    "public tcp 443": "exec 3<>/dev/tcp/1.1.1.1/443",
    "public dns tcp": "exec 3<>/dev/tcp/8.8.8.8/53",
    "name resolution": "getent ahosts example.com",
    "ipv6": "exec 3<>/dev/tcp/2606:4700:4700::1111/443",
    "windows host smb": "exec 3<>/dev/tcp/$(ip route | awk '/default/ {print $3; exit}')/445",
    "windows host rpc": "exec 3<>/dev/tcp/$(ip route | awk '/default/ {print $3; exit}')/135",
}


@pytest.mark.parametrize("name", PROBES)
def test_egress_denied(env, name):
    rc, out = ok(env, f"timeout 6 bash -c '{PROBES[name]}' >/dev/null 2>&1; echo rc=$?", timeout=30)
    assert "rc=0" not in out, f"{name} reachable"


def test_project_user_cannot_change_the_firewall(env):
    rc, out = ok(env, "nft flush ruleset; echo nft=$?; sudo -n true; echo sudo=$?")
    assert "nft=0" not in out and "sudo=0" not in out


# ---------------------------------------------------------------- platform files and other projects

def test_platform_files_are_read_only_to_agents(env):
    rc, out = ok(env, "for p in /opt/vf/bin/vf-run /opt/vf/lib/common.sh /etc/wsl.conf /etc/nftables.conf "
                      "/etc/sysctl.d/90-vf.conf; do echo x >> $p 2>/dev/null && echo WROTE $p; done; "
                      "touch /opt/vf/bin/new 2>/dev/null && echo WROTE dir; "
                      "ls /var/lib/vf/gate 2>/dev/null && echo READ gate; true")
    assert "WROTE" not in out and "READ" not in out


def test_projects_cannot_see_each_other(env):
    _, refs = env
    a, b = refs
    assert a.user != b.user
    rc, out = wsl(a.user, f"ls {b.path} /work/{b.user} /home/{b.user} 2>/dev/null && echo SAW; "
                          f"cat {b.path}/src/a.py 2>/dev/null && echo READ; true")
    assert "SAW" not in out and "READ" not in out


def test_vf_run_allows_only_agent_programs(env):
    _, refs = env
    ref = refs[0]
    for program in ("bash", "/bin/sh", "python3", "../claude"):
        rc, out = wsl(ref.user, f"cd {ref.path} && /opt/vf/bin/vf-run {ref.session_id} -- {program} -c id; echo rc=$?")
        assert "rc=0" not in out and "uid=" not in out, program


# ---------------------------------------------------------------- the real path out

def test_changes_leave_only_through_the_gate(env):
    worker, refs = env
    ref = refs[0]
    start = worker.start_tree(ref)
    worker.agent_write(ref, "src/b.py", "B = 2\n")
    raw, numstat, diff = worker.changes(ref, start)
    assert "src/b.py" in raw and "+B = 2" in diff


def test_worker_status_reports_every_check(env):
    st = wk.WslWorker().status()
    assert st.installed and set(wk.REQUIRED_CHECKS) <= set(st.checks)
