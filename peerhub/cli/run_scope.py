"""Resolve the run-store scope shared by run commands and result reads."""
from __future__ import annotations

import sqlite3
from collections.abc import Callable, Generator, Mapping
from contextlib import closing, contextmanager
from dataclasses import dataclass, field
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


@contextmanager
def _run_snapshot(db: str | Path) -> Generator[sqlite3.Connection | None]:
    path = Path(db).parent / RUNS_DB
    if not path.is_file():
        yield None
        return
    with closing(sqlite3.connect(f"{path.resolve().as_uri()}?mode=ro", uri=True, timeout=30)) as conn:
        conn.execute("BEGIN")
        exists = conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='runs'").fetchone()
        yield conn if exists else None


def lookup_scoped_run(db: str | Path, scope: RunScope | None, run_id: str) -> RunStatus | None:
    """Read one run through the supported inbox reader without creating or migrating runs.db."""
    from peerhub.extensions.run_worker import RunInbox

    if scope is None:
        return None
    with _run_snapshot(db) as conn:
        return RunInbox(conn).lookup_run(scope, run_id) if conn is not None else None


@dataclass(frozen=True)
class ResultRun:
    """Internal result-reader evidence. Omit the submitted intent from representations."""

    status: RunStatus
    ask_json: object = field(repr=False)
    ask_digest: str | None = field(repr=False)


def lookup_result_run(db: str | Path, scope: RunScope | None, run_id: str) -> ResultRun | None:
    """Read the scoped status and its private submitted intent from one snapshot."""
    from peerhub.extensions.run_worker import RunStatus

    if scope is None:
        return None
    with _run_snapshot(db) as conn:
        if conn is None:
            return None
        columns = {column[1] for column in conn.execute("PRAGMA table_info(runs)")}
        digest = "ask_digest" if "ask_digest" in columns else "NULL AS ask_digest"
        row = conn.execute(f"""
            SELECT state, stream, invocation_id, receipt_ref, ask_json, {digest} FROM runs
            WHERE caller = ? AND generation = ? AND run_id = ?
        """, (scope.caller, scope.generation, run_id)).fetchone()
        return ResultRun(RunStatus(*row[:4]), row[4], row[5]) if row else None
