"""Clear outcomes (#1267, #1325, #1328): one answer says what happened and what to do next."""
from __future__ import annotations

import argparse
import json
import os
import sqlite3
from contextlib import closing
from pathlib import Path

import pytest

from peerhub.cli import main as entry
from peerhub.cli import update
from peerhub.cli.app import build_parser, main
from peerhub.cli.ask_receipts import _receipt_bytes  # pyright: ignore[reportPrivateUsage]
from peerhub.core.models import Peer, Stream
from peerhub.core.shell import format_shell_command
from peerhub.core.store import CoreStore
from peerhub.core.workspace import Workspace
from peerhub.extensions import ask as ask_module, caller, followup_queue, monitor_alerts, run_worker
from peerhub.extensions.ask import ask
from peerhub.extensions.bridge import Bridge
from peerhub.extensions.bridge_claims import ClaimStore
from tests.communication.fakes import CrashInjected, FakeRuntimeTarget

pytestmark = [pytest.mark.integration, pytest.mark.sqlite]


def cli(capsys, db, *argv):
    try:
        code = main(["--db", str(db), *argv])
    except SystemExit as exc:
        code = exc.code
    out = capsys.readouterr()
    return code, out.out, out.err


def busy_error():
    error = sqlite3.OperationalError("database is locked")
    error.sqlite_errorcode = sqlite3.SQLITE_BUSY
    return error


def raises(error):
    def fail(*_args, **_kwargs):
        raise error

    return fail


@pytest.fixture
def db(tmp_path, monkeypatch):
    monkeypatch.setattr(caller, "detect_caller", lambda *a, **kw: {"session": "caller"})
    path = tmp_path / "core.db"
    store = CoreStore(path)
    store.register_peer(Peer(peer_id="p"))
    store.create_stream(Stream(stream_id="s", members=["p"]))
    Workspace(tmp_path).generation()
    return path


# --- R1: an unknown ID is an error


def missing_line(kind, name, db):
    return f"[{kind}_not_found] {kind} {name} does not exist in {db}; next: "


@pytest.mark.parametrize("tables", [False, True])
def test_followup_list_of_an_unknown_stream_is_an_error(capsys, db, tables):
    if tables:
        with closing(sqlite3.connect(db)) as conn, conn:
            followup_queue.ensure_schema(conn)
    code, out, err = cli(capsys, db, "followup", "list", "NOSUCH")
    assert (code, out) == (1, "")
    assert err.startswith(missing_line("stream", "NOSUCH", db)) and "stream list" in err and "--db" in err
    code, out, _ = cli(capsys, db, "followup", "list", "NOSUCH", "--json")
    assert code == 1 and json.loads(out) == {
        "status": "NOT_FOUND",
        "error": {"code": "stream_not_found", "message": f"stream NOSUCH does not exist in {db}"}}
    assert cli(capsys, db, "followup", "list", "s") == (0, "", "")  # an existing stream with no entries


def test_followup_entries_without_a_stream_row_still_list(capsys, db, tmp_path):
    prompt = tmp_path / "next.md"
    prompt.write_text("next", encoding="utf-8")
    code, out, err = cli(capsys, db, "followup", "s", "--prompt-file", str(prompt), "--request-id", "k", "--peer", "p")
    assert code == 0, err
    queue_id = out.split("\t")[0]
    with closing(sqlite3.connect(db)) as conn, conn:
        conn.execute("DELETE FROM stream_members WHERE stream_id='s'")
        conn.execute("DELETE FROM streams WHERE stream_id='s'")
    for options in ([], ["--after", "999"]):  # whether it lists does not depend on the page asked for
        code, out, err = cli(capsys, db, "followup", "list", "s", *options)
        assert (code, err) == (0, "") and (queue_id in out) == (not options)
    assert cli(capsys, db, "followup", "cancel", queue_id, "--expected-revision", "0")[0] == 0
    assert cli(capsys, db, "followup", "list", "s") == (0, "", "")  # an entry in any state keeps the stream listable


def test_record_read_of_an_unknown_stream_is_an_error(capsys, db):
    code, out, err = cli(capsys, db, "record", "read", "--stream", "NOSUCH")
    assert (code, out) == (1, "") and err.startswith(missing_line("stream", "NOSUCH", db))
    code, out, _ = cli(capsys, db, "record", "read", "--stream", "NOSUCH", "--json")
    assert code == 1 and json.loads(out)["error"]["code"] == "stream_not_found"
    assert cli(capsys, db, "record", "read", "--stream", "s", "--json")[0] == 0


APPEND = ("record", "append", "--kind", "message", "--body", "x", "--idempotency-key", "k")


@pytest.mark.parametrize("argv,kind", [
    (("offset", "get", "--peer", "p", "--stream", "NOSUCH"), "stream"),
    (("offset", "get", "--peer", "NOSUCH", "--stream", "s"), "peer"),
    (("offset", "advance", "--peer", "p", "--stream", "NOSUCH", "--position", "0", "--revision", "1"), "stream"),
    (("offset", "advance", "--peer", "NOSUCH", "--stream", "s", "--position", "0", "--revision", "1"), "peer"),
    ((*APPEND, "--stream", "NOSUCH", "--author-peer", "p"), "stream"),
    ((*APPEND, "--stream", "s", "--author-peer", "NOSUCH"), "peer"),
    (("stream", "create", "--stream", "new", "--members", "NOSUCH"), "peer"),
])
def test_an_unknown_stream_or_peer_is_named(capsys, db, argv, kind):
    code, out, err = cli(capsys, db, *argv)
    assert (code, out) == (1, "")
    assert err.startswith(missing_line(kind, "NOSUCH", db)) and f"{kind} list" in err
    code, out, _ = cli(capsys, db, *argv, "--json")
    assert code == 1 and json.loads(out) == {
        "status": "NOT_FOUND",
        "error": {"code": f"{kind}_not_found", "message": f"{kind} NOSUCH does not exist in {db}"}}


def test_next_has_no_db_option_when_the_store_was_not_named(capsys, db, monkeypatch):
    monkeypatch.setenv("PEERHUB_DB", str(db))
    assert main(["offset", "get", "--peer", "p", "--stream", "NOSUCH"]) == 1
    assert capsys.readouterr().err.rstrip().endswith("next: peerhub stream list")


# --- R2: a refused lookup writes nothing to stdout


def test_a_refused_result_and_stream_health_leave_stdout_empty(capsys, db, monkeypatch):
    code, out, err = cli(capsys, db, "result", "absent")
    assert (code, out) == (1, "") and "[unknown_id]" in err
    assert json.loads(cli(capsys, db, "result", "absent", "--json")[1]) == {"reason": "unknown_id", "records_returned": 0}
    generations = iter(["before", "after"])
    with monkeypatch.context() as patch:
        patch.setattr("peerhub.extensions.delivery_reads.running_workspace_generation", lambda _db: next(generations))
        code, out, err = cli(capsys, db, "result", "absent")
    assert (code, out) == (1, "") and "[scope_changed]" in err
    code, out, err = cli(capsys, db, "diag", "health", "--stream", "NOSUCH")
    assert (code, out) == (1, "") and err.startswith(missing_line("stream", "NOSUCH", db))
    code, out, _ = cli(capsys, db, "diag", "health", "--stream", "NOSUCH", "--json")
    assert code == 1 and json.loads(out)["status"] == "NOT_FOUND"


# --- R3: a usage error names COMMAND --help


def parser_nodes(parser, path=()):
    yield path
    for action in parser._actions:
        if isinstance(action, argparse._SubParsersAction):
            for name, child in action.choices.items():
                yield from parser_nodes(child, (*path, name))


@pytest.mark.parametrize("path", list(parser_nodes(build_parser())), ids=lambda path: " ".join(path) or "root")
def test_every_parser_node_names_its_own_help(capsys, path):
    with pytest.raises(SystemExit) as exc:
        build_parser().parse_args([*path, "--no-such-option"])
    assert exc.value.code == 2
    assert capsys.readouterr().err.rstrip().endswith(f"next: {' '.join(('peerhub', *path))} --help")


def test_the_chosen_command_is_reset_for_each_parse(capsys):
    parser = build_parser()
    parser.parse_args(["followup", "list", "s"])
    with pytest.raises(SystemExit):
        parser.parse_args(["--no-such-option"])
    assert capsys.readouterr().err.rstrip().endswith("next: peerhub --help")


def test_a_diag_option_check_names_diag_help(capsys, db):
    code, _, err = cli(capsys, db, "diag", "--plan", "health")
    assert code == 2 and err.rstrip().endswith("next: peerhub diag --help")


# --- R4: the store code says what a caller can do


def assert_busy(capsys, db, *argv):
    code, _, err = cli(capsys, db, *argv)
    assert code == 4 and err.startswith("[storage_busy] STORAGE BUSY: database is locked"), (code, err)
    assert format_shell_command(["peerhub", "--db", str(db), "diag", "health"]) in err and "before replaying provider work" in err


@pytest.mark.parametrize("target,argv", [
    ("peerhub.core.store.CoreStore.append_record", (*APPEND, "--stream", "s", "--author-peer", "p")),
    ("peerhub.extensions.observation_model.read_only_authorizer", ("session", "list")),
    ("peerhub.extensions.bridge_ledger.reap_dead_asks", ("monitor", "repair")),
    ("peerhub.extensions.diag.integrity_check", ("diag", "integrity")),
])
def test_a_locked_store_is_busy(capsys, db, monkeypatch, target, argv):
    monkeypatch.setattr(target, raises(busy_error()))
    assert_busy(capsys, db, *argv)


def test_run_work_on_a_locked_store_is_busy_and_launches_nothing(capsys, db, monkeypatch):
    monkeypatch.setenv(run_worker.ENABLE_ENV, "1")
    monkeypatch.setattr(run_worker.RunStore, "__init__", raises(busy_error()))
    monkeypatch.setattr(ask_module, "ask", raises(AssertionError("launched")))
    assert_busy(capsys, db, "run", "work")


ALERTS = "peerhub.extensions.monitor_read_model.render_monitor_frame"
PROMPT = "peerhub.extensions.monitor_queries.read_ask_prompt"


@pytest.mark.parametrize("target,ask_id", [(ALERTS, "a1:rec-000000000000"), (PROMPT, "000000000000")],
                         ids=["alerts", "prompt"])
def test_monitor_open_on_a_locked_store_is_busy(capsys, db, monkeypatch, target, ask_id):
    monkeypatch.setattr(target, raises(busy_error()))
    assert_busy(capsys, db, "monitor", "open", ask_id)


@pytest.mark.parametrize("target,ask_id", [(ALERTS, "a1:rec-000000000000"), (PROMPT, "000000000000")],
                         ids=["alerts", "prompt"])
def test_monitor_open_on_a_damaged_store_is_not_busy(capsys, db, monkeypatch, target, ask_id):
    monkeypatch.setattr(target, raises(sqlite3.DatabaseError("database disk image is malformed")))
    code, _, err = cli(capsys, db, "monitor", "open", ask_id)
    assert code == 4 and err.startswith("[diag_unavailable]") and "storage_busy" not in err


@pytest.fixture
def quiet_host(monkeypatch):
    monkeypatch.setattr(update, "_scan_upgrade_processes", lambda: ([], []))


def plan(capsys, db):
    code, out, err = cli(capsys, db, "update", "--plan", "--json")
    return code, json.loads(out), err


def touch(path):
    info = path.stat()
    os.utime(path, ns=(info.st_atime_ns, info.st_mtime_ns + 1_000_000_000))


def on_reads(monkeypatch, *events):
    """Run one event before each of the first plan reads; None reads normally."""
    real, pending, calls = update._store_plan, list(events), []

    def read(conn, db, generation):
        calls.append(None)
        if pending and (event := pending.pop(0)) is not None:
            event(db)
        return real(conn, db, generation)

    monkeypatch.setattr(update, "_store_plan", read)
    return calls


def lock(_db):
    raise busy_error()


def change_and_malformed(db):
    touch(db)
    raise sqlite3.DatabaseError("database disk image is malformed")


@pytest.mark.parametrize("event", [lock, touch, change_and_malformed])
def test_update_plan_retries_a_lock_or_a_change(capsys, db, monkeypatch, quiet_host, event):
    calls = on_reads(monkeypatch, event)
    code, report, err = plan(capsys, db)
    assert (code, report["status"], len(calls)) == (0, "READY", 2), err


@pytest.mark.parametrize("event", [lock, touch])
def test_update_plan_that_stays_busy_says_so_after_four_reads(capsys, db, monkeypatch, quiet_host, event):
    calls = on_reads(monkeypatch, *[event] * 9)
    code, report, err = plan(capsys, db)
    assert (code, report["status"], report["error_code"], len(calls)) == (4, "UNAVAILABLE", "storage_busy", 4)
    assert err.startswith("[storage_busy] Store stayed busy through 4 reads") and not report["commands"]


def test_update_plan_keeps_the_code_of_an_error_on_an_unchanged_file(capsys, db, monkeypatch, quiet_host):
    def malformed(_db):
        raise sqlite3.DatabaseError("database disk image is malformed")

    calls = on_reads(monkeypatch, malformed)
    code, report, err = plan(capsys, db)
    assert (code, report["error_code"], len(calls)) == (4, "storage_corrupt", 1)
    assert err.startswith("[storage_corrupt]")


@pytest.mark.parametrize("suffix", ["-wal", "-shm", "-journal"])
def test_update_plan_never_says_ready_beside_a_lone_sidecar(capsys, db, monkeypatch, quiet_host, suffix):
    db.with_name(db.name + suffix).write_bytes(b"left over")
    calls = on_reads(monkeypatch)
    code, report, err = plan(capsys, db)
    assert (code, report["status"], report["error_code"], calls) == (4, "UNAVAILABLE", "store_unsettled", [])
    assert err.startswith(f"[store_unsettled] Store sidecar files did not settle (core.db{suffix})")
    assert report["commands"] == []


@pytest.mark.parametrize("changed", [True, False], ids=["sidecars-changed", "sidecars-same"])
def test_update_plan_retries_a_failed_open_only_when_the_sidecars_changed(capsys, db, monkeypatch, quiet_host, changed):
    sidecars = [db.with_name(db.name + suffix) for suffix in ("-wal", "-shm")]
    for path in sidecars:
        path.write_bytes(b"")
    opens = []

    def fail_open(*_args, **_kwargs):
        opens.append(None)
        if changed:  # the last writer closed: the next try finds no sidecar and reads the file
            for path in sidecars:
                path.unlink()
        raise sqlite3.OperationalError("unable to open database file")

    monkeypatch.setattr(update, "create_connection", fail_open)
    reads = on_reads(monkeypatch)
    code, report, err = plan(capsys, db)
    expected = (0, "READY", None, 1, 1) if changed else (4, "UNAVAILABLE", "storage_corrupt", 1, 0)
    assert (code, report["status"], report.get("error_code"), len(opens), len(reads)) == expected, err


def test_update_plan_reads_the_generation_again_on_a_retry(capsys, db, monkeypatch, quiet_host):
    with closing(sqlite3.connect(db)) as conn, conn:
        conn.execute("CREATE TABLE bridge_claims (stream_id, peer_id, expires_at, workspace_generation)")
        conn.execute("INSERT INTO bridge_claims VALUES ('s', 'p', 1e12, 'restored')")

    def restore(path):
        (path.parent / "workspace.generation").write_text("restored", encoding="utf-8")
        touch(path)

    calls = on_reads(monkeypatch, restore)
    code, report, err = plan(capsys, db)
    assert (code, report["status"], len(calls)) == (1, "BLOCKED", 2), err
    assert report["running_asks"] == [{"stream": "s", "peer": "p"}]


@pytest.mark.parametrize("cause,expected", [("sidecar", "store_unsettled"), ("change", "storage_busy")])
def test_stale_roots_names_why_it_could_not_read(capsys, db, monkeypatch, cause, expected):
    if cause == "sidecar":
        db.with_name(db.name + "-journal").write_bytes(b"left over")
    else:
        from peerhub.cli import diag_roots

        real = diag_roots._scan
        monkeypatch.setattr(diag_roots, "_scan", lambda *args: (touch(db), real(*args))[1])
    code, out, err = cli(capsys, db, "diag", "--stale-roots", "--json")
    report = json.loads(out)
    assert (code, report["status"], report["error_code"]) == (4, "FAILED", expected)
    code, _, err = cli(capsys, db, "diag", "--stale-roots")
    assert code == 4 and err.startswith(f"[{expected}]") and "peerhub diag --stale-roots --help" in err


def test_a_damaged_file_stays_corrupt(capsys, tmp_path):
    damaged = tmp_path / "core.db"
    damaged.write_bytes(b"not a database" * 100)
    code, _, err = cli(capsys, damaged, "peer", "list")
    assert code == 4 and err.startswith("[storage_corrupt]")


# --- R6: refusals and closed prompts say what is true

STREAM = "s"
NOTHING = "Nothing was stored or launched for this prompt."
MAY_HAVE_RUN = "An earlier attempt may have run: inspect the workspace before submitting it again."


def send(db, request, runtime, **options):
    return ask(db, "cx", f"prompt of {request}", stream_id=STREAM, request_id=request, workspace=db.parent,
               runtime=runtime, **options)


def record(db, request):
    with closing(sqlite3.connect(db)) as conn:
        return conn.execute("SELECT record_id FROM records WHERE idempotency_key=?", (f"ask:{request}",)).fetchone()[0]


def assert_stored(result, db, request, *, may_have_run):
    message = result["error"]["message"]
    assert f"This prompt is stored as record {record(db, request)}; this call launched nothing." in message
    assert NOTHING not in message and (MAY_HAVE_RUN in message) == may_have_run
    assert "Inspect it with `peerhub --db" in message and "new, unique --stream" in message


def die_in_delivery():
    raise CrashInjected("after_marker")


@pytest.mark.parametrize("dry_run", [False, True])
def test_the_refusal_of_a_stored_uncertain_request_says_it_is_stored(tmp_path, dry_run):
    db, runtime = tmp_path / "core.db", FakeRuntimeTarget()
    runtime.script_deliver(("timeout", 5))
    send(db, "A", runtime)
    result = send(db, "A", runtime, dry_run=dry_run)
    assert result["status"] == "blocked_uncertain"
    assert_stored(result, db, "A", may_have_run=True)


def test_a_stored_request_with_no_attempt_does_not_say_it_may_have_run(tmp_path):
    db, runtime = tmp_path / "core.db", FakeRuntimeTarget()
    runtime.script_deliver(("call", die_in_delivery))
    with pytest.raises(CrashInjected):
        send(db, "A", runtime)
    queued = send(db, "B", runtime)  # stored behind A, never attempted
    assert "queued behind it" in queued["error"]["message"]
    message = send(db, "B", runtime, dry_run=True)["error"]["message"]  # #1325: as the ask, queued
    assert "This prompt is queued behind it" in message and MAY_HAVE_RUN not in message and NOTHING not in message


def test_a_request_that_was_not_stored_keeps_the_old_text(tmp_path):
    db, runtime = tmp_path / "core.db", FakeRuntimeTarget()
    runtime.script_deliver(("started", "x"), ("timeout", 5))  # STARTED: the ask would store nothing
    send(db, "A", runtime)
    refused = send(db, "B", runtime, dry_run=True)
    assert NOTHING in refused["error"]["message"] and "is stored as record" not in refused["error"]["message"]


def test_a_reserved_job_that_has_not_started_may_have_run(tmp_path, monkeypatch):
    db, runtime = tmp_path / "core.db", FakeRuntimeTarget()
    fire = Bridge._fire

    def die(self, point):
        if point == "bridge.before_runtime_invoke":
            raise CrashInjected(point)
        return fire(self, point)

    with monkeypatch.context() as patch:
        patch.setattr(Bridge, "_fire", die)
        with pytest.raises(CrashInjected):
            send(db, "A", runtime)

    def held(conn, claim):
        return conn.execute("SELECT d.delivery_id,d.record_id,d.certainty,i.invocation_no FROM bridge_deliveries d "
                            "JOIN bridge_invocations i USING(delivery_id)").fetchone()

    monkeypatch.setattr(ClaimStore, "reserved_job_hold", staticmethod(held))
    result = send(db, "A", runtime)
    assert (result["status"], result["certainty"]) == ("blocked_uncertain", "NOT_STARTED")
    assert_stored(result, db, "A", may_have_run=True)
    # the flag agrees with the message, and the receipt names the stored prompt
    assert result["prompt_stored"] is True
    receipt = json.loads(_receipt_bytes(argparse.Namespace(task_class=None, expect_paths=[]), result))
    assert receipt["rows"][0]["evidence_ref"] == record(db, "A")

    refused = send(db, "B", runtime, orphan_receipts=True)  # never stored
    assert refused["prompt_stored"] is False
    assert "is stored as record" not in refused["error"]["message"]
    receipt = json.loads(_receipt_bytes(argparse.Namespace(task_class=None, expect_paths=[]), refused))
    assert receipt["rows"][0]["evidence_ref"] is None


def follow_up_request(db):
    with closing(sqlite3.connect(db)) as conn, conn:
        followup_queue.ensure_schema(conn)
        conn.execute("INSERT INTO followup_batches (batch_id, caller, generation, stream, stream_generation, members, "
                     "claimed_at) VALUES ('b1','caller','g',?,'sg','[]',0)", (STREAM,))
    return "followup-b1"


def run_request(db):
    with closing(sqlite3.connect(db.parent / "runs.db")) as conn:
        store = run_worker.RunStore(conn)
        run_id = store.submit(run_worker.RunScope("caller", "g"), "key", STREAM, '{"peer":"cx","prompt":"p"}')
    return f"run-{run_id}"


def follow_up_text(db):
    command = format_shell_command(["peerhub", "--db", str(db), "followup", "list", STREAM])
    return ("It was a queued follow-up batch: do not send it as a new ask. The caller that queued it can see its "
            f"entries with {command}. Do not queue text again while its entry is pending or claimed; cancel a held "
            "entry before queuing its text again.")


def run_text(db):
    command = format_shell_command(["peerhub", "--db", str(db), "run", "inbox"])
    return ("It was a detached run's prompt: check the run before submitting that work again. The caller that "
            f"submitted it sees it in {command} once it has finished or is held, until acknowledged "
            "(needs PEERHUB_RUN_WORKER=1).")


def close_prompt(db, monkeypatch, capsys, request):
    """Fail `request` before launch and let a later ask close it; returns that ask's stderr line and the replay."""
    runtime = FakeRuntimeTarget().script_deliver(("prespawn_error", "missing executable"))
    monkeypatch.setattr(ask_module, "CliRuntimeTarget", lambda *a, **kw: runtime)
    monkeypatch.setattr("peerhub.cli.monitor_refresh.refresh_dispatch_quota", lambda *a, **kw: None)
    base = ["--db", str(db), "ask", "cx"]
    assert entry([*base, "first", "--stream", STREAM, "--request-id", request]) == 1
    capsys.readouterr()
    assert entry([*base, "second", "--stream", STREAM, "--request-id", "B"]) == 0
    closed, = [line for line in capsys.readouterr().err.splitlines() if "never started" in line]
    assert entry([*base, "first", "--stream", STREAM, "--request-id", request, "--json"]) == 1
    return closed, json.loads(capsys.readouterr().out)["error"]["message"]


@pytest.mark.parametrize("seed,text", [(follow_up_request, follow_up_text), (run_request, run_text)],
                         ids=["followup", "run"])
def test_a_closed_queued_prompt_is_not_to_be_sent_again(tmp_path, monkeypatch, capsys, seed, text):
    db = tmp_path / "core.db"
    CoreStore(db)
    closed, message = close_prompt(db, monkeypatch, capsys, seed(db))
    assert text(db) in closed and "new request ID" not in closed
    assert text(db) in message and "new request id" not in message.lower() and "Cause: " in message


@pytest.mark.parametrize("request_id", ["followup-x", "run-tests"])
def test_a_callers_own_request_id_with_a_queue_prefix_may_be_sent_again(tmp_path, monkeypatch, capsys, request_id):
    db = tmp_path / "core.db"
    CoreStore(db)
    follow_up_request(db)  # both tables exist and hold another batch and run
    run_request(db)
    closed, message = close_prompt(db, monkeypatch, capsys, request_id)
    assert "Send it again with a new request ID." in closed
    assert "Send it again with a new request id." in message and "queued follow-up" not in message


def test_the_run_disabled_text_has_no_internal_reference(capsys, db, monkeypatch):
    monkeypatch.delenv(run_worker.ENABLE_ENV, raising=False)
    code, _, err = cli(capsys, db, "run", "inbox")
    assert code == 2 and "set PEERHUB_RUN_WORKER=1 to turn them on" in err and "row 101" not in err
    assert "row 101" not in cli(capsys, db, "explain", "run_disabled")[1]


@pytest.mark.parametrize("argv,text", [
    (("sandbox", "--help"), "Grant Codex sandbox users and all local users inheritable read and execute access to a directory"),
    (("diag", "--help"), "Scripts read --plan --json; the text table is for people and may change."),
])
def test_help_says_who_gets_access_and_what_scripts_read(capsys, argv, text):
    with pytest.raises(SystemExit):
        main(list(argv))
    assert text in " ".join(capsys.readouterr().out.split())
