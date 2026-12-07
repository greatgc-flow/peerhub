import json
import time
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Barrier

import pytest

from peerhub.cli.app import main
from peerhub.extensions import dispatch_policy
from peerhub.extensions.dispatch_policy import StartDecision, WorkspacePact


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
