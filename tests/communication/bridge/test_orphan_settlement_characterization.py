"""Batch 0 golden traces for the public reaper at 269ef612."""

import sqlite3
from contextlib import closing, contextmanager, nullcontext
from json import dumps, loads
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
            "SELECT seq,delivery_id,stream_id,peer_id,kind,certainty,detail FROM bridge_evidence "
            "WHERE seq>2 AND kind!='launch_reserved' ORDER BY seq"
        )]

    def reserve_job(self, name: str = test_orphan_deadline.JOB_NAME) -> None:
        with self.conn:
            self.conn.execute("INSERT INTO bridge_evidence (delivery_id,stream_id,peer_id,kind,certainty,detail) "
                              "SELECT delivery_id,stream_id,peer_id,kind,certainty,json_set(detail,'$.provider_job',?) "
                              "FROM bridge_evidence WHERE kind='launch_reserved' ORDER BY seq DESC LIMIT 1", (name,))


@pytest.fixture
def orphan_tape(ledger: sqlite3.Connection, monkeypatch: pytest.MonkeyPatch):
    # Reuse the reservation fixture and reopen it through independent SQLite connections.
    uri = "file:orphan-tape?mode=memory&cache=shared"
    connect = sqlite3.connect
    db = Path("orphan-tape.db").resolve()
    generation = db.parent / "workspace.generation"
    with closing(connect(uri, uri=True)) as keeper:
        keeper.row_factory = sqlite3.Row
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
        exists, is_file, read_text = Path.exists, Path.is_file, Path.read_text
        monkeypatch.setattr(Path, "exists", lambda path: path == generation or exists(path))
        monkeypatch.setattr(Path, "is_file", lambda path: path in (db, generation) or is_file(path))
        monkeypatch.setattr(Path, "read_text", lambda path, **kwargs: "workspace" if path == generation else read_text(path, **kwargs))

        def open_db(database: str, **kwargs: object) -> sqlite3.Connection:
            database = str(database)
            if database in (str(db), db.as_uri() + "?mode=rw") or database.startswith(db.as_uri() + "?mode=ro"):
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
    tape.reserve_job()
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
    assert missing_job_takeover(tape, monkeypatch) == (0, False)
    assert tape.evidence() == []
    assert tape.state() == (("workspace", "s", "cx", "owner", 1, 90), ("d", 1, 1), ("STARTED", 0, None), (0, 1), 0)
    assert tape.passes == [["BEGIN IMMEDIATE", "COMMIT"]]
    tape.tree.terminate.assert_not_called()


def test_missing_job_leaves_no_durable_hold(orphan_tape: OrphanTape, monkeypatch: pytest.MonkeyPatch):
    """An unobservable reserved job keeps the original fence beyond TTL."""
    tape = orphan_tape
    result = missing_job_takeover(tape, monkeypatch)
    if tape.state()[3] != (0, 1):
        pytest.fail("takeover changed the offset")
    assert result == (0, False)


def test_unreserved_expired_claim_allows_takeover(orphan_tape: OrphanTape):
    with orphan_tape.conn:
        orphan_tape.conn.execute("UPDATE bridge_claims SET expires_at=90")
    claims = ClaimStore(Path("orphan-tape.db").resolve(), lambda: "workspace", clock=lambda: 100)
    assert claims.acquire("cx", "s", "replacement", 60).generation == 2


@pytest.mark.parametrize("numbered", [True, False], ids=["numbered", "legacy"])
def test_expired_started_job_keeps_fence(orphan_tape: OrphanTape, numbered: bool):
    evidence: dict[str, str | int] = {"provider_job": test_orphan_deadline.JOB_NAME}
    if numbered:
        evidence["invocation_no"] = 1
    with orphan_tape.conn:
        orphan_tape.conn.execute("UPDATE bridge_claims SET expires_at=90")
        orphan_tape.conn.execute("INSERT INTO bridge_evidence (delivery_id,stream_id,peer_id,kind,certainty,detail) "
                                 "VALUES ('d','s','cx','started','STARTED',?)", (dumps(evidence),))
    claims = ClaimStore(Path("orphan-tape.db").resolve(), lambda: "workspace", clock=lambda: 100)
    with pytest.raises(ClaimHeldError) as blocked:
        claims.acquire("cx", "s", "replacement", 60)
    assert blocked.value.invocation is not None and blocked.value.invocation["delivery_id"] == "d"
    assert orphan_tape.state()[0] == ("workspace", "s", "cx", "owner", 1, 90)


def test_live_other_owner_keeps_claim_contention(orphan_tape: OrphanTape):
    orphan_tape.reserve_job()
    claims = ClaimStore(Path("orphan-tape.db").resolve(), lambda: "workspace", clock=lambda: 100)
    with pytest.raises(ClaimHeldError) as blocked:
        claims.acquire("cx", "s", "replacement", 60)
    assert blocked.value.invocation is None
    assert blocked.value.owner_id == "owner"
    with pytest.raises(ClaimHeldError) as blocked:
        claims.acquire("cx", "s", "owner", 60)
    assert blocked.value.invocation is not None
    assert orphan_tape.state() == UNSETTLED


@pytest.mark.parametrize("settled_elsewhere", [False, True], ids=["retry", "committed"])
def test_reaper_keeps_empty_witness_until_commit(orphan_tape: OrphanTape, monkeypatch: pytest.MonkeyPatch, settled_elsewhere: bool):
    tape = orphan_tape
    tape.reserve_job()
    launch_detail = tape.conn.execute("SELECT detail FROM bridge_evidence WHERE kind='launch_reserved' ORDER BY seq DESC").fetchone()[0]
    launch = bridge_ledger.DeadlineLaunch.read(launch_detail)
    tree = tape.tree
    tree.active.side_effect = [True, False, False]
    wrapper = Mock(side_effect=[True, False, False])
    stdout = Mock()
    monkeypatch.setattr(bridge_ledger, "sys", SimpleNamespace(
        argv=["reaper", "orphan-tape.db", "workspace", "s", "cx", "d", "1", launch_detail, "{}"], stdout=stdout))
    monkeypatch.setattr(bridge_ledger, "claim_wrapper_alive", wrapper)
    monkeypatch.setattr(bridge_ledger.DeadlineLaunch, "tree", lambda _: closing(tree))
    def commit_elsewhere(*_args: object, **_kwargs: object) -> int:
        with tape.conn:
            tape.conn.execute("INSERT INTO bridge_evidence (delivery_id,stream_id,peer_id,kind,certainty,detail) "
                              "VALUES ('d','s','cx','processes_dead','STARTED',?)",
                              (dumps({"invocation_no": 1, "proof": "job_active_zero"}),))
        return 0

    attempts = Mock(side_effect=commit_elsewhere if settled_elsewhere else [0, 1])
    monkeypatch.setattr(bridge_ledger, "reap_dead_asks", attempts)

    bridge_ledger.run_ask_reaper()

    assert attempts.call_count == (1 if settled_elsewhere else 2)
    if not settled_elsewhere:
        assert attempts.call_args_list[0] == attempts.call_args_list[1]
    assert attempts.call_args.kwargs["_witness"] == (launch, tree)
    tree.close.assert_called_once_with()


def test_sweeper_signal_then_zero_same_handle_settles(orphan_tape: OrphanTape, monkeypatch: pytest.MonkeyPatch):
    tape = orphan_tape
    tape.reserve_job()
    opened: list[str] = []

    @contextmanager
    def tree(launch: bridge_ledger.DeadlineLaunch):
        assert launch.job == test_orphan_deadline.JOB_NAME
        opened.append("open")
        try:
            yield tape.tree
        finally:
            assert tape.evidence()[-1][4] == "runtime_timeout"
            opened.append("close")

    monkeypatch.setattr(bridge_ledger.DeadlineLaunch, "tree", tree)
    tape.tree.active.return_value = True
    assert reap() == 1
    assert opened == ["open", "close"]
    assert reap() == 0
    tape.tree.terminate.assert_called_once_with()
    detail = loads(str(tape.evidence()[-1][-1]))
    assert detail["proof"] == "job_active_zero"
    assert detail["signal_attribution"] == "confirmed"


def test_handle_lost_after_signal(orphan_tape: OrphanTape, monkeypatch: pytest.MonkeyPatch):
    tape = orphan_tape
    tape.reserve_job()
    tape.tree.active.side_effect = [True, True, OSError("observation lost")]
    tape.tree.terminate.side_effect = None
    tape.tree.terminate.return_value = True
    assert reap() == 0
    monkeypatch.setattr(bridge_ledger.DeadlineLaunch, "tree", lambda _: nullcontext(None))
    assert reap() == 0
    assert [event[4] for event in tape.evidence()] == ["orphan_timeout_requested", "orphan_timeout_signalled"]
    assert tape.state() == UNSETTLED
    tape.tree.terminate.assert_called_once_with()


def test_signal_poll_budget(orphan_tape: OrphanTape, monkeypatch: pytest.MonkeyPatch):
    tape = orphan_tape
    tape.reserve_job()
    now, reads = 50.0, []

    def active():
        reads.append(now)
        return True

    def sleep(seconds: float) -> None:
        nonlocal now
        # An independent writer can take the lock while this observer waits.
        tape.conn.execute("BEGIN IMMEDIATE")
        tape.conn.rollback()
        now += seconds

    tape.clock.monotonic = lambda: now
    tape.clock.sleep = sleep
    tape.tree.active.side_effect = active
    tape.tree.terminate.side_effect = None
    tape.tree.terminate.return_value = True
    monkeypatch.setattr(bridge_ledger.DeadlineLaunch, "tree", Mock(return_value=closing(tape.tree)))
    assert reap() == 0
    assert reads == [50.0, 50.0, *(50.0 + quarter / 4 for quarter in range(21))]
    assert tape.state() == UNSETTLED
    tape.tree.terminate.assert_called_once_with()
    tape.tree.close.assert_called_once_with()


def test_same_owner_cannot_reacquire_reserved_job(orphan_tape: OrphanTape):
    orphan_tape.reserve_job()
    with orphan_tape.conn:
        orphan_tape.conn.execute("UPDATE bridge_claims SET expires_at=90")
    claims = ClaimStore(Path("orphan-tape.db").resolve(), lambda: "workspace", clock=lambda: 100)
    with pytest.raises(ClaimHeldError):
        claims.acquire("cx", "s", "owner", 60)
    assert orphan_tape.state()[0] == ("workspace", "s", "cx", "owner", 1, 90)
