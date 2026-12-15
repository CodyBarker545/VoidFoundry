import os
import stat
from pathlib import Path, PureWindowsPath

ROOT = Path(__file__).resolve().parents[2]
WORKSPACES = ROOT.parent / "VoidFoundryWorkspaces"


def checked(root: Path, relative: str = ".") -> Path:
    """Validate every existing component before following it."""
    name = PureWindowsPath(relative)
    if (
        not root.is_absolute()
        or str(root).startswith("\\\\")
        or name.anchor
        or ".." in name.parts
    ):
        raise PermissionError("outside workspace")
    target = root.joinpath(*name.parts)
    for part in name.parts:
        key = part.casefold()
        if (
            ":" in part
            or part.endswith((" ", "."))
            or os.path.isreserved(part)
            or key.startswith((".env", ".git", ".ssh", ".aws", ".codex", ".claude"))
            or key.endswith((".key", ".pem", ".pfx"))
            or key in {"credentials", "auth.json"}
        ):
            raise PermissionError("protected path")
    for component in [*reversed(target.parents), target]:
        info = component.lstat()
        if (
            stat.S_ISLNK(info.st_mode)
            or getattr(info, "st_file_attributes", 0)
            & stat.FILE_ATTRIBUTE_REPARSE_POINT
        ):
            raise PermissionError("link or junction")
    if not target.resolve(strict=True).is_relative_to(root.resolve(strict=True)):
        raise PermissionError("outside workspace")
    return target


def approve_scratch(path: Path):
    base = WORKSPACES / "scratch"
    if path.parent != base or not path.name.startswith("run-"):
        raise PermissionError("unapproved project")
    checked(path)
    if any(p.name != ".git" for p in path.iterdir()) or not (path / ".git").is_dir():
        raise PermissionError("expected empty disposable repository")
    if (path / ".git").is_junction() or (path / ".git").is_symlink():
        raise PermissionError("unsafe repository")
