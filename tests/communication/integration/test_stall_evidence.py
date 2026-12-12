"""Invocation-scoped workspace evidence stays separate from settlement (#841)."""
from __future__ import annotations

import json
import sqlite3
import sys
from collections.abc import Generator
from contextlib import closing, contextmanager
from pathlib import Path
from types import SimpleNamespace

import pytest

from peerhub.extensions import ask as ask_module
from peerhub.extensions import bridge_schema, workspace_changes
from peerhub.extensions.adapters import CliRuntimeTarget
from peerhub.extensions.ask import _WorkspaceEvidence
from peerhub.extensions.bridge_claims import ClaimScopeError, ClaimStore, ClaimToken, StaleClaimError
from peerhub.extensions.bridge_errors import InvocationMarkerError
from peerhub.extensions.bridge_ledger import BridgeLedger
from tests.communication.adapters.conftest import FAKE
from tests.communication.fakes.runtime import FakeRuntimeTarget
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


@pytest.mark.parametrize("cli", [False, True], ids=["fake-runtime", "cli-runtime"])
def test_workspace_collector_checks_the_factory_result(ledger, monkeypatch: pytest.MonkeyPatch, cli: bool) -> None:
    bridge, token, _, _ = ledger
    runtime = CliRuntimeTarget("cx", Path.cwd()) if cli else FakeRuntimeTarget()
    monkeypatch.setattr(ask_module, "CliRuntimeTarget", lambda *args, **kwargs: runtime)
    target = ask_module.build_ask_target("cx", Path.cwd(), writable=True)

    collector = _WorkspaceEvidence.attach(bridge, token, target, writable=True)

    if cli:
        assert collector is not None
        assert bridge.before_workspace_invocation == collector.begin
    else:
        assert collector is None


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


@pytest.fixture
def writer_registry(monkeypatch: pytest.MonkeyPatch) -> Generator[workspace_changes.Worktree]:
    root = Path.cwd()
    tree = workspace_changes.Worktree(root, root / ".git", "opaque")
    uri = "file:overlap-stall-evidence?mode=memory&cache=shared"
    monkeypatch.setattr(workspace_changes.Worktree, "_connect", lambda self, **_: sqlite3.connect(uri, uri=True))
    monkeypatch.setattr(workspace_changes.Worktree, "discover", staticmethod(lambda _: tree))
    with closing(sqlite3.connect(uri, uri=True)):
        yield tree


def test_overlapping_ask_collectors_skip_the_second_baseline_and_drop_both_comparisons(
    ledger, writer_registry: workspace_changes.Worktree, monkeypatch: pytest.MonkeyPatch,
) -> None:
    bridge, token, _, conn = ledger
    with conn:
        conn.execute("INSERT INTO bridge_claims SELECT 'foreign',peer_id,owner_id,generation,expires_at,lease_sec,"
                     "workspace_generation FROM bridge_claims WHERE stream_id='s'")
    root = str(writer_registry.root)
    first_target = SimpleNamespace(workspace=root, env={}, add_dirs=[])
    second_target = SimpleNamespace(workspace=root, env={}, add_dirs=[])
    first = _WorkspaceEvidence(bridge, token, first_target, writable=True)
    second = _WorkspaceEvidence(bridge, ClaimToken(token.workspace_generation, 2, "ask", "cx", "foreign"), second_target, writable=True)
    snapshots: list[str] = []

    def snapshot(path: str) -> workspace_changes.Snapshot:
        snapshots.append(path)
        return {"head": "a" * 40, "entries": {}, "partial": False}

    monkeypatch.setattr(workspace_changes, "snapshot", snapshot)
    first.begin("d", 2)
    second.begin("other", 2)
    assert first.before is not None and second.before is None and snapshots == [root]

    second_target.workspace_tree_exited = True
    assert second.finish("other")["reason"] == "interrupted_or_unproven"
    second.close()
    first_target.workspace_tree_exited = True
    assert first.finish("d")["reason"] == "interrupted_or_unproven"
    assert snapshots == [root]
    first.close()
    assert writer_registry.enter("third") and writer_registry.alone("third", root)


def test_writer_registry_reaps_a_reused_owner_pid(writer_registry: workspace_changes.Worktree,
                                                  monkeypatch: pytest.MonkeyPatch) -> None:
    born = 1.0
    monkeypatch.setattr(workspace_changes, "_writer_started", lambda _: born)
    assert writer_registry.enter("crashed")
    born = 2.0
    assert writer_registry.enter("replacement")
    assert not writer_registry.alone("crashed", writer_registry.root)
    assert writer_registry.alone("replacement", writer_registry.root)


def test_writer_registry_refuses_a_home_inside_a_checkout(monkeypatch: pytest.MonkeyPatch) -> None:
    checkout = Path(__file__).resolve().parents[3]
    workspace = checkout / "another-checkout"
    tree = workspace_changes.Worktree(workspace, workspace / ".git", "opaque")
    monkeypatch.setattr(Path, "home", classmethod(lambda _: checkout))

    def no_write(*args, **kwargs):
        pytest.fail("writer registry attempted a write in the checkout")

    monkeypatch.setattr(Path, "mkdir", no_write)
    with pytest.raises(OSError, match="outside the checkout"):
        tree.enter("writer")


def test_registration_failure_disables_the_collector(ledger, monkeypatch: pytest.MonkeyPatch) -> None:
    bridge, token, _, conn = ledger
    root = Path.cwd()
    tree = workspace_changes.Worktree(root, root / ".git", "opaque")
    monkeypatch.setattr(workspace_changes.Worktree, "discover", staticmethod(lambda _: tree))

    def unavailable(*args, **kwargs):
        raise sqlite3.OperationalError("database is locked")

    monkeypatch.setattr(workspace_changes.Worktree, "_connect", unavailable)
    target = SimpleNamespace(workspace=str(root), env={}, add_dirs=[])
    collector = _WorkspaceEvidence(bridge, token, target, writable=True)
    collector.begin("d", 2)
    assert target.workspace_activity is None and collector.before is None
    assert collector.finish("d")["reason"] == "interrupted_or_unproven"
    collector.close()
    assert conn.execute("SELECT 1 FROM bridge_evidence WHERE kind='workspace_progress_v1'").fetchone() is None


@pytest.mark.parametrize("tree_exited", [False, True], ids=["unproven", "proven"])
def test_retained_comparison_requires_exit_and_preserves_paths(ledger, monkeypatch: pytest.MonkeyPatch,
                                                              writer_registry: workspace_changes.Worktree,
                                                              tree_exited: bool) -> None:
    bridge, token, _, conn = ledger
    root = Path.cwd()
    target = SimpleNamespace(workspace=str(root), env={"PEERHUB_TEST_TOKEN": "fixture-92"}, add_dirs=[])
    snapshots: list[str] = []

    def snapshot(path: str) -> workspace_changes.Snapshot:
        assert not conn.in_transaction
        entries = {"edited.txt": ("?", "one", False), "note-fixture-92.txt": ("?", "two", False)} if snapshots else {}
        snapshots.append(path)
        return {"head": "a" * 40, "entries": entries, "partial": False}

    monkeypatch.setattr(workspace_changes, "snapshot", snapshot)
    collector = _WorkspaceEvidence(bridge, token, target, writable=True)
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
    assert writer_registry.alone(collector.writer, root)
    collector.close()  # A reaped root releases its writer even when the tree could not be verified.
    assert writer_registry.enter("next")
    assert tuple(conn.execute("SELECT * FROM bridge_deliveries WHERE delivery_id='d'").fetchone()) == terminal


@pytest.mark.parametrize("report_activity", [False, True], ids=["plain", "observed"])
def test_ungated_cli_activity_keeps_the_silence_timeout(report_activity: bool) -> None:
    # A real BoundedProcess runs through the CLI adapter without a launch gate or scratch.
    command = [sys.executable, "-c", "import sys,time; sys.stdin.read(); print('working',flush=True); time.sleep(20)"]
    target = CliRuntimeTarget("cx", Path.cwd(), command=command, timeout_s=8, silence_timeout_s=1.5)
    ticks: list[float] = []
    if report_activity:
        target.workspace_activity = ticks.append
    events = list(target.deliver("test", SimpleNamespace(body="check", metadata={}, stream_id="test"), []))
    assert [event[0] for event in events] == ["started", "timeout"]
    assert events[-1][1] == 1.5 and events[-1][3]["kind"] == "silence"
    assert target.workspace_root_exited
    assert bool(ticks) is report_activity
    if report_activity:
        assert target.workspace_tree_exited is False


def test_gated_cli_reports_tree_exit_with_terminal_output() -> None:
    target = CliRuntimeTarget("cx", Path.cwd(), command=[sys.executable, FAKE], timeout_s=8,
                              env_extra={"FAKE_KIND": "cx"})
    ticks: list[float] = []
    launches: list[dict[str, object]] = []
    target.workspace_activity = ticks.append
    record = SimpleNamespace(body="check", metadata={}, stream_id="test")
    events = list(target.deliver_supervised("test", record, [], launches.append))
    assert [event[0] for event in events] == ["started", "terminal"]
    assert ticks and len(launches) == 1 and target.workspace_root_exited
    assert target.workspace_tree_exited is (sys.platform == "win32" or sys.platform.startswith("linux"))
