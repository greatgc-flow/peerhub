"""Read-only checks for a workspace virtual environment's base interpreter."""
from __future__ import annotations

import os
import stat
from pathlib import Path


def base_interpreter_issue(workspace: str | Path) -> dict[str, str] | None:
    cfg = Path(workspace) / ".venv" / "pyvenv.cfg"
    try:
        if not cfg.is_file():
            return None
        home = next((line.partition("=")[2].strip() for line in cfg.read_text(encoding="utf-8").splitlines()
                     if line.partition("=")[0].strip().lower() == "home"), "")
        if not home:
            return None
        base = Path(home)
        try:
            info = base.stat()
            readable = os.access(base, os.R_OK | os.X_OK)
            if not stat.S_ISDIR(info.st_mode):
                readable = False
            if readable:
                list(base.iterdir())
        except (OSError, PermissionError):
            readable = False
        if not readable:
            return {"class": "venv_base_unreadable", "path": str(base)}
    except (OSError, UnicodeError):
        return None
    return None


def format_issue(issue: dict[str, str]) -> str:
    return (f"venv_base_unreadable: {issue['path']}; grant read+execute to the sandbox identity and Users "
            "on the interpreter directory, or recreate the venv from a readable interpreter")
