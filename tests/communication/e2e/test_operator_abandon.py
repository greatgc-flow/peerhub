"""Operator closure through the public CLI, including pre-0.29.2 queued prompts."""
from __future__ import annotations

import json
import sqlite3
from contextlib import closing
from pathlib import Path

import pytest

from peerhub.cli.app import main
from peerhub.core.shell import format_shell_command
from peerhub.core.store import CoreStore
from peerhub.extensions.ask import ask
from peerhub.extensions.bridge_ledger import ASK_KEY_PREFIX
from peerhub.extensions.bridge_recovery import stranded
from peerhub.extensions.recovery_classification import select_guidance_code
from tests.communication.fakes import FakeRuntimeTarget


@pytest.mark.parametrize("queue", ["keep", "cancel"])
def test_operator_closes_only_the_named_ask_and_handles_the_previewed_queue(tmp_path: Path, queue: str, capsys):
    db = tmp_path / "store" / "core.db"
    runtime = FakeRuntimeTarget().script_deliver(("started", "first"), ("timeout", 1, True))
    def turn(prompt: str, request: str):
        return ask(db, "worker", prompt, stream_id="work", request_id=request, workspace=tmp_path, runtime=runtime)

    first = turn("first", "one")
    assert first["status"] == "uncertain"
    store = CoreStore(db)
    prompt = store.read_records("work", 0, 1)[0]
    queued = store.append_record(stream_id="work", author_peer_id=prompt.author_peer_id, kind="prompt", body="second",
                                 metadata=prompt.metadata, targets=prompt.targets, idempotency_key=ASK_KEY_PREFIX + "two",
                                 created_at=prompt.created_at)
    args = ["--db", str(db), "monitor", "abandon", "--stream", "work", "--ask", prompt.record_id]
    assert main(["--db", str(db), "diag", "health", "--stream", "work", "--json"]) == 0
    assert json.loads(capsys.readouterr().out)["health"]["action"] == format_shell_command(["peerhub", *args])
    def dump():
        with closing(sqlite3.connect(db)) as conn:
            return list(conn.iterdump())

    initial = dump()
    assert main([*args, "--json"]) == 0
    preview = json.loads(capsys.readouterr().out)
    assert preview["status"] == "preview" and preview["queued_records"] == [queued.record_id]
    assert {"recorded_head", "current_head", "working_tree_files"} <= preview.keys()
    assert dump() == initial
    for extra in (["--queue", queue], ["--cause", "caller lost"]):
        assert main([*args, "--apply", *extra]) != 0
        capsys.readouterr()
        assert dump() == initial
    apply = [*args, "--apply", "--queue", queue, "--cause", "caller lost", "--json"]
    assert main(apply) == 0
    output = capsys.readouterr()
    assert json.loads(output.err)["status"] == "preview"
    closed = json.loads(output.out)
    settled = dump()
    assert main(apply) == 0 and json.loads(capsys.readouterr().out) == closed
    assert dump() == settled
    with closing(sqlite3.connect(db)) as conn:
        assert conn.execute("SELECT certainty,acked,response_record_id FROM bridge_deliveries WHERE delivery_id=?",
                            (first["delivery_id"],)).fetchone() == ("STARTED", 1, None)
        assert not conn.execute("SELECT 1 FROM bridge_reconciliations").fetchall()
        assert conn.execute("SELECT COUNT(*) FROM bridge_evidence WHERE kind='operator_closed'").fetchone()[0] == (
            1 if queue == "keep" else 2)
    runtime.calls.clear()
    repeated = turn("first", "one")
    assert (repeated["status"], repeated["cause"]) == ("abandoned", "caller lost")
    assert runtime.calls == []
    second = turn("second", "two")
    assert second["status"] == ("delivered" if queue == "keep" else "cancelled")
    assert runtime.count("deliver") == (1 if queue == "keep" else 0)
    assert turn("third", "three")["status"] == "delivered"
    assert prompt.record_id not in [call[2] for call in runtime.calls if call[0] == "deliver"]
    assert all(prompt.record_id not in history for history in runtime.catch_ups)
    if queue == "cancel":
        assert all(queued.record_id not in history for history in runtime.catch_ups)


def test_a_kept_prompt_is_closed_by_an_ask_with_another_id(tmp_path: Path, capsys):
    db = tmp_path / "store" / "core.db"
    runtime = FakeRuntimeTarget().script_deliver(("started", "first"), ("timeout", 1, True))
    def turn(prompt: str, request: str):
        return ask(db, "worker", prompt, stream_id="work", request_id=request, workspace=tmp_path, runtime=runtime)

    first = turn("first", "one")
    prompt = CoreStore(db).read_records("work", 0, 1)[0]
    queued = CoreStore(db).append_record(
        stream_id="work", author_peer_id=prompt.author_peer_id, kind="prompt", body="second", metadata=prompt.metadata,
        targets=prompt.targets, idempotency_key=ASK_KEY_PREFIX + "two", created_at=prompt.created_at)
    assert main(["--db", str(db), "monitor", "abandon", "--stream", "work", "--ask", first["record_id"],
                 "--apply", "--queue", "keep", "--cause", "caller lost"]) == 0
    capsys.readouterr()
    runtime.calls.clear()

    third = turn("third", "three")

    assert third["status"] == "delivered"
    assert third["closed_unstarted"] == [{"record_id": queued.record_id, "request_id": "two"}]
    assert turn("second", "two")["status"] == "failed_not_started"
    assert [call[2] for call in runtime.calls if call[0] == "deliver"] == [third["record_id"]]


@pytest.mark.parametrize("stat", [None, {"files": 1, "insertions": 3, "deletions": 1, "binary_files": 0}])
def test_operator_abandon_persists_the_stat_at_application(tmp_path, capsys, monkeypatch, stat):
    from peerhub.extensions import workspace_changes

    db = tmp_path / "store" / "core.db"
    runtime = FakeRuntimeTarget().script_deliver(("started", "first"), ("timeout", 1, True))
    first = ask(db, "worker", "first", stream_id="work", request_id="one", workspace=tmp_path, runtime=runtime)
    assert first["status"] == "uncertain"
    args = ["--db", str(db), "monitor", "abandon", "--stream", "work", "--ask", first["record_id"], "--json"]
    observed = []

    def sample(workspace):
        observed.append(workspace)
        return stat

    monkeypatch.setattr(workspace_changes, "working_tree_diff_stat", sample)
    assert main(args) == 0
    assert "working_tree_diff_stat_at_close" not in json.loads(capsys.readouterr().out)
    assert main([*args, "--apply", "--queue", "keep", "--cause", "caller lost"]) == 0
    assert json.loads(capsys.readouterr().out)["working_tree_diff_stat_at_close"] == stat
    assert main(args) == 0
    assert json.loads(capsys.readouterr().out)["working_tree_diff_stat_at_close"] == stat
    assert observed == [str(tmp_path)]


def test_only_an_unsettled_started_prompt_is_a_closure_candidate():
    with closing(sqlite3.connect(":memory:")) as conn:
        conn.row_factory = sqlite3.Row
        conn.executescript("""
            CREATE TABLE records(record_id,kind,metadata_json);
            CREATE TABLE bridge_deliveries(delivery_id,record_id,stream_id,peer_id,seq,certainty,acked,result_json);
            CREATE TABLE bridge_evidence(seq INTEGER PRIMARY KEY,delivery_id,kind,detail);
            CREATE TABLE bridge_claims(stream_id,peer_id,workspace_generation,expires_at);
            INSERT INTO records VALUES ('r','prompt','{}');
            INSERT INTO bridge_deliveries VALUES ('d','r','s','p',1,'STARTED',0,NULL);
            INSERT INTO bridge_evidence(delivery_id,kind,detail) VALUES ('d','no_terminal','{"termination_confirmed":true}');
        """)
        assert stranded(conn, "s", "p", "g")["record_id"] == "r"
        assert stranded(conn, "other", "p", "g") is None
        conn.execute("INSERT INTO bridge_evidence(delivery_id,kind,detail) VALUES ('d','refusal_detected',?)", ('{"task_outcome":"NOT_EXECUTED"}',))
        assert stranded(conn, "s", "p", "g") is None
        conn.execute("DELETE FROM bridge_evidence WHERE kind='refusal_detected'")
        for certainty, acked, result in [("STARTED", 1, None), ("STARTED", 0, '{"reason":"incomplete"}'),
                                         ("MAY_HAVE_STARTED", 0, None), ("TERMINAL", 0, None)]:
            conn.execute("UPDATE bridge_deliveries SET certainty=?,acked=?,result_json=?", (certainty, acked, result))
            assert stranded(conn, "s", "p", "g") is None


@pytest.mark.parametrize("process_state", ["alive", "orphan running", None, "gone, processes dead"])
def test_expired_or_superseded_claim_checks_original_processes(monkeypatch, process_state):
    from peerhub.extensions import bridge_recovery

    with closing(sqlite3.connect(":memory:")) as conn:
        conn.row_factory = sqlite3.Row
        conn.executescript("""
            CREATE TABLE records(record_id,kind,metadata_json);
            CREATE TABLE bridge_deliveries(delivery_id,record_id,stream_id,peer_id,seq,certainty,acked,result_json);
            CREATE TABLE bridge_evidence(seq INTEGER PRIMARY KEY,delivery_id,kind,detail);
            CREATE TABLE bridge_claims(stream_id,peer_id,workspace_generation,expires_at);
            INSERT INTO records VALUES ('r','prompt','{}');
            INSERT INTO bridge_deliveries VALUES ('d','r','s','p',1,'STARTED',0,NULL);
            INSERT INTO bridge_claims VALUES ('s','p','g',0);
            INSERT INTO bridge_evidence VALUES
                (1,'d','no_terminal','{"termination_confirmed":true}'),
                (2,'d','about_to_invoke','{"caller":{"ask_pid":123},"invocation_no":2}'),
                (3,'d','started','{"provider_pid":456,"invocation_no":2}');
        """)

        def process(caller, provider, *, require_parent_exit):
            assert json.loads(caller) == {"ask_pid": 123}
            assert json.loads(provider) == {"provider_pid": 456, "invocation_no": 2}
            assert require_parent_exit is False
            return process_state

        monkeypatch.setattr(bridge_recovery, "ask_process_state", process)
        assert (stranded(conn, "s", "p", "g") is not None) == (process_state == "gone, processes dead")
        conn.execute("UPDATE bridge_claims SET workspace_generation='other',expires_at=1e20")
        assert (stranded(conn, "s", "p", "g") is not None) == (process_state == "gone, processes dead")


def test_ask_replays_closure_committed_between_preflight_and_claim(tmp_path, monkeypatch):
    from peerhub.extensions import ask as ask_mod
    from peerhub.extensions.ask import open_ask_snapshot
    from peerhub.extensions.bridge_claims import ClaimStore
    from peerhub.extensions.bridge_recovery import apply_abandon, preview, read_abandon_generation

    db = tmp_path / "core.db"
    runtime = FakeRuntimeTarget().script_deliver(("started", "first"), ("timeout", 1, True))
    monkeypatch.setattr(ask_mod, "build_ask_target", lambda *args, **kwargs: runtime)
    opts = dict(db_path=db, peer_id="cx", prompt="question", stream_id="work", request_id="same",
                workspace=tmp_path, writable=True, expect_paths=["src/**"])
    first = ask(**opts)
    assert first["status"] == "uncertain"
    runtime.calls.clear()
    acquisitions = []
    acquire = ClaimStore.acquire

    def track(self, peer_id, stream_id, owner_id, lease_sec, **kwargs):
        acquisitions.append(owner_id.partition("-")[0])
        return acquire(self, peer_id, stream_id, owner_id, lease_sec, **kwargs)

    def close_between_reads(path):
        with closing(open_ask_snapshot(path)) as conn:
            inspection = preview(conn, "work", first["record_id"], read_abandon_generation(path))
        assert apply_abandon(path, inspection, "stopped caller", "keep")["status"] == "abandoned"

    monkeypatch.setattr(ClaimStore, "acquire", track)
    replay = ask(**opts, before_claim=close_between_reads)
    assert acquisitions == ["abandon", "ask"]
    assert (replay["status"], replay["cause"], replay["requested_record_id"], replay["delivery_id"]) == (
        "abandoned", "stopped caller", first["record_id"], first["delivery_id"])
    assert replay["workspace_changes"] == {"status": "unavailable", "reason": "replay"}
    assert replay["scope_breach"] == {"status": "unavailable", "expected": ["src/**"]}
    assert ask(**opts) == replay
    assert runtime.calls == []


def test_abandon_apply_reports_marker_lost_after_preview(monkeypatch):
    from peerhub.extensions import bridge_recovery

    def missing(self, **kwargs):
        assert self.name == "workspace.generation"
        raise FileNotFoundError(self)

    def unexpected_claim(*args, **kwargs):
        pytest.fail("opened claims without a generation marker")

    monkeypatch.setattr(Path, "read_text", missing)
    monkeypatch.setattr(bridge_recovery, "ClaimStore", unexpected_claim)
    inspection = {"status": "preview", "stream_id": "work", "peer_id": "worker", "workspace_generation": "old"}
    with pytest.raises(ValueError, match="without workspace.generation"):
        bridge_recovery.apply_abandon(Path("core.db"), inspection, "stopped caller", "keep")


@pytest.mark.parametrize("apply", [[], ["--apply", "--cause", "caller lost", "--queue", "keep"]])
@pytest.mark.parametrize("marker_text", [None, " \n"])
def test_abandon_refuses_missing_or_empty_generation(tmp_path, capsys, apply, marker_text):
    db = tmp_path / "core.db"
    CoreStore(db)
    marker = tmp_path / "workspace.generation"
    if marker_text is not None:
        marker.write_text(marker_text, encoding="utf-8")
    assert main(["--db", str(db), "monitor", "abandon", "--stream", "work", "--ask", "missing", *apply]) == 2
    assert "Cannot abandon an ask" in capsys.readouterr().err
    assert (marker.read_text(encoding="utf-8") if marker.exists() else None) == marker_text


def test_explain_names_the_explicit_closure_controls(capsys):
    assert main(["explain", "monitor", "abandon", "--json"]) == 0
    entry = json.loads(capsys.readouterr().out)
    assert entry["recover"][0]["argv"] == ["peerhub", "monitor", "abandon", "--stream", "STREAM_ID", "--ask", "RECORD_ID"]
    for flag in ("--apply", "--cause", "--queue keep", "--queue cancel"):
        assert flag in entry["recover"][0]["prereqs"]
    for disposition in ("abandoned", "cancelled"):
        assert select_guidance_code(status=disposition, reason="operator_closed") == entry["code"]


def test_queue_cancellation_rolls_back_the_closure_on_partial_failure():
    from peerhub.extensions import bridge_registry, bridge_schema
    from peerhub.extensions.ask import _read_delivery_result
    from peerhub.extensions.bridge_claims import ClaimToken
    from peerhub.extensions.bridge_errors import IllegalCertaintyTransition
    from peerhub.extensions.bridge_ledger import BridgeLedger, PersistedRecord
    from peerhub.extensions.bridge_recovery import _close_in, preview
    from peerhub.extensions.profile_stats import reply_cause

    token = ClaimToken("generation", 2, "operator", "peer", "stream")
    with closing(sqlite3.connect(":memory:")) as conn:
        conn.row_factory = sqlite3.Row
        conn.executescript("""
            CREATE TABLE records(record_id PRIMARY KEY,stream_id,author_peer_id,position,kind,metadata_json,targets_json,body_json);
            CREATE TABLE bridge_claims(stream_id,peer_id,workspace_generation,expires_at);
            INSERT INTO records VALUES ('r1','stream','user',1,'prompt','{}','["peer"]','"first"');
            INSERT INTO records VALUES ('r2','stream','user',2,'prompt','{}','["peer"]','"second"');
        """)
        for statement in bridge_schema._DDL:
            conn.execute(statement)
        bridge_registry.initialize(conn, bridge_schema.upgrade_session_context, lambda _: None)
        for statement in bridge_schema._POST_REGISTRY_DDL:
            conn.execute(statement)
        did = BridgeLedger.insert_attempt(conn, token, PersistedRecord("r1", 1), 1)
        conn.execute("UPDATE bridge_deliveries SET certainty='STARTED' WHERE delivery_id=?", (did,))
        BridgeLedger._evidence(conn, "stream", "peer", "no_terminal", did, "STARTED", termination_confirmed=True)
        inspection = preview(conn, "stream", "r1", "generation")
        BridgeLedger._evidence(conn, "stream", "peer", "about_to_invoke", did, "STARTED", invocation_no=2)
        with pytest.raises(ValueError, match="Process cleanup could not be confirmed"):
            _close_in(conn, token, inspection, "lost caller", "cancel", 1.0)
        BridgeLedger._evidence(conn, "stream", "peer", "no_terminal", did, "STARTED", termination_confirmed=True)
        with pytest.raises(ValueError, match="Queued prompts changed"):
            _close_in(conn, token, {**inspection, "queued_records": []}, "lost caller", "cancel", 1.0)
        conn.execute("CREATE TRIGGER interrupt BEFORE INSERT ON bridge_deliveries WHEN NEW.record_id='r2' "
                     "BEGIN SELECT RAISE(ABORT,'cancel interrupted'); END")
        conn.commit()
        with pytest.raises(sqlite3.IntegrityError, match="cancel interrupted"), conn:
            _close_in(conn, token, inspection, "lost caller", "cancel", 1.0)
        assert not BridgeLedger.operator_closed_records(conn, "stream", "peer")
        assert tuple(conn.execute("SELECT acked,result_json FROM bridge_deliveries").fetchone()) == (0, None)
        conn.execute("DROP TRIGGER interrupt")
        with conn:
            closed = _close_in(conn, token, inspection, "lost caller", "cancel", 2.0)
        assert closed["working_tree_diff_stat_at_close"] is None
        assert preview(conn, "stream", "r1", "generation") == closed
        assert BridgeLedger.operator_closed_records(conn, "stream", "peer") == {"r1", "r2"}
        with pytest.raises(IllegalCertaintyTransition, match="operator-closed"):
            BridgeLedger._transition_at(conn, did, "TERMINAL", "terminal", 3.0)
        receipts = [_read_delivery_result(conn, r) for r in conn.execute("SELECT * FROM bridge_deliveries ORDER BY seq")]
        assert [(r["status"], r["certainty"], r["cause"]) for r in receipts] == [
            ("abandoned", "STARTED", "lost caller"), ("cancelled", "NOT_STARTED", "lost caller")]
        assert not conn.execute("SELECT 1 FROM bridge_reconciliations").fetchall()
        cancelled = conn.execute("SELECT delivery_id,terminal_at,result_json AS result,certainty,0 AS live "
                                 "FROM bridge_deliveries WHERE record_id='r2'").fetchone()
        assert reply_cause(cancelled) == ("refused", "cancelled")
