import argparse
from collections.abc import Callable
from contextlib import closing
from pathlib import Path
import sqlite3
import subprocess
import sys
from unittest.mock import MagicMock

import pytest

from peerhub.cli import run_cmd
from peerhub.extensions import caller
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
        assert run_pending(runs, scope, launch, wake, lambda owner, identity: False, lambda invocation: None) == 2
        rows = runs.inbox(scope)
        assert [(r.run_id, r.outcome) for r in rows] == [(ids[0], "completed"), (ids[2], "completed")]
        assert runs.inbox(other) == []
        assert runs.ack(scope, rows[0].cursor) == rows[0].cursor
        assert runs.ack(scope, 0) == rows[0].cursor
        assert [r.run_id for r in runs.inbox(scope)] == [ids[2]]
        assert await_inbox(runs, scope, wake, rows[-1].cursor, 0) == []

        # The stranded claim reserved an invocation but has no receipt: hold, never replay.
        assert run_pending(runs, scope, launch, wake, lambda owner, identity: False, lambda invocation: None) == 1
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
        assert run_pending(runs, scope, unused, wake, lambda owner, identity: True, lambda invocation: None) == 0
        assert runs.holds_fence(claim)
        assert run_pending(runs, scope, unused, wake, lambda owner, identity: False, lambda invocation: "bridge:7") == 1
        wake.signal.assert_called_once_with()
        assert not runs.holds_fence(claim)
        assert runs.completion(scope, run_id) == Completion("completed", 7, "bridge:7")


def test_ack_rejects_cursor_past_callers_highest_sequence() -> None:
    with closing(sqlite3.connect(":memory:")) as conn:
        runs = RunStore(conn)
        scope = RunScope("caller", "generation")
        other = RunScope("other", "generation")
        for caller in (other, scope):
            run_id = runs.submit(caller, "k", "lane", "{}")
            claim = runs.claim(caller, run_id)
            assert claim is not None and runs.reserve_invocation(claim, 1) and runs.complete(claim, 1, "bridge:1")
        top = runs.inbox(scope)[-1].cursor
        assert top == 2  # the sequence is shared; the other caller holds 1
        with pytest.raises(ValueError, match="past the highest"):
            runs.ack(scope, top + 1000)
        assert runs.acked(scope) == 0
        assert runs.ack(scope, top) == top


def test_wake_file_stays_bounded_and_changes_on_signal(tmp_path: Path) -> None:
    wake = Wake(tmp_path / "runs.wake")
    seen = wake.mark()
    for _ in range(50):
        wake.signal()
    assert wake.mark() != seen
    assert (tmp_path / "runs.wake").stat().st_size <= 2


def test_migration_runs_under_write_lock_and_is_repeatable(tmp_path: Path) -> None:
    path = tmp_path / "runs.db"
    with closing(sqlite3.connect(path)) as conn:
        conn.execute("CREATE TABLE runs (caller TEXT, generation TEXT, request_key TEXT, run_id TEXT UNIQUE, "
                     "stream TEXT, ask_json TEXT, state TEXT, fence INTEGER, invocation_id INTEGER, receipt_ref TEXT)")
        conn.commit()
    first = sqlite3.connect(path, timeout=30)
    second = sqlite3.connect(path, timeout=30)
    statements: list[str] = []
    first.set_trace_callback(statements.append)
    try:
        RunStore(first)
        assert "BEGIN IMMEDIATE" in statements
        RunStore(second)
        columns = {row[1] for row in second.execute("PRAGMA table_info(runs)")}
        assert {"done_seq", "owner_pid", "owner_identity"} <= columns
        assert not first.in_transaction
    finally:
        first.close()
        second.close()


def test_owner_identity_is_stored_and_passed_to_liveness() -> None:
    with closing(sqlite3.connect(":memory:")) as conn:
        runs = RunStore(conn)
        scope = RunScope("caller", "generation")
        run_id = runs.submit(scope, "k", "lane", "{}")
        assert runs.claim(scope, run_id, 5, "linux:boot:99") is not None
        assert [(pid, ident) for _, pid, ident in runs.claimed(scope)] == [(5, "linux:boot:99")]
        seen: list[tuple[int | None, str | None]] = []

        def alive(pid: int | None, identity: str | None) -> bool:
            seen.append((pid, identity))
            return True

        run_pending(runs, scope, lambda claim, reserve: None, MagicMock(spec=Wake), alive, lambda invocation: None)
        assert seen == [(5, "linux:boot:99")]


def _run_args(tmp_path: Path, action: str = "inbox", **extra: object) -> argparse.Namespace:
    return argparse.Namespace(db=str(tmp_path / "core.db"), run_action=action, ack=False, **extra)


def test_cli_refuses_without_session_or_owner_token(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setenv("PEERHUB_RUN_WORKER", "1")
    (tmp_path / "workspace.generation").write_text("gen", encoding="utf-8")
    monkeypatch.setattr(caller, "detect_caller", lambda: {"session": None, "owner": None, "label": "shared-folder"})
    assert run_cmd.run_run(_run_args(tmp_path)) == 2
    assert "run_caller_unidentified" in capsys.readouterr().err
    assert not (tmp_path / "runs.db").exists()


def test_cli_refuses_without_workspace_generation(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setenv("PEERHUB_RUN_WORKER", "1")
    monkeypatch.setattr(caller, "detect_caller", lambda: {"session": "s1"})
    assert run_cmd.run_run(_run_args(tmp_path)) == 2
    assert "run_generation_missing" in capsys.readouterr().err


def test_cli_ack_past_highest_sequence_is_rejected(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setenv("PEERHUB_RUN_WORKER", "1")
    (tmp_path / "workspace.generation").write_text("gen", encoding="utf-8")
    monkeypatch.setattr(caller, "detect_caller", lambda: {"session": "s1"})
    assert run_cmd.run_run(_run_args(tmp_path, "ack", cursor=1000)) == 2
    assert "run_ack_rejected" in capsys.readouterr().err
