"""Operator recovery of a stopped ask before its stream lease expires."""
import json
from contextlib import nullcontext

import pytest

from peerhub.extensions import bridge_ledger, bridge_recovery, caller, process_tree
from peerhub.extensions.bridge_claims import ClaimStore
from tests.communication.package.test_orphan_operator_exit import DB, blocked_ask, hold, ledger, orphan_tape  # noqa: F401


@pytest.fixture
def stopped(hold, blocked_ask, monkeypatch):
    ClaimStore(DB, lambda: "workspace")
    detail = {"v": 1, "host": "local", "ns": "local", "ask_pid": 42, "ask_created": 12.0}
    with hold.conn:
        hold.conn.execute("UPDATE bridge_claims SET expires_at=1e12")
        hold.conn.execute("INSERT INTO bridge_claim_callers VALUES ('s','cx',1,?)", (json.dumps(detail),))
    monkeypatch.setattr(caller, "host_id", lambda: "local")
    monkeypatch.setattr(caller, "pid_namespace", lambda: "local")
    monkeypatch.setattr(process_tree, "process_created", lambda pid: 15.0)
    return hold


def exit_event(tape, invocation=1):
    with tape.conn:
        tape.conn.execute("INSERT INTO bridge_evidence (delivery_id,stream_id,peer_id,kind,certainty,detail) "
                          "VALUES ('d','s','cx','runtime_error','STARTED',?)",
                          (json.dumps({"termination_confirmed": True, "invocation_no": invocation}),))


def test_reclaim_after_owner_and_job_exit(stopped):
    exit_event(stopped)
    inspection = bridge_recovery.preview(stopped.conn, "s", "r", "workspace")
    assert bridge_recovery.apply_abandon(DB, inspection, "stopped ask", "keep")["status"] == "abandoned"
    claims = ClaimStore(DB, lambda: "workspace")
    assert claims.acquire("cx", "s", "next", 60).generation == 3
    assert stopped.conn.execute("SELECT count(*) FROM bridge_invocations").fetchone()[0] == 1
    assert stopped.state()[2][1] == 1


@pytest.mark.parametrize("case", ["live_owner", "unknown_owner", "unknown_job", "outstanding_job", "wrong_invocation",
                                  "live_with_empty_job"])
def test_reclaim_requires_both_exits(stopped, monkeypatch, case):
    if case in ("live_owner", "unknown_owner"):
        exit_event(stopped)
    if case == "live_owner":
        monkeypatch.setattr(process_tree, "process_created", lambda pid: 12.0)
    elif case == "unknown_owner":
        monkeypatch.setattr(caller, "pid_namespace", lambda: "unknown")
    elif case == "live_with_empty_job":
        monkeypatch.setattr(bridge_ledger, "claim_wrapper_alive",
                            lambda detail, **_: json.loads(detail).get("ask_pid") == 42)
        monkeypatch.setattr(bridge_ledger.DeadlineLaunch, "tree", lambda _: nullcontext(stopped.tree))
    elif case in ("outstanding_job", "wrong_invocation"):
        if case == "wrong_invocation":
            exit_event(stopped, invocation=2)
        stopped.tree.active.return_value = True
        monkeypatch.setattr(bridge_ledger.DeadlineLaunch, "tree", lambda _: nullcontext(stopped.tree))
    before = stopped.state()
    with pytest.raises(ValueError, match="confirmed process cleanup"):
        bridge_recovery.preview(stopped.conn, "s", "r", "workspace")
    assert stopped.state() == before
    stopped.tree.terminate.assert_not_called()


@pytest.mark.parametrize("change", ["owner_id='replacement'", "generation=2"])
def test_reclaim_rechecks_fence_inside_acquire(stopped, monkeypatch, change):
    exit_event(stopped)
    inspection = bridge_recovery.preview(stopped.conn, "s", "r", "workspace")
    acquire = ClaimStore.acquire

    def replace_then_acquire(self, *args, **kwargs):
        with stopped.conn:
            stopped.conn.execute(f"UPDATE bridge_claims SET {change}, expires_at=0")
        return acquire(self, *args, **kwargs)

    monkeypatch.setattr(ClaimStore, "acquire", replace_then_acquire)
    with pytest.raises(ValueError, match="Claim changed since inspection"):
        bridge_recovery.apply_abandon(DB, inspection, "stopped ask", "keep")
    assert stopped.conn.execute(f"SELECT count(*) FROM bridge_claims WHERE {change} AND expires_at=0").fetchone()[0] == 1
    assert stopped.state()[2] == ("STARTED", 0, None)
    assert stopped.conn.execute("SELECT count(*) FROM bridge_invocations").fetchone()[0] == 1


@pytest.mark.parametrize("expired", [False, True])
def test_job_exit_rechecked_at_takeover(stopped, monkeypatch, expired):
    if expired:
        with stopped.conn:
            stopped.conn.execute("UPDATE bridge_claims SET expires_at=0")
    exit_event(stopped)
    inspection = bridge_recovery.preview(stopped.conn, "s", "r", "workspace")
    before = stopped.state()
    acquire = ClaimStore.acquire

    def new_invocation(self, *args, **kwargs):
        with stopped.conn:
            stopped.conn.execute("INSERT INTO bridge_invocations (delivery_id,invocation_no,stream_id,peer_id,claim_generation) "
                                 "VALUES ('d',2,'s','cx',1)")
            stopped.conn.execute("INSERT INTO bridge_evidence (delivery_id,stream_id,peer_id,kind,certainty,detail) "
                                 """VALUES ('d','s','cx','about_to_invoke','NOT_STARTED','{"invocation_no":2}')""")
        return acquire(self, *args, **kwargs)

    monkeypatch.setattr(ClaimStore, "acquire", new_invocation)
    with pytest.raises(ValueError, match="Process cleanup could not be confirmed" if expired else "Claim or invocation changed"):
        bridge_recovery.apply_abandon(DB, inspection, "stopped ask", "keep")
    assert stopped.state() == before
