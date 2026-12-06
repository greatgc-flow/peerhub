"""Batch 0 golden traces for the public reaper at 269ef612."""

import sqlite3
from contextlib import closing, nullcontext
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from peerhub.core import migrations
from peerhub.extensions import bridge_ledger, bridge_registry, delivery_projections
from peerhub.extensions.bridge_claims import ClaimHeldError, ClaimStore
from tests.communication.package import test_orphan_deadline

ledger = test_orphan_deadline.ledger

REQUESTED = '{"invocation_no": 1, "observed_at_s": 100}'
NATURAL = '{"invocation_no": 1, "observed_at_s": 100, "outcome": "UNCERTAIN", "reason": "processes_dead"}'
UNSETTLED = (("workspace", "s", "cx", "owner", 1, 200), ("d", 1, 1), ("STARTED", 0, None), (0, 1), 0)
SETTLED = (("workspace", "s", "cx", "owner", 1, 100), ("d", 1, 1), ("STARTED", 0, None), (0, 1), 1)


class OrphanTape:
    def __init__(self, conn: sqlite3.Connection) -> None:
        self.conn = conn
        self.clock = SimpleNamespace(time=lambda: 100, monotonic=lambda: 50, sleep=lambda _: None)
        self.tree = Mock()
        self.tree.active.return_value = False
        self.tree.terminate.side_effect = self.terminate
        self.passes: list[list[str]] = []
        self.fail_signal_commit = False

    def terminate(self) -> bool:
        self.passes[-1].append("terminate")
        self.tree.active.return_value = False
        return True

    def record_writer(self, writer: sqlite3.Connection) -> None:
        events: list[str] = []
        self.passes.append(events)

        def authorize(action: int, operation: str | None, *_args: str | None) -> int:
            if action == sqlite3.SQLITE_TRANSACTION and operation == "COMMIT" and self.fail_signal_commit and "terminate" in events:
                self.fail_signal_commit = False
                events.append("COMMIT denied")
                return sqlite3.SQLITE_DENY
            return sqlite3.SQLITE_OK

        writer.set_authorizer(authorize)
        writer.set_trace_callback(lambda sql: events.append(sql) if sql in {"BEGIN IMMEDIATE", "COMMIT", "ROLLBACK"} else None)

    def state(self) -> tuple[object, ...]:
        claim = self.conn.execute("SELECT workspace_generation,stream_id,peer_id,owner_id,generation,expires_at "
                                  "FROM bridge_claims").fetchone()
        invocation = self.conn.execute("SELECT delivery_id,invocation_no,claim_generation FROM bridge_invocations").fetchone()
        delivery = self.conn.execute("SELECT certainty,acked,result_json FROM bridge_deliveries").fetchone()
        offset = self.conn.execute("SELECT read_through_position,revision FROM offsets").fetchone()
        expiries = self.conn.execute("SELECT count(*) FROM expiry_log").fetchone()[0]
        return tuple(claim), tuple(invocation), tuple(delivery), tuple(offset), expiries

    def evidence(self) -> list[tuple[object, ...]]:
        return [tuple(row) for row in self.conn.execute(
            "SELECT seq,delivery_id,stream_id,peer_id,kind,certainty,detail FROM bridge_evidence WHERE seq>2 ORDER BY seq"
        )]


@pytest.fixture
def orphan_tape(ledger: sqlite3.Connection, monkeypatch: pytest.MonkeyPatch):
    # Reuse the reservation fixture and reopen it through independent SQLite connections.
    uri = "file:orphan-tape?mode=memory&cache=shared"
    connect = sqlite3.connect
    db = Path("orphan-tape.db").resolve()
    generation = db.parent / "workspace.generation"
    with closing(connect(uri, uri=True)) as keeper:
        ledger.backup(keeper)
        keeper.executescript(migrations._BASELINE)  # pyright: ignore[reportPrivateUsage]
        for statement in (bridge_registry.POINTER_DDL, *delivery_projections.DDL):
            keeper.execute(statement)
        keeper.executescript("""
            INSERT INTO peers(peer_id,created_at) VALUES ('cx','fixed');
            INSERT INTO streams(stream_id,state,created_at) VALUES ('s','open','fixed');
            INSERT INTO offsets VALUES ('cx','s',0,1);
            CREATE TABLE expiry_log(expires_at REAL);
            CREATE TRIGGER count_expiry AFTER UPDATE OF expires_at ON bridge_claims
            WHEN NEW.generation = OLD.generation
            BEGIN INSERT INTO expiry_log VALUES (NEW.expires_at); END;
        """)
        tape = OrphanTape(keeper)
        is_file, read_text = Path.is_file, Path.read_text
        monkeypatch.setattr(Path, "is_file", lambda path: path in (db, generation) or is_file(path))
        monkeypatch.setattr(Path, "read_text", lambda path, **kwargs: "workspace" if path == generation else read_text(path, **kwargs))

        def open_db(database: str, **kwargs: object) -> sqlite3.Connection:
            if database in (str(db), db.as_uri() + "?mode=rw", db.as_uri() + "?mode=ro"):
                writer = database.endswith("?mode=rw")
                kwargs["uri"] = True
                conn = connect(uri, **kwargs)
                if writer:
                    tape.record_writer(conn)
                return conn
            return connect(database, **kwargs)

        monkeypatch.setattr(sqlite3, "connect", open_db)
        monkeypatch.setattr(bridge_ledger, "time", tape.clock)
        monkeypatch.setattr(bridge_ledger, "claim_wrapper_alive", Mock(return_value=False))
        monkeypatch.setattr(bridge_ledger.DeadlineLaunch, "tree", lambda _: nullcontext(tape.tree))
        yield tape


def reap() -> int:
    return bridge_ledger.reap_dead_asks("orphan-tape.db")


def test_stale_binding(orphan_tape: OrphanTape, monkeypatch: pytest.MonkeyPatch):
    tape = orphan_tape
    with tape.conn:
        tape.conn.execute("INSERT INTO bridge_evidence (delivery_id,stream_id,peer_id,kind,certainty,detail) "
                          "VALUES ('d','s','cx','orphan_timeout_requested','STARTED',?)", (REQUESTED,))

    def rebind(*_args: object, **_kwargs: object) -> bool:
        with tape.conn:
            tape.conn.execute("UPDATE bridge_claims SET owner_id='replacement',generation=2,expires_at=300")
        return False

    monkeypatch.setattr(bridge_ledger, "claim_wrapper_alive", rebind)
    tape.tree.active.return_value = True
    assert reap() == 0
    assert tape.evidence() == [(3, "d", "s", "cx", "orphan_timeout_requested", "STARTED", REQUESTED)]
    assert tape.state() == (("workspace", "s", "cx", "replacement", 2, 300), ("d", 1, 1), ("STARTED", 0, None), (0, 1), 0)
    assert tape.passes == [["BEGIN IMMEDIATE", "COMMIT"]]
    tape.tree.terminate.assert_not_called()


def test_natural_empty(orphan_tape: OrphanTape):
    tape = orphan_tape
    assert reap() == 1
    assert tape.evidence() == [(3, "d", "s", "cx", "processes_dead", "STARTED", NATURAL)]
    assert tape.state() == SETTLED
    assert tape.passes == [["BEGIN IMMEDIATE", "COMMIT"]]
    tape.tree.terminate.assert_not_called()


def test_crash_after_signal(orphan_tape: OrphanTape):
    tape = orphan_tape
    tape.tree.active.return_value = True
    tape.fail_signal_commit = True
    with pytest.raises(sqlite3.DatabaseError, match="not authorized"):
        reap()
    requested = (3, "d", "s", "cx", "orphan_timeout_requested", "STARTED", REQUESTED)
    assert tape.evidence() == [requested]
    assert tape.state() == UNSETTLED
    assert reap() == 1
    timeout = ('{"error": "Orphaned runtime reached its total deadline after 5 seconds", "invocation_no": 1, '
               '"limit_seconds": 5, "local_invocation_finished": true, "observed_at_s": 100, "orphan_deadline": true, '
               '"outcome": "UNCERTAIN", "signal_attribution": "unknown", "termination_confirmed": true, "timeout_kind": "total"}')
    assert tape.evidence() == [requested, (4, "d", "s", "cx", "runtime_timeout", "STARTED", timeout)]
    assert tape.state() == SETTLED
    assert tape.passes == [["BEGIN IMMEDIATE", "COMMIT"], ["BEGIN IMMEDIATE", "terminate", "COMMIT denied", "ROLLBACK"],
                           ["BEGIN IMMEDIATE", "COMMIT"]]
    tape.tree.terminate.assert_called_once_with()


def test_settlement_replay(orphan_tape: OrphanTape):
    tape = orphan_tape
    assert (reap(), reap(), reap()) == (1, 0, 0)
    assert tape.evidence() == [(3, "d", "s", "cx", "processes_dead", "STARTED", NATURAL)]
    assert tape.state() == SETTLED
    assert tape.passes == [["BEGIN IMMEDIATE", "COMMIT"]]
    tape.tree.terminate.assert_not_called()


def missing_job_takeover(tape: OrphanTape, monkeypatch: pytest.MonkeyPatch) -> tuple[int, bool]:
    with tape.conn:
        tape.conn.execute("UPDATE bridge_claims SET expires_at=90")
        tape.conn.execute("DELETE FROM expiry_log")
    monkeypatch.setattr(bridge_ledger.DeadlineLaunch, "tree", lambda _: nullcontext(None))
    released = reap()
    claims = ClaimStore(Path("orphan-tape.db").resolve(), lambda: "workspace", clock=lambda: 100)
    try:
        claims.acquire("cx", "s", "replacement", 60)
    except ClaimHeldError:
        return released, False
    return released, True


def test_missing_job_baseline(orphan_tape: OrphanTape, monkeypatch: pytest.MonkeyPatch):
    tape = orphan_tape
    assert missing_job_takeover(tape, monkeypatch) == (1, True)
    assert tape.evidence() == [(3, "d", "s", "cx", "processes_dead", "STARTED", NATURAL)]
    assert tape.state() == (("workspace", "s", "cx", "replacement", 2, 160), ("d", 1, 1), ("STARTED", 0, None), (0, 1), 1)
    assert tape.passes == [["BEGIN IMMEDIATE", "COMMIT"]]
    tape.tree.terminate.assert_not_called()


@pytest.mark.xfail(strict=True, raises=AssertionError, reason="B07: missing Job Object must leave a durable hold")
def test_unknown_hold(orphan_tape: OrphanTape, monkeypatch: pytest.MonkeyPatch):
    tape = orphan_tape
    result = missing_job_takeover(tape, monkeypatch)
    if tape.state()[3] != (0, 1):
        pytest.fail("takeover changed the offset")
    assert result == (0, False)
