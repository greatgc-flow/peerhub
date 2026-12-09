"""Invocation-scoped workspace evidence stays separate from settlement (#841)."""
from __future__ import annotations

import json
import sqlite3
from collections.abc import Generator
from contextlib import closing, contextmanager
from pathlib import Path
from types import SimpleNamespace

import pytest

from peerhub.extensions import bridge_schema, workspace_changes
from peerhub.extensions.ask import _WorkspaceEvidence
from peerhub.extensions.bridge_claims import ClaimScopeError, ClaimStore, ClaimToken, StaleClaimError
from peerhub.extensions.bridge_errors import InvocationMarkerError
from peerhub.extensions.bridge_ledger import BridgeLedger
from tests.communication.harness.clock import ManualClock

pytestmark = pytest.mark.integration


class MemoryClaims(ClaimStore):
    def __init__(self, conn: sqlite3.Connection, clock: ManualClock) -> None:
        self.conn = conn
        super().__init__(":memory:", lambda: "workspace-generation", clock.now)

    @contextmanager
    def _tx(self) -> Generator[sqlite3.Connection]:
        with self.conn:
            self.conn.execute("BEGIN IMMEDIATE")
            yield self.conn


class MemoryLedger(BridgeLedger):
    def _fire(self, point: str) -> None:
        pass


@pytest.fixture
def ledger() -> Generator[tuple[BridgeLedger, ClaimToken, ManualClock, sqlite3.Connection]]:
    clock = ManualClock()
    token = ClaimToken("workspace-generation", 2, "ask", "cx", "s")
    with closing(sqlite3.connect(":memory:")) as conn:
        conn.row_factory = sqlite3.Row
        bridge = MemoryLedger()
        bridge.claims = MemoryClaims(conn, clock)
        with conn:
            for ddl in bridge_schema._DDL:
                conn.execute(ddl)
            conn.execute("INSERT INTO bridge_claims VALUES ('s','cx','ask',2,?,?,?)",
                         (clock.now() + 30, 30, token.workspace_generation))
            conn.execute("INSERT INTO bridge_deliveries (delivery_id,seq,stream_id,peer_id,record_id,record_position,"
                         "attempt,certainty,claim_generation) VALUES "
                         "('d',1,'s','cx','prompt',1,1,'NOT_STARTED',1),"
                         "('other',2,'foreign','cx','prompt',1,1,'NOT_STARTED',2)")
            conn.execute("INSERT INTO bridge_invocations (delivery_id,invocation_no,stream_id,peer_id,claim_generation) "
                         "VALUES ('d',1,'s','cx',1),('d',2,'s','cx',2),('other',2,'foreign','cx',2)")
            conn.execute("INSERT INTO bridge_evidence (delivery_id,stream_id,peer_id,kind,detail) "
                         "VALUES ('d','s','cx','workspace_comparison_v1','malformed legacy JSON')")
        yield bridge, token, clock, conn


SCOPE: dict[str, object] = dict(invocation_no=2, claim_generation=2, workspace_generation="workspace-generation",
                                workspace_id="opaque-worktree", collector_id="collector")
COMPARISON: dict[str, object] = dict(before_at_s=1000.0, after_at_s=1001.0, comparison_complete=True,
                                     changed_count=85, changed_count_lower_bound=85, paths=["file"], paths_omitted=84)


def _settle(conn: sqlite3.Connection) -> tuple[object, ...]:
    with conn:
        conn.execute("UPDATE bridge_deliveries SET certainty='STARTED' WHERE delivery_id='d'")
        conn.execute("""UPDATE bridge_deliveries SET certainty='TERMINAL',acked=1,result_json='{"response":"saved"}',
                     result_digest='settled-digest',response_record_id='reply' WHERE delivery_id='d'""")
    return tuple(conn.execute("SELECT * FROM bridge_deliveries WHERE delivery_id='d'").fetchone())


def test_comparison_is_idempotent_and_fenced_to_the_exact_invocation(ledger) -> None:
    bridge, token, clock, conn = ledger
    with pytest.raises(ClaimScopeError):
        bridge._note(token, "other", "workspace_progress_v1", progress="invoked", **SCOPE)
    for bad in ({"invocation_no": 1}, {"claim_generation": 1}, {"workspace_generation": "foreign"}):
        with pytest.raises(InvocationMarkerError):
            bridge._note(token, "d", "workspace_progress_v1", progress="invoked", **(SCOPE | bad))
    bridge._note(token, "d", "workspace_progress_v1", progress="invoked", observed_monotonic_s=11.0, **SCOPE)
    with conn:
        conn.execute("UPDATE bridge_deliveries SET certainty='STARTED' WHERE delivery_id='d'")
    bridge._note(token, "d", "workspace_progress_v1", progress="output", observed_monotonic_s=17.0, **SCOPE)
    activity = json.loads(conn.execute("SELECT detail FROM bridge_evidence ORDER BY seq DESC LIMIT 1").fetchone()[0])
    assert activity == SCOPE | dict(progress="output", observed_monotonic_s=17.0, observed_at_s=clock.now())

    terminal = _settle(conn)
    with pytest.raises(InvocationMarkerError):
        bridge._note(token, "d", "workspace_comparison_v1", **(SCOPE | {"collector_id": "replacement"}), **COMPARISON)
    with pytest.raises(InvocationMarkerError):
        bridge._note(token, "d", "workspace_comparison_v1", **(SCOPE | {"workspace_id": "replacement"}), **COMPARISON)
    digest = bridge._note(token, "d", "workspace_comparison_v1", **SCOPE, **COMPARISON)
    assert digest and bridge._note(token, "d", "workspace_comparison_v1", **SCOPE, **COMPARISON) == digest
    with pytest.raises(InvocationMarkerError):
        bridge._note(token, "d", "workspace_comparison_v1", **SCOPE, **(COMPARISON | {"changed_count": 86}))
    rows = conn.execute("SELECT detail FROM bridge_evidence WHERE kind='workspace_comparison_v1' ORDER BY seq").fetchall()
    assert len(rows) == 2 and json.loads(rows[-1][0]) == SCOPE | COMPARISON | {"digest": digest}
    assert tuple(conn.execute("SELECT * FROM bridge_deliveries WHERE delivery_id='d'").fetchone()) == terminal


def test_expired_collector_cannot_append_to_a_settled_delivery(ledger) -> None:
    bridge, token, clock, conn = ledger
    bridge._note(token, "d", "workspace_progress_v1", progress="invoked", **SCOPE)
    terminal = _settle(conn)
    clock.advance(31)
    with pytest.raises(StaleClaimError, match="expired"):
        bridge._note(token, "d", "workspace_comparison_v1", **SCOPE, **COMPARISON)
    assert conn.execute("SELECT COUNT(*) FROM bridge_evidence WHERE kind='workspace_comparison_v1' "
                        "AND json_valid(detail)").fetchone()[0] == 0
    assert tuple(conn.execute("SELECT * FROM bridge_deliveries WHERE delivery_id='d'").fetchone()) == terminal


def test_overlap_invalidates_both_windows_even_after_the_other_writer_exits(monkeypatch: pytest.MonkeyPatch) -> None:
    root = Path.cwd()
    tree = workspace_changes.Worktree(root, root / ".git", "opaque")
    uri = "file:overlap-stall-evidence?mode=memory&cache=shared"
    monkeypatch.setattr(workspace_changes.Worktree, "_connect", lambda self, **_: sqlite3.connect(uri, uri=True))
    monkeypatch.setattr(workspace_changes.Worktree, "discover", staticmethod(lambda _: tree))
    with closing(sqlite3.connect(uri, uri=True)):
        assert tree.enter("first") and tree.alone("first", root)
        assert not tree.enter("second") and not tree.alone("first", root) and not tree.alone("second", root)
        tree.leave("second")
        assert not tree.alone("first", root)
        tree.leave("first")
        assert tree.enter("third") and tree.alone("third", root)


@pytest.mark.parametrize("tree_exited", [False, True], ids=["unproven", "proven"])
def test_retained_comparison_requires_exit_and_preserves_paths(ledger, monkeypatch: pytest.MonkeyPatch,
                                                              tree_exited: bool) -> None:
    bridge, token, _, conn = ledger
    root = Path.cwd()
    tree = workspace_changes.Worktree(root, root / ".git", "opaque")
    target = SimpleNamespace(workspace=str(root), env={"PEERHUB_TEST_TOKEN": "fixture-92"}, add_dirs=[])
    snapshots: list[str] = []

    def snapshot(path: str) -> workspace_changes.Snapshot:
        assert not conn.in_transaction
        entries = {"edited.txt": ("?", "one", False), "note-fixture-92.txt": ("?", "two", False)} if snapshots else {}
        snapshots.append(path)
        return {"head": "a" * 40, "entries": entries, "partial": False}

    monkeypatch.setattr(workspace_changes.Worktree, "discover", staticmethod(lambda _: tree))
    monkeypatch.setattr(workspace_changes.Worktree, "enter", lambda *args: True)
    monkeypatch.setattr(workspace_changes.Worktree, "alone", lambda *args: True)
    monkeypatch.setattr(workspace_changes, "snapshot", snapshot)
    collector = _WorkspaceEvidence(bridge, token, target)
    collector.begin("d", 2)
    terminal = _settle(conn)
    target.workspace_tree_exited = tree_exited
    comparison = collector.finish("d")
    raw = conn.execute("SELECT detail FROM bridge_evidence WHERE kind='workspace_comparison_v1' "
                       "AND json_valid(detail)").fetchone()
    if tree_exited:
        assert comparison["status"] == "observed" and snapshots == [str(root)] * 2
        assert json.loads(raw[0])["paths"] == ["edited.txt", "note-[REDACTED].txt"]
    else:
        assert comparison == {"status": "unavailable", "reason": "interrupted_or_unproven"}
        assert snapshots == [str(root)] and raw is None
    assert tuple(conn.execute("SELECT * FROM bridge_deliveries WHERE delivery_id='d'").fetchone()) == terminal
