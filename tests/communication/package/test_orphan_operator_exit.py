"""Operator exit and replay on a fenced orphan reservation."""
import json
import shlex
import sqlite3
import tempfile
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing, nullcontext
from importlib import import_module
from pathlib import Path
from threading import Barrier, get_ident, local
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from peerhub.cli import main
from peerhub.cli.ask_hold import render_hold_receipt
from peerhub.extensions import bridge_ledger, bridge_recovery, bridge_schema
from peerhub.extensions.adapters.cli_runtime import CliRuntimeTarget
from peerhub.extensions.bridge_claims import ClaimHeldError, ClaimStore, StaleClaimError
from peerhub.extensions.bridge_recovery import invocation_stopped, job_unobservable_holds, orphan_override
from tests.communication.bridge.test_orphan_settlement_characterization import OrphanTape, orphan_tape, reap  # noqa: F401
from tests.communication.package.test_orphan_deadline import JOB_NAME, ledger  # noqa: F401

DB = Path("orphan-tape.db").resolve()


@pytest.fixture
def hold(orphan_tape: OrphanTape, monkeypatch: pytest.MonkeyPatch):
    orphan_tape.reserve_job()
    monkeypatch.setattr(bridge_ledger.DeadlineLaunch, "tree", lambda _: nullcontext(None))
    return orphan_tape


def test_override_missing_store():
    assert not DB.exists()
    with pytest.raises(FileNotFoundError):
        orphan_override(DB, "d", 1)
    assert not DB.exists()


def test_preview_includes_scoped_apply(hold: OrphanTape):
    before = hold.state()
    preview = orphan_override(DB, "d", 1)
    assert preview["status"] == "preview" and preview["reason"] == "job_unobservable"
    assert preview["apply_argv"] == ["peerhub", "--db", str(DB), "monitor", "orphan-override", "--delivery", "d", "--invocation", "1",
                                     "--apply", "--expect-fence", preview["fence"], "--reason", "REASON"]
    assert hold.state() == before and not hold.evidence() and not hold.passes


def test_release_unknown_guard(hold: OrphanTape):
    preview = orphan_override(DB, "d", 1)
    kwargs = dict(apply=True, expect_fence=preview["fence"], reason="Inspected the effects")
    first, second = orphan_override(DB, "d", 1, **kwargs), orphan_override(DB, "d", 1, **kwargs)
    assert first == second
    assert (first["status"], first["outcome"], first["termination_confirmed"]) == ("applied", "UNCERTAIN", None)
    assert hold.state()[1:] == (("d", 1, 1), ("STARTED", 0, None), (0, 1), 1)
    assert [event[4] for event in hold.evidence()] == ["orphan_hold_overridden"]
    assert not invocation_stopped(hold.conn, "d")
    hold.tree.terminate.assert_not_called()
    claim = ClaimStore(DB, lambda: "workspace").acquire("cx", "s", "next", 60)
    assert claim.generation == 2


@pytest.mark.parametrize("ledger", ["NOT_STARTED"], indirect=True)
def test_override_promotes_reserved_not_started_invocation(hold: OrphanTape):
    assert hold.state()[2] == ("NOT_STARTED", 0, None)
    preview = orphan_override(DB, "d", 1)
    kwargs = dict(apply=True, expect_fence=preview["fence"], reason="Checked effects")
    first = orphan_override(DB, "d", 1, **kwargs)
    assert first["status"] == "applied"
    assert hold.state()[2:4] == (("MAY_HAVE_STARTED", 0, None), (0, 1))
    assert [(event[4], event[5]) for event in hold.evidence()] == [
        ("invocation_unresolved_recovered", "MAY_HAVE_STARTED"), ("orphan_hold_overridden", "MAY_HAVE_STARTED"),
    ]
    assert orphan_override(DB, "d", 1, **kwargs)["audit_id"] == first["audit_id"]
    assert hold.state()[4] == 1


@pytest.mark.parametrize(("fence", "reason", "cause"), [(None, None, "expected_fence_required"),
                                                       ("H", "REASON", "override_reason_required")])
def test_missing_expect_fence(hold: OrphanTape, fence: str | None, reason: str | None, cause: str):
    before = hold.state()
    result = orphan_override(DB, "d", 1, apply=True, expect_fence=fence, reason=reason)
    assert (result["status"], result["reason"]) == ("refused", cause)
    assert hold.state() == before and not hold.passes and not hold.evidence()


@pytest.mark.parametrize(("wrapper", "cause"), [(None, "wrapper_unverified"), (False, "tree_active")])
def test_override_rechecks_process(hold: OrphanTape, monkeypatch: pytest.MonkeyPatch, wrapper: bool | None, cause: str):
    preview = orphan_override(DB, "d", 1)
    monkeypatch.setattr(bridge_ledger, "claim_wrapper_alive", Mock(return_value=wrapper))
    hold.tree.active.return_value = True
    monkeypatch.setattr(bridge_ledger.DeadlineLaunch, "tree", lambda _: nullcontext(hold.tree))
    assert orphan_override(DB, "d", 1, apply=True, expect_fence=preview["fence"], reason="Checked effects")["reason"] == cause
    assert not hold.evidence()


def test_fence_changed(hold: OrphanTape):
    preview = orphan_override(DB, "d", 1)
    with hold.conn:
        hold.conn.execute("UPDATE bridge_claims SET generation=2,owner_id='successor',expires_at=300")
    assert orphan_override(DB, "d", 1, apply=True, expect_fence=preview["fence"], reason="Checked effects")["reason"] == "override_fence_changed"
    assert hold.state()[0][-3:] == ("successor", 2, 300) and not hold.evidence()


def test_late_natural_exit_wins(hold: OrphanTape, monkeypatch: pytest.MonkeyPatch):
    preview = orphan_override(DB, "d", 1)
    monkeypatch.setattr(bridge_ledger.DeadlineLaunch, "tree", lambda _: nullcontext(hold.tree))
    assert reap() == 1
    assert orphan_override(DB, "d", 1, apply=True, expect_fence=preview["fence"], reason="Checked effects")["reason"] == "override_fence_changed"
    assert [event[4] for event in hold.evidence()] == ["processes_dead"]
    assert invocation_stopped(hold.conn, "d")


def test_failed_commit(hold: OrphanTape, monkeypatch: pytest.MonkeyPatch):
    preview = orphan_override(DB, "d", 1)
    before = hold.state()
    connect = sqlite3.connect

    def connect_with_failure(database: str, **kwargs: object):
        conn = connect(database, **kwargs)
        if database == DB.as_uri() + "?mode=rw":
            conn.set_authorizer(lambda action, operation, *_: sqlite3.SQLITE_DENY
                                if action == sqlite3.SQLITE_TRANSACTION and operation == "COMMIT" else sqlite3.SQLITE_OK)
        return conn

    monkeypatch.setattr(sqlite3, "connect", connect_with_failure)
    with pytest.raises(sqlite3.DatabaseError, match="not authorized"):
        orphan_override(DB, "d", 1, apply=True, expect_fence=preview["fence"], reason="Checked effects")
    assert hold.state() == before and not hold.evidence()


def test_restore_between_preview_apply(hold: OrphanTape, monkeypatch: pytest.MonkeyPatch):
    preview = orphan_override(DB, "d", 1)
    read = Path.read_text
    monkeypatch.setattr(Path, "read_text", lambda path, **kwargs: "restored" if path.name == "workspace.generation" else read(path, **kwargs))
    with hold.conn:
        hold.conn.execute("UPDATE bridge_claims SET workspace_generation='restored'")
    assert orphan_override(DB, "d", 1, apply=True, expect_fence=preview["fence"], reason="Checked effects")["reason"] == "override_fence_changed"
    assert not hold.evidence()


def test_stale_completion_after_override(hold: OrphanTape):
    preview = orphan_override(DB, "d", 1)
    claims = ClaimStore(DB, lambda: "workspace", clock=lambda: 100)
    original = bridge_ledger.ClaimToken("workspace", 1, "owner", "cx", "s")
    assert orphan_override(DB, "d", 1, apply=True, expect_fence=preview["fence"], reason="Checked effects")["status"] == "applied"
    # The override used wall time. Advance the old lease before a new owner claims the lane.
    with hold.conn:
        hold.conn.execute("UPDATE bridge_claims SET expires_at=90")
    successor = claims.acquire("cx", "s", "replacement", 60)
    with pytest.raises(StaleClaimError):
        with claims.fenced(original):
            pytest.fail("overridden invocation could publish a late result")
    claims.assert_current(successor)
    assert hold.state()[2:4] == (("STARTED", 0, None), (0, 1))


def test_diag_counts_current_fences(hold: OrphanTape, monkeypatch: pytest.MonkeyPatch):
    with hold.conn:
        for stream, delivery, wrapper in (("s2", "d2", 2), ("live", "d3", 3)):
            hold.conn.execute("INSERT INTO streams(stream_id,state,created_at) VALUES (?,'open','fixed')", (stream,))
            hold.conn.execute("INSERT INTO bridge_claims VALUES (?,'cx','owner',1,200,60,'workspace')", (stream,))
            hold.conn.execute("INSERT INTO bridge_deliveries (delivery_id,seq,stream_id,peer_id,record_id,record_position,"
                              "attempt,certainty,claim_generation,acked) VALUES (?,?,?,'cx',?,1,1,'NOT_STARTED',1,0)",
                              (delivery, wrapper, stream, delivery))
            hold.conn.execute("UPDATE bridge_deliveries SET certainty='STARTED' WHERE delivery_id=?", (delivery,))
            hold.conn.execute("INSERT INTO bridge_invocations (delivery_id,invocation_no,stream_id,peer_id,claim_generation) "
                              "VALUES (?,1,?,'cx',1)", (delivery, stream))
            hold.conn.execute("INSERT INTO bridge_evidence (delivery_id,stream_id,peer_id,kind,certainty,detail) "
                              "SELECT ?,?,peer_id,kind,certainty,json_set(detail,'$.caller.ask_pid',?) FROM bridge_evidence "
                              "WHERE delivery_id='d' AND kind IN ('about_to_invoke','launch_reserved') ORDER BY seq", (delivery, stream, wrapper))
    monkeypatch.setattr(bridge_ledger, "claim_wrapper_alive", lambda raw, **_: json.loads(raw).get("ask_pid") == 3)
    before = hold.conn.total_changes
    for _ in range(2):
        assert job_unobservable_holds(DB, None, None) == 2
    preview = orphan_override(DB, "d", 1)
    assert hold.conn.total_changes == before and not hold.passes
    assert orphan_override(DB, "d", 1, apply=True, expect_fence=preview["fence"], reason="Checked effects")["status"] == "applied"
    assert job_unobservable_holds(DB, None, None) == 1
    hold.tree.terminate.assert_not_called()


@pytest.fixture
def blocked_ask(hold: OrphanTape, monkeypatch: pytest.MonkeyPatch):
    ask_module = import_module("peerhub.extensions.ask")
    stat = Path.stat
    monkeypatch.setattr(Path, "stat", lambda path, *args, **kwargs: SimpleNamespace(st_size=1) if path == DB else stat(path, *args, **kwargs))
    store = Mock()
    monkeypatch.setattr(ask_module, "CoreStore", Mock(return_value=store))
    monkeypatch.setattr(bridge_schema, "initialize", Mock())
    # #1052: the tape store lives in the current directory, so the read-only workspace must be elsewhere.
    runtime = CliRuntimeTarget("cx", tempfile.gettempdir(), command=["provider-must-not-start"])
    provider = Mock(side_effect=AssertionError("unexpected provider start"))
    monkeypatch.setattr(runtime, "deliver_supervised", provider)
    metadata = dict(runtime_kind=runtime.runtime_kind, binding=runtime.binding(), session_selector="latest",
                    adapter_fingerprint=runtime.fingerprint(), workspace_generation="workspace")
    with hold.conn:
        hold.conn.execute("ALTER TABLE bridge_deliveries ADD COLUMN session_snapshot_json TEXT")
        hold.conn.execute("INSERT INTO records (record_id,stream_id,position,author_peer_id,kind,body_json,targets_json,"
                          "metadata_json,idempotency_key,payload_digest,created_at,appended_at) "
                          "VALUES ('r','s',1,'user','prompt','\"question\"','[\"cx\"]',?,'ask:original','fixture','fixed','fixed')",
                          (json.dumps(metadata),))
    return ask_module.ask, runtime, provider, store


@pytest.mark.parametrize("request_id", ["original", "new"])
def test_empty_but_unobservable_offers_fresh_stream(hold: OrphanTape, blocked_ask, request_id):
    ask, runtime, provider, store = blocked_ask
    with hold.conn:
        hold.conn.execute("UPDATE bridge_claims SET expires_at=90")
    result = ask(DB, "cx", "question", stream_id="s", request_id=request_id, runtime=runtime, orphan_receipts=True)
    assert (result["status"], result["reason"], result["stream_id"], result["delivery_id"]) == (
        "blocked_uncertain", "job_unobservable", "s", "d")
    assert result["downstream"] is None and result["termination_confirmed"] is None
    assert result["next"] == "fresh_stream_for_independent_work"
    text = render_hold_receipt(result)
    assert text is not None
    action, command = text.split(" | ")
    assert action == result["next"]
    assert shlex.split(command) == ["peerhub", "ask", "cx", "--fresh", "--stream", "NEW_UNIQUE_STREAM",
                                    "--request-id", "NEW_REQUEST", "--query-file", "HANDOFF.md"]
    assert "orphan-override --delivery d --invocation 1" in result["recovery_command"]
    assert hold.state()[0] == ("workspace", "s", "cx", "owner", 1, 90)
    store.append_record.assert_not_called()
    store.create_stream.assert_not_called()
    provider.assert_not_called()


def test_blocked_uncertain_records_claim_refused_without_touching_the_hold(hold: OrphanTape, blocked_ask):
    # R-claim-refused-observation: the held-invocation receipt branch records once, read-only against the claim (#1065).
    ask, runtime, provider, _ = blocked_ask
    with hold.conn:
        hold.conn.execute("UPDATE bridge_claims SET expires_at=90")
    before = hold.state()
    for _ in range(2):
        result = ask(DB, "cx", "question", stream_id="s", request_id="new", runtime=runtime, orphan_receipts=True)
        assert result["status"] == "blocked_uncertain"
    rows = hold.conn.execute("SELECT source,payload_json FROM observations WHERE kind='claim_refused'").fetchall()
    assert [(source, json.loads(payload)["branch"], json.loads(payload)["owner_id"]) for source, payload in rows] == [
        ("session_bridge.ask", "blocked_uncertain", "owner")]
    assert hold.state() == before  # claim, delivery, invocation and evidence unchanged
    hold.tree.terminate.assert_not_called()
    provider.assert_not_called()


def test_original_request_stays_uncertain(hold: OrphanTape, blocked_ask):
    ask, runtime, provider, store = blocked_ask
    preview = orphan_override(DB, "d", 1)
    assert orphan_override(DB, "d", 1, apply=True, expect_fence=preview["fence"], reason="Checked effects")["status"] == "applied"
    result = ask(DB, "cx", "question", stream_id="s", request_id="original", runtime=runtime, orphan_receipts=True)
    assert (result["outcome"], result["termination_confirmed"]) == ("UNCERTAIN", None)
    store.append_record.assert_not_called()
    provider.assert_not_called()
    assert hold.conn.execute("SELECT count(*) FROM bridge_invocations").fetchone()[0] == 1


def test_legacy_orphan_receipt_requires_proof(hold: OrphanTape, blocked_ask):
    ask, runtime, provider, _ = blocked_ask
    with hold.conn:
        hold.conn.execute("INSERT INTO bridge_evidence (delivery_id,stream_id,peer_id,kind,certainty,detail) "
                          "VALUES ('d','s','cx','processes_dead','STARTED','{\"invocation_no\":1}')")
    result = ask(DB, "cx", "question", stream_id="s", request_id="original", runtime=runtime, orphan_receipts=True)
    assert (result["status"], result["reason"]) == ("blocked_uncertain", "tree_exit_unverified")
    provider.assert_not_called()
    assert not invocation_stopped(hold.conn, "d")


def test_abandon_does_not_bypass_hold(hold: OrphanTape, blocked_ask, capsys: pytest.CaptureFixture[str]):
    rc = main(["--db", str(DB), "monitor", "abandon", "--stream", "s", "--ask", "r",
               "--apply", "--cause", "Checked effects", "--queue", "keep"])
    assert rc == 2
    assert "confirmed process cleanup" in capsys.readouterr().err
    assert hold.state()[2:4] == (("STARTED", 0, None), (0, 1))
    assert not hold.evidence()


@pytest.mark.parametrize("legacy_death", [False, True], ids=["pid-only", "legacy-death"])
def test_abandon_requires_job_exit_with_pid_only_start(hold: OrphanTape, blocked_ask, capsys: pytest.CaptureFixture[str],
                                                       monkeypatch: pytest.MonkeyPatch, legacy_death: bool):
    events = [("about_to_invoke", {"invocation_no": 1, "caller": {}}),
              ("launch_reserved", {"invocation_no": 1, "provider_job": JOB_NAME}),
              ("started", {"invocation_no": 1, "provider_pid": 42, "provider_created": 123.0})]
    if legacy_death:
        events.append(("processes_dead", {"invocation_no": 1}))
    with hold.conn:
        hold.conn.execute("UPDATE bridge_claims SET expires_at=90")
        hold.conn.executemany("INSERT INTO bridge_evidence (delivery_id,stream_id,peer_id,kind,certainty,detail) "
                              "VALUES ('d','s','cx',?,'STARTED',?)", [(kind, json.dumps(detail)) for kind, detail in events])
    pid_probe = Mock(return_value=bridge_recovery.PROCESSES_DEAD)
    monkeypatch.setattr(bridge_recovery, "ask_process_state", pid_probe)
    before = hold.state()
    argv = ["--db", str(DB), "monitor", "abandon", "--stream", "s", "--ask", "r"]
    assert main(argv) == 2
    assert "confirmed process cleanup" in capsys.readouterr().err
    assert main([*argv, "--apply", "--cause", "Checked effects", "--queue", "keep"]) == 2
    assert not invocation_stopped(hold.conn, "d")
    assert hold.state() == before
    pid_probe.assert_not_called()


def test_abandon_accepts_proved_empty_hold(hold: OrphanTape, blocked_ask, capsys: pytest.CaptureFixture[str],
                                           monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(bridge_ledger.DeadlineLaunch, "tree", lambda _: nullcontext(hold.tree))
    rc = main(["--db", str(DB), "monitor", "abandon", "--stream", "s", "--ask", "r", "--apply", "--cause", "Checked effects",
               "--queue", "keep", "--json"])
    assert rc == 0, capsys.readouterr().err
    assert hold.state()[2][1] == 1
    assert [event[4] for event in hold.evidence()] == ["processes_dead", "operator_closed"]
    hold.tree.terminate.assert_not_called()


def test_compact_hold_has_action(blocked_ask):
    ask, runtime, provider, _ = blocked_ask
    with pytest.raises(ClaimHeldError):
        ask(DB, "cx", "question", stream_id="s", request_id="new", runtime=runtime)
    replay = ask(DB, "cx", "question", stream_id="s", request_id="original", runtime=runtime)
    assert replay["status"] == "blocked_uncertain" and "next" not in replay
    result = ask(DB, "cx", "question", stream_id="s", request_id="original", runtime=runtime, orphan_receipts=True)
    assert result["next"] == "fresh_stream_for_independent_work"
    assert render_hold_receipt(result) is not None
    provider.assert_not_called()


@pytest.mark.parametrize("contender", ["sweep", "override"])
def test_concurrent_sweep_and_override(hold: OrphanTape, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, contender: str):
    db = tmp_path / "store.db"
    with closing(sqlite3.connect(db)) as copy:
        hold.conn.backup(copy)
    (tmp_path / "workspace.generation").write_text("workspace", encoding="utf-8")
    operator_thread = get_ident()
    monkeypatch.setattr(bridge_ledger.DeadlineLaunch, "tree",
                        lambda _: nullcontext(None if get_ident() == operator_thread else hold.tree))
    preview = orphan_override(db, "d", 1)
    assert preview["status"] == "preview"

    ready, state = Barrier(2, timeout=5), local()

    def wrapper(*_args, **_kwargs):
        if get_ident() != operator_thread and not getattr(state, "seen", False):
            state.seen = True
            ready.wait()
        return False

    monkeypatch.setattr(bridge_ledger, "claim_wrapper_alive", wrapper)
    with ThreadPoolExecutor(max_workers=2) as work:
        sweep = work.submit(bridge_ledger.reap_dead_asks, db)
        if contender == "sweep":
            second = work.submit(bridge_ledger.reap_dead_asks, db)
            assert sweep.result(timeout=10) + second.result(timeout=10) == 1
        else:
            ready.wait()
            applied = orphan_override(db, "d", 1, apply=True, expect_fence=preview["fence"], reason="Checked effects")
            assert sweep.result(timeout=10) + int(applied["status"] == "applied") == 1
    with closing(sqlite3.connect(db)) as reader:
        assert reader.execute("SELECT count(*) FROM bridge_evidence WHERE kind IN "
                              "('processes_dead','orphan_hold_overridden')").fetchone()[0] == 1
        assert reader.execute("SELECT count(*) FROM expiry_log").fetchone()[0] == 1
        assert reader.execute("SELECT acked FROM bridge_deliveries").fetchone()[0] == 0
        assert reader.execute("SELECT read_through_position FROM offsets").fetchone()[0] == 0
