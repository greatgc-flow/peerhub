"""Filesystem-only Git worktree discovery shared by store and config readers."""

from pathlib import Path


def main_worktree_from_files(base: Path) -> Path | None:
    """Read the linked worktree's Git pointers without starting a process."""
    if base.exists() and not base.is_dir():
        return None
    for directory in (base, *base.parents):
        if not directory.is_dir():
            continue
        marker = directory / ".git"
        if marker.is_dir() or (directory / "HEAD").is_file() and (directory / "objects").is_dir():
            return None  # main or bare repository; do not cross into an enclosing repository
        if marker.is_file():
            try:
                pointer = marker.read_text(encoding="utf-8").strip()
                if not pointer.startswith("gitdir: "):
                    return None
                git_dir = (directory / pointer.removeprefix("gitdir: ")).resolve()
                common = (git_dir / (git_dir / "commondir").read_text(encoding="utf-8").strip()).resolve()
                return common.parent if common.name == ".git" and common.is_dir() else None
            except (OSError, UnicodeError, ValueError):
                return None
    return None
