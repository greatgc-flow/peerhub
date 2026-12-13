"""Read-only checks for a workspace virtual environment's base interpreter."""
from __future__ import annotations

import os
import stat
from pathlib import Path


_CFG_LIMIT = 16 * 1024


def _home(cfg: Path) -> str:
    with cfg.open("rb") as stream:
        raw = stream.read(_CFG_LIMIT + 1)
    if len(raw) > _CFG_LIMIT:
        return ""
    for line in raw.decode("utf-8").splitlines():
        key, _, value = line.partition("=")
        if key.strip().lower() == "home":
            return value.strip()
    return ""


def base_interpreter_issue(workspace: str | Path) -> dict[str, str] | None:
    """Best-effort heuristic for the current process identity; never raises and never writes."""
    try:
        cfg = Path(workspace) / ".venv" / "pyvenv.cfg"
        if not cfg.is_file():
            return None
        home = _home(cfg)
        base = Path(home) if home else None
        if base is None or not base.is_absolute():
            return None
        try:
            readable = stat.S_ISDIR(base.stat().st_mode) and os.access(base, os.R_OK | os.X_OK)
            if readable:
                next(base.iterdir(), None)
        except OSError:
            readable = False
        if not readable:
            return {"class": "venv_base_unreadable", "path": str(base)}
    except (OSError, ValueError, UnicodeError, RuntimeError):
        return None
    return None


def format_issue(issue: dict[str, str]) -> str:
    return (f"venv_base_unreadable (heuristic for this process, not the sandbox identity): {issue['path']}; grant read+execute to the sandbox identity and Users "
            "on the interpreter directory, or recreate the venv from a readable interpreter")
