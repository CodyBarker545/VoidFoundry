"""The only way Void Foundry runs Git.

Repository-controlled configuration can execute programs (hooks, fsmonitor, filters,
pagers, credential helpers). Every call here ignores system and global configuration,
points hooks at an empty directory, disables fsmonitor and external diff/text
conversion, and runs with a scrubbed environment and bounded output.
"""
import os
import subprocess

from .policy import WORKSPACES

ENV_KEEP = {"SYSTEMROOT", "WINDIR", "TEMP", "TMP", "PATH", "PATHEXT", "COMSPEC", "USERPROFILE"}
MAX_OUTPUT = 4 * 1024 * 1024


class GitError(RuntimeError):
    pass


def _hooks_dir():
    path = WORKSPACES / ".vf-empty-hooks"
    path.mkdir(parents=True, exist_ok=True)
    return path


def git_env():
    env = {k: v for k, v in os.environ.items() if k.upper() in ENV_KEEP}
    env.update(GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_GLOBAL=os.devnull, GIT_TERMINAL_PROMPT="0",
               GIT_OPTIONAL_LOCKS="0", GIT_PAGER="", GIT_EDITOR="false", GIT_ASKPASS="",
               GIT_ATTR_NOSYSTEM="1", LC_ALL="C")
    return env


def safe_args():
    return ["-c", f"core.hooksPath={_hooks_dir().as_posix()}", "-c", "core.fsmonitor=false",
            "-c", "core.autocrlf=false", "-c", "core.safecrlf=false", "-c", "diff.external=",
            "-c", "protocol.ext.allow=never", "-c", "core.sshCommand=false",
            "-c", "credential.helper=", "-c", "submodule.recurse=false"]


def git_bytes(args, *, cwd, timeout=30, input=None, check=True, limit=None) -> bytes:
    proc = subprocess.run(["git", *safe_args(), *args], cwd=cwd, env=git_env(), input=input,
                          capture_output=True, timeout=timeout,
                          creationflags=subprocess.CREATE_NO_WINDOW)
    if len(proc.stdout) > (MAX_OUTPUT if limit is None else limit):
        raise GitError("git output limit")
    if check and proc.returncode != 0:
        # Never surface stderr: it can echo repository content.
        raise GitError(f"git {args[0]} failed ({proc.returncode})")
    return proc.stdout


def git(args, *, cwd, timeout=30, input=None, check=True) -> str:
    return git_bytes(args, cwd=cwd, timeout=timeout, input=input, check=check).decode("utf-8", errors="replace")


def head(root) -> str:
    """Committed revision of a project. Read-only; no working tree inspection."""
    value = git(["rev-parse", "--verify", "HEAD^{commit}"], cwd=root, timeout=10).strip()
    if len(value) not in (40, 64) or any(c not in "0123456789abcdef" for c in value):
        raise GitError("unexpected revision")
    return value
