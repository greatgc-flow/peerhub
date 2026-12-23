"""#1308: an ask runs only its own prompt; a never-started one ahead of it is closed."""
import json
import sqlite3
import time
from contextlib import closing
from types import SimpleNamespace

import pytest

from peerhub.core.models import utc_now_iso
from peerhub.core.store import CoreStore
from peerhub.core.workspace import Workspace
from peerhub.extensions import dispatch_policy, monitor_activity, profile_stats
from peerhub.extensions.ask import ask
from peerhub.extensions.bridge import Bridge
from peerhub.extensions.bridge_claims import ClaimStore
from peerhub.extensions.bridge_errors import SessionError
from tests.communication.fakes import CrashInjected, FakeRuntimeTarget

STREAM = "s"
PREPARATION = ("prespawn_error", "missing executable")


@pytest.fixture
def db(tmp_path):
    return tmp_path / "core.db"


def send(db, request, *, runtime, prompt=None, **options):
    return ask(db, "cx", prompt or f"prompt of {request}", stream_id=STREAM, request_id=request,
               workspace=db.parent, runtime=runtime, **options)


def rows(db, query, *args):
    with closing(sqlite3.connect(db)) as conn:
        return conn.execute(query, args).fetchall()


def delivered(runtime):
    return [call[2] for call in runtime.calls if call[0] == "deliver"]


def record(db, request):
    return rows(db, "SELECT record_id FROM records WHERE idempotency_key=?", f"ask:{request}")[0][0]


def superseded(db):
    return [row[0] for row in rows(
        db, "SELECT d.record_id FROM bridge_evidence e JOIN bridge_deliveries d USING(delivery_id) "
            "WHERE e.kind='request_superseded' ORDER BY e.seq")]


def append(db, kind, key, *, body=None, targets=("cx",), **metadata):
    return CoreStore(db).append_record(stream_id=STREAM, author_peer_id="user", kind=kind, body={} if body is None else body,
                                       targets=list(targets), idempotency_key=key, metadata=metadata,
                                       created_at=utc_now_iso())


def failed_a(db, runtime):
    runtime.script_deliver(PREPARATION)
    first = send(db, "A", runtime=runtime)
    assert first["status"] == "failed_not_started"
    return first


def leave_queued(db, monkeypatch, how, runtime):
    """Ask A, stopped before any provider start in the named way."""
    if how == "preparation":
        failed_a(db, runtime)
    elif how == "session_unavailable":
        runtime.script_create(*[SessionError("no session")] * 3)
        assert send(db, "A", runtime=runtime)["status"] == "session_unavailable"
    elif how == "deferred":
        pact = SimpleNamespace(reserve=lambda *_: (SimpleNamespace(allowed=False, reason="busy"), None))
        with monkeypatch.context() as patch:
            patch.setattr(dispatch_policy.WorkspacePact, "configured", lambda *_: pact)
            assert send(db, "A", runtime=runtime)["status"] == "deferred"
    elif how == "killed_after_append":
        def die(*_args, **_kwargs):
            raise CrashInjected(how)

        with monkeypatch.context() as patch:
            patch.setattr(Bridge, "run_cycle", die)
            with pytest.raises(CrashInjected):
                send(db, "A", runtime=runtime)
    else:  # killed after the delivery row
        runtime.script_create(CrashInjected(how))
        with pytest.raises(CrashInjected):
            send(db, "A", runtime=runtime)


@pytest.mark.parametrize("how", ["preparation", "session_unavailable", "deferred", "killed_after_append",
                                 "killed_after_delivery"])
def test_the_next_ask_closes_a_never_started_prompt_and_runs_its_own(db, monkeypatch, how):
    runtime = FakeRuntimeTarget()
    leave_queued(db, monkeypatch, how, runtime)
    runtime.calls.clear()

    second = send(db, "B", runtime=runtime)

    assert (second["status"], second["record_id"]) == ("delivered", record(db, "B"))
    assert delivered(runtime) == [record(db, "B")]
    assert second["closed_unstarted"] == [{"record_id": record(db, "A"), "request_id": "A"}]
    runtime.calls.clear()
    replay = send(db, "A", runtime=runtime)
    assert (replay["status"], replay["error"]["code"]) == ("failed_not_started", "delivery_failed")
    assert "new request id" in replay["error"]["message"] and runtime.calls == []


@pytest.mark.parametrize("kind", ["prompt", "note"])
def test_the_close_stops_at_the_first_record_it_may_not_close(db, kind):
    runtime = FakeRuntimeTarget()
    send(db, "seed", runtime=runtime)
    append(db, "control.pause", "pause")
    for request in ("A1", "A2"):
        assert send(db, request, runtime=runtime)["processed_status"] == "paused"
    hand = append(db, kind, "hand", body="by hand", session_selector="latest")
    assert send(db, "A3", runtime=runtime)["processed_status"] == "paused"
    append(db, "control.resume", "resume")
    runtime.calls.clear()

    result = send(db, "B", runtime=runtime)

    assert result["status"] == "pending_earlier_record" and result["record_id"] == hand.record_id
    assert delivered(runtime) == [hand.record_id]
    assert superseded(db) == [record(db, "A1"), record(db, "A2")]
    assert rows(db, "SELECT count(*) FROM bridge_deliveries WHERE record_id=?", record(db, "A3")) == [(0,)]


@pytest.mark.parametrize("session", ["fresh_bootstrap", "native_resume", "local_resume"])
def test_a_closed_prompt_is_not_sent_as_history(db, session):
    runtime = FakeRuntimeTarget(native=session == "native_resume")
    options = {}
    if session != "fresh_bootstrap":
        first = send(db, "P", runtime=runtime)
        if session == "local_resume":
            assert send(db, "Q", runtime=runtime, fresh=True)["status"] == "delivered"
            options = {"session": first["session"]["handle"]}
    failed_a(db, runtime)
    runtime.catch_ups.clear()

    assert send(db, "B", runtime=runtime, **options)["status"] == "delivered"

    assert record(db, "A") not in runtime.catch_ups[-1]
    if session == "local_resume":
        assert record(db, "Q") in runtime.catch_ups[-1]  # the local catch-up path did run


def test_the_same_request_id_runs_until_another_ask_closes_it(db):
    runtime = FakeRuntimeTarget()
    failed_a(db, runtime)
    assert send(db, "A", runtime=runtime)["status"] == "delivered"  # guard: retry runs the same record
    runtime.script_deliver(PREPARATION)
    assert send(db, "C", runtime=runtime)["status"] == "failed_not_started"
    send(db, "B", runtime=runtime)
    runtime.calls.clear()

    replay = send(db, "C", runtime=runtime)

    assert replay["status"] == "failed_not_started" and runtime.calls == []


def uncertain_then_authorized(db, runtime):
    runtime.script_deliver(("timeout", 5))
    first = send(db, "A", runtime=runtime)
    assert first["status"] == "uncertain"
    reconcile(db, first)
    return first


def failed_retry(db, runtime):
    """Attempt 1 may have run; the authorized attempt 2 failed before start."""
    first = uncertain_then_authorized(db, runtime)
    runtime.script_deliver(PREPARATION)
    assert send(db, "A", runtime=runtime)["status"] == "failed_not_started"
    runtime.calls.clear()
    return first


def attempts_of_a(db):
    return rows(db, "SELECT attempt, certainty, acked FROM bridge_deliveries WHERE record_id=? ORDER BY attempt",
                record(db, "A"))


def assert_held_behind_a(result, runtime, db):
    assert (result["status"], result["processed_status"]) == ("pending_earlier_record", "blocked_uncertain")
    assert runtime.calls == [] and superseded(db) == []
    assert "queued" in result["error"]["message"] and "Nothing was stored" not in result["error"]["message"]


def test_another_ask_neither_runs_nor_closes_a_failed_retry(db):
    runtime = FakeRuntimeTarget()
    first = failed_retry(db, runtime)

    second = send(db, "B", runtime=runtime)

    assert_held_behind_a(second, runtime, db)
    assert (second["certainty"], second["delivery_id"]) == ("MAY_HAVE_STARTED", first["delivery_id"])
    message = second["error"]["message"]
    assert "Retry request ID A" in message and "new, unique --stream" in message
    assert "control.cancel" not in message
    assert send(db, "A", runtime=runtime)["status"] == "delivered"  # the named way on works


def test_a_cancel_never_releases_a_failed_retry(db):
    runtime = FakeRuntimeTarget()
    failed_retry(db, runtime)
    append(db, "control.cancel", "cancel")

    second = send(db, "B", runtime=runtime)

    assert_held_behind_a(second, runtime, db)
    message = second["error"]["message"]
    assert "Retry request ID" not in message and "new, unique --stream" in message
    assert attempts_of_a(db) == [(1, "MAY_HAVE_STARTED", 0), (2, "NOT_STARTED", 0)]
    assert send(db, "A", runtime=runtime)["status"] == "blocked_uncertain" and runtime.calls == []


def test_a_cancel_that_arrives_while_a_retry_is_prepared_does_not_release_the_stream(db, monkeypatch):
    runtime = FakeRuntimeTarget()
    uncertain_then_authorized(db, runtime)
    runtime.calls.clear()
    fire = Bridge._fire

    def cancel_during_preparation(self, point):
        if point == "bridge.before_session_resolve":
            append(db, "control.cancel", "cancel")
        return fire(self, point)

    with monkeypatch.context() as patch:
        patch.setattr(Bridge, "_fire", cancel_during_preparation)
        retry = send(db, "A", runtime=runtime)

    assert retry["status"] == "blocked_uncertain"
    assert_held_behind_a(send(db, "B", runtime=runtime), runtime, db)
    assert delivered(runtime) == [] and attempts_of_a(db) == [(1, "MAY_HAVE_STARTED", 0), (2, "NOT_STARTED", 0)]


def test_an_ordinary_ask_takes_no_write_transaction_to_look_for_records_to_close(db, monkeypatch):
    runtime = FakeRuntimeTarget()
    writer = ClaimStore._writer
    taken = []

    def counting(path, *, uri=False):
        taken.append(path)
        return writer(path, uri=uri)

    monkeypatch.setattr(ClaimStore, "_writer", staticmethod(counting))

    def cost(request):
        taken.clear()
        assert send(db, request, runtime=runtime)["status"] == "delivered"
        return len(taken)

    send(db, "seed", runtime=runtime)  # the previous reply now sits between the offset and the next prompt
    cycle = Bridge.run_cycle

    def cycle_before_1308(self, *args, own_record=None, on_closed=None, **options):
        return cycle(self, *args, **options)  # no own record: the cycle looks for nothing to close

    with monkeypatch.context() as patch:
        patch.setattr(Bridge, "run_cycle", cycle_before_1308)
        before = cost("P")

    assert cost("Q") == before


@pytest.mark.parametrize("kind", ["prompt", "note"])
def test_only_a_prompt_with_an_ask_key_counts_as_an_asks(db, kind):
    runtime = FakeRuntimeTarget()
    send(db, "seed", runtime=runtime)
    hand = append(db, kind, "ask:hand", body="by hand", session_selector="latest")
    runtime.calls.clear()

    result = send(db, "B", runtime=runtime)

    if kind == "prompt":  # closed like any ask's prompt that never started
        assert (result["status"], delivered(runtime)) == ("delivered", [record(db, "B")])
        assert result["closed_unstarted"] == [{"record_id": hand.record_id, "request_id": "hand"}]
    else:  # not an ask's: delivered as before, and the stream moves on
        assert (result["status"], result["record_id"]) == ("pending_earlier_record", hand.record_id)
        assert delivered(runtime) == [hand.record_id] and superseded(db) == []
        assert send(db, "B", runtime=runtime)["status"] == "delivered"


def reconcile(db, first):
    bridge = Bridge(CoreStore(db), ClaimStore(db, Workspace(db.parent).generation), owner_id="operator")
    authorization = append(db, "control.reconcile", "retry", targets=(),
                           body={"decision": "RETRY", "delivery_id": first["delivery_id"]})
    bridge.reconcile_uncertain(first["record_id"], authorization)


@pytest.mark.parametrize("authorized", [False, True])
def test_another_ask_neither_runs_nor_closes_an_uncertain_turn(db, authorized):
    runtime = FakeRuntimeTarget()
    runtime.script_deliver(("timeout", 5))
    first = send(db, "A", runtime=runtime)
    if authorized:
        reconcile(db, first)
    runtime.calls.clear()

    second = send(db, "B", runtime=runtime)

    assert second["processed_status"] == "blocked_uncertain"
    assert runtime.calls == [] and superseded(db) == []
    if authorized:
        assert "control.cancel" not in second["error"]["message"]
        assert send(db, "A", runtime=runtime)["status"] == "delivered"  # only its own id runs it


def test_a_cancel_never_closes_a_turn_that_may_have_run(db):
    runtime = FakeRuntimeTarget()

    def die():
        raise CrashInjected("after_marker")

    runtime.script_deliver(("call", die))
    with pytest.raises(CrashInjected):
        send(db, "A", runtime=runtime)
    append(db, "control.cancel", "cancel")
    runtime.calls.clear()

    second = send(db, "B", runtime=runtime)

    assert second["processed_status"] == "blocked_uncertain" and runtime.calls == []
    assert rows(db, "SELECT certainty, acked, result_json FROM bridge_deliveries") == [("MAY_HAVE_STARTED", 0, None)]


def test_an_accepted_cancel_is_kept(db, monkeypatch):
    runtime = FakeRuntimeTarget()
    leave_queued(db, monkeypatch, "killed_after_delivery", runtime)
    append(db, "control.cancel", "cancel")
    runtime.calls.clear()

    second = send(db, "B", runtime=runtime)

    assert (second["status"], second["record_id"]) == ("delivered", record(db, "B"))
    assert superseded(db) == [] and "closed_unstarted" not in second
    assert send(db, "A", runtime=runtime)["status"] == "cancelled"
    assert delivered(runtime) == [record(db, "B")]


def test_a_retry_that_loses_to_a_close_runs_nothing(db):
    runtime = FakeRuntimeTarget()
    failed_a(db, runtime)
    hand = []

    def gate(acquire):
        send(db, "B", runtime=FakeRuntimeTarget(binding="other"))  # closes A before the retry has its claim
        hand.append(append(db, "prompt", "hand", body="by hand", session_selector="latest"))
        return acquire(False)

    runtime.calls.clear()
    retry = send(db, "A", runtime=runtime, launch_gate=gate)

    assert (retry["status"], retry["record_id"]) == ("failed_not_started", record(db, "A"))
    assert runtime.calls == [] and hand


def die_after_the_close(monkeypatch):
    def die(*_args, **_kwargs):
        raise CrashInjected("after_close")

    monkeypatch.setattr(Bridge, "begin_attempt", die)


def test_a_closed_prompt_counts_as_refused(db, monkeypatch):
    runtime = FakeRuntimeTarget()
    leave_queued(db, monkeypatch, "session_unavailable", runtime)  # no prespawn evidence
    with monkeypatch.context() as patch:
        die_after_the_close(patch)
        with pytest.raises(CrashInjected):
            send(db, "B", runtime=runtime)

    measured, = profile_stats.ask_measurements(str(db), record(db, "A"))
    assert (measured["reply"], measured["cause"]) == ("refused", "prespawn")
    with closing(sqlite3.connect(db)) as conn:
        conn.row_factory = sqlite3.Row
        activity = monitor_activity.read_activity_group(conn, str(db), time.time(), human=True, text_on=False,
                                                        liveness=lambda *_: None, process_probe=None,
                                                        output={}, errors={})
    assert activity is not None
    assert [(row["state"], row["note"]) for row in activity["asks"]] == [("error", "delivery_failed")]


@pytest.mark.parametrize("mode", [[], ["--json"], ["--quiet"], ["--final-only"]])
@pytest.mark.parametrize("closing_ask_fails", [False, True])
def test_the_closing_ask_reports_on_stderr_in_every_output_mode(tmp_path, monkeypatch, capsys, mode, closing_ask_fails):
    from peerhub.cli import main, monitor_refresh
    from peerhub.extensions import ask as module

    runtime = FakeRuntimeTarget().script_deliver(PREPARATION)
    monkeypatch.setattr(module, "CliRuntimeTarget", lambda *a, **kw: runtime)
    monkeypatch.setattr(monitor_refresh, "refresh_dispatch_quota", lambda *a, **kw: None)
    base = ["--db", str(tmp_path / "core.db"), "ask", "cx"]
    assert main([*base, "first", "--request-id", "A"]) == 1
    capsys.readouterr()
    if closing_ask_fails:
        die_after_the_close(monkeypatch)
        with pytest.raises(CrashInjected):
            main([*base, "second", "--request-id", "B", *mode])
    else:
        assert main([*base, "second", "--request-id", "B", *mode]) == 0
    captured = capsys.readouterr()

    lines = [line for line in captured.err.splitlines() if "never started" in line]
    assert len(lines) == 1 and "request ID A" in lines[0]
    if mode == ["--json"] and not closing_ask_fails:
        result = json.loads(captured.out)
        assert [row["request_id"] for row in result["closed_unstarted"]] == ["A"]
        assert lines[0] in result["stderr"]
