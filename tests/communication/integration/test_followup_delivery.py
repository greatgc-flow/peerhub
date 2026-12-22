"""Follow-up delivery over the real bridge (RT12, RT17, RT20, RT21).

Real file-backed SQLite stores and ask(); the provider is a fake runtime whose
durable start counter increments when a delivery actually starts. Concurrency is
synchronized with events; timeouts are hang guards only.
"""
from __future__ import annotations

import json
import os
import sqlite3
import threading
from concurrent.futures import ThreadPoolExecutor, as_completed
from contextlib import closing
from pathlib import Path
from typing import Any

import pytest

from peerhub.core.models import utc_now_iso
from peerhub.core.store import CoreStore
from peerhub.core.workspace import Workspace
from peerhub.extensions.ask import ask
from peerhub.extensions.bridge import Bridge
from peerhub.extensions.bridge_claims import ClaimHeldError, ClaimStore
from peerhub.extensions.bridge_ledger import TURN_LINEAGE, Turn, latest_turn, turn_lineage
from peerhub.extensions.followup_delivery import ancestry_reason, deliver_next, direct_ask, recover_stream
from peerhub.extensions.followup_queue import (
    BATCH_UTF8_LIMIT, FollowupScope, Submission, ensure_schema, read_frontier_sql, stage_sql,
)
from peerhub.extensions.process_tree import process_created
from tests.communication.fakes import CrashInjected, FakeRuntimeTarget

pytestmark = [pytest.mark.integration, pytest.mark.sqlite, pytest.mark.claim, pytest.mark.platform_sensitive]

PEER, STREAM, SGEN = "p", "s", "g1"
GUARD = 30


class CountingRuntime(FakeRuntimeTarget):
    """Fake provider; the counter file is the durable start count. crash: before_start | after_start."""

    def __init__(self, counter: Path) -> None:
        super().__init__()
        self.counter = counter
        self.crash: str | None = None
        self.hold: threading.Event | None = None
        self.entered = threading.Event()
        self._lock = threading.Lock()

    def deliver(self, external_session_id: str, record: Any, catch_up: list):
        if self.crash == "before_start":
            raise CrashInjected("before_start")
        with self._lock:
            self.counter.write_text(str(starts(self.counter) + 1), encoding="ascii")
        if self.crash == "after_start":
            yield ("started", "x")
            raise CrashInjected("after_start")
        self.entered.set()
        if self.hold is not None:
            assert self.hold.wait(GUARD)
        yield from super().deliver(external_session_id, record, catch_up)


def starts(counter: Path) -> int:
    return int(counter.read_text(encoding="ascii")) if counter.exists() else 0


@pytest.fixture
def env(tmp_path):
    db = tmp_path / "core.db"
    runtime = CountingRuntime(tmp_path / "starts")
    scope = FollowupScope("lead", Workspace(tmp_path).generation())
    first = ask(db, PEER, "first turn", stream_id=STREAM, request_id="t0", workspace=tmp_path, runtime=runtime)
    assert first["status"] == "delivered"
    return db, runtime, scope, first["record_id"]


def stage(db: Path, scope: FollowupScope, prompts: list[str], anchor: str) -> list[str]:
    with closing(sqlite3.connect(db, isolation_level=None)) as conn:
        conn.execute("BEGIN IMMEDIATE")
        ensure_schema(conn)
        ids = [stage_sql(conn, scope, f"key-{anchor}-{n}-{len(prompt)}", STREAM, SGEN, anchor, prompt, now=1.0)
               for n, prompt in enumerate(prompts)]
        conn.execute("COMMIT")
    return ids


def rows(db: Path, query: str, *args: Any) -> list[tuple]:
    with closing(sqlite3.connect(db)) as conn:
        return conn.execute(query, args).fetchall()


def states(db: Path) -> list[str]:
    return [row[0] for row in rows(db, "SELECT state FROM followups ORDER BY seq")]


def deliver(env, **kwargs: Any):
    db, runtime, scope, _ = env
    kwargs.setdefault("runtime", runtime)
    return deliver_next(db, scope, STREAM, PEER, stream_generation=SGEN, workspace=db.parent, **kwargs)


def frontier(db: Path, scope: FollowupScope) -> str | None:
    with closing(sqlite3.connect(db)) as conn:
        current = read_frontier_sql(conn, scope, STREAM)
    return None if current is None else current.frontier


def test_33_entries_split_32_plus_1_and_frontier_advances_without_moving_anchors(env):
    db, runtime, scope, anchor = env
    prompts = [f"message {n}" for n in range(33)]
    stage(db, scope, prompts, anchor)  # no wake after enqueue: the scan still finds the committed rows
    woken: list[str] = []
    first = deliver(env, wake=woken.append)
    assert (first.status, woken) == ("delivered", [STREAM])
    assert states(db) == ["delivered"] * 32 + ["pending"]
    body = rows(db, "SELECT body_json FROM records WHERE record_id=(SELECT prompt_ref FROM followups WHERE seq=1)")[0][0]
    assert json.loads(body) == "\n\n".join(prompts[:32])
    assert frontier(db, scope) == rows(db, "SELECT prompt_ref FROM followups WHERE seq=1")[0][0]
    second = deliver(env, wake=woken.append)
    assert second.status == "delivered" and woken == [STREAM]  # nothing left to wake after the last batch
    assert states(db) == ["delivered"] * 33
    assert {row[0] for row in rows(db, "SELECT predecessor FROM followups")} == {anchor}
    assert rows(db, "SELECT frontier FROM followup_batches ORDER BY claimed_at") == [
        (anchor,), (rows(db, "SELECT prompt_ref FROM followups WHERE seq=1")[0][0],)]
    assert deliver(env).status == "idle"
    assert starts(runtime.counter) == 3


def test_an_entry_for_another_peer_ends_the_prefix_and_keeps_stream_fifo(env):
    db, runtime, scope, anchor = env
    with closing(sqlite3.connect(db, isolation_level=None)) as conn:
        conn.execute("BEGIN IMMEDIATE")
        ensure_schema(conn)
        for key, peer in (("own", PEER), ("other", "q"), ("later", PEER)):
            stage_sql(conn, scope, key, STREAM, SGEN, anchor, key, submission=Submission(peer_id=peer), now=1.0)
        conn.execute("COMMIT")
    assert deliver(env).status == "delivered"
    assert states(db) == ["delivered", "pending", "pending"]  # the batch stopped before the other peer's entry
    outcome = deliver(env)
    assert (outcome.status, outcome.reason) == ("busy", "peer_changes")  # the later own entry does not bypass it
    assert states(db) == ["delivered", "pending", "pending"]
    assert json.loads(rows(db, "SELECT body_json FROM records WHERE record_id=(SELECT prompt_ref FROM followups "
                                "WHERE seq=1)")[0][0]) == "own"
    assert starts(runtime.counter) == 2


def test_utf8_budget_splits_the_prefix_by_size(env):
    db, runtime, scope, anchor = env
    big = "é" * (BATCH_UTF8_LIMIT // 3)  # two bytes per character: two do not fit one batch
    stage(db, scope, [big, big], anchor)
    assert deliver(env).status == "delivered"
    assert states(db) == ["delivered", "pending"]
    assert deliver(env).status == "delivered"
    assert starts(runtime.counter) == 3


def test_direct_ask_winner_leaves_entries_pending_then_wakes_one_resume(env):
    db, runtime, scope, anchor = env
    stage(db, scope, ["queued"], anchor)
    woken: list[str] = []
    result = direct_ask(db, PEER, "direct", stream_id=STREAM, request_id="d1", wake=woken.append,
                        workspace=db.parent, runtime=runtime)
    assert result["status"] == "delivered" and woken == [STREAM]
    assert states(db) == ["pending"]
    assert frontier(db, scope) is None  # only a worker scan creates a frontier, after checking the anchor
    with closing(sqlite3.connect(db)) as conn:
        assert turn_lineage(conn, STREAM, PEER, result["record_id"])["predecessor"] == anchor
    outcome = deliver(env)
    assert outcome.status == "delivered"
    assert rows(db, "SELECT predecessor, dispatch_frontier FROM followups") == [(anchor, result["record_id"])]
    assert starts(runtime.counter) == 3


def test_direct_ask_without_stream_wakes_the_default_stream_and_survives_a_failed_wake(env):
    db, runtime, scope, _ = env
    chat = ask(db, PEER, "chat turn", request_id="c0", workspace=db.parent, runtime=runtime)
    with closing(sqlite3.connect(db, isolation_level=None)) as conn:
        conn.execute("BEGIN IMMEDIATE")
        ensure_schema(conn)
        stage_sql(conn, scope, "chat-key", chat["stream_id"], SGEN, chat["record_id"], "queued", now=1.0)
        conn.execute("COMMIT")
    woken: list[str] = []

    def lost(stream: str) -> None:
        woken.append(stream)
        raise OSError("wake file locked")

    result = direct_ask(db, PEER, "direct", stream_id=None, request_id="c1", wake=lost, workspace=db.parent, runtime=runtime)
    assert result["status"] == "delivered" and result["stream_id"] == chat["stream_id"]
    assert woken == [chat["stream_id"]] and result["wake_error"] == "OSError"  # the committed turn outlives the hint
    assert states(db) == ["pending"]
    quiet: list[str] = []
    assert direct_ask(db, PEER, "elsewhere", stream_id=STREAM, request_id="s1", wake=quiet.append,
                      workspace=db.parent, runtime=runtime)["status"] == "delivered"
    assert quiet == []  # nothing waits on STREAM: no wake


def test_two_workers_and_a_direct_ask_race_for_one_stream_owner(env):
    db, runtime, scope, anchor = env
    stage(db, scope, ["a", "b"], anchor)
    runtime.hold = threading.Event()
    go = threading.Barrier(3)

    def worker():
        go.wait(GUARD)
        return deliver(env)

    def direct():
        go.wait(GUARD)
        try:
            return direct_ask(db, PEER, "direct", stream_id=STREAM, request_id="race", workspace=db.parent, runtime=runtime)
        except ClaimHeldError:
            return "lost"

    with ThreadPoolExecutor(3) as pool:
        futures = [pool.submit(worker), pool.submit(worker), pool.submit(direct)]
        for finished, _ in enumerate(as_completed(futures, timeout=GUARD), 1):
            if finished == 2:  # both losers returned while the winner's provider is still running
                runtime.hold.set()
        results = [f.result(GUARD) for f in futures]
    workers, direct_result = results[:2], results[2]
    delivered = [r for r in workers if r.status == "delivered"]
    direct_won = isinstance(direct_result, dict) and direct_result["status"] == "delivered"
    assert len(delivered) + direct_won == 1  # exactly one authoritative stream owner
    assert all(r.status == "busy" for r in workers if r.status != "delivered"), (workers, direct_result)
    assert starts(runtime.counter) == 2  # the first turn plus the single winner
    while deliver(env).status == "delivered":
        pass
    assert states(db) == ["delivered", "delivered"]
    assert len(rows(db, "SELECT DISTINCT batch_id FROM followups")) == 1
    assert starts(runtime.counter) == 3 if direct_won else 2


def test_workers_stay_busy_while_a_direct_ask_runs_and_resume_once_after_it(env):
    db, runtime, scope, anchor = env
    stage(db, scope, ["queued"], anchor)
    runtime.hold = threading.Event()
    runtime.entered.clear()  # the first turn already entered once
    woken: list[str] = []
    with ThreadPoolExecutor(1) as pool:
        running = pool.submit(direct_ask, db, PEER, "direct", stream_id=STREAM, request_id="first", wake=woken.append,
                              workspace=db.parent, runtime=runtime)
        assert runtime.entered.wait(GUARD)
        assert [deliver(env).status for _ in range(2)] == ["busy", "busy"]
        assert states(db) == ["pending"]
        runtime.hold.set()
        assert running.result(GUARD)["status"] == "delivered"
    assert woken == [STREAM]
    assert deliver(env).status == "delivered"
    assert starts(runtime.counter) == 3


def test_claim_taken_after_scan_records_claim_refused_and_stays_busy(env):  # R-claim-refused-observation
    db, runtime, scope, anchor = env
    stage(db, scope, ["queued"], anchor)
    claims = ClaimStore(db, generation=Workspace(db.parent).generation)
    taken: list[Any] = []

    def race(point: str) -> None:
        if point == "scanned" and not taken:  # a direct ask claims the stream between the scan and the acquire
            taken.append(claims.acquire(PEER, STREAM, "live-wrapper", 60))

    outcome = deliver(env, _fault=race)
    assert (outcome.status, outcome.reason) == ("busy", "stream_claimed")
    payloads = [(source, json.loads(raw)) for source, raw in
                rows(db, "SELECT source,payload_json FROM observations WHERE kind='claim_refused'")]
    assert [(source, p["branch"], p["stream_id"], p["owner_id"], p["claim_generation"], p["request_id"])
            for source, p in payloads] == [
        ("followup_delivery", "followup_claim_held", STREAM, "live-wrapper", taken[0].generation, None)]
    assert rows(db, "SELECT owner_id,generation FROM bridge_claims WHERE stream_id=? AND peer_id=?", STREAM, PEER) == [
        ("live-wrapper", taken[0].generation)]  # the live holder is untouched
    assert states(db) == ["pending"] and starts(runtime.counter) == 1


CLAIM_ROW = "SELECT owner_id,generation,expires_at FROM bridge_claims WHERE stream_id=? AND peer_id=?"
REFUSED = "SELECT source,payload_json FROM observations WHERE kind='claim_refused'"


def test_live_claim_seen_by_the_scan_records_one_claim_refused_and_stays_busy(env):  # R-claim-refused-observation
    db, runtime, scope, anchor = env
    stage(db, scope, ["queued"], anchor)
    ClaimStore(db, generation=Workspace(db.parent).generation).acquire(PEER, STREAM, "live-wrapper", 60)
    before = rows(db, CLAIM_ROW, STREAM, PEER)
    outcome = deliver(env)
    assert (outcome.status, outcome.reason, outcome.batch_id) == ("busy", "stream_claimed", None)
    found = [(source, json.loads(raw)) for source, raw in rows(db, REFUSED)]
    assert [(source, p["branch"], p["stream_id"], p["owner_id"], p["request_id"], p["claim_generation"])
            for source, p in found] == [("followup_delivery", "followup_scan_claimed", STREAM, "live-wrapper", None, before[0][1])]
    assert rows(db, CLAIM_ROW, STREAM, PEER) == before  # owner, generation and expiry untouched
    assert states(db) == ["pending"] and starts(runtime.counter) == 1
    assert deliver(env).reason == "stream_claimed"  # a repeat inside the dedup window adds no row
    assert len(rows(db, REFUSED)) == 1


def test_scan_claim_observation_failure_keeps_the_busy_outcome(env, monkeypatch):  # R-claim-refused-observation
    from peerhub.extensions.observation import ObservationStore

    def boom(*_args: Any, **_kwargs: Any) -> None:
        raise sqlite3.OperationalError("database is locked")

    db, runtime, scope, anchor = env
    stage(db, scope, ["queued"], anchor)
    ClaimStore(db, generation=Workspace(db.parent).generation).acquire(PEER, STREAM, "live-wrapper", 60)
    before = rows(db, CLAIM_ROW, STREAM, PEER)
    monkeypatch.setattr(ObservationStore, "append", boom)
    outcome = deliver(env)
    assert (outcome.status, outcome.reason) == ("busy", "stream_claimed")
    assert rows(db, CLAIM_ROW, STREAM, PEER) == before and states(db) == ["pending"]
    assert rows(db, "SELECT COUNT(*) FROM observations WHERE kind='claim_refused'") == [(0,)]


def test_frontier_cas_loss_rereads_proof_and_dispatches_after_the_new_turn(env):
    db, runtime, scope, anchor = env
    stage(db, scope, ["queued"], anchor)
    turns: list[str] = []

    def race(point: str) -> None:
        if point == "scanned" and not turns:
            turns.append(direct_ask(db, PEER, "interleaved", stream_id=STREAM, request_id="cas", workspace=db.parent,
                                    runtime=runtime)["record_id"])

    assert deliver(env, _fault=race).status == "delivered"
    assert rows(db, "SELECT predecessor, dispatch_frontier FROM followups") == [(anchor, turns[0])]
    assert rows(db, "SELECT frontier FROM followup_batches") == [(turns[0],)]
    assert starts(runtime.counter) == 3


def test_unrelated_anchor_holds_with_reason_and_text(env):
    db, runtime, scope, _ = env
    stage(db, scope, ["keep me"], "not-a-turn")
    outcome = deliver(env)
    assert (outcome.status, outcome.reason) == ("held", "predecessor_unrelated")
    assert rows(db, "SELECT state, hold_reason, prompt FROM followups") == [("held", "predecessor_unrelated", "keep me")]
    assert starts(runtime.counter) == 1


def test_a_turn_outside_the_shared_boundary_is_unproven_and_holds(env):
    db, runtime, scope, anchor = env
    stage(db, scope, ["keep me"], anchor)
    store = CoreStore(db)
    store.append_record(stream_id=STREAM, author_peer_id="user", kind="prompt", body="raw", targets=[PEER],
                        idempotency_key="raw-1", metadata={"session_selector": "latest"}, created_at=utc_now_iso())
    bridge = Bridge(store, ClaimStore(db, generation=Workspace(db.parent).generation), owner_id="raw")
    assert bridge.delivery_cycle(PEER, STREAM, runtime).status == "delivered"  # clean, but no recorded predecessor
    expire_claims(db)  # delivery_cycle leaves its claim to the lease
    outcome = deliver(env)
    assert (outcome.status, outcome.reason) == ("held", "predecessor_unproven")
    assert rows(db, "SELECT state, prompt, predecessor FROM followups") == [("held", "keep me", anchor)]
    assert starts(runtime.counter) == 2


def test_crash_during_joint_claim_rolls_back_queue_and_stream_claim(env):
    db, runtime, scope, anchor = env
    stage(db, scope, ["queued"], anchor)
    owners = rows(db, "SELECT owner_id, generation FROM bridge_claims")

    def crash(point: str) -> None:
        if point == "claimed":
            raise CrashInjected(point)

    with pytest.raises(CrashInjected):
        deliver(env, _fault=crash)
    assert states(db) == ["pending"]
    assert rows(db, "SELECT count(*) FROM followup_batches") == [(0,)]
    assert rows(db, "SELECT owner_id, generation FROM bridge_claims") == owners
    assert deliver(env).status == "delivered"
    assert starts(runtime.counter) == 2


def dead(*_args: Any, **_kwargs: Any) -> bool:
    return False


def expire_claims(db: Path) -> None:
    with closing(sqlite3.connect(db)) as conn, conn:
        conn.execute("UPDATE bridge_claims SET expires_at = 0")  # the dead owner's lease has run out


def test_crash_after_claim_before_reservation_releases_only_after_owner_exit(env):
    db, runtime, scope, anchor = env
    stage(db, scope, ["queued"], anchor)

    def crash(point: str) -> None:
        if point == "acquired":
            raise CrashInjected(point)

    with pytest.raises(CrashInjected):
        deliver(env, _fault=crash)
    assert states(db) == ["claimed"]
    assert recover_stream(db, scope, STREAM, PEER) == {"alive": 1}  # this process is the recorded owner
    woken: list[str] = []
    assert recover_stream(db, scope, STREAM, PEER, owner_alive=dead, wake=woken.append) == {"released": 1}
    assert states(db) == ["pending"] and woken == [STREAM]
    expire_claims(db)
    assert deliver(env).status == "delivered"
    assert starts(runtime.counter) == 2


@pytest.mark.parametrize("cut, provider_starts", [("before_start", 0), ("after_start", 1)])
def test_crash_after_reservation_holds_and_never_starts_again(env, cut, provider_starts):
    db, runtime, scope, anchor = env
    stage(db, scope, ["queued"], anchor)
    runtime.crash = cut
    with pytest.raises(CrashInjected):
        deliver(env)
    runtime.crash = None
    assert rows(db, "SELECT state, invocation_id IS NOT NULL FROM followups") == [("claimed", 1)]
    assert recover_stream(db, scope, STREAM, PEER, owner_alive=dead) == {"held": 1}
    assert rows(db, "SELECT state, hold_reason, prompt FROM followups") == [("held", "started_unreconciled", "queued")]
    expire_claims(db)
    assert deliver(env).status in ("held", "busy")
    assert starts(runtime.counter) == 1 + provider_starts


def test_crash_after_bridge_settlement_repairs_the_projection_without_redispatch(env):
    db, runtime, scope, anchor = env
    stage(db, scope, ["queued", "later"], anchor)

    def crash_in_settlement(*args: Any, on_settled: Any, **kwargs: Any) -> dict[str, Any]:
        def hook(*_hook_args: Any) -> None:
            raise CrashInjected("settled")
        return ask(*args, on_settled=hook, **kwargs)

    with pytest.raises(CrashInjected):
        deliver(env, ask_fn=crash_in_settlement)
    assert states(db) == ["claimed", "claimed"]
    assert recover_stream(db, scope, STREAM, PEER, owner_alive=dead) == {"repaired": 1}
    assert states(db) == ["delivered", "delivered"]
    receipt, prompt_ref = rows(db, "SELECT receipt_ref, prompt_ref FROM followups WHERE seq=1")[0]
    seq = rows(db, "SELECT seq FROM bridge_deliveries WHERE record_id=?", prompt_ref)[0][0]
    assert receipt == f"bridge:{seq}" and frontier(db, scope) == prompt_ref
    with closing(sqlite3.connect(db)) as conn:
        assert turn_lineage(conn, STREAM, PEER, prompt_ref)["predecessor"] == anchor
        assert latest_turn(conn, STREAM, PEER).record_id == prompt_ref
    assert deliver(env).status == "idle"
    assert starts(runtime.counter) == 2


def test_reused_pid_is_not_the_recorded_owner(env):
    db, runtime, scope, anchor = env
    stage(db, scope, ["queued"], anchor)

    def crash(point: str) -> None:
        if point == "acquired":
            raise CrashInjected(point)

    with pytest.raises(CrashInjected):
        deliver(env, _fault=crash)
    evidence = json.loads(rows(db, "SELECT evidence FROM followup_batches")[0][0])
    assert evidence["pid"] == os.getpid() and evidence["created"] == process_created(os.getpid())
    assert recover_stream(db, scope, STREAM, PEER) == {"alive": 1}
    evidence.update(identity=None, created=evidence["created"] - 1)  # same PID, another process creation
    with closing(sqlite3.connect(db)) as conn, conn:
        conn.execute("UPDATE followup_batches SET evidence = ?", (json.dumps(evidence),))
    assert recover_stream(db, scope, STREAM, PEER) == {"released": 1}
    assert starts(runtime.counter) == 1


def crash_before_reserve(*args: Any, on_invocation: Any, **kwargs: Any) -> dict[str, Any]:
    def hook(*_hook_args: Any) -> bool:
        raise CrashInjected("before_reserve")  # the prompt is stored; the marker transaction rolls back
    return ask(*args, on_invocation=hook, **kwargs)


def fail_before_start(env, request: str = "a") -> str:
    db, runtime, _, _ = env
    runtime.script_deliver(("prespawn_error", "missing executable"))
    result = ask(db, PEER, "never starts", stream_id=STREAM, request_id=request, workspace=db.parent, runtime=runtime)
    assert result["status"] == "failed_not_started"
    return result["record_id"]


def next_ask(env) -> None:
    db, runtime, _, _ = env
    result = ask(db, PEER, "next", stream_id=STREAM, request_id="b", workspace=db.parent, runtime=runtime)
    assert result["status"] == "delivered"  # #1308: its own prompt, not the failed one


def test_an_entry_staged_before_a_closed_prompt_still_delivers(env):
    db, _runtime, scope, anchor = env
    stage(db, scope, ["queued"], anchor)  # #1308: staged before the failing ask had a delivery
    fail_before_start(env)
    next_ask(env)
    assert deliver(env).status == "delivered"  # the closing ask's lineage names the turn before the closed one
    assert states(db) == ["delivered"]


def test_an_entry_staged_to_follow_a_closed_prompt_is_held(env):
    db, _runtime, scope, _ = env
    failed = fail_before_start(env)
    stage(db, scope, ["queued"], failed)
    next_ask(env)
    outcome = deliver(env)
    assert (outcome.status, outcome.reason) == ("held", "predecessor_unrelated")


def test_a_cancelled_turn_still_holds_an_entry_staged_before_it(env):
    db, runtime, scope, anchor = env
    stage(db, scope, ["queued"], anchor)
    options = dict(stream_id=STREAM, request_id="a", workspace=db.parent, runtime=runtime, fresh=True)
    runtime.script_create(CrashInjected("after_delivery"))
    with pytest.raises(CrashInjected):
        ask(db, PEER, "cancelled", **options)
    CoreStore(db).append_record(stream_id=STREAM, author_peer_id="user", kind="control.cancel", body={}, targets=[PEER],
                                idempotency_key="cancel-a", metadata={}, created_at=utc_now_iso())
    assert ask(db, PEER, "cancelled", **options)["status"] == "cancelled"
    outcome = deliver(env)
    assert (outcome.status, outcome.reason) == ("held", "predecessor_uncertain")


def test_append_then_crash_before_reservation_holds_the_stored_prompt(env):
    db, runtime, scope, anchor = env
    stage(db, scope, ["queued"], anchor)
    with pytest.raises(CrashInjected):
        deliver(env, ask_fn=crash_before_reserve)
    assert rows(db, "SELECT count(*) FROM bridge_invocations") == [(1,)]  # only the first turn's marker
    assert recover_stream(db, scope, STREAM, PEER, owner_alive=dead) == {"held": 1}
    assert rows(db, "SELECT state, hold_reason, prompt FROM followups") == [
        ("held", "prompt_appended_unreserved", "queued")]
    assert starts(runtime.counter) == 1


def deliver_as_an_older_ask(env) -> str:
    """Deliver the oldest queued record as an ask did before #1308, whoever had stored it."""
    db, runtime, _, _ = env
    claims = ClaimStore(db, generation=Workspace(db.parent).generation)
    return Bridge(CoreStore(db), claims, owner_id="older").delivery_cycle(PEER, STREAM, runtime).status


def test_a_stored_batch_prompt_delivered_by_another_ask_is_adopted_not_redispatched(env):
    db, runtime, scope, anchor = env
    stage(db, scope, ["queued"], anchor)
    with pytest.raises(CrashInjected):
        deliver(env, ask_fn=crash_before_reserve)
    expire_claims(db)
    assert deliver_as_an_older_ask(env) == "delivered"
    assert recover_stream(db, scope, STREAM, PEER, owner_alive=dead) == {"repaired": 1}
    assert states(db) == ["delivered"]
    assert deliver(env).status == "idle"
    assert starts(runtime.counter) == 2


def test_an_earlier_undelivered_record_keeps_the_queue_busy_without_storing_a_prompt(env):
    db, runtime, scope, anchor = env
    stage(db, scope, ["queued"], anchor)
    CoreStore(db).append_record(stream_id=STREAM, author_peer_id="user", kind="prompt", body="raw", targets=[PEER],
                                idempotency_key="raw-1", metadata={"session_selector": "latest"},
                                created_at=utc_now_iso())
    outcome = deliver(env)
    assert (outcome.status, outcome.reason) == ("busy", "pending_earlier_record")
    assert states(db) == ["pending"]
    assert rows(db, "SELECT count(*) FROM records WHERE idempotency_key LIKE 'ask:followup-%'") == [(0,)]
    assert starts(runtime.counter) == 1


def test_late_enqueue_during_the_first_batch_waits_for_the_next(env):
    db, runtime, scope, anchor = env
    stage(db, scope, ["first"], anchor)
    runtime.hold = threading.Event()
    runtime.entered.clear()
    with ThreadPoolExecutor(1) as pool:
        running = pool.submit(deliver, env)
        assert runtime.entered.wait(GUARD)
        stage(db, scope, ["late"], anchor)
        runtime.hold.set()
        assert running.result(GUARD).status == "delivered"
    assert states(db) == ["delivered", "pending"]
    assert deliver(env).status == "delivered"
    assert len(rows(db, "SELECT DISTINCT batch_id FROM followups")) == 2
    assert starts(runtime.counter) == 3


def lineage(db: Path, links: list[tuple[str, str | None, str, str | None]]) -> None:
    with closing(sqlite3.connect(db)) as conn, conn:
        for turn, predecessor, generation, binding in links:
            conn.execute("INSERT INTO bridge_evidence (delivery_id, stream_id, peer_id, kind, certainty, detail) "
                         "VALUES (NULL, ?, ?, ?, NULL, ?)", (STREAM, PEER, TURN_LINEAGE, json.dumps(
                             {"turn": turn, "predecessor": predecessor, "workspace_generation": generation,
                              "binding": binding})))


@pytest.mark.parametrize("case, reason", [("binding", "binding_changed"), ("none_binding", "binding_changed"),
                                          ("generation", "generation_changed"), ("long", "ancestry_unbounded")])
def test_unsafe_lineage_steps_hold_with_their_reason(env, case, reason):
    db, _runtime, scope, _ = env
    gen = scope.generation
    links = {
        "binding": [("x2", "x1", gen, "b"), ("x1", "x0", gen, "a")],
        "none_binding": [("x2", "x1", gen, None), ("x1", "x0", gen, "a")],
        "generation": [("x2", "x1", gen, "a"), ("x1", "x0", "older", "a")],
        "long": [(f"x{n}", f"x{n - 1}", gen, "a") for n in range(70, 0, -1)],
    }[case]
    lineage(db, links)
    latest = Turn(links[0][0], "synthetic", 10**9, True)
    with closing(sqlite3.connect(db)) as conn:
        assert ancestry_reason(conn, STREAM, PEER, "x0", latest, gen) == reason


def test_a_binding_change_after_the_verified_frontier_holds(env):
    db, runtime, scope, anchor = env
    stage(db, scope, ["first"], anchor)
    assert deliver(env).status == "delivered"  # creates the verified frontier under the first binding
    stage(db, scope, ["second"], anchor)  # anchored at the frontier base
    runtime.set_binding("model-b/profile-2")
    assert direct_ask(db, PEER, "other binding", stream_id=STREAM, request_id="b", workspace=db.parent,
                      runtime=runtime)["status"] == "delivered"
    assert frontier(db, scope) == rows(db, "SELECT prompt_ref FROM followups WHERE seq=1")[0][0]  # did not advance
    outcome = deliver(env)
    assert (outcome.status, outcome.reason) == ("held", "binding_changed")
    assert starts(runtime.counter) == 3


def test_an_uncertain_running_turn_holds_before_reporting_an_earlier_record(env):
    db, runtime, scope, anchor = env
    stage(db, scope, ["queued"], anchor)
    runtime.crash = "after_start"
    with pytest.raises(CrashInjected):
        ask(db, PEER, "crashes", stream_id=STREAM, request_id="c", workspace=db.parent, runtime=runtime)
    runtime.crash = None
    outcome = deliver(env)
    assert (outcome.status, outcome.reason) == ("held", "predecessor_uncertain")
    assert starts(runtime.counter) == 2


def test_adopting_a_batch_prompt_another_ask_still_runs_waits_for_its_settlement(env):
    db, runtime, scope, anchor = env
    stage(db, scope, ["queued"], anchor)
    with pytest.raises(CrashInjected):
        deliver(env, ask_fn=crash_before_reserve)
    expire_claims(db)
    runtime.hold = threading.Event()
    runtime.entered.clear()
    with ThreadPoolExecutor(1) as pool:
        running = pool.submit(deliver_as_an_older_ask, env)
        assert runtime.entered.wait(GUARD)
        assert recover_stream(db, scope, STREAM, PEER, owner_alive=dead) == {"deferred": 1}
        assert states(db) == ["claimed"]
        runtime.hold.set()
        assert running.result(GUARD) == "delivered"
    assert recover_stream(db, scope, STREAM, PEER, owner_alive=dead) == {"repaired": 1}
    assert states(db) == ["delivered"] and starts(runtime.counter) == 2
