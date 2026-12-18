"""`peerhub diag running`: lease-active deliveries from existing tables; read-only, no provider calls."""
import hashlib
import json
import sqlite3
import time
from contextlib import closing, nullcontext
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from peerhub.cli.app import main
from peerhub.extensions import bridge_claims, bridge_registry, bridge_schema, caller, delivery_projections, liveness, process_tree
from peerhub.extensions.bridge_ledger import BridgeLedger
from peerhub.extensions.diag_running import MAX_ROWS, format_running, running_report
from peerhub.extensions.monitor_activity import read_activity_group
from peerhub.extensions.monitor_alerts import build_alerts
from tests.communication.harness.core import CoreHarness

pytestmark = [pytest.mark.integration, pytest.mark.diag]

NOW = 1_790_812_800.0
BINDING = "cx.standard/test-model/low#0123456789ab"


@pytest.fixture
def db(tmp_path):
    h = CoreHarness(tmp_path / "ws")
    with closing(sqlite3.connect(h.db_path)) as c:
        for stmt in bridge_schema._DDL:  # pyright: ignore[reportPrivateUsage]
            c.execute(stmt)
        c.execute(bridge_claims._DDL)  # pyright: ignore[reportPrivateUsage]
        # Created by the session-receipts layer in real stores: one session_call evidence row per delivery.
        c.execute("CREATE UNIQUE INDEX IF NOT EXISTS idx_be_session_call_once ON bridge_evidence(delivery_id) WHERE kind='session_call'")
        c.commit()
    return h.db_path


def add(db, n, *, certainty="STARTED", acked=0, claim_expires=NOW + 60.0, claim_generation=1, delivery_generation=1,
        stream=None, peer="cx", request_id=None, binding=BINDING, metadata=None, start="valid", evidence_rows=None,
        workspace_generation=None, with_record=True):
    """One delivery with its record, claim and (optionally) session_call evidence."""
    stream = stream or f"s{n}"
    request_id = request_id or f"req-{n}"
    meta = json.dumps({"binding": binding} if metadata is None else metadata)
    generation = workspace_generation or Path(db).parent.joinpath("workspace.generation").read_text(encoding="utf-8")
    with closing(sqlite3.connect(db)) as c:
        if with_record:
            c.execute("INSERT INTO records (record_id,stream_id,position,author_peer_id,kind,metadata_json,idempotency_key,"
                      "payload_digest,created_at,appended_at) VALUES (?,?,?,?,?,?,?,?,?,?)",
                      (f"r{n}", stream, 1, "user", "prompt", meta, f"ask:{request_id}", "digest",
                       "2026-10-01T00:00:00Z", "2026-10-01T00:00:00Z"))
        c.execute("INSERT OR REPLACE INTO bridge_claims (stream_id,peer_id,owner_id,generation,expires_at,lease_sec,workspace_generation) "
                  "VALUES (?,?,?,?,?,?,?)", (stream, peer, "owner", claim_generation, claim_expires, 60.0, generation))
        c.execute("INSERT INTO bridge_deliveries (delivery_id,seq,stream_id,peer_id,record_id,record_position,attempt,certainty,"
                  "claim_generation) VALUES (?,?,?,?,?,?,?,?,?)",
                  (f"d{n}", n, stream, peer, f"r{n}", 1, 1, "NOT_STARTED", delivery_generation))
        for step in {"NOT_STARTED": [], "MAY_HAVE_STARTED": ["MAY_HAVE_STARTED"], "STARTED": ["STARTED"],
                     "TERMINAL": ["STARTED", "TERMINAL"]}[certainty]:  # certainty is forward-only (DB trigger)
            c.execute("UPDATE bridge_deliveries SET certainty=? WHERE delivery_id=?", (step, f"d{n}"))
        if acked:
            c.execute("UPDATE bridge_deliveries SET acked=1 WHERE delivery_id=?", (f"d{n}",))
        rows = evidence_rows
        if rows is None and start == "valid":
            rows = [("session_call", "STARTED", json.dumps({"started_at": NOW - 30.0}))]
        elif rows is None and start == "malformed":
            rows = [("session_call", "STARTED", "not json")]
        for kind, cert, detail in rows or []:
            c.execute("INSERT INTO bridge_evidence (delivery_id,stream_id,peer_id,kind,certainty,detail) VALUES (?,?,?,?,?,?)",
                      (f"d{n}", stream, peer, kind, cert, detail))
        c.commit()


def report(db, **kw):
    return running_report(db, read_at=NOW, **kw)


def test_started_delivery_row_fields(db):
    add(db, 1)
    rep = report(db)
    assert rep["status"] == "OK" and rep["truncated"] is False
    assert rep["rows"] == [{
        "peer_id": "cx", "profile": "cx.standard", "binding": BINDING, "stream_id": "s1", "request_id": "req-1",
        "delivery_id": "d1", "certainty": "STARTED", "started_at": NOW - 30.0, "elapsed_s": 30.0,
        "lease_expires_in_s": 60.0, "caller": None, "relation": "unknown", "relation_basis": None}]


@pytest.fixture
def lease_store(monkeypatch):
    from peerhub.extensions.diag import ReadonlyDiag

    with closing(sqlite3.connect(":memory:")) as store:
        store.row_factory = sqlite3.Row
        store.execute("CREATE TABLE records (record_id TEXT PRIMARY KEY, idempotency_key TEXT, metadata_json TEXT, "
                      "body_json TEXT, kind TEXT DEFAULT 'prompt', stream_id TEXT, author_peer_id TEXT, reply_to TEXT)")
        for statement in bridge_schema._DDL:  # pyright: ignore[reportPrivateUsage]
            store.execute(statement)
        store.execute(bridge_claims._DDL)  # pyright: ignore[reportPrivateUsage]

        def open_snapshot(self):
            snapshot = sqlite3.connect(":memory:")
            store.backup(snapshot)
            snapshot.row_factory = sqlite3.Row
            return snapshot

        monkeypatch.setattr(ReadonlyDiag, "_open", open_snapshot)
        yield store


def seed_leases(store, count, *, peers=("cx",)):
    scopes = [(f"s{i}", peers[i % len(peers)]) for i in range(count)]
    with store:
        store.executemany(
            "INSERT INTO bridge_claims VALUES (?, ?, 'claim-owner', 1, ?, 60, 'test')",
            [(stream, peer, NOW + 60) for stream, peer in scopes],
        )
        store.executemany(
            "INSERT INTO bridge_deliveries "
            "(delivery_id,seq,stream_id,peer_id,record_id,record_position,attempt,certainty,claim_generation) "
            "VALUES (?, ?, ?, ?, ?, 1, 1, 'NOT_STARTED', 1)",
            [(f"d{i}", i, stream, peer, f"r{i}") for i, (stream, peer) in enumerate(scopes)],
        )


def test_peer_filter_applies_before_limit_and_scope_of_truncation(lease_store):
    seed_leases(lease_store, 4, peers=("cx", "cc"))
    limited = report(__file__, peer="cc", limit=1)
    assert [row["delivery_id"] for row in limited["rows"]] == ["d1"]
    assert limited["truncated"] and "more rows not shown" in format_running(limited)
    complete = report(__file__, peer="cc", limit=2)
    assert [row["delivery_id"] for row in complete["rows"]] == ["d1", "d3"]
    assert not complete["truncated"]
    empty = report(__file__, peer="ag", limit=1)
    assert not empty["rows"] and not empty["truncated"] and "(none)" in format_running(empty)
    partial = {**empty, "truncated": True}
    assert "more rows not shown" in format_running(partial) and "(none)" not in format_running(partial)


def test_reports_newest_caller_evidence_and_classifies_against_each_reader(lease_store, monkeypatch):
    from peerhub.extensions import caller

    monkeypatch.setenv("PEERHUB_OWNER", "reader-one")
    first = caller.detect_caller()
    second = {**first, "owner": "reader-two"}
    seed_leases(lease_store, 3)
    with lease_store:
        lease_store.executemany(
            "INSERT INTO bridge_evidence (delivery_id,stream_id,peer_id,kind,certainty,detail) "
            "VALUES (?, ?, 'cx', 'caller', 'NOT_STARTED', ?)",
            [("d0", "s0", json.dumps(second)), ("d0", "s0", json.dumps(first)), ("d1", "s1", json.dumps(second)),
             ("d2", "s2", "malformed")],
        )
    rows = report(__file__)["rows"]
    assert [(row["caller"]["owner"], row["relation"]) for row in rows[:2]] == [
        (first["owner"], "mine"), (second["owner"], "other")]
    assert rows[2]["caller"] is None and rows[2]["relation"] == "unknown"
    monkeypatch.setenv("PEERHUB_OWNER", second["owner"])
    assert [row["relation"] for row in report(__file__)["rows"]] == ["other", "mine", "unknown"]


def test_plan_counts_all_active_leases_while_running_report_limits_rows(lease_store):
    from peerhub.extensions.diag_running import MAX_ROWS, sample_load

    count = MAX_ROWS ** 3
    seed_leases(lease_store, count)
    limited = report(__file__)
    assert limited["truncated"] and len(limited["rows"]) == MAX_ROWS
    load = sample_load(__file__, read_at=NOW)
    assert load["active"] == count and load["peers"]["cx"] == {"active": count}
    assert load["active_by_relation"] == {"mine": 0, "other": 0, "unknown": count}


@pytest.fixture
def abandoned_leases(lease_store: sqlite3.Connection, monkeypatch: pytest.MonkeyPatch) -> sqlite3.Connection:
    monkeypatch.setattr(caller, "host_id", lambda: "test-host")
    monkeypatch.setattr(caller, "pid_namespace", lambda: "test-ns")
    monkeypatch.setattr(process_tree, "process_created", lambda pid: NOW - 30 if pid == 300 else None)
    monkeypatch.setattr(process_tree, "provider_descendant", lambda *_: False)
    monkeypatch.setattr(liveness, "windows_host", lambda: False)  # legacy evidence; Windows needs a `win:` identity
    seed_leases(lease_store, 4)
    with lease_store:
        for stmt in (*bridge_registry.DDL, *delivery_projections.DDL):
            lease_store.execute(stmt)
        lease_store.execute("UPDATE bridge_deliveries SET certainty='STARTED' WHERE delivery_id!='d2'")
        for i in range(4):
            stream, delivery = f"s{i}", f"d{i}"
            detail = dict(v=1, host="remote-host" if i == 3 else "test-host", ns="test-ns", tool="?", label="lead",
                          ask_pid=200 + i, ask_created=NOW - 60, caller_pid=100 + i, caller_created=NOW - 120)
            lease_store.execute("INSERT INTO bridge_evidence (delivery_id,stream_id,peer_id,kind,certainty,detail) "
                                "VALUES (?,?,'cx','caller','NOT_STARTED',?)", (delivery, stream, json.dumps(detail)))
            lease_store.execute("INSERT INTO bridge_invocations (delivery_id,invocation_no,stream_id,peer_id,claim_generation) "
                                "VALUES (?,1,?,'cx',1)", (delivery, stream))
            kind, certainty = ("about_to_invoke", "NOT_STARTED") if i == 2 else ("started", "STARTED")
            provider = dict(provider_pid=300 if i == 1 else 310 + i, provider_created=NOW - 30)
            lease_store.execute("INSERT INTO bridge_evidence (delivery_id,stream_id,peer_id,kind,certainty,detail) "
                                "VALUES (?,?,'cx',?,?,?)", (delivery, stream, kind, certainty, "{}" if i == 2 else json.dumps(provider)))
            if i == 2:
                lease_store.execute("INSERT INTO bridge_evidence (delivery_id,stream_id,peer_id,kind,certainty,detail) "
                                    "VALUES (?,?,'cx','launch_reserved','NOT_STARTED',?)",
                                    (delivery, stream, json.dumps(provider)))
    return lease_store


def test_monitor_and_diag_report_dead_asks_and_orphans_without_writes(
    abandoned_leases: sqlite3.Connection, monkeypatch: pytest.MonkeyPatch,
) -> None:
    from peerhub.extensions import monitor_activity
    from peerhub.extensions.diag_running import sample_load

    monkeypatch.setattr(monitor_activity, "read_stall", lambda *args, **kw: pytest.fail("unproved liveness reached stall reader"))

    def activity(at: float) -> dict[str, Any]:
        data = read_activity_group(abandoned_leases, __file__, at, human=True, text_on=True,
                                   liveness=None, process_probe=None, output={}, errors={})
        assert data is not None
        return data

    before = list(abandoned_leases.iterdump())
    data = activity(NOW)
    asks = {row["name"]: row for row in data["asks"]}
    assert data["counts"]["running"] == 2
    assert (asks["s0"]["state"], asks["s0"]["certainty"], asks["s0"]["ended_exact"]) == (
        "gone, processes dead", "UNKNOWN", False)
    assert asks["s1"]["state"] == "orphan running" and asks["s1"]["ended_at"] is None
    assert asks["s1"]["stall"] is None
    for activity_at in (data, activity(NOW + 3000)):
        alerts = build_alerts(asks=activity_at["asks"], pools=None, accounts=None, facts_report=None, failures=[], now=NOW)
        assert [(a["code"], a["kind"], a["subject"]) for a in alerts] == [("a2", "orphan running", "cx s1")]
    overdue = activity(NOW + 61)["asks"]
    assert next(row for row in overdue if row["state"] == "overdue")["stall"] is None
    alerts = build_alerts(asks=overdue, pools=None, accounts=None, facts_report=None,
                          failures=[], now=NOW + 61)
    assert [(a["kind"], a["subject"]) for a in alerts] == [("orphan running", "cx s1"), ("overdue", "cx s3")]
    diag = report(__file__)
    assert [row.get("state") for row in diag["rows"]] == [
        "gone, processes dead", "orphan running", "gone, processes dead", None]
    assert "gone, processes dead" in format_running(diag) and "orphan running" in format_running(diag)
    assert sample_load(__file__, read_at=NOW)["active"] == 2
    assert list(abandoned_leases.iterdump()) == before


def test_dead_ask_release_is_idempotent_and_preserves_uncertainty(abandoned_leases: sqlite3.Connection) -> None:
    for now, expected in ((NOW, 2), (NOW + 1, 0)):
        candidates = _dead_candidates(abandoned_leases, now)
        with abandoned_leases:
            abandoned_leases.execute("BEGIN IMMEDIATE")
            assert BridgeLedger.release_dead_asks(abandoned_leases, "test", now, candidates) == expected
    assert [tuple(row) for row in abandoned_leases.execute(
        "SELECT stream_id,expires_at,generation FROM bridge_claims ORDER BY stream_id")] == [
        ("s0", NOW, 1), ("s1", NOW + 60, 1), ("s2", NOW, 1), ("s3", NOW + 60, 1)]
    assert [tuple(row) for row in abandoned_leases.execute(
        "SELECT delivery_id,certainty,result_json,acked FROM bridge_deliveries ORDER BY seq")] == [
        ("d0", "STARTED", None, 0), ("d1", "STARTED", None, 0),
        ("d2", "MAY_HAVE_STARTED", None, 0), ("d3", "STARTED", None, 0)]
    assert [tuple(row) for row in abandoned_leases.execute(
        "SELECT delivery_id,json_extract(detail,'$.reason'),json_extract(detail,'$.outcome') "
        "FROM bridge_evidence WHERE kind='processes_dead' ORDER BY delivery_id")] == [
        ("d0", "processes_dead", "UNCERTAIN"), ("d2", "processes_dead", "UNCERTAIN")]
    assert BridgeLedger.open_invocation(abandoned_leases, "d2") is None
    assert {row["delivery_id"] for row in report(__file__)["rows"]} == {"d1", "d3"}


def test_retry_uses_current_invocation_and_only_its_process_evidence(abandoned_leases: sqlite3.Connection) -> None:
    conn = abandoned_leases
    with conn:
        conn.execute("UPDATE bridge_claims SET generation=2 WHERE stream_id='s2'")
        conn.execute("INSERT INTO bridge_evidence (delivery_id,stream_id,peer_id,kind,certainty,detail) "
                     """VALUES ('d2','s2','cx','prespawn_failure','NOT_STARTED','{"invocation_no":1}')""")
        conn.execute("INSERT INTO bridge_invocation_resolutions VALUES ('d2',1,'prespawn_failure',1)")
        conn.execute("INSERT INTO bridge_invocations (delivery_id,invocation_no,stream_id,peer_id,claim_generation) "
                     "VALUES ('d2',2,'s2','cx',2)")
        caller_detail = dict(v=1, host="test-host", ns="test-ns", ask_pid=450, ask_created=NOW - 1)
        conn.execute("INSERT INTO bridge_evidence (delivery_id,stream_id,peer_id,kind,certainty,detail) "
                     "VALUES ('d2','s2','cx','about_to_invoke','NOT_STARTED',?)",
                     (json.dumps(dict(invocation_no=2, caller=caller_detail)),))
        conn.execute("UPDATE bridge_claims SET expires_at=? WHERE stream_id!='s2'", (NOW - 1,))
    (row,) = report(__file__)["rows"]
    assert row["delivery_id"] == "d2" and row["caller"]["ask_pid"] == 450
    assert "state" not in row  # the first invocation's launch is not evidence about this retry
    candidates = _dead_candidates(conn, NOW)
    with conn:
        conn.execute("BEGIN IMMEDIATE")
        BridgeLedger.release_dead_asks(conn, "test", NOW, candidates)
        assert BridgeLedger.open_invocation(conn, "d2") == 2
        conn.execute("INSERT INTO bridge_evidence (delivery_id,stream_id,peer_id,kind,certainty,detail) "
                     "VALUES ('d2','s2','cx','launch_reserved','NOT_STARTED',?)",
                     (json.dumps(dict(invocation_no=2, provider_pid=451, provider_created=NOW)),))
    candidates = _dead_candidates(conn, NOW)
    with conn:
        conn.execute("BEGIN IMMEDIATE")
        assert BridgeLedger.release_dead_asks(conn, "test", NOW, candidates) == 1
    assert BridgeLedger.open_invocation(conn, "d2") is None
    assert not report(__file__)["rows"]


def test_gate_skips_dead_invocations_but_counts_a_later_live_ask(abandoned_leases: sqlite3.Connection) -> None:
    conn = abandoned_leases
    with conn:
        conn.execute("UPDATE bridge_claims SET expires_at=? WHERE stream_id='s3'", (NOW - 1,))
        inactive = BridgeLedger.inactive_claims(BridgeLedger.claim_activity(conn, "test", NOW).fetchall())
        assert BridgeLedger.has_active_asks(conn, "test", NOW, inactive)
        conn.execute("UPDATE bridge_claims SET expires_at=? WHERE stream_id='s1'", (NOW - 1,))
        inactive = BridgeLedger.inactive_claims(BridgeLedger.claim_activity(conn, "test", NOW).fetchall())
        assert not BridgeLedger.has_active_asks(conn, "test", NOW, inactive)


def test_preinvocation_claim_can_expire_without_delivery_evidence(lease_store: sqlite3.Connection,
                                                               monkeypatch: pytest.MonkeyPatch) -> None:
    conn = lease_store
    monkeypatch.setattr(process_tree, "process_created", lambda pid: NOW if pid == 300 else None)
    monkeypatch.setattr(liveness, "windows_host", lambda: False)  # legacy evidence; Windows needs a `win:` identity
    seed_leases(conn, 2)
    reader = caller.detect_caller()
    with conn:
        conn.execute(bridge_claims._DDL_CALLERS)  # pyright: ignore[reportPrivateUsage]
        conn.execute("INSERT INTO bridge_claims VALUES ('s2','cx','claim-owner',1,?,60,'test')", (NOW + 60,))
        for i, pid in enumerate((301, 300, 302)):
            detail = {**reader, "ask_pid": pid, "ask_created": NOW, "ask_identity": None,
                      "caller_pid": 300, "caller_created": NOW}
            conn.execute("INSERT INTO bridge_claim_callers VALUES (?, 'cx', 1, ?)", (f"s{i}", json.dumps(detail)))
    candidates = _dead_candidates(conn, NOW)
    with conn:
        conn.execute("BEGIN IMMEDIATE")
        assert BridgeLedger.release_dead_asks(conn, "test", NOW, candidates) == 2
    assert [r[0] for r in conn.execute("SELECT expires_at FROM bridge_claims ORDER BY stream_id")] == [NOW, NOW + 60, NOW]
    assert [r[0] for r in conn.execute("SELECT certainty FROM bridge_deliveries ORDER BY seq")] == ["NOT_STARTED"] * 2
    assert conn.execute("SELECT count(*) FROM bridge_evidence").fetchone()[0] == 0


def _dead_candidates(conn: sqlite3.Connection, now: float) -> list[sqlite3.Row]:
    rows = BridgeLedger.claim_activity(conn, "test", now, include_expired=True).fetchall()
    return BridgeLedger.dead_ask_candidates(rows, now)


@pytest.mark.parametrize("change", ("takeover", "heartbeat", "launch_evidence", "same_kind_evidence"))
def test_dead_ask_release_rechecks_claim_and_invocation_under_lock(
    abandoned_leases: sqlite3.Connection, change: str,
) -> None:
    conn = abandoned_leases
    candidates = [row for row in _dead_candidates(conn, NOW) if row["delivery_id"] == "d2"]
    assert len(candidates) == 1
    if change == "takeover":
        sql = "UPDATE bridge_claims SET generation=2 WHERE stream_id='s2'"
    elif change == "heartbeat":
        sql = "UPDATE bridge_claims SET expires_at=expires_at+1 WHERE stream_id='s2'"
    else:
        kind = "started" if change == "launch_evidence" else candidates[0]["last_kind"]
        sql = ("INSERT INTO bridge_evidence(delivery_id,stream_id,peer_id,kind,certainty,detail) "
               f"VALUES ('d2','s2','cx','{kind}','NOT_STARTED','{{}}')")
    with conn:
        conn.execute(sql)
    with conn:
        conn.execute("BEGIN IMMEDIATE")
        assert BridgeLedger.release_dead_asks(conn, "test", NOW, candidates) == 0
        assert BridgeLedger.open_invocation(conn, "d2") == 1
        assert conn.execute("SELECT COUNT(*) FROM bridge_evidence WHERE kind='processes_dead'").fetchone()[0] == 0


def test_monitor_retains_orphan_alert_after_claim_takeover(abandoned_leases: sqlite3.Connection) -> None:
    conn = abandoned_leases
    with conn:
        conn.execute("UPDATE bridge_claims SET generation=2 WHERE stream_id='s1'")
    for text_on in (False, True):
        activity = read_activity_group(conn, __file__, NOW, human=True, text_on=text_on,
                                       liveness=None, process_probe=None, output={}, errors={})
        assert activity is not None
        alerts = build_alerts(asks=activity["asks"], pools=None, accounts=None, facts_report=None, failures=[], now=NOW)
        assert [(a["code"], a["kind"], a["subject"]) for a in alerts] == [("a2", "orphan running", "cx s1")]


def test_expired_claim_is_excluded(db):
    add(db, 1, claim_expires=NOW - 1.0)
    add(db, 2, claim_expires=NOW)  # lease must be strictly in the future
    add(db, 3)
    assert [r["delivery_id"] for r in report(db)["rows"]] == ["d3"]


def test_claim_generation_mismatch_is_excluded(db):
    add(db, 1, claim_generation=2, delivery_generation=1)
    assert report(db)["rows"] == []


def test_terminal_and_acked_are_excluded(db):
    add(db, 1, certainty="TERMINAL")
    add(db, 2, certainty="MAY_HAVE_STARTED")
    add(db, 3, acked=1)
    add(db, 4)
    assert [r["delivery_id"] for r in report(db)["rows"]] == ["d4"]


def test_not_started_and_started_are_distinguished(db):
    add(db, 1, certainty="NOT_STARTED", start="none")
    add(db, 2, certainty="STARTED")
    rows = {r["delivery_id"]: r for r in report(db)["rows"]}
    assert rows["d1"]["certainty"] == "NOT_STARTED" and rows["d1"]["started_at"] is None and rows["d1"]["elapsed_s"] is None
    assert rows["d2"]["certainty"] == "STARTED" and rows["d2"]["elapsed_s"] == 30.0


@pytest.mark.parametrize("start", ["none", "malformed"])
def test_missing_or_invalid_start_evidence_yields_null_timing(db, start):
    add(db, 1, start=start)
    row = report(db)["rows"][0]
    assert row["certainty"] == "STARTED" and row["started_at"] is None and row["elapsed_s"] is None
    assert row["lease_expires_in_s"] == 60.0


@pytest.mark.parametrize("detail", ['{"started_at": "soon"}', '{"started_at": true}', '{"started_at": NaN}', '[1]', '{}'])
def test_non_numeric_started_at_is_not_valid_evidence(db, detail):
    add(db, 1, evidence_rows=[("session_call", "STARTED", detail)])
    row = report(db)["rows"][0]
    assert row["started_at"] is None and row["elapsed_s"] is None


def test_other_evidence_kinds_do_not_count_as_start(db):
    add(db, 1, evidence_rows=[("session_telemetry", "STARTED", json.dumps({"started_at": NOW - 5})),
                              ("session_call", "MAY_HAVE_STARTED", json.dumps({"started_at": NOW - 5}))])
    assert report(db)["rows"][0]["started_at"] is None


def test_several_evidence_kinds_per_delivery_yield_one_row(db):
    add(db, 1, evidence_rows=[("session_telemetry", "STARTED", json.dumps({"started_at": NOW - 99.0})),
                              ("session_call", "STARTED", json.dumps({"started_at": NOW - 10.0})),
                              ("terminal", "TERMINAL", "{}")])
    rows = report(db)["rows"]
    assert len(rows) == 1 and rows[0]["started_at"] == NOW - 10.0 and rows[0]["elapsed_s"] == 10.0


def test_the_real_schema_forbids_a_second_session_call_per_delivery(db):
    add(db, 1)
    with closing(sqlite3.connect(db)) as c, pytest.raises(sqlite3.IntegrityError):
        c.execute("INSERT INTO bridge_evidence (delivery_id,stream_id,peer_id,kind,certainty,detail) VALUES ('d1','s1','cx','session_call','STARTED','{}')")


def test_defensive_latest_started_wins_even_without_the_unique_index(db):
    """Not reachable in a real store (see above); proves the query never fans out if the index were ever missing."""
    with closing(sqlite3.connect(db)) as c:
        c.execute("DROP INDEX idx_be_session_call_once")
        c.commit()
    add(db, 1, evidence_rows=[("session_call", "STARTED", json.dumps({"started_at": NOW - 90.0})),
                              ("session_call", "STARTED", json.dumps({"started_at": NOW - 10.0}))])
    rows = report(db)["rows"]
    assert len(rows) == 1 and rows[0]["started_at"] == NOW - 10.0


def test_future_started_at_clamps_elapsed_to_zero(db):
    add(db, 1, evidence_rows=[("session_call", "STARTED", json.dumps({"started_at": NOW + 5.0}))])
    assert report(db)["rows"][0]["elapsed_s"] == 0.0


def test_binding_and_request_id_derivation(db):
    add(db, 1, metadata={"other": 1})
    add(db, 2, peer="cc", binding="cc.deep/x/high")
    rows = {r["delivery_id"]: r for r in report(db)["rows"]}
    assert rows["d1"]["binding"] is None and rows["d1"]["profile"] is None
    assert rows["d2"]["profile"] == "cc.deep" and rows["d2"]["binding"] == "cc.deep/x/high"
    assert rows["d2"]["request_id"] == "req-2"


@pytest.mark.parametrize("binding", ["test-model/low#0123456789ab", "default/default", "test-model/low", "a/b/c/d#0123456789ab",
                                     "gpt-5.1/high#0123456789ab", "nodot/m/e#0123456789ab", ".lead/m/e", "x./m/e"])
def test_profile_less_or_malformed_bindings_have_no_profile(db, binding):
    """A profile-less ask binds `model/effort#hash`: the model must never be shown as the profile."""
    add(db, 1, binding=binding)
    row = report(db)["rows"][0]
    assert row["profile"] is None and row["binding"] == binding


@pytest.mark.parametrize("peer, binding, profile", [
    ("cc-work", "cc.standard/opus/high#0123456789ab", "cc.standard"),   # an account-bound / custom peer uses a builtin provider's profile
    ("reviewer", "cx.deep-think/gpt-5/xhigh", "cx.deep-think"),
    ("claude", "cc.effort/default/default#abcdefabcdef", "cc.effort"),  # provider alias peer
    ("agy", "ag.standard/gemini-pro/default", "ag.standard"),
])
def test_profile_comes_from_the_binding_not_from_the_peer_id(db, peer, binding, profile):
    add(db, 1, peer=peer, binding=binding)
    assert report(db)["rows"][0]["profile"] == profile


def test_missing_prompt_record_gives_null_request_id_and_profile(db):
    add(db, 1, with_record=False)
    row = report(db)["rows"][0]
    assert row["request_id"] is None and row["profile"] is None and row["binding"] is None and row["delivery_id"] == "d1"


def test_claim_from_another_workspace_generation_is_not_lease_active(db):
    add(db, 1, workspace_generation="a-restored-lineage")  # a restore replaced the lineage: bridge_claims treats this claim as not live
    add(db, 2)
    assert [r["delivery_id"] for r in report(db)["rows"]] == ["d2"]


def test_truncation_at_twenty_one(db):
    for n in range(1, MAX_ROWS + 2):
        add(db, n)
    rep = report(db)
    assert MAX_ROWS == 20 and len(rep["rows"]) == 20 and rep["truncated"] is True
    assert [r["delivery_id"] for r in rep["rows"]] == [f"d{n}" for n in range(1, 21)]


def test_exactly_twenty_is_not_truncated(db):
    for n in range(1, MAX_ROWS + 1):
        add(db, n)
    rep = report(db)
    assert len(rep["rows"]) == 20 and rep["truncated"] is False


def test_running_progress_samples_own_output_and_measured_same_class_asks(lease_store, monkeypatch, capsys):
    from peerhub.extensions import diag_running

    seed_leases(lease_store, 2)
    lease_store.execute("UPDATE bridge_deliveries SET certainty='STARTED' WHERE delivery_id='d1'")
    lease_store.execute("INSERT INTO records(record_id,idempotency_key,metadata_json) VALUES ('r1','ask:q',?)", (json.dumps({
        "task_class": "review", "ask_workspace": "D:/lane", "ask_workspace_head": "a" * 40,
    }),))
    lease_store.executemany(
        "INSERT INTO bridge_evidence(delivery_id,stream_id,peer_id,kind,certainty,detail) VALUES (?,?,?,?,?,?)",
        [(delivery, "s1", "cx", kind, "STARTED", json.dumps({"observed_at_s": stamp}))
         for delivery, kind, stamp in (("d1", "output", NOW - 20), ("d1", "about_to_invoke", NOW - 10),
                                         ("d1", "heartbeat", NOW - 1), ("other", "output", NOW - 2))],
    )
    claims = SimpleNamespace(fenced=lambda _: nullcontext(lease_store), now=lambda: NOW - 3)
    ledger = SimpleNamespace(claims=claims, _evidence=BridgeLedger._evidence)
    token = bridge_claims.ClaimToken("test", 1, "claim-owner", "cx", "s1")
    lease_store.executemany(
        "INSERT INTO records(record_id,idempotency_key,metadata_json) VALUES (?,?,?)",
        [(f"done{n}", f"ask:done{n}", json.dumps({"task_class": task_class}))
         for n, task_class in ((10, "review"), (11, "review"), (12, "write"), (13, "review"))],
    )
    for n, elapsed in ((10, 2_000_000_000), (11, 6_000_000_000), (12, 99_000_000_000), (13, None)):
        lease_store.execute(
            "INSERT INTO bridge_deliveries(delivery_id,seq,stream_id,peer_id,record_id,record_position,attempt,certainty,"
            "claim_generation,acked) VALUES (?,?,?,?,?,1,1,'NOT_STARTED',1,0)",
            (f"done{n}", n, f"done{n}", "cx", f"done{n}"),
        )
        lease_store.execute("UPDATE bridge_deliveries SET certainty='STARTED' WHERE delivery_id=?", (f"done{n}",))
        lease_store.execute("UPDATE bridge_deliveries SET certainty='TERMINAL',acked=1 WHERE delivery_id=?", (f"done{n}",))
        lease_store.execute(
            "INSERT INTO bridge_evidence(delivery_id,stream_id,peer_id,kind,certainty,detail) "
            "VALUES (?,?,?,'terminal','TERMINAL',?)",
            (f"done{n}", f"done{n}", "cx", json.dumps({"peerhub_timing": {"elapsed_ns": elapsed}})),
        )
    lease_store.execute(
        "INSERT INTO bridge_evidence(delivery_id,stream_id,peer_id,kind,certainty,detail) "
        "VALUES ('d1','s1','cx','session_call','STARTED',?)", (json.dumps({"started_at": NOW - 30}),),
    )
    lease_store.commit()
    monkeypatch.setattr(diag_running, "time", SimpleNamespace(time=lambda: NOW, monotonic=time.monotonic))
    monkeypatch.setattr(diag_running, "inspect_progress", lambda workspace, head, *, deadline: {
        "commits_since_request": 2 if (workspace, head) == ("D:/lane", "a" * 40) else None,
        "working_tree_diff_stat": {"files": 1, "insertions": 2, "deletions": 0},
    })
    args = ["--db", __file__, "diag", "running", "--peer", "cx"]
    assert main([*args, "--json"]) == 0
    assert json.loads(capsys.readouterr().out)["rows"][1]["progress"]["last_provider_activity_at"] is None
    BridgeLedger._note(ledger, token, "d1", "output", "STARTED", chunk="progress")
    lease_store.commit()
    assert main([*args, "--json"]) == 0
    pending, row = json.loads(capsys.readouterr().out)["rows"]
    assert "progress" not in pending
    assert row["elapsed_s"] == 30.0
    assert row["progress"] == {
        "task_class": "review", "sample_count": 2, "median_elapsed_s": 4.0,
        "last_provider_activity_at": NOW - 3, "commits_since_request": 2,
        "working_tree_diff_stat": {"files": 1, "insertions": 2, "deletions": 0},
    }
    assert main(args) == 0
    rendered = " ".join(capsys.readouterr().out.split())
    assert "median 4s (2 samples)" in rendered
    assert f"last output {datetime.fromtimestamp(NOW - 3, timezone.utc):%Y-%m-%d %H:%M:%SZ}" in rendered
    assert "commits 2 | tracked diff 1 file +2/-0" in rendered


@pytest.mark.parametrize("silence", [None, 300], ids=["silence-off", "pipe-silence-300"])
def test_stall_hint_matches_diag_and_monitor_for_current_invocation(lease_store, monkeypatch, silence):
    from peerhub.cli.monitor_running_view import compact_running, expanded_running
    from peerhub.extensions import diag_running, monitor_activity

    seed_leases(lease_store, 1)
    lease_store.execute("UPDATE bridge_deliveries SET certainty='STARTED'")
    detail = dict(invocation_no=2, claim_generation=1, workspace_generation="test", workspace_id="tree", collector_id="writer")

    def note(kind, **evidence):
        lease_store.execute("INSERT INTO bridge_evidence(delivery_id,stream_id,peer_id,kind,detail) VALUES ('d0','s0','cx',?,?)",
                            (kind, json.dumps(evidence)))
        lease_store.commit()

    lease_store.execute("INSERT INTO bridge_invocations(delivery_id,invocation_no,stream_id,peer_id,claim_generation) "
                        "VALUES ('d0',1,'s0','cx',1),('d0',2,'s0','cx',1)")
    note("workspace_progress_v1", **(detail | {"invocation_no": 1, "progress": "output", "observed_monotonic_s": 699}))
    note("about_to_invoke", invocation_no=2, claim_generation=1, caller={"v": 1},
         timeout_policy={"silence_mode": "off" if silence is None else "pipe_activity", "silence_seconds": silence})
    note("workspace_progress_v1", **detail, progress="invoked", observed_monotonic_s=100)
    note("launch_reserved", invocation_no=2, provider_pid=42, deadline_monotonic=2000)
    workspace = "test"
    local = True
    tick = 699
    monkeypatch.setattr(diag_running, "running_workspace_generation", lambda _: workspace)
    monkeypatch.setattr(monitor_activity, "_workspace_generation", lambda _: (workspace, None))
    for module in (diag_running, monitor_activity):
        monkeypatch.setattr(module, "ask_process_state", lambda *a, **kw: "alive" if local else None)
        monkeypatch.setattr(module, "time", SimpleNamespace(monotonic=lambda: tick))
    monkeypatch.setattr(diag_running, "_same_clock", lambda _: True)

    def check(expected):
        diag = report(__file__, include_progress=True)
        monitor = read_activity_group(lease_store, __file__, NOW, human=True, text_on=False,
                                      liveness=None, process_probe=None, output={}, errors={})
        assert monitor is not None
        assert monitor["asks"][0].get("stall") is expected
        assert (diag["rows"][0]["stall"] if diag["rows"] else None) is expected
        assert (diag_running.STALL_HINT in format_running(diag)) is (expected is True)
        assert ("stall" in "\n".join(compact_running(monitor, 100, False)[0])) is (expected is True)
        expanded = expanded_running(monitor, 180, False, None, rich=False, paint=False, links=False)
        assert (diag_running.STALL_HINT in "\n".join(expanded)) is (expected is True)

    check(False)
    tick = 700
    check(silence is None)
    local = False
    check(None)
    local = True
    workspace = "foreign"
    check(None)
    workspace = "test"
    note("workspace_progress_v1", **detail, progress="output", observed_monotonic_s=699)
    check(False)


def test_monitor_stall_reads_are_capped_by_activity_detail_scope(lease_store, monkeypatch):
    from peerhub.extensions import monitor_activity, monitor_queries

    seed_leases(lease_store, 5)
    lease_store.execute("UPDATE bridge_deliveries SET certainty='STARTED' WHERE delivery_id!='d2'")
    calls: list[str] = []

    def read_stall(conn, delivery, generation, **facts):
        calls.append(delivery)
        return False

    monkeypatch.setattr(monitor_queries, "ACTIVITY_SCOPE_CAP", 3)
    monkeypatch.setattr(monitor_activity, "_workspace_generation", lambda _: ("test", None))
    monkeypatch.setattr(monitor_activity, "ask_process_state", lambda *args: "alive")
    monkeypatch.setattr(monitor_activity, "read_stall", read_stall)
    data = read_activity_group(lease_store, __file__, NOW, human=True, text_on=False,
                               liveness=None, process_probe=None, output={}, errors={})
    assert data is not None and data["counts"]["running"] == 5
    assert sorted(calls) == ["d0", "d1"]


@pytest.mark.parametrize("deadline,silence,same_clock,expected", [
    (699, None, True, False), (1000, 599, True, False), (1000, None, False, None), (None, None, True, None),
])
def test_stall_classifier_respects_earlier_deadlines_and_unknown_clock(deadline, silence, same_clock, expected):
    from peerhub.extensions.diag_running import classify_stall

    assert classify_stall(started=100, last_output=None, now=700, total_deadline=deadline,
                          silence=silence, same_clock=same_clock) is expected


def test_report_has_no_progress_or_staleness_fields(db):
    add(db, 1)
    rep = report(db)
    assert set(rep["rows"][0]) == {"peer_id", "profile", "binding", "stream_id", "request_id", "delivery_id", "certainty",
                                   "started_at", "elapsed_s", "lease_expires_in_s", "relation", "relation_basis", "caller"}  # M10: ownership facts
    assert set(rep) == {"schema_version", "status", "read_at", "rows", "claims", "claims_error", "truncated", "error", "basis",
                        "limit", "peer", "reader_identified"}
    assert rep["claims_error"] is None


def test_settled_delivery_claim_holder_is_listed(db):  # R-diag-running-claim-holder
    add(db, 1, certainty="TERMINAL", acked=1)  # settled delivery, lease still held by the wrapper
    add(db, 2)
    add(db, 3, peer="ag", certainty="TERMINAL", acked=1)
    rep = report(db)
    assert [r["delivery_id"] for r in rep["rows"]] == ["d2"]
    by_stream = {c["stream_id"]: c for c in rep["claims"]}
    assert set(by_stream) == {"s1", "s2", "s3"}
    assert by_stream["s1"] == {"stream_id": "s1", "peer_id": "cx", "owner_id": "owner", "claim_generation": 1,
                               "lease_expires_in_s": 60.0, "request_id": "req-1", "delivery_id": "d1", "shown_in_rows": False}
    assert by_stream["s2"]["shown_in_rows"] is True
    assert [c["stream_id"] for c in report(db, peer="ag")["claims"]] == ["s3"]
    text = format_running(rep)
    assert "CLAIMS" in text and "s1" in text and "owner=owner" in text and "delivery=d1" in text
    assert "s2 owner" not in text
    json.dumps(rep)


def test_claims_exclude_expired_and_other_generation_and_missing_table(db, tmp_path):  # R-diag-running-claim-holder
    add(db, 1, claim_expires=NOW - 1, certainty="TERMINAL", acked=1)
    add(db, 2, workspace_generation="other", certainty="TERMINAL", acked=1)
    assert report(db)["claims"] == []
    assert "CLAIMS" not in format_running(report(db))
    assert report(CoreHarness(tmp_path / "bare").db_path)["claims"] == []
    assert report(db)["claims_error"] is None and report(CoreHarness(tmp_path / "bare2").db_path)["claims_error"] is None


def test_unreadable_claim_read_reports_claims_error_not_no_holders(tmp_path):  # R-diag-running-claim-holder
    h = CoreHarness(tmp_path / "legacy")
    with closing(sqlite3.connect(h.db_path)) as c:  # a legacy bridge_claims without workspace_generation
        c.execute("CREATE TABLE bridge_claims (stream_id TEXT, peer_id TEXT, owner_id TEXT, generation INTEGER, "
                  "expires_at REAL, lease_sec REAL, PRIMARY KEY (stream_id, peer_id))")
        c.execute("INSERT INTO bridge_claims VALUES ('s','cx','owner',1,?,60.0)", (NOW + 60.0,))
        c.commit()
    rep = report(h.db_path)
    assert rep["claims"] == [] and rep["status"] == "OK" and rep["rows"] == [] and rep["error"] is None
    assert rep["claims_error"].startswith("OperationalError:") and "workspace_generation" in rep["claims_error"]
    text = format_running(rep)
    assert f"CLAIMS unreadable: {rep['claims_error']} (holders unknown, not none)" in text
    assert "(none)" not in text and "(no running rows)" in text
    json.dumps(rep)


def test_missing_bridge_tables_is_empty_not_an_error(tmp_path):
    h = CoreHarness(tmp_path / "bare")
    rep = report(h.db_path)
    assert rep["status"] == "OK" and rep["rows"] == [] and rep["truncated"] is False


def test_missing_database_is_unavailable_and_not_created(tmp_path):
    path = tmp_path / "nope" / "core.db"
    rep = report(path)
    assert rep["status"] == "UNAVAILABLE" and rep["rows"] == []
    assert not path.exists() and not path.parent.exists()


def test_human_output_header_states_lease_not_liveness(db):
    add(db, 1)
    add(db, 2, certainty="NOT_STARTED", start="none")
    text = format_running(report(db))
    head = text.splitlines()[0].lower()
    assert "lease" in head and "not proof" in head
    assert "d1" in text and "d2" in text and "STARTED" in text and "NOT_STARTED" in text
    assert "30s" in text


def test_human_output_shows_the_recorded_start_time_or_an_unknown_marker(db):
    add(db, 1)  # started NOW - 30
    add(db, 2, start="none")
    add(db, 3, certainty="NOT_STARTED", start="none")
    rep = report(db)
    lines = format_running(rep).splitlines()
    header = next(line for line in lines if line.startswith("PEER"))
    assert "STARTED" in header.split()  # a column of its own, besides the CERTAINTY value
    cell = {line.split()[4]: line for line in lines if line.split() and line.split()[0] == "cx"}  # DELIVERY column -> row
    expected = datetime.fromtimestamp(NOW - 30.0, timezone.utc).strftime("%Y-%m-%d %H:%M:%SZ")
    assert expected in cell["d1"] and "30s" in cell["d1"]
    for delivery in ("d2", "d3"):
        assert "?" in cell[delivery] and expected not in cell[delivery]
    by_id = {r["delivery_id"]: r for r in rep["rows"]}  # JSON parity: the same instant, as epoch seconds
    assert by_id["d1"]["started_at"] == NOW - 30.0 and by_id["d2"]["started_at"] is None and by_id["d3"]["started_at"] is None


def test_human_output_none_when_empty(db):
    text = format_running(report(db))
    assert text.splitlines()[-1] == "(none)"


def test_human_output_marks_truncation(db):
    for n in range(1, MAX_ROWS + 2):
        add(db, n)
    assert "more" in format_running(report(db)).splitlines()[-1]


# ---- query cost -----------------------------------------------------------------------------

def seed_expired_history(db, scopes, per_scope, tag):
    """`scopes` finished scopes (expired claim, acked deliveries), `per_scope` deliveries each; one live delivery besides."""
    generation = Path(db).parent.joinpath("workspace.generation").read_text(encoding="utf-8")
    with closing(sqlite3.connect(db)) as c:
        c.executemany("INSERT INTO bridge_claims (stream_id,peer_id,owner_id,generation,expires_at,lease_sec,workspace_generation) VALUES (?,?,?,?,?,?,?)",
                      [(f"{tag}{s}", "cx", "o", 1, NOW - 100.0, 60.0, generation) for s in range(scopes)])
        c.executemany("INSERT INTO bridge_deliveries (delivery_id,seq,stream_id,peer_id,record_id,record_position,attempt,certainty,claim_generation,acked) "
                      "VALUES (?,?,?,?,?,?,?,?,?,?)",
                      [(f"{tag}d{s}-{i}", s * per_scope + i + 100, f"{tag}{s}", "cx", f"{tag}r{s}-{i}", i, 1, "NOT_STARTED", 1, 1)
                       for s in range(scopes) for i in range(per_scope)])
        c.commit()


def run_traced(db):
    """Run the real reader and return (the SELECT it executed, SQLite VM instructions that SELECT took)."""
    from peerhub.extensions.diag import ReadonlyDiag
    statements, steps = [], [0]

    def factory(path):
        conn = sqlite3.connect(f"file:{Path(path).as_posix()}?mode=ro", uri=True)
        conn.row_factory = sqlite3.Row
        conn.set_trace_callback(statements.append)
        conn.set_progress_handler(lambda: steps.__setitem__(0, steps[0] + 1) or 0, 1)
        return conn

    assert ReadonlyDiag(db, connection_factory=factory).running(read_at=NOW, limit=20)["status"] == "OK"
    select = next(s for s in statements if "FROM bridge_claims c" in s)
    return select, steps[0]


def test_running_query_is_driven_from_claims_and_uses_delivery_indexes(db):
    add(db, 1)
    select, _ = run_traced(db)
    with closing(sqlite3.connect(db)) as c:
        plan = [row[3] for row in c.execute("EXPLAIN QUERY PLAN " + select)]
    assert not any(step.startswith("SCAN d") or step.startswith("SCAN bridge_deliveries") for step in plan), plan
    assert any("SEARCH d" in step and "USING" in step and "INDEX" in step for step in plan), plan


def running_query_steps(db):
    return run_traced(db)[1]


def test_delivery_history_in_finished_scopes_does_not_add_query_work(tmp_path):
    small = CoreHarness(tmp_path / "small").db_path
    big = CoreHarness(tmp_path / "big").db_path
    for path in (small, big):
        with closing(sqlite3.connect(path)) as c:
            for stmt in bridge_schema._DDL:  # pyright: ignore[reportPrivateUsage]
                c.execute(stmt)
            c.execute(bridge_claims._DDL)  # pyright: ignore[reportPrivateUsage]
            c.commit()
    seed_expired_history(small, scopes=150, per_scope=1, tag="h")
    seed_expired_history(big, scopes=150, per_scope=60, tag="h")  # 9000 finished deliveries instead of 150
    add(small, 1)
    add(big, 1)
    assert [r["delivery_id"] for r in report(big)["rows"]] == ["d1"]
    assert running_query_steps(big) <= running_query_steps(small) * 1.3, "history of finished scopes must not be read"


SCOPE_INDEX = "idx_bd_scope_claim_generation"


def seed_live_scope_history(db, deliveries):
    """`deliveries` acknowledged deliveries of earlier claim generations in the scope of the live claim of `add(db, 1, ...)`."""
    with closing(sqlite3.connect(db)) as c:
        c.executemany("INSERT INTO bridge_deliveries (delivery_id,seq,stream_id,peer_id,record_id,record_position,attempt,certainty,claim_generation,acked) "
                      "VALUES (?,?,?,?,?,?,?,?,?,?)",
                      [(f"old{i}", i + 100, "s1", "cx", f"old-r{i}", i, 1, "NOT_STARTED", 1 + i % 5, 1) for i in range(deliveries)])
        c.commit()


def index_names(db):
    with closing(sqlite3.connect(db)) as c:
        return {r[0] for r in c.execute("SELECT name FROM sqlite_master WHERE type='index'")}


def test_history_inside_the_one_live_scope_does_not_add_query_work(tmp_path):
    """#330: the deliveries of earlier claim generations in the live claim's own scope are skipped by the scope index."""
    small, big = CoreHarness(tmp_path / "small").db_path, CoreHarness(tmp_path / "big").db_path
    for path, history in ((small, 10), (big, 3000)):
        with closing(sqlite3.connect(path)) as c:
            for stmt in bridge_schema._DDL:  # pyright: ignore[reportPrivateUsage]
                c.execute(stmt)
            c.execute(bridge_claims._DDL)  # pyright: ignore[reportPrivateUsage]
            c.commit()
        seed_live_scope_history(path, history)
        add(path, 1, claim_generation=6, delivery_generation=6)
    assert [r["delivery_id"] for r in report(big)["rows"]] == ["d1"]
    assert running_query_steps(big) <= running_query_steps(small) * 1.3, "the live scope's own history must not be read"
    assert SCOPE_INDEX in index_names(big)


def test_running_works_on_a_store_without_the_scope_index(tmp_path):
    """A store last opened by an older peerhub has no scope index; the read-only reader neither needs nor creates it."""
    path = CoreHarness(tmp_path / "old").db_path
    with closing(sqlite3.connect(path)) as c:
        for stmt in bridge_schema._DDL:  # pyright: ignore[reportPrivateUsage]
            if SCOPE_INDEX not in stmt and "idx_bd_running_scope" not in stmt:
                c.execute(stmt)
        c.execute(bridge_claims._DDL)  # pyright: ignore[reportPrivateUsage]
        c.commit()
    seed_live_scope_history(path, 50)
    add(path, 1, claim_generation=6, delivery_generation=6)
    rep = report(path)
    assert rep["status"] == "OK" and [r["delivery_id"] for r in rep["rows"]] == ["d1"]
    assert SCOPE_INDEX not in index_names(path)


# ---- read-only guarantees -------------------------------------------------------------------

def sha(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def test_running_report_is_read_only(db, monkeypatch):
    add(db, 1)
    before = sha(db)
    calls = []
    monkeypatch.setattr("peerhub.extensions.observation.ObservationStore.capture", lambda *a, **k: calls.append("capture"))
    monkeypatch.setattr("subprocess.Popen", lambda *a, **k: calls.append("spawn"))
    report(db)
    assert sha(db) == before and calls == []
    with closing(sqlite3.connect(db)) as c:
        assert c.execute("PRAGMA journal_mode").fetchone()[0] != "memory"


# ---- CLI -----------------------------------------------------------------------------------

def run(capsys, db, *args):
    code = main(["--db", str(db), "diag", "running", *args])
    cap = capsys.readouterr()
    return code, cap.out, cap.err


def seed_live(db):
    """Rows relative to the real clock for the CLI (which reads time.time())."""
    now = time.time()
    add(db, 1, claim_expires=now + 120.0,
        evidence_rows=[("session_call", "STARTED", json.dumps({"started_at": now - 40.0}))])


def test_cli_json(db, capsys):
    seed_live(db)
    code, out, _ = run(capsys, db, "--json")
    rep = json.loads(out)
    assert code == 0 and rep["status"] == "OK" and rep["truncated"] is False
    row = rep["rows"][0]
    assert row["delivery_id"] == "d1" and row["request_id"] == "req-1" and row["certainty"] == "STARTED"
    assert 39 < row["elapsed_s"] < 60 and 100 < row["lease_expires_in_s"] <= 120


def test_cli_human_table(db, capsys):
    seed_live(db)
    code, out, _ = run(capsys, db)
    lines = out.splitlines()
    assert code == 0 and "lease" in lines[0].lower() and "not proof" in lines[0].lower()
    assert "d1" in out and "req-1" in out and "cx.standard" in out


def test_cli_human_none(db, capsys):
    code, out, _ = run(capsys, db)
    assert code == 0 and out.strip().splitlines()[-1] == "(none)"


def test_cli_json_empty(db, capsys):
    code, out, _ = run(capsys, db, "--json")
    assert code == 0 and json.loads(out)["rows"] == []


def test_cli_is_read_only(db, capsys):
    seed_live(db)
    before = sha(db)
    run(capsys, db)
    run(capsys, db, "--json")
    assert sha(db) == before


def test_cli_missing_store_exits_5_and_creates_nothing(tmp_path, capsys):
    path = tmp_path / "missing" / "core.db"
    code, _, _ = run(capsys, path)
    assert code == 5 and not path.parent.exists()


def test_cli_storage_fault_exits_4_with_the_error_once_on_stderr(tmp_path, capsys):
    path = tmp_path / "ws" / "core.db"
    path.parent.mkdir()
    path.write_bytes(b"this is not a sqlite database" * 20)
    code, out, err = run(capsys, path)
    assert code == 4
    assert err.count("[diag_unavailable]") == 1 and "next:" in err
    assert "Lease-active deliveries" in out and "(none)" not in out  # no false "nothing running" on a failed read
    assert "DatabaseError" not in out  # the error text is on stderr only
    code, out, err = run(capsys, path, "--json")
    assert code == 4 and json.loads(out)["status"] == "FAILED" and json.loads(out)["error"]


def test_cli_future_schema_exits_6(db, capsys):
    with closing(sqlite3.connect(db)) as c:
        c.execute("PRAGMA user_version = 99999")
        c.commit()
    code, out, err = run(capsys, db)
    assert code == 6 and err.count("[diag_unavailable]") == 1 and "SchemaVersionError" not in out and "(none)" not in out
    code, out, _ = run(capsys, db, "--json")
    assert code == 6 and json.loads(out)["status"] == "SCHEMA_VERSION"


def test_unreadable_generation_file_is_a_failed_report_not_a_traceback(db, capsys, monkeypatch):
    add(db, 1)
    real = Path.read_text

    def read_text(self, *a, **kw):
        if self.name == "workspace.generation":
            raise PermissionError("denied")
        return real(self, *a, **kw)

    monkeypatch.setattr(Path, "read_text", read_text)
    rep = report(db)
    assert rep["status"] == "FAILED" and rep["rows"] == [] and "PermissionError" in rep["error"]
    code, out, err = run(capsys, db)
    assert code == 4 and err.count("[diag_unavailable]") == 1 and "(none)" not in out


def test_without_a_generation_file_every_generation_matches(db):
    add(db, 1, workspace_generation="anything")
    db.parent.joinpath("workspace.generation").unlink()
    assert [r["delivery_id"] for r in report(db)["rows"]] == ["d1"]


def test_cli_help_says_lease_not_liveness(capsys):
    with pytest.raises(SystemExit):
        main(["diag", "running", "--help"])
    out = " ".join(capsys.readouterr().out.lower().split())  # argparse wraps lines
    assert "lease" in out and "not proof" in out and "read-only" in out
