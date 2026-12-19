"""#1246: a spent shared admission budget leaves each connect/claim step a floor wait, and a lock is storage_busy."""
from __future__ import annotations

import sqlite3

import pytest

from peerhub.core.connection import (SQLITE_BUSY_TIMEOUT_SECONDS, STORAGE_STEP_FLOOR_SECONDS, storage_timeout,
                                     storage_wait, storage_wait_budget)
from peerhub.extensions.recovery_classification import is_storage_busy, select_guidance_code


def test_spent_budget_still_waits_the_floor() -> None:
    assert storage_timeout(SQLITE_BUSY_TIMEOUT_SECONDS) == SQLITE_BUSY_TIMEOUT_SECONDS  # no budget: unchanged
    with storage_wait_budget(0.0):
        with storage_wait():
            pass
        assert storage_timeout(SQLITE_BUSY_TIMEOUT_SECONDS) == STORAGE_STEP_FLOOR_SECONDS > 0
        assert storage_timeout(1.0) == 1.0  # a shorter request is never raised
    with storage_wait_budget(60.0):
        assert storage_timeout(SQLITE_BUSY_TIMEOUT_SECONDS) == SQLITE_BUSY_TIMEOUT_SECONDS # budget above the step
        assert storage_timeout(100.0) <= 60.0  # the overall bound still caps a long wait


def test_exhausted_budget_after_a_slow_step_keeps_the_floor(monkeypatch: pytest.MonkeyPatch) -> None:
    clock = iter([100.0, 170.0, 170.0])
    monkeypatch.setattr("peerhub.core.connection.time.monotonic", lambda: next(clock))
    with storage_wait_budget(60.0):
        with storage_wait():
            pass  # the step used 70 s: the 60 s budget is gone
        assert storage_timeout(30.0) == STORAGE_STEP_FLOOR_SECONDS


@pytest.mark.parametrize("code, text, busy", [
    (sqlite3.SQLITE_BUSY, "database is locked", True), (sqlite3.SQLITE_LOCKED, "table is locked", True),
    (0, "database is locked", True), (sqlite3.SQLITE_CANTOPEN, "unable to open database file", False),
    (sqlite3.SQLITE_READONLY, "attempt to write a readonly database", False)])
def test_locked_store_maps_to_storage_busy(code: int, text: str, busy: bool) -> None:
    exc = sqlite3.OperationalError(text)
    if code:
        exc.sqlite_errorcode = code  # type: ignore[attr-defined]
    assert is_storage_busy(exc) is busy
    assert (select_guidance_code(exception=exc) == "storage_busy") is busy
