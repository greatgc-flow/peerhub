import argparse
from collections.abc import Callable
from contextlib import closing
from pathlib import Path
import sqlite3
import subprocess
import sys
import time
from unittest.mock import MagicMock

import pytest

from peerhub.cli import run_cmd, run_scope
from peerhub.extensions import caller
from peerhub.extensions.run_worker import (
    Claim, Completion, InboxRow, RunInbox, RunScope, RunStatus, RunStore, Wake,
    run_pending,
)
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
        "task.xml", "submitted", "provider-ready", "worker.pid", "owner-exited", "provider-starts",
    )}
    root = MagicMock(spec=Path)
    root.__truediv__.side_effect = files.__getitem__
    files["submitted"].is_file.return_value = failure != "breakaway"
    files["submitted"].read_text.return_value = "observed-run"
    files["provider-ready"].is_file.return_value = True
    files["worker.pid"].read_text.return_value = "123"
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
    reader = MagicMock()
    reader.__enter__.return_value.await_page.return_value = (
        [] if failure == "restart" else [InboxRow("observed-run", "fake-lane", "held")]
    )
    reader.__enter__.return_value.completion.return_value = Completion("held", qualification.INVOCATION, None)
    monkeypatch.setattr(qualification.subprocess, "Popen", MagicMock(return_value=process))
    monkeypatch.setattr(qualification, "Job", MagicMock(return_value=job))
    monkeypatch.setattr(qualification.psutil, "Process", MagicMock(return_value=old_worker))
    monkeypatch.setattr(qualification, "read_inbox", MagicMock(return_value=reader))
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
        assert not (tmp_path / "worker-settled").exists()
    finally:
        worker.stop()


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
        assert run_pending(runs, scope, unused, wake, lambda owner, identity: True, lambda invocation, run: None) == 0
        assert runs.holds_fence(claim)
        assert run_pending(runs, scope, unused, wake, lambda owner, identity: False, lambda invocation, run: "bridge:7") == 1
        wake.signal.assert_called_once_with()
        assert not runs.holds_fence(claim)
        assert runs.completion(scope, run_id) == Completion("completed", 7, "bridge:7")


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

        run_pending(runs, scope, lambda claim, reserve: None, MagicMock(spec=Wake), alive, lambda invocation, run: None)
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


def test_cli_ack_unknown_cursor_is_rejected(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setenv("PEERHUB_RUN_WORKER", "1")
    (tmp_path / "workspace.generation").write_text("gen", encoding="utf-8")
    monkeypatch.setattr(caller, "detect_caller", lambda: {"session": "s1"})
    assert run_cmd.run_run(_run_args(tmp_path, "ack", cursor="unknown")) == 2
    assert "run_ack_rejected" in capsys.readouterr().err


def _settle(runs: RunStore, scope: RunScope, key: str, invocation: int) -> str:
    run_id = runs.submit(scope, key, "lane", "{}")
    claim = runs.claim(scope, run_id)
    assert claim is not None
    assert runs.reserve_invocation(claim, invocation)
    assert runs.complete(claim, invocation, f"bridge:{invocation}")
    return run_id


def test_inbox_rejects_foreign_and_unknown_ack_and_paging_cursors(tmp_path: Path) -> None:
    ada = RunScope("ada", "generation")
    ben = RunScope("ben", "generation")
    stale = RunScope("ada", "previous")
    database = tmp_path / "runs.db"
    with closing(sqlite3.connect(database)) as conn:
        runs = RunStore(conn)
        first = _settle(runs, ada, "first", 1)
        foreign = _settle(runs, ben, "foreign", 2)
        last = _settle(runs, ada, "last", 3)
        pending = runs.submit(ada, "pending", "lane", "{}")
        for scope, ident in ((ada, foreign), (ben, first), (stale, first), (ada, pending), (ada, "unknown")):
            with pytest.raises(ValueError, match="unknown settled cursor"):
                runs.ack(scope, ident)
            with pytest.raises(ValueError, match="unknown settled cursor"):
                runs.inbox(scope, after=ident)
        assert [row.run_id for row in runs.inbox(ada, limit=1)] == [first]
        assert [row.run_id for row in runs.inbox(ada, after=first, limit=1)] == [last]
        assert runs.ack(ada, last) == last
        assert runs.ack(ada, first) == last

    with closing(sqlite3.connect(database)) as conn:
        reopened = RunStore(conn)
        assert reopened.inbox(ada) == []
        assert [row.run_id for row in reopened.inbox(ben)] == [foreign]


def test_inbox_cursor_recovers_missed_wake_in_caller_scope(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    database = tmp_path / "runs.db"
    scope = RunScope("ada", "generation")
    with closing(sqlite3.connect(database)) as writer:
        runs = RunStore(writer)
        first = _settle(runs, scope, "first", 1)
        runs.ack(scope, first)
        _settle(runs, RunScope(scope.caller, "previous"), "stale", 2)
        foreign = _settle(runs, RunScope("other", scope.generation), "foreign", 3)

        second = None

        def settle_without_signal(delay: float) -> None:
            nonlocal second
            assert 0 < delay <= 1
            assert second is None
            second = _settle(runs, scope, "second", 4)

        monkeypatch.setattr(time, "sleep", settle_without_signal)
        with closing(sqlite3.connect(database.as_uri() + "?mode=ro", uri=True)) as reader:
            inbox = RunInbox(reader)
            assert inbox.await_page(scope, timeout=0) == []
            page = inbox.await_page(scope, timeout=1)
            assert second is not None and [row.run_id for row in page] == [second]
            assert inbox.await_page(scope, after=first, timeout=0) == page
            assert inbox.await_page(scope, after=page[-1].cursor, timeout=0) == []
            with pytest.raises(ValueError, match="unknown settled cursor"):
                inbox.await_page(scope, after=foreign, timeout=1)
            assert inbox.inbox(scope) == page


@pytest.mark.parametrize("timeout", [-1, float("nan"), float("inf"), 1_000_000])
def test_inbox_await_rejects_unbounded_wait(timeout: float) -> None:
    with closing(sqlite3.connect(":memory:")) as conn:
        with pytest.raises(ValueError, match="invalid inbox timeout"):
            RunInbox(conn).await_page(RunScope("ada", "generation"), timeout=timeout)


def test_inbox_await_bounds_sqlite_lock_wait(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    scope = RunScope("ada", "generation")
    database = tmp_path / "runs.db"
    with closing(sqlite3.connect(database)) as writer:
        run_id = _settle(RunStore(writer), scope, "first", 1)
        with closing(sqlite3.connect(database.as_uri() + "?mode=ro", uri=True, timeout=20)) as reader:
            writer.execute("BEGIN EXCLUSIVE")

            def release_after_poll(delay: float) -> None:
                assert 0 < delay <= 1
                assert reader.execute("PRAGMA busy_timeout").fetchone()[0] == 0
                writer.rollback()

            monkeypatch.setattr(time, "sleep", release_after_poll)
            inbox = RunInbox(reader)
            with pytest.raises(sqlite3.OperationalError, match="locked"):
                inbox.await_page(scope, timeout=0)
            assert reader.execute("PRAGMA busy_timeout").fetchone()[0] == 20_000
            assert [row.run_id for row in inbox.await_page(scope, timeout=1)] == [run_id]
            assert reader.execute("PRAGMA busy_timeout").fetchone()[0] == 20_000


def test_inbox_bounds_page_and_returns_scoped_lifecycle(tmp_path: Path) -> None:
    database = tmp_path / "runs.db"
    scope = RunScope("ada", "generation")
    with closing(sqlite3.connect(database)) as conn:
        runs = RunStore(conn)
        last = _settle(runs, scope, "first", 1)
        ids = [last] + [_settle(runs, scope, f"key-{i}", i) for i in range(2, 90)]
        first_page = runs.inbox(scope)
        assert 0 < len(first_page) < len(ids)
        assert first_page[0].cursor == last
        remaining = runs.inbox(scope, after=first_page[-1].cursor)
        assert [r.run_id for r in first_page + remaining] == ids
        with pytest.raises(ValueError, match="page limit"):
            runs.inbox(scope, limit=10_000)
        run_id = runs.submit(scope, "held", "lane", '{"writable":false}')
        assert runs.lookup_run(scope, run_id).state == "pending"
        claim = runs.claim(scope, run_id)
        assert claim is not None and runs.lookup_run(scope, run_id).state == "claimed"
        assert runs.reserve_invocation(claim, 91) and runs.recover(claim)
        held = runs.lookup_run(scope, run_id)
        assert (held.state, held.stream, held.invocation_id, held.receipt_ref) == ("held", "lane", 91, None)
        completed = runs.lookup_run(scope, last)
        assert (completed.state, completed.invocation_id, completed.receipt_ref) == ("completed", 1, "bridge:1")
        assert runs.lookup_run(RunScope("ada", "next"), run_id) is None
        assert not hasattr(held, "ask_json")


def test_inbox_migrates_qualification_completions_without_requeueing(tmp_path: Path) -> None:
    database = tmp_path / "runs.db"
    scope = RunScope("ada", "generation")
    with closing(sqlite3.connect(database)) as conn:
        conn.executescript("""
            CREATE TABLE runs (
                caller TEXT NOT NULL, generation TEXT NOT NULL, request_key TEXT NOT NULL,
                run_id TEXT NOT NULL UNIQUE, stream TEXT NOT NULL, ask_json TEXT NOT NULL,
                state TEXT NOT NULL DEFAULT 'pending', fence INTEGER NOT NULL DEFAULT 0,
                invocation_id INTEGER, receipt_ref TEXT, PRIMARY KEY (caller, generation, request_key)
            );
            INSERT INTO runs VALUES
                ('ada', 'generation', 'first', 'held', 'lane', '{}', 'held', 1, 1, NULL),
                ('ada', 'generation', 'second', 'pending', 'lane', '{}', 'pending', 0, NULL, NULL),
                ('ada', 'generation', 'third', 'done', 'lane', '{}', 'completed', 1, 3, 'bridge:3');
        """)
        runs = RunStore(conn)
        assert [row.run_id for row in runs.inbox(scope)] == ["held", "done"]
        assert runs.completion(scope, "held") == Completion("held", 1, None)
        assert runs.claim(scope, "held") is None
        assert runs.ack(scope, "held") == "held"
        received = _settle(runs, scope, "live", 4)
        assert [row.run_id for row in RunStore(conn).inbox(scope)] == ["done", received]
        assert conn.execute("PRAGMA user_version").fetchone()[0] == 0


def test_run_store_commits_schema_on_an_idle_autocommit_connection(tmp_path: Path) -> None:
    database = tmp_path / "runs.db"
    scope = RunScope("ada", "generation")
    with closing(sqlite3.connect(database, autocommit=True)) as conn:
        runs = RunStore(conn)
        assert not conn.in_transaction
        run_id = _settle(runs, scope, "done", 1)
        with closing(sqlite3.connect(database, timeout=0)) as other:
            assert [row.run_id for row in RunStore(other).inbox(scope)] == [run_id]


def test_run_store_rolls_back_an_incomplete_migration(tmp_path: Path) -> None:
    database = tmp_path / "runs.db"

    def deny_cursor_table(action, name, *_):
        if action == sqlite3.SQLITE_CREATE_TABLE and name == "run_cursors":
            return sqlite3.SQLITE_DENY
        return sqlite3.SQLITE_OK

    with closing(sqlite3.connect(database, autocommit=True)) as conn:
        conn.set_authorizer(deny_cursor_table)
        with pytest.raises(sqlite3.DatabaseError):
            RunStore(conn)
        conn.set_authorizer(None)
        assert not conn.in_transaction
        assert conn.execute("SELECT name FROM sqlite_master WHERE name = 'runs'").fetchone() is None
        assert RunStore(conn).inbox(RunScope("ada", "generation")) == []


def test_submit_compares_canonical_ask_digest_not_raw_text() -> None:
    with closing(sqlite3.connect(":memory:")) as conn:
        scope = RunScope("caller", "generation")
        runs = RunStore(conn)
        run_id = runs.submit(scope, "request", "lane", '{"mode": "read", "peer": "cx", "web": []}')
        assert runs.submit(scope, "request", "lane", '{"web":[],"peer":"cx","mode":"read"}') == run_id
        for changed in ('{"mode":"write","peer":"cx","web":[]}', '{"mode":"read","peer":"ag","web":[]}'):
            with pytest.raises(ValueError, match="different ask"):
                runs.submit(scope, "request", "lane", changed)
        with pytest.raises(ValueError, match="different ask"):
            runs.submit(scope, "request", "other-lane", '{"mode":"read","peer":"cx","web":[]}')
        for invalid in ('{"mode":"read","mode":"write"}', "not json", '{"n": NaN}'):
            with pytest.raises(ValueError):
                runs.submit(scope, "fresh", "lane", invalid)
        assert runs.pending(scope) == [run_id]


def test_submit_retry_matches_legacy_raw_string_snapshot(tmp_path: Path) -> None:
    database = tmp_path / "runs.db"
    scope = RunScope("ada", "generation")
    with closing(sqlite3.connect(database)) as conn:
        conn.executescript("""
            CREATE TABLE runs (
                caller TEXT NOT NULL, generation TEXT NOT NULL, request_key TEXT NOT NULL,
                run_id TEXT NOT NULL UNIQUE, stream TEXT NOT NULL, ask_json TEXT NOT NULL,
                state TEXT NOT NULL DEFAULT 'pending', fence INTEGER NOT NULL DEFAULT 0,
                invocation_id INTEGER, receipt_ref TEXT, done_seq INTEGER, owner_pid INTEGER,
                owner_identity TEXT, PRIMARY KEY (caller, generation, request_key)
            );
            INSERT INTO runs (caller, generation, request_key, run_id, stream, ask_json) VALUES
                ('ada', 'generation', 'spaced', 'legacy', 'lane', '{"peer": "cx", "mode": "read"}'),
                ('ada', 'generation', 'raw', 'opaque', 'lane', 'not json');
        """)
        runs = RunStore(conn)
        assert runs.submit(scope, "spaced", "lane", '{"mode":"read","peer":"cx"}') == "legacy"
        with pytest.raises(ValueError, match="different ask"):
            runs.submit(scope, "spaced", "lane", '{"mode":"write","peer":"cx"}')
        with pytest.raises(ValueError, match="different ask"):
            runs.submit(scope, "raw", "lane", "{}")
        assert runs.lookup_run(scope, "legacy") == RunStatus("pending", "lane", None, None)
        claim = runs.claim(scope, "opaque")
        assert claim is not None and claim.ask_json == "not json"


def test_ack_rejects_a_future_run_and_keeps_the_cursor(tmp_path: Path) -> None:
    scope = RunScope("ada", "generation")
    with closing(sqlite3.connect(tmp_path / "runs.db")) as conn:
        runs = RunStore(conn)
        settled = _settle(runs, scope, "settled", 1)
        pending = runs.submit(scope, "pending", "lane", "{}")
        claimed = runs.submit(scope, "claimed", "lane", "{}")
        reserved = runs.submit(scope, "reserved", "lane", "{}")
        assert runs.claim(scope, claimed) is not None
        held = runs.claim(scope, reserved)
        assert held is not None and runs.reserve_invocation(held, 2)
        assert runs.ack(scope, settled) == settled
        for future in (pending, claimed, reserved):
            with pytest.raises(ValueError, match="unknown settled cursor"):
                runs.ack(scope, future)
            with pytest.raises(ValueError, match="unknown settled cursor"):
                runs.inbox(scope, after=future)
        assert runs.complete(held, 2, "bridge:2")
        assert [row.run_id for row in runs.inbox(scope)] == [reserved]
        assert runs.ack(scope, reserved) == reserved


def test_cli_submit_shares_result_reader_scope_and_canonical_retry(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setenv("PEERHUB_RUN_WORKER", "1")
    (tmp_path / "workspace.generation").write_text("  gen \n", encoding="utf-8")
    detail = {"session": "s1", "owner": None}
    monkeypatch.setattr(caller, "detect_caller", lambda: detail)
    db = tmp_path / "core.db"

    def submit(ask: str) -> int:
        args = _run_args(tmp_path, "submit", stream="lane", request_key="k", ask_json=ask)
        return run_cmd.run_run(args)

    assert submit('{"mode":"read","peer":"cx"}') == 0
    run_id = capsys.readouterr().out.strip()
    assert submit('{"peer": "cx", "mode": "read"}') == 0
    assert capsys.readouterr().out.strip() == run_id
    assert submit('{"peer":"cx","mode":"write"}') == 2
    assert "run_submit_rejected" in capsys.readouterr().err
    scope = run_scope.run_scope(detail, run_scope.read_run_generation(db))
    assert scope == RunScope("s1", "gen")
    status = run_scope.lookup_scoped_run(db, scope, run_id)
    assert status is not None and status.state == "pending"
