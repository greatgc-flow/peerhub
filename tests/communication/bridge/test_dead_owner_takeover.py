"""R-lease-dead-owner-takeover: the next ask takes over a stream claim whose owner provably exited.

A Windows owner records `win:<MachineGuid>:<creation FILETIME>`. Only this machine's reading of that PID counts: a
later creation time proves the PID was reused. Uncertain liveness keeps the claim until its lease ends.
"""
import json
import os
import sqlite3
import sys
from contextlib import closing

import psutil
import pytest

from peerhub.extensions import bridge_registry, bridge_schema, caller, delivery_projections, liveness, process_tree
from peerhub.extensions.bridge_claims import ClaimHeldError, ClaimStore
from peerhub.extensions.bridge_ledger import BridgeLedger, reap_dead_asks
from tests.communication.harness.core import CoreHarness

GUID = "0b1c2d3e-4f50-6172-8394-a5b6c7d8e9f0"
TICKS = 134_000_000_000_000_000
LATER = TICKS + 50_000_000  # five seconds later, in 100 ns FILETIME units
LABEL = "box|win32"
OWNER = {"v": 1, "host": LABEL, "ns": "-", "ask_pid": 4242, "ask_created": 100.0, "ask_identity": f"win:{GUID}:{TICKS}"}


def machine(monkeypatch, *, guid=GUID, label=LABEL, created=100.0, ticks=TICKS):
    monkeypatch.setattr(caller, "host_id", lambda: label)
    monkeypatch.setattr(caller, "pid_namespace", lambda: "-")
    monkeypatch.setattr(liveness, "windows_host", lambda: True)
    monkeypatch.setattr(process_tree, "machine_guid", lambda: guid)
    monkeypatch.setattr(process_tree, "process_created", created if callable(created) else lambda pid: created)
    monkeypatch.setattr(process_tree, "creation_ticks", lambda pid: ticks)


@pytest.fixture
def held(tmp_path, monkeypatch):
    harness = CoreHarness(tmp_path / "ws")
    harness.create_peer({"peer_id": "cx"})
    harness.create_peer({"peer_id": "me"})
    harness.create_stream({"stream_id": "s", "members": ["me", "cx"]})
    claims = ClaimStore(harness.db_path, generation=harness.ws.generation)
    with closing(sqlite3.connect(harness.db_path)) as conn, conn:
        for statement in (*bridge_schema._DDL, *bridge_registry.DDL, bridge_registry.POINTER_DDL,  # pyright: ignore[reportPrivateUsage]
                          *delivery_projections.DDL):
            conn.execute(statement)
    machine(monkeypatch)
    assert claims.acquire("cx", "s", "dead-owner", 1200, caller=OWNER).generation == 1
    return harness.db_path, claims


def claim_row(db):
    with closing(sqlite3.connect(db)) as conn:
        return conn.execute("SELECT owner_id, generation, expires_at FROM bridge_claims").fetchone()


def set_owner(db, **changes):
    with closing(sqlite3.connect(db)) as conn, conn:
        conn.execute("UPDATE bridge_claim_callers SET detail=?", (json.dumps({**OWNER, **changes}),))


@pytest.mark.parametrize("probe", [dict(created=None, ticks=-1), dict(created=250.0, ticks=LATER)],
                         ids=["pid_gone", "pid_reused"])
def test_next_ask_takes_over_a_dead_owner(held, monkeypatch, probe):
    db, claims = held
    machine(monkeypatch, **probe)
    assert reap_dead_asks(db) == 1
    token = claims.acquire("cx", "s", "next", 60)
    assert (token.owner_id, token.generation) == ("next", 2)  # the dead owner's token is fenced


def denied(pid):
    raise psutil.AccessDenied(pid)


UNCERTAIN = {
    "alive": (dict(ticks=TICKS), {}),
    "access_denied": (dict(created=denied), {}),
    "ticks_unreadable": (dict(ticks=-1), {}),
    "earlier_ticks_after_clock_step": (dict(ticks=TICKS - 50_000_000), {}),
    "other_machine_same_label_pid_reused": (dict(guid="ffffffff-0000-0000-0000-000000000000", ticks=LATER), {}),
    "other_machine_same_label_pid_gone": (dict(guid="ffffffff-0000-0000-0000-000000000000", created=None), {}),
    "machine_unreadable": (dict(guid=None, created=None), {}),
    "out_of_range_ticks": (dict(ticks=LATER), {"ask_identity": f"win:{GUID}:1{'0' * 20}"}),
    "float_ticks": (dict(ticks=LATER), {"ask_identity": f"win:{GUID}:1e300"}),
    "legacy_float_record": (dict(created=250.0, ticks=LATER), {"ask_identity": None}),
    "legacy_record_pid_gone": (dict(created=None, ticks=-1), {"ask_identity": None}),
    "malformed_identity_pid_gone": (dict(created=None, ticks=-1), {"ask_identity": f"win:{GUID}:x"}),
    "linux_identity_on_windows_pid_gone": (dict(created=None, ticks=-1), {"ask_identity": f"linux:{GUID}:7"}),
    "foreign_host": (dict(label="elsewhere|win32", created=None), {}),
}
WITHOUT_PROOF = [None, f"win:{GUID}:x", f"win:{GUID}:0", f"linux:{GUID}:7", 42]


@pytest.mark.parametrize("case", list(UNCERTAIN))
def test_uncertain_owner_keeps_the_claim(held, monkeypatch, case):
    db, claims = held
    probe, owner = UNCERTAIN[case]
    machine(monkeypatch, **probe)
    if owner:
        set_owner(db, **owner)
    before = claim_row(db)
    assert reap_dead_asks(db) == 0
    with pytest.raises(ClaimHeldError):
        claims.acquire("cx", "s", "next", 60)
    assert claim_row(db) == before


@pytest.mark.parametrize("identity", WITHOUT_PROOF)
def test_windows_owner_without_valid_identity_is_never_dead(held, monkeypatch, identity):
    """Every early-release path asks `claim_wrapper_alive` (bridge_ledger inactive_claims and dead_ask_candidates,
    bridge_recovery invocation_stopped and _dead_owner, WorkspacePact._live): without a valid same-machine identity a
    missing PID is unknown on Windows, and the launch gate still counts the claim."""
    db, claims = held
    machine(monkeypatch, created=None, ticks=-1)  # no process at the recorded PID
    set_owner(db, ask_identity=identity)
    detail = json.dumps({**OWNER, "ask_identity": identity})
    assert liveness.claim_wrapper_alive(detail) is None
    assert liveness.claim_wrapper_alive(detail, reused_is_gone=True) is None
    with closing(sqlite3.connect(db)) as conn:
        conn.row_factory = sqlite3.Row
        rows = BridgeLedger.claim_activity(conn, claims.workspace_generation(), claims.now()).fetchall()
        assert not BridgeLedger.inactive_claims(rows)
        assert BridgeLedger.has_active_asks(conn, claims.workspace_generation(), claims.now(), set())
    machine(monkeypatch, created=100.0, ticks=-1)  # legacy evidence may still prove the owner alive
    assert liveness.claim_wrapper_alive(detail) is True


def test_non_job_invocation_never_infers_death_from_reuse(monkeypatch):
    """A reused wrapper or provider PID cannot certify that a non-Job-Object provider tree exited (clock steps)."""
    machine(monkeypatch, created=999.0, ticks=LATER)
    monkeypatch.setattr(process_tree, "provider_descendant", lambda *_: False)
    provider = json.dumps({"provider_pid": 4343, "provider_created": 101.0})
    assert liveness.ask_process_state(json.dumps(OWNER), provider, require_parent_exit=False) is None


def test_reused_provider_after_wrapper_exit_skips_the_descendant_scan(monkeypatch):
    """Wrapper gone, provider PID reused: unknown before any descendant scan can discard a live child."""
    machine(monkeypatch, created=lambda pid: {4343: 105.0}.get(pid), ticks=LATER)

    def scan(*_args):
        raise AssertionError("descendant scan must not run for a reused provider PID")

    monkeypatch.setattr(process_tree, "provider_descendant", scan)
    provider = json.dumps({"provider_pid": 4343, "provider_created": 101.0})
    assert liveness.ask_process_state(json.dumps(OWNER), provider, require_parent_exit=False) is None


@pytest.mark.skipif(sys.platform != "win32", reason="reads this machine's MachineGuid and kernel creation time")
def test_recorded_windows_identity_reads_alive_for_the_live_owner():
    detail = caller.detect_caller()
    assert process_tree.WINDOWS_IDENTITY.fullmatch(detail["ask_identity"]) and detail["ask_pid"] == os.getpid()
    assert liveness.claim_wrapper_alive(json.dumps(detail)) is True
