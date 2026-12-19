"""Central SQLite connection factory (Slice 1).

Enforces:
- PRAGMA journal_mode = WAL
- PRAGMA busy_timeout = 5000 (default)
- PRAGMA foreign_keys = ON
- PRAGMA recursive_triggers = ON
Every checkout asserts PRAGMA foreign_keys == 1.
"""
from __future__ import annotations

import os
import time
from contextlib import contextmanager
from contextvars import ContextVar
from pathlib import Path
import sqlite3
from collections.abc import Callable, Generator

# Contention default for the durable store and its writers.
SQLITE_BUSY_TIMEOUT_MS = 30_000
SQLITE_BUSY_TIMEOUT_SECONDS = SQLITE_BUSY_TIMEOUT_MS / 1000

# A shared admission budget never leaves a connect or claim step less than this wait: a spent budget used to give 0 s,
# so the next step failed at once with "database is locked" (#1246). Admission stays bounded: each step waits at most this.
STORAGE_STEP_FLOOR_SECONDS = 5.0

_storage_seconds: ContextVar[float | None] = ContextVar("storage_seconds", default=None)
_storage_started: ContextVar[float | None] = ContextVar("storage_started", default=None)


@contextmanager
def storage_wait_budget(seconds: float) -> Generator[None]:
    """Share a storage wait budget until admission is complete or the operation exits."""
    budget = _storage_seconds.set(seconds)
    started = _storage_started.set(None)
    try:
        yield
    finally:
        _storage_started.reset(started)
        _storage_seconds.reset(budget)


def finish_storage_admission() -> None:
    """Restore normal timeouts before delivery, settlement or release of an admitted claim."""
    _storage_seconds.set(None)


@contextmanager
def storage_wait() -> Generator[None]:
    seconds = _storage_seconds.get()
    if seconds is None or _storage_started.get() is not None:
        yield
        return
    started = time.monotonic()
    token = _storage_started.set(started)
    try:
        yield
    finally:
        _storage_seconds.set(max(0.0, seconds - (time.monotonic() - started)))
        _storage_started.reset(token)


def storage_timeout(seconds: float) -> float:
    budget, started = _storage_seconds.get(), _storage_started.get()
    if budget is None:
        return seconds
    elapsed = time.monotonic() - started if started is not None else 0.0
    return min(seconds, max(STORAGE_STEP_FLOOR_SECONDS, budget - elapsed))


def cap_busy_timeout(conn: sqlite3.Connection, seconds: float) -> None:
    if _storage_seconds.get() is not None:
        conn.execute(f"PRAGMA busy_timeout = {int(storage_timeout(seconds) * 1000)}")


def _sqlite3_module():
    import sys
    store_mod = sys.modules.get("peerhub.core.store")
    if store_mod is not None and hasattr(store_mod, "sqlite3"):
        return store_mod.sqlite3
    return sqlite3


def enable_wal(conn: sqlite3.Connection, *, wait_seconds: float = 30.0, _sleep: Callable[[float], None] = time.sleep,
               _clock: Callable[[], float] = time.monotonic) -> None:
    """Switch the database to WAL, waiting out concurrent first-time creators.

    Converting a fresh database to WAL needs an exclusive lock, and SQLite may report "database is locked" for it at once
    instead of invoking the busy handler. Several processes opening a new store together (concurrent importers) hit that
    race, so retry ONLY that error until the deadline; every other error propagates immediately."""
    deadline = _clock() + wait_seconds
    delay = 0.02
    while True:
        try:
            conn.execute("PRAGMA journal_mode = WAL;")
            return
        except sqlite3.OperationalError as exc:
            if "locked" not in str(exc).lower() or _clock() >= deadline:
                raise
            _sleep(delay)
            delay = min(delay * 2, 0.25)


def create_connection(
    path: str | os.PathLike[str],
    *,
    readonly: bool = False,
    timeout_ms: int = 5000,
) -> sqlite3.Connection:
    """Create and configure a SQLite connection enforcing standard pragmas."""
    sql = _sqlite3_module()
    db_path = Path(path)
    timeout_ms = int(storage_timeout(timeout_ms / 1000) * 1000)
    if readonly:
        uri = db_path.resolve().as_uri() + "?mode=ro"
        conn = sql.connect(uri, uri=True, timeout=timeout_ms / 1000.0)
        conn.execute("PRAGMA query_only = ON;")
    else:
        conn = sql.connect(str(db_path), timeout=timeout_ms / 1000.0)
        enable_wal(conn)

    conn.execute(f"PRAGMA busy_timeout = {int(timeout_ms)};")
    conn.execute("PRAGMA foreign_keys = ON;")
    conn.execute("PRAGMA recursive_triggers = ON;")

    # Assert checkout invariant
    fk = conn.execute("PRAGMA foreign_keys").fetchone()[0]
    if fk != 1:
        conn.close()
        raise RuntimeError("failed to enforce PRAGMA foreign_keys == 1")

    return conn
