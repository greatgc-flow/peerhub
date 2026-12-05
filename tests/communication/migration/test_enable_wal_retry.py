"""enable_wal waits out the concurrent first-creator race (database is locked on the WAL conversion), nothing else."""
import sqlite3

import pytest

from peerhub.core.migrations import enable_wal


class FakeConn:
    def __init__(self, errors):
        self.errors, self.calls = list(errors), 0

    def execute(self, sql):
        self.calls += 1
        assert sql == "PRAGMA journal_mode = WAL;"
        if self.errors:
            raise self.errors.pop(0)


class Clock:
    def __init__(self):
        self.now, self.sleeps = 0.0, []

    def __call__(self):
        return self.now

    def sleep(self, s):
        self.sleeps.append(s)
        self.now += s


def _locked():
    return sqlite3.OperationalError("database is locked")


def test_positive_control_no_error_calls_once_and_never_sleeps():
    c, clk = FakeConn([]), Clock()
    enable_wal(c, _sleep=clk.sleep, _clock=clk)
    assert c.calls == 1 and clk.sleeps == []


def test_locked_is_retried_until_it_succeeds_with_bounded_backoff():
    c, clk = FakeConn([_locked(), _locked(), _locked()]), Clock()
    enable_wal(c, _sleep=clk.sleep, _clock=clk)
    assert c.calls == 4 and clk.sleeps == [0.02, 0.04, 0.08]


def test_backoff_is_capped():
    c, clk = FakeConn([_locked()] * 9), Clock()
    enable_wal(c, _sleep=clk.sleep, _clock=clk)
    assert max(clk.sleeps) == 0.25 and c.calls == 10


def test_deadline_exhaustion_raises_the_original_locked_error():
    c, clk = FakeConn([_locked()] * 1000), Clock()
    with pytest.raises(sqlite3.OperationalError, match="database is locked"):
        enable_wal(c, wait_seconds=1.0, _sleep=clk.sleep, _clock=clk)
    assert clk.now >= 1.0 and c.calls < 1000


@pytest.mark.parametrize("msg", ["disk I/O error", "attempt to write a readonly database", "database or disk is full",
                                 "file is not a database"])
def test_other_operational_errors_propagate_immediately(msg):
    c, clk = FakeConn([sqlite3.OperationalError(msg)]), Clock()
    with pytest.raises(sqlite3.OperationalError, match=msg):
        enable_wal(c, _sleep=clk.sleep, _clock=clk)
    assert c.calls == 1 and clk.sleeps == []


def test_non_operational_errors_are_not_swallowed():
    c, clk = FakeConn([sqlite3.DatabaseError("malformed")]), Clock()
    with pytest.raises(sqlite3.DatabaseError):
        enable_wal(c, _sleep=clk.sleep, _clock=clk)
    assert c.calls == 1


def test_real_connection_switches_a_fresh_database_to_wal(tmp_path):
    conn = sqlite3.connect(tmp_path / "x.db")
    try:
        enable_wal(conn)
        assert conn.execute("PRAGMA journal_mode").fetchone()[0].lower() == "wal"
    finally:
        conn.close()


def test_observation_store_first_open_waits_out_a_locked_wal_conversion(tmp_path, monkeypatch):
    """#645: the observation store used a raw WAL pragma, so a concurrent first creator's lock failed the open."""
    from peerhub.extensions import observation

    failures = []

    class LockedOnce(sqlite3.Connection):
        def execute(self, sql, *args):
            if "journal_mode = WAL" in sql and not failures:
                failures.append(sql)
                raise _locked()
            return super().execute(sql, *args)

    real_connect = sqlite3.connect
    monkeypatch.setattr(observation.sqlite3, "connect", lambda *a, **k: real_connect(*a, factory=LockedOnce, **k))
    store = observation.ObservationStore(tmp_path / "obs.db")
    assert failures, "the locked WAL conversion was never exercised"
    with store._connect() as conn:
        assert conn.execute("PRAGMA journal_mode").fetchone()[0].lower() == "wal"


def test_observation_store_concurrent_first_opens_all_succeed(tmp_path):
    from concurrent.futures import ThreadPoolExecutor

    from peerhub.extensions.observation import ObservationStore

    db = tmp_path / "obs.db"
    with ThreadPoolExecutor(8) as pool:
        list(pool.map(lambda _: ObservationStore(db), range(8)))


def test_no_raw_wal_pragma_outside_enable_wal():
    """Every WAL switch goes through enable_wal (bounded retry on the first-creator race)."""
    import re
    from pathlib import Path

    import peerhub

    root = Path(peerhub.__file__).parent
    raw = re.compile(r"journal_mode\s*=\s*WAL", re.IGNORECASE)
    offenders = [str(p.relative_to(root)) for p in root.rglob("*.py")
                 if p.name != "connection.py" and raw.search(p.read_text(encoding="utf-8"))]
    assert offenders == []
