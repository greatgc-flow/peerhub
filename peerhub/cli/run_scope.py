"""Resolve the run-store scope shared by run commands and result reads."""
from __future__ import annotations

import sqlite3
from collections.abc import Callable, Mapping
from contextlib import closing
from pathlib import Path
from typing import TYPE_CHECKING

from peerhub.core.store import RUNS_DB

if TYPE_CHECKING:
    from peerhub.extensions.run_worker import RunScope, RunStatus

__all__ = ["RUNS_DB", "RUNS_WAKE", "lookup_scoped_run", "read_run_generation", "run_caller_id", "run_scope", "worker_wake"]
RUNS_WAKE = "runs.wake"


def worker_wake(db: str | Path) -> Callable[[str], None] | None:
    """The run worker's wake hint beside the store, or None while detached runs are off or unavailable."""
    try:
        from peerhub.extensions import run_worker
    except ImportError:
        return None
    if not run_worker.enabled():
        return None
    wake = run_worker.Wake(Path(db).parent / RUNS_WAKE)
    return lambda _stream: wake.signal()


def run_caller_id(detail: Mapping[str, object]) -> str:
    """A session or owner token identifies the caller; a label does not."""
    caller = detail.get("session") or detail.get("owner")
    return caller if isinstance(caller, str) else ""


def read_run_generation(db: str | Path) -> str:
    """The workspace generation beside the database, or empty when missing."""
    try:
        return (Path(db).parent / "workspace.generation").read_text(encoding="utf-8").strip()
    except OSError:
        return ""


def run_scope(detail: Mapping[str, object], generation: str | None) -> RunScope | None:
    from peerhub.extensions.run_worker import RunScope

    caller, generation = run_caller_id(detail), (generation or "").strip()
    return RunScope(caller, generation) if caller and generation else None


def lookup_scoped_run(db: str | Path, scope: RunScope | None, run_id: str) -> RunStatus | None:
    """Read one run through the supported inbox reader without creating or migrating runs.db."""
    from peerhub.extensions.run_worker import RunInbox

    path = Path(db).parent / RUNS_DB
    if scope is None or not path.is_file():
        return None
    with closing(sqlite3.connect(f"{path.resolve().as_uri()}?mode=ro", uri=True, timeout=30)) as conn:
        if conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='runs'").fetchone() is None:
            return None
        return RunInbox(conn).lookup_run(scope, run_id)
