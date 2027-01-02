"""Run worker over the real bridge: BridgeLauncher, bridge_receipt and owner_alive (RT12, RT13).

Real file-backed run and bridge stores; the fake provider's start counter is durable.
"""
from __future__ import annotations

import json
import os
import sqlite3
from collections.abc import Callable
from contextlib import closing
from functools import partial
from pathlib import Path
from typing import Any

import pytest

from peerhub.cli.app import main
from peerhub.core.models import utc_now_iso
from peerhub.core.store import CoreStore
from peerhub.core.workspace import Workspace
from peerhub.extensions.ask import ask
from peerhub.extensions.bridge import Bridge
from peerhub.extensions.bridge_claims import ClaimStore
from peerhub.extensions.process_tree import process_created
from peerhub.extensions.run_launcher import BridgeLauncher, bridge_receipt, owner_alive
from peerhub.extensions.run_worker import Claim, RunScope, RunStore, Wake, ask_digest, owner_identity, run_pending
from tests.communication.fakes import CrashInjected
from tests.communication.integration.test_followup_delivery import CountingRuntime, starts

pytestmark = [pytest.mark.integration, pytest.mark.sqlite, pytest.mark.claim, pytest.mark.platform_sensitive]

SCOPE = RunScope("lead", "gen-1")
ASK = json.dumps({"peer": "p", "prompt": "run me"})


@pytest.fixture
def env(tmp_path):
    conn = sqlite3.connect(tmp_path / "runs.db")
    yield tmp_path / "core.db", RunStore(conn), CountingRuntime(tmp_path / "starts"), Wake(tmp_path / "wake")
    conn.close()


def dead(_pid: object, _identity: object) -> bool:
    return False


def drain(env, launch: Callable[..., Any] | None = None, alive: Callable[..., bool] = owner_alive) -> int:
    db, store, runtime, wake = env
    return run_pending(store, SCOPE, launch or BridgeLauncher(db, runtime=runtime, workspace=db.parent), wake, alive,
                       bridge_receipt(db))


def test_launch_reserves_then_completes_from_the_verified_receipt(env):
    db, store, runtime, wake = env
    run_id = store.submit(SCOPE, "k", "s", ASK)
    assert drain(env) == 1 and wake.mark() == 1
    status = store.lookup_run(SCOPE, run_id)
    assert status.state == "completed" and status.receipt_ref == bridge_receipt(db)(status.invocation_id, run_id)
    with closing(sqlite3.connect(db)) as conn:
        seq, = conn.execute("SELECT d.seq FROM bridge_invocations i JOIN bridge_deliveries d USING(delivery_id) "
                            "WHERE i.rowid = ?", (status.invocation_id,)).fetchone()
    assert status.receipt_ref == f"bridge:{seq}"
    assert drain(env) == 0 and starts(runtime.counter) == 1


@pytest.mark.parametrize("text", ["run\nme", "run\r\nme", "run\rme", "\ufeffrun\nme"],
                         ids=["lf", "crlf", "cr", "bom"])
def test_result_round_trip_from_real_worker(env, monkeypatch, capsys, text):
    db, store, runtime, _ = env
    monkeypatch.setenv("PEERHUB_OWNER", SCOPE.caller)
    monkeypatch.delenv("CLAUDE_CODE_SESSION_ID", raising=False)
    monkeypatch.delenv("CODEX_THREAD_ID", raising=False)
    (db.parent / "workspace.generation").write_text(SCOPE.generation, encoding="utf-8")
    run_id = store.submit(SCOPE, "round-trip", "s", json.dumps({"peer": "p", "prompt": text}))
    assert drain(env) == 1
    assert store.lookup_run(SCOPE, run_id).state == "completed"
    with closing(sqlite3.connect(db)) as conn:
        prompt_id, body = conn.execute("SELECT record_id, body_json FROM records WHERE kind='prompt'").fetchone()
    assert json.loads(body) == text

    args = ["--db", str(db), "result", run_id, "--full", "--json"]
    assert main(args) == 0
    result = json.loads(capsys.readouterr().out)
    assert result["status"] == "verified" and result["prompt_id"] == prompt_id
    assert main(["--db", str(db), "result", result["prompt_id"], "--full", "--json"]) == 0
    assert json.loads(capsys.readouterr().out) == result

    with closing(sqlite3.connect(db.parent / "runs.db")) as conn, conn:
        changed = json.dumps({"peer": "p", "prompt": text + " changed"})
        conn.execute("UPDATE runs SET ask_json=?, ask_digest=? WHERE run_id=?", (changed, ask_digest(changed), run_id))
    assert main(args) == 3
    assert json.loads(capsys.readouterr().out) == {
        "run_id": run_id, "locator": run_id, "stream": "s", "state": "completed",
        "status": "held", "verification": "unverified",
    }
    assert starts(runtime.counter) == 1


def test_refused_reservation_starts_nothing(env):
    db, store, runtime, _ = env
    store.submit(SCOPE, "k", "s", ASK)
    claim = store.claim(SCOPE, store.pending(SCOPE)[0])
    assert BridgeLauncher(db, runtime=runtime, workspace=db.parent)(claim, lambda _invocation: False) is None
    with closing(sqlite3.connect(db)) as conn:
        assert conn.execute("SELECT count(*) FROM bridge_invocations").fetchone() == (0,)
    assert starts(runtime.counter) == 0


def test_unsupported_ask_snapshot_starts_nothing(env):
    db, store, runtime, _ = env
    store.submit(SCOPE, "k", "s", json.dumps({"peer": "p", "prompt": "x", "shell": "rm"}))
    assert drain(env) == 0 and starts(runtime.counter) == 0


def test_crash_after_settlement_before_projection_repairs_without_replay(env):
    db, store, runtime, _ = env
    run_id = store.submit(SCOPE, "k", "s", ASK)
    real = BridgeLauncher(db, runtime=runtime, workspace=db.parent)

    def crash_after(claim: Claim, reserve: Callable[[int], bool], /) -> None:
        real(claim, reserve)
        raise CrashInjected("after_settlement")

    with pytest.raises(CrashInjected):
        drain(env, crash_after)
    assert store.lookup_run(SCOPE, run_id).state == "claimed"
    assert drain(env) == 0  # this process is still the recorded owner
    assert drain(env, alive=dead) == 1
    assert store.lookup_run(SCOPE, run_id).state == "completed"
    assert starts(runtime.counter) == 1


@pytest.mark.parametrize("cut, provider_starts", [("before_start", 0), ("after_start", 1)])
def test_crash_after_reservation_holds_and_never_replays(env, cut, provider_starts):
    db, store, runtime, _ = env
    run_id = store.submit(SCOPE, "k", "s", ASK)
    runtime.crash = cut
    with pytest.raises(CrashInjected):
        drain(env)
    runtime.crash = None
    assert store.lookup_run(SCOPE, run_id).invocation_id is not None
    assert drain(env, alive=dead) == 1
    assert store.lookup_run(SCOPE, run_id).state == "held"
    assert drain(env, alive=dead) == 0
    assert starts(runtime.counter) == provider_starts


def test_crash_before_reservation_returns_to_pending_and_continues_the_same_prompt(env):
    db, store, runtime, _ = env
    run_id = store.submit(SCOPE, "k", "s", ASK)
    real = BridgeLauncher(db, runtime=runtime, workspace=db.parent)

    def crash_before(claim: Claim, reserve: Callable[[int], bool], /) -> None:
        raise CrashInjected("before_reservation")

    with pytest.raises(CrashInjected):
        drain(env, crash_before)
    assert drain(env, real, alive=dead) == 1
    assert store.lookup_run(SCOPE, run_id).state == "completed"
    with closing(sqlite3.connect(db)) as conn:
        assert conn.execute("SELECT count(*) FROM records WHERE kind = 'prompt'").fetchone() == (1,)
    assert starts(runtime.counter) == 1


def test_reused_pid_reads_as_gone_and_unknown_identity_as_alive(env):
    db, store, runtime, _ = env
    pid = os.getpid()
    assert owner_alive(pid, None, created=process_created(pid))
    assert not owner_alive(pid, None, created=(process_created(pid) or 0) - 1)  # same PID, another process
    assert not owner_alive(pid, "linux:boot:1", identity_of=lambda _pid: "linux:boot:2")
    assert owner_alive(pid, None) and owner_alive(None, None)  # unverifiable: never reclaimed
    assert owner_alive(pid, owner_identity(pid)) and not owner_alive(pid, "created:1.0")
    run_id = store.submit(SCOPE, "k", "s", ASK)

    def crash_after(claim: Claim, reserve: Callable[[int], bool], /) -> None:
        BridgeLauncher(db, runtime=runtime, workspace=db.parent)(claim, reserve)
        raise CrashInjected("after_settlement")

    with pytest.raises(CrashInjected):
        drain(env, crash_after)
    with closing(sqlite3.connect(db.parent / "runs.db")) as conn, conn:
        conn.execute("UPDATE runs SET owner_identity = 'linux:boot:1'")
    assert drain(env, alive=partial(owner_alive, identity_of=lambda _pid: "linux:boot:1")) == 0
    assert drain(env, alive=partial(owner_alive, identity_of=lambda _pid: "linux:boot:2")) == 1
    assert store.lookup_run(SCOPE, run_id).state == "completed" and starts(runtime.counter) == 1


def test_receipt_lookup_misses_unknown_invocations_and_missing_stores(tmp_path: Path):
    assert bridge_receipt(tmp_path / "absent.db")(1, "run") is None


def test_a_rolled_back_marker_id_reused_by_another_ask_never_completes_the_run(env):
    db, store, runtime, _ = env
    run_id = store.submit(SCOPE, "k", "s", ASK)
    claim = store.claim(SCOPE, run_id)
    reserved: list[int] = []

    def reserve_then_die(invocation: int) -> bool:
        reserved.append(invocation)
        assert store.reserve_invocation(claim, invocation)  # the run DB commits ...
        raise CrashInjected("bridge_commit")  # ... and the bridge marker transaction rolls back

    with pytest.raises(CrashInjected):
        BridgeLauncher(db, runtime=runtime, workspace=db.parent)(claim, reserve_then_die)
    other = ask(db, "p", "unrelated", stream_id="other", request_id="o", workspace=db.parent, runtime=runtime)
    assert other["status"] == "delivered"
    with closing(sqlite3.connect(db)) as conn:
        assert conn.execute("SELECT max(rowid) FROM bridge_invocations").fetchone() == (reserved[0],)  # ID reused
    assert bridge_receipt(db)(reserved[0], run_id) is None
    assert drain(env, alive=dead) == 1
    assert store.lookup_run(SCOPE, run_id).state == "held"
    assert starts(runtime.counter) == 1


def test_an_earlier_undelivered_record_stores_no_run_prompt(env):
    db, store, runtime, _ = env
    ask(db, "p", "first", stream_id="s", request_id="first", workspace=db.parent, runtime=runtime)
    CoreStore(db).append_record(stream_id="s", author_peer_id="user", kind="prompt", body="raw", targets=["p"],
                                idempotency_key="raw-1", metadata={"session_selector": "latest"},
                                created_at=utc_now_iso())
    store.submit(SCOPE, "k", "s", ASK)
    assert drain(env) == 0
    with closing(sqlite3.connect(db)) as conn:
        assert conn.execute("SELECT count(*) FROM records WHERE idempotency_key LIKE 'ask:run-%'").fetchone() == (0,)
    assert starts(runtime.counter) == 1


def test_a_run_prompt_delivered_by_another_ask_is_adopted_not_relaunched(env):
    db, store, runtime, _ = env
    run_id = store.submit(SCOPE, "k", "s", ASK)

    def crash_before_reserve(*args: Any, on_invocation: Any, **kwargs: Any) -> dict[str, Any]:
        def hook(*_hook_args: Any) -> bool:
            raise CrashInjected("before_reserve")
        return ask(*args, on_invocation=hook, **kwargs)

    with pytest.raises(CrashInjected):
        drain(env, BridgeLauncher(db, ask_fn=crash_before_reserve, runtime=runtime, workspace=db.parent))
    with closing(sqlite3.connect(db)) as conn, conn:
        conn.execute("UPDATE bridge_claims SET expires_at = 0")
    # An ask before #1308 delivered the stored run prompt as an earlier record, outside any reservation.
    claims = ClaimStore(db, generation=Workspace(db.parent).generation)
    assert Bridge(CoreStore(db), claims, owner_id="older").delivery_cycle("p", "s", runtime).status == "delivered"
    assert drain(env, alive=dead) == 1  # back to pending, relaunched, and the delivered invocation adopted
    assert store.lookup_run(SCOPE, run_id).state == "completed"
    assert starts(runtime.counter) == 1


def test_a_run_whose_prompt_another_ask_closed_is_held_not_relaunched_for_ever(env):
    db, store, runtime, _ = env
    run_id = store.submit(SCOPE, "k", "s", ASK)

    def crash_before_reserve(*args: Any, on_invocation: Any, **kwargs: Any) -> dict[str, Any]:
        def hook(*_hook_args: Any) -> bool:
            raise CrashInjected("before_reserve")
        return ask(*args, on_invocation=hook, **kwargs)

    with pytest.raises(CrashInjected):
        drain(env, BridgeLauncher(db, ask_fn=crash_before_reserve, runtime=runtime, workspace=db.parent))
    with closing(sqlite3.connect(db)) as conn, conn:
        conn.execute("UPDATE bridge_claims SET expires_at = 0")
    other = ask(db, "p", "direct", stream_id="s", request_id="later", workspace=db.parent, runtime=runtime)
    assert other["status"] == "delivered"  # #1308: the run's never-started prompt was closed, not delivered
    assert drain(env, alive=dead) == 0  # back to pending, relaunched once: nothing can start
    assert drain(env, alive=dead) == 1
    assert store.lookup_run(SCOPE, run_id).state == "held"
    assert [row.outcome for row in store.inbox(SCOPE)] == ["held"]
    assert drain(env, alive=dead) == 0 and starts(runtime.counter) == 1


def test_a_record_after_the_stored_run_prompt_does_not_block_its_continuation(env):
    db, store, runtime, _ = env
    run_id = store.submit(SCOPE, "k", "s", ASK)

    def crash_before_reserve(*args: Any, on_invocation: Any, **kwargs: Any) -> dict[str, Any]:
        def hook(*_hook_args: Any) -> bool:
            raise CrashInjected("before_reserve")
        return ask(*args, on_invocation=hook, **kwargs)

    with pytest.raises(CrashInjected):
        drain(env, BridgeLauncher(db, ask_fn=crash_before_reserve, runtime=runtime, workspace=db.parent))
    CoreStore(db).append_record(stream_id="s", author_peer_id="user", kind="prompt", body="after", targets=["p"],
                                idempotency_key="after-1", metadata={"session_selector": "latest"},
                                created_at=utc_now_iso())
    assert drain(env, alive=dead) == 1  # released, relaunched: the later record is not earlier than its prompt
    assert store.lookup_run(SCOPE, run_id).state == "completed"
    assert starts(runtime.counter) == 1
