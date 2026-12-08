from collections.abc import Callable
from contextlib import closing
from pathlib import Path
import sqlite3
import subprocess
import sys
from unittest.mock import MagicMock

import pytest

from peerhub.extensions.run_worker import Claim, Completion, RunScope, RunStore, Wake, await_inbox, run_pending
from tools import qualify_run_worker as qualification


def test_submit_retry_returns_same_run() -> None:
    with closing(sqlite3.connect(":memory:")) as conn:
        scope = RunScope("caller", "generation")
        runs = RunStore(conn)
        run_id = runs.submit(scope, "request", "lane", "{}")
        assert RunStore(conn).submit(scope, "request", "lane", "{}") == run_id
        with pytest.raises(ValueError, match="different ask"):
            runs.submit(scope, "request", "lane", '{"writable":true}')
        for other in (RunScope("other", "generation"), RunScope("caller", "next")):
            assert runs.claim(other, run_id) is None
            assert runs.submit(other, "request", "lane", "{}") != run_id

        first = runs.claim(scope, run_id)
        assert first is not None
        assert runs.claim(scope, run_id) is None
        assert runs.recover(first)
        second = runs.claim(scope, run_id)
        assert second is not None and second.fence != first.fence
        assert not runs.reserve_invocation(first, 1)
        assert not runs.recover(first)
        assert runs.reserve_invocation(second, 2)
        assert not runs.complete(second, 1, "wrong")
        assert runs.complete(second, 2, "bridge:2")
        assert runs.completion(scope, run_id) == Completion("completed", 2, "bridge:2")


class LocalWorker:
    def __init__(self, root: Path) -> None:
        self.root = root
        self.process: subprocess.Popen[bytes] | None = None

    def start(self) -> None:
        assert self.process is None
        self.process = subprocess.Popen(qualification.command("worker", self.root), cwd=qualification.CHECKOUT)

    def stop(self) -> None:
        if self.process is not None:
            self.process.kill()
            self.process.wait(timeout=qualification.TIMEOUT)
            self.process = None


@pytest.mark.parametrize(("failure", "message"), [
    (None, ""),
    ("breakaway", "waiting for breakaway denial"),
    ("teardown", "lead job teardown did not terminate"),
    ("restart", "waiting for restart settlement"),
    ("provider", "expected exactly one fake provider start"),
    ("cleanup", "task still exists after deletion"),
])
def test_qualification_receipt_uses_observed_evidence(
    monkeypatch: pytest.MonkeyPatch, failure: str | None, message: str,
) -> None:
    files = {name: MagicMock(spec=Path) for name in (
        "task.xml", "submitted", "provider-ready", "worker.pid", "owner-exited", "worker-settled", "provider-starts",
    )}
    root = MagicMock(spec=Path)
    root.__truediv__.side_effect = files.__getitem__
    files["submitted"].is_file.return_value = failure != "breakaway"
    files["submitted"].read_text.return_value = "observed-run"
    files["provider-ready"].is_file.return_value = True
    files["worker.pid"].read_text.return_value = "123"
    files["worker-settled"].is_file.return_value = failure != "restart"
    files["provider-starts"].read_text.return_value = "start\nstart\n" if failure == "provider" else "start\n"

    child = MagicMock()
    child.poll.return_value = None
    child.wait.return_value = 1
    process = MagicMock()
    process.__enter__.return_value = child
    job = MagicMock()
    job.terminate.return_value = failure != "teardown"
    old_worker = MagicMock()
    old_worker.is_running.return_value = True
    store = MagicMock()
    store.__enter__.return_value.completion.return_value = Completion("held", qualification.INVOCATION, None)
    monkeypatch.setattr(qualification.subprocess, "Popen", MagicMock(return_value=process))
    monkeypatch.setattr(qualification, "Job", MagicMock(return_value=job))
    monkeypatch.setattr(qualification.psutil, "Process", MagicMock(return_value=old_worker))
    monkeypatch.setattr(qualification, "store", MagicMock(return_value=store))
    monkeypatch.setattr(qualification, "TIMEOUT", 0)
    monkeypatch.setattr(qualification.ET.ElementTree, "write", MagicMock())
    monkeypatch.setattr(qualification.subprocess, "check_output", MagicMock(return_value='"user","sid"'))
    monkeypatch.setattr(qualification.subprocess, "run", MagicMock())

    calls: list[tuple[str, ...]] = []

    def scheduler(*args: str) -> str:
        calls.append(args)
        if args[0] == "/Query" and failure != "cleanup":
            raise subprocess.CalledProcessError(1, args)
        return ""

    monkeypatch.setattr(qualification, "scheduler", scheduler)

    if failure is None:
        assert qualification.qualify(root) == {
            "run_id": "observed-run", "breakaway_denied": True, "lead_job_terminated": True,
            "worker_restarted": True, "provider_starts": 1, "outcome": "held", "task_removed": True,
        }
        assert [args[0] for args in calls] == ["/Create", "/Run", "/End", "/Run", "/Delete", "/Query"]
    else:
        error = TimeoutError if failure in ("breakaway", "restart") else RuntimeError
        with pytest.raises(error, match=message):
            qualification.qualify(root)
    assert calls[-2:] == [("/Delete", "/TN", calls[0][2], "/F"), ("/Query", "/TN", calls[0][2])]


@pytest.mark.skipif(sys.platform != "win32", reason="native Windows Job Objects")
def test_denied_breakaway_lead_teardown_then_worker_restart_windows(tmp_path: Path) -> None:
    worker = LocalWorker(tmp_path)
    try:
        receipt = qualification.exercise_windows(tmp_path, worker.start, worker.stop)
        run_id = receipt["run_id"]
        assert isinstance(run_id, str)
        assert receipt["breakaway_denied"] and receipt["lead_job_terminated"] and receipt["worker_restarted"]
        assert receipt["provider_starts"] == 1 and receipt["outcome"] == "held"
        with qualification.store(tmp_path) as runs:
            assert runs.completion(qualification.SCOPE, run_id) == Completion("held", qualification.INVOCATION, None)
    finally:
        worker.stop()


def test_lost_worker_after_provider_start_holds_without_replay(tmp_path: Path) -> None:
    run_id = qualification.submit(tmp_path)
    assert qualification.submit(tmp_path) == run_id
    worker = LocalWorker(tmp_path)
    try:
        result, worker_restarted, provider_starts = qualification.exercise_restart(
            tmp_path, run_id, worker.start, worker.stop, lambda: None,
        )
        assert worker_restarted and provider_starts == 1
        with qualification.store(tmp_path) as runs:
            assert runs.completion(qualification.SCOPE, run_id) == result
            assert runs.claim(qualification.SCOPE, run_id) is None
    finally:
        worker.stop()


def test_inbox_cursor_recovers_missed_wake_in_caller_scope(tmp_path: Path) -> None:
    with closing(sqlite3.connect(":memory:")) as conn:
        runs = RunStore(conn)
        scope = RunScope("caller", "generation")
        other = RunScope("other", "generation")
        wake = Wake(tmp_path / "runs.wake")
        ids = [runs.submit(scope, key, "lane", "{}") for key in ("a", "b", "c")]
        runs.submit(other, "a", "lane", "{}")

        def launch(claim: Claim, reserve: Callable[[int], bool]) -> tuple[int, str] | None:
            number = 10 + ids.index(claim.run_id)
            assert reserve(number)
            return None if claim.run_id == ids[1] else (number, f"bridge:{number}")

        # Nothing reads the wake file: the cursor alone recovers the completions.
        assert run_pending(runs, scope, launch, wake, lambda owner: False, lambda invocation: None) == 2
        rows = runs.inbox(scope)
        assert [(r.run_id, r.outcome) for r in rows] == [(ids[0], "completed"), (ids[2], "completed")]
        assert runs.inbox(other) == []
        assert runs.ack(scope, rows[0].cursor) == rows[0].cursor
        assert runs.ack(scope, 0) == rows[0].cursor
        assert [r.run_id for r in runs.inbox(scope)] == [ids[2]]
        assert await_inbox(runs, scope, wake, rows[-1].cursor, 0) == []

        # The stranded claim reserved an invocation but has no receipt: hold, never replay.
        assert run_pending(runs, scope, launch, wake, lambda owner: False, lambda invocation: None) == 1
        assert runs.completion(scope, ids[1]) == Completion("held", 11, None)
        held = await_inbox(runs, scope, wake, rows[-1].cursor, 0)
        assert [(r.run_id, r.outcome) for r in held] == [(ids[1], "held")]


def test_worker_defers_to_live_owner_and_reuses_receipt() -> None:
    with closing(sqlite3.connect(":memory:")) as conn:
        runs = RunStore(conn)
        scope = RunScope("caller", "generation")
        run_id = runs.submit(scope, "k", "lane", "{}")
        claim = runs.claim(scope, run_id, 1)
        assert claim is not None and runs.holds_fence(claim) and runs.reserve_invocation(claim, 7)
        reserved = runs.active_claim(scope, run_id)
        assert reserved is not None

        def unused(claim: Claim, reserve: Callable[[int], bool]) -> None:
            raise AssertionError("must not launch")

        wake = MagicMock(spec=Wake)
        assert run_pending(runs, scope, unused, wake, lambda owner: True, lambda invocation: None) == 0
        assert runs.holds_fence(claim)
        assert run_pending(runs, scope, unused, wake, lambda owner: False, lambda invocation: "bridge:7") == 1
        wake.signal.assert_called_once_with()
        assert not runs.holds_fence(claim)
        assert runs.completion(scope, run_id) == Completion("completed", 7, "bridge:7")
