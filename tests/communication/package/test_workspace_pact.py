import json
import re
import sqlite3
import time
from collections.abc import Callable, Iterator
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing, contextmanager
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Barrier

import pytest

from peerhub.cli.app import main
from peerhub.core.models import Record
from peerhub.extensions import bridge_delivery, dispatch_policy
from peerhub.extensions.bridge_ledger import DeadlineLaunch
from peerhub.extensions.dispatch_policy import StartDecision, WorkspacePact
from peerhub.extensions.runtime_contract import RuntimeEvent, reply_evidence
from tests.communication.fakes import FakeRuntimeTarget


@pytest.fixture
def pact_path(monkeypatch: pytest.MonkeyPatch) -> Iterator[Path]:
    monkeypatch.setattr(dispatch_policy, "free_ram_bytes", lambda: 16 * 1024**3)
    with TemporaryDirectory(prefix="peerhub-workspace-pact-") as directory:
        yield Path(directory) / "pact.json"


def _policy(path: Path, *, pause: str | None = None, expires: float | None = None, total: int = 1) -> None:
    path.write_text(json.dumps({
        "version": 1, "workspaces": ["first", "second"], "peer_caps": {"cx": 1},
        "total_cap": total, "min_free_ram_gib": 8, "pause_reason": pause,
        "expires_at": time.time() + 600 if expires is None else expires,
    }), encoding="utf-8")


def test_documented_workspace_pact_example(pact_path: Path) -> None:
    doc = Path(__file__).resolve().parents[3] / "docs" / "config-hierarchy.md"
    section = doc.read_text(encoding="utf-8").partition("## Share one host between workspaces\n")[2]
    example = re.search(r"```json\n(.*?)\n```", section, re.DOTALL)
    assert example is not None
    policy = json.loads(example[1])
    policy["expires_at"] = time.time() - 1
    pact = WorkspacePact(pact_path, policy["workspaces"][0])
    pact_path.write_text(json.dumps(policy), encoding="utf-8")
    assert pact.preview(["cx"])["cx"] == StartDecision(False, "workspace pact expired")
    policy["expiry"] = policy.pop("expires_at")
    pact_path.write_text(json.dumps(policy), encoding="utf-8")
    assert pact.preview(["cx"])["cx"] == StartDecision(False, "invalid workspace pact")


def test_two_workspaces_cannot_claim_last_slot(pact_path: Path) -> None:
    _policy(pact_path)
    starting = Barrier(2)

    def start(workspace: str):
        starting.wait(timeout=5)
        return WorkspacePact(pact_path, workspace).reserve("cx", "same-invocation")

    with ThreadPoolExecutor(max_workers=2) as workers:
        results = list(workers.map(start, ("first", "second")))
    assert sorted(decision.allowed for decision, _ in results) == [False, True]
    assert [d.reason for d, _ in results if not d.allowed] == ["workspace pact total cap reached"]
    _policy(pact_path, total=2)
    preview = WorkspacePact(pact_path, "second").preview(["cx", "cc"])
    assert preview["cx"] == StartDecision(False, "workspace pact peer cap reached")
    assert preview["cc"].allowed
    for _, slot in results:
        if slot is not None:
            slot.release()
    assert WorkspacePact(pact_path, "second").preview(["cx"])["cx"].allowed


def test_plan_and_dispatch_agree_on_pause_and_ram(
    pact_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch,
) -> None:
    from tests.communication.diag.test_diag_plan_339 import _report

    monkeypatch.setenv(dispatch_policy.PACT_PATH_ENV, str(pact_path))
    monkeypatch.setenv(dispatch_policy.PACT_WORKSPACE_ENV, "first")
    monkeypatch.setattr("peerhub.extensions.diag_quota.read_quota_snapshot", lambda *a, **kw: _report())
    monkeypatch.setattr("peerhub.extensions.adapters.profiles.list_profiles", lambda *a, **kw: [])
    monkeypatch.setattr("peerhub.extensions.adapters.profiles.dispatch_exclusions", lambda: {})
    pact = WorkspacePact(pact_path, "first")
    args = ["--db", __file__, "diag", "--plan", "--peer", "codex", "--json"]
    for pause, reason in (("owner pause", "workspace pact paused: owner pause"),
                          (None, "workspace pact requires 8 GiB free RAM")):
        _policy(pact_path, pause=pause)
        monkeypatch.setattr(dispatch_policy, "free_ram_bytes", lambda: 7 * 1024**3)
        assert main(args) == 0
        assert json.loads(capsys.readouterr().out)["start_admission"]["codex"] == {"allowed": False, "reason": reason}
        assert pact.reserve("cx", "dispatch") == (StartDecision(False, reason), None)
    assert WorkspacePact(pact_path, "outside").reserve("cx", "dispatch")[0].allowed
    pact_path.write_text('{"version": 1, "version": 1}', encoding="utf-8")
    assert pact.reserve("cx", "dispatch") == (StartDecision(False, "invalid workspace pact"), None)


def test_expired_pact_defers_and_live_reservation_survives_restart(
    pact_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    _policy(pact_path)
    pact = WorkspacePact(pact_path, "first")
    assert pact.preview(["cx"])["cx"].allowed
    assert not pact.ledger.exists()
    decision, slot = pact.reserve("cx", "live")
    assert decision.allowed and slot is not None
    slot.record_process({"provider_pid": 42})
    monkeypatch.setattr(dispatch_policy, "ask_process_state", lambda *a, **kw: "alive")

    _policy(pact_path, expires=time.time() - 1)
    restarted = WorkspacePact(pact_path, "second")
    assert restarted.reserve("cx", "next") == (StartDecision(False, "workspace pact expired"), None)
    _policy(pact_path)
    assert restarted.reserve("cx", "next") == (StartDecision(False, "workspace pact total cap reached"), None)
    monkeypatch.setattr(dispatch_policy, "ask_process_state", lambda *a, **kw: None)
    assert not restarted.preview(["cx"])["cx"].allowed
    monkeypatch.setattr(dispatch_policy, "ask_process_state", lambda *a, **kw: dispatch_policy.PROCESSES_DEAD)
    assert restarted.reserve("cx", "next")[0].allowed


@pytest.mark.parametrize("exit_verified", [True, False])
def test_ask_rechecks_pact_at_queued_resume_and_holds_until_exit(
    pact_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], exit_verified: bool,
) -> None:
    monkeypatch.setenv(dispatch_policy.PACT_PATH_ENV, str(pact_path))
    monkeypatch.setenv(dispatch_policy.PACT_WORKSPACE_ENV, "first")
    other = WorkspacePact(pact_path, "second")
    bodies: list[str] = []
    refreshes: list[str] = []
    exited = False

    class Tree:
        def active(self) -> bool:
            if not exit_verified:
                raise OSError("exit unobservable")
            return not exited

    @contextmanager
    def tree(_launch: DeadlineLaunch) -> Iterator[Tree]:
        yield Tree()

    class GatedRuntime(FakeRuntimeTarget):
        runtime_kind = "cx"

        def deliver_supervised(self, _session: str, record: Record, _catch_up: list[Record],
                               publish: Callable[[dict[str, object]], None]) -> Iterator[RuntimeEvent]:
            nonlocal exited
            with closing(sqlite3.connect(other.ledger)) as conn:
                assert conn.execute("SELECT process FROM reservations").fetchall() == [(None,)]
                publish({"provider_pid": 42, "provider_created": 123.0,
                         "deadline_monotonic": time.monotonic() + 60, "limit_seconds": 60})
                raw, = conn.execute("SELECT process FROM reservations").fetchone()
                assert json.loads(raw) == {"provider_pid": 42, "provider_created": 123.0}
            assert other.reserve("cx", "competing")[0] == StartDecision(False, "workspace pact total cap reached")
            bodies.append(record.body)
            try:
                yield ("started", "gated-exec")
                yield ("terminal", {"response": "answer", **reply_evidence(terminal=True, answer_loss=False)})
            finally:
                exited = True

    runtime = GatedRuntime()
    monkeypatch.setattr("peerhub.extensions.ask.CliRuntimeTarget", lambda *a, **kw: runtime)
    monkeypatch.setattr("peerhub.cli.monitor_refresh.refresh_dispatch_quota", lambda _db, peer: refreshes.append(peer))
    monkeypatch.setattr(DeadlineLaunch, "tree", tree)
    monkeypatch.setattr(bridge_delivery, "arm_ask_reaper", lambda *a: None)
    monkeypatch.setattr(dispatch_policy, "ask_process_state", lambda *a, **kw: None)
    db = pact_path.with_name("core.db")
    argv = ["--db", str(db), "ask", "cx", "queued prompt", "--stream", "pact", "--request-id", "queued", "--json"]

    _policy(pact_path, pause="owner pause")
    assert main(argv) != 0
    first = json.loads(capsys.readouterr().out)
    assert (first["status"], first["reason"]) == ("deferred", "workspace pact paused: owner pause")
    assert not bodies
    assert not runtime.calls

    for policy, reason in (({"expires": time.time() - 1}, "workspace pact expired"),
                           ({"total": 0}, "workspace pact total cap reached"),
                           ({}, "workspace pact requires 8 GiB free RAM")):
        _policy(pact_path, **policy)
        monkeypatch.setattr(dispatch_policy, "free_ram_bytes", lambda: 7 * 1024**3)
        assert main(argv) != 0
        result = json.loads(capsys.readouterr().out)
        assert (result["status"], result["reason"]) == ("deferred", reason)
        assert result["requested_record_id"] == first["requested_record_id"]
        assert not bodies

    monkeypatch.setattr(dispatch_policy, "free_ram_bytes", lambda: 16 * 1024**3)
    _policy(pact_path, total=2)
    _, competing = other.reserve("cx", "competing")
    assert competing is not None
    assert main(argv) != 0
    assert json.loads(capsys.readouterr().out)["reason"] == "workspace pact peer cap reached"
    assert not refreshes
    competing.release()

    _policy(pact_path)
    assert main(argv) == 0
    completed = json.loads(capsys.readouterr().out)
    assert completed["requested_record_id"] == first["requested_record_id"]
    assert bodies == ["queued prompt"]
    assert refreshes == ["cx"]
    monkeypatch.setattr(dispatch_policy, "claim_wrapper_alive", lambda _owner: False)
    assert other.preview(["cx"])["cx"].allowed is exit_verified

    _policy(pact_path, pause="owner pause")
    assert main(argv) == 0  # a settled replay does not need a start slot
    assert bodies == ["queued prompt"]


def test_ask_reclaims_prelaunch_slot_only_after_verified_wrapper_exit(
    pact_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str],
) -> None:
    _policy(pact_path)
    first = WorkspacePact(pact_path, "first")
    _, abandoned = first.reserve("cx", "abandoned")
    assert abandoned is not None
    monkeypatch.setenv(dispatch_policy.PACT_WORKSPACE_ENV, "second")
    monkeypatch.delenv(dispatch_policy.PACT_PATH_ENV, raising=False)
    runtime = FakeRuntimeTarget()
    monkeypatch.setattr(runtime, "in_process", True, raising=False)
    for exchange in ("inactive", "resumed"):
        runtime.script_deliver(("started", exchange), ("terminal", {"response": exchange}))
    monkeypatch.setattr("peerhub.extensions.ask.CliRuntimeTarget", lambda *a, **kw: runtime)
    monkeypatch.setattr("peerhub.cli.monitor_refresh.refresh_dispatch_quota", lambda *_args: None)
    argv = ["--db", str(pact_path.with_name("core.db")), "ask", "cx", "prompt", "--json"]
    assert main([*argv, "--stream", "inactive"]) == 0
    assert runtime.count("deliver") == 1
    capsys.readouterr()

    monkeypatch.setenv(dispatch_policy.PACT_PATH_ENV, str(pact_path))
    monkeypatch.setattr(dispatch_policy, "claim_wrapper_alive", lambda _owner: None)
    resumed = [*argv, "--stream", "resumed", "--request-id", "resumed"]
    assert main(resumed) != 0
    assert json.loads(capsys.readouterr().out)["reason"] == "workspace pact total cap reached"
    assert runtime.count("deliver") == 1

    monkeypatch.setattr(dispatch_policy, "claim_wrapper_alive", lambda _owner: False)
    assert main(resumed) == 0
    assert runtime.count("deliver") == 2
    with closing(sqlite3.connect(first.ledger)) as conn:
        assert conn.execute("SELECT invocation FROM reservations").fetchall() == []
