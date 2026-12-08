"""Offline pins for B19's show handler and the CLI chain producer."""
from __future__ import annotations

import json
import sqlite3
from contextlib import nullcontext
from io import StringIO
from pathlib import Path
from types import SimpleNamespace

import pytest

from peerhub._reply_completeness import reply_evidence
from peerhub.cli import batch_cmd
from peerhub.cli.app import main
from peerhub.cli.arguments import ArgumentParser
from peerhub.core.migrations import get_migration_registry
from peerhub.extensions import ask, batch, bridge_schema, delivery_reads

PROMPT = "rec-000000000001"
RESPONSE = "rec-000000000002"


def _show(db, record_id=PROMPT):
    # I00 registers the same parser and handler in app.main.
    from peerhub.cli import job_views

    parser = ArgumentParser()
    job_views.register_show_parser(parser.add_subparsers(dest="subcommand"))
    args = parser.parse_args(["show", "ask", record_id, "--full"])
    args.db, args.db_source = str(db), "explicit"
    return job_views.run_show(args)


@pytest.mark.parametrize("disappears_before_open", [False, True])
def test_show_missing_store(monkeypatch, capsys, disappears_before_open):
    db = Path(__file__).with_name("b19-missing.db")
    assert not db.exists()
    if disappears_before_open:
        original_is_file = Path.is_file
        initially_present = iter([True])
        monkeypatch.setattr(Path, "is_file", lambda path: next(initially_present, False)
                            if path == db else original_is_file(path))
    assert _show(db) == 5
    output = capsys.readouterr()
    assert "store_missing" in output.err
    assert not db.exists()


def _seed_show(monkeypatch, *, owner="fixture-reader", generation="g1", verified=True,
               stream="s", reply="complete answer", usage=None, acked=1, run=False):
    db = Path(__file__)
    monkeypatch.setenv("PEERHUB_OWNER", "fixture-reader")
    trace = []

    def open_snapshot(path):
        assert path == db
        conn = sqlite3.connect(":memory:")
        conn.row_factory = sqlite3.Row
        get_migration_registry()[0].apply(conn)
        for table in ("bridge_deliveries", "bridge_evidence"):
            conn.execute(next(ddl for ddl in bridge_schema._DDL if ddl.startswith(f"CREATE TABLE IF NOT EXISTS {table} (")))
        proof = reply_evidence(terminal=True, answer_loss=not verified)
        for record_id, author, position, kind, body, parent, metadata in (
            (PROMPT, "user", 1, "prompt", "private prompt", None, {"workspace_generation": generation}),
            (RESPONSE, "cx", 2, "response", reply, PROMPT, dict(proof, delivery_id="d", execution_id="e", **({"usage": usage} if usage else {}))),
            ("rec-000000000003", "cx", 3, "response", "unlinked answer", PROMPT, {}),
        ):
            conn.execute(
                "INSERT INTO records(record_id,stream_id,author_peer_id,position,kind,body_json,reply_to,"
                "metadata_json,idempotency_key,payload_digest,created_at,appended_at) VALUES (?,?,?,?,?,?,?,?,?,'','','')",
                (record_id, stream, author, position, kind, json.dumps(body), parent, json.dumps(metadata), record_id),
            )
        conn.execute(
            "INSERT INTO bridge_deliveries(delivery_id,seq,stream_id,peer_id,record_id,record_position,"
            "attempt,certainty,claim_generation,execution_id,result_json,response_record_id,acked) "
            "VALUES ('d',1,?,'cx',?,1,1,'TERMINAL',1,'e',?,?,?)",
            (stream, PROMPT, json.dumps(dict(proof, response=reply)), RESPONSE, acked),
        )
        if run:
            conn.execute("CREATE TABLE runs (run_id TEXT, state TEXT, receipt_ref TEXT)")
            conn.execute("INSERT INTO runs VALUES ('run-1','completed','bridge:1')")
        conn.execute("INSERT INTO bridge_evidence(delivery_id,stream_id,peer_id,kind,detail) VALUES ('d',?,'cx','caller',?)",
                     (stream, json.dumps(dict(v=1, owner=owner))))
        conn.commit()
        conn.execute("PRAGMA query_only=ON")
        conn.set_trace_callback(trace.append)
        return conn

    monkeypatch.setattr(ask, "open_ask_snapshot", open_snapshot)
    monkeypatch.setattr(delivery_reads, "running_workspace_generation", lambda db: "g1")
    monkeypatch.setattr(batch.subprocess, "Popen", lambda *a, **kw: pytest.fail("unexpected process start"))
    monkeypatch.setattr(ask, "reap_dead_asks", lambda *a, **kw: pytest.fail("unexpected sweep"))
    return db, trace


@pytest.mark.parametrize("scope", ["owner", "generation", "kind"])
def test_show_foreign_scope(monkeypatch, capsys, scope):
    db, _ = _seed_show(monkeypatch, owner="fixture-other" if scope == "owner" else "fixture-reader",
                       generation="old" if scope == "generation" else "g1")
    assert _show(db, RESPONSE if scope == "kind" else PROMPT) == 1
    output = capsys.readouterr()
    assert "unknown_id" in output.err
    assert json.loads(output.out)["records_returned"] == 0
    assert _show(db, "rec-000000000099") == 1
    assert capsys.readouterr() == output


def test_show_full(monkeypatch, capsys):
    db, trace = _seed_show(monkeypatch)
    assert _show(db) == 0
    output = json.loads(capsys.readouterr().out)
    assert output["requested_record_id"] == PROMPT
    assert output["response_record_id"] == RESPONSE
    assert output["response"] == "complete answer"
    assert all(sql.lstrip().upper().startswith(("BEGIN", "SELECT", "PRAGMA")) for sql in trace)


def test_show_requires_reply_proof(monkeypatch, capsys):
    db, _ = _seed_show(monkeypatch, verified=False)
    assert _show(db) == 1
    assert json.loads(capsys.readouterr().out)["records_returned"] == 0


def test_show_full_recovers_reply_locator(monkeypatch, capsys):
    monkeypatch.setattr("peerhub.extensions.caller.host_id", lambda: "fixture-host")
    stream = "x" * 1024
    db, _ = _seed_show(monkeypatch, stream=stream)
    assert _show(db) == 0
    output = json.loads(capsys.readouterr().out)
    assert (output["stream"], output["response_record_id"], output["response_position"]) == (stream, RESPONSE, 2)


def test_show_generation_changes_during_read(monkeypatch, capsys):
    db, _ = _seed_show(monkeypatch)
    snapshots = iter(["g1", "g2"])
    monkeypatch.setattr(delivery_reads, "running_workspace_generation", lambda db: next(snapshots))
    assert _show(db) == 1
    assert json.loads(capsys.readouterr().out) == {"reason": "scope_changed", "records_returned": 0}


def _result(db, ident=PROMPT, *flags):
    from peerhub.cli import job_views

    parser = ArgumentParser()
    job_views.register_result_parser(parser.add_subparsers(dest="subcommand"))
    args = parser.parse_args(["result", ident, *flags])
    args.db, args.db_source = str(db), "explicit"
    return job_views.run_result(args)


MEASURED = {"coverage": {"state": "MEASURED"}, "normalized": {"provider_input_tokens": 10, "output_tokens": 3,
                                                             "cache_read_input_tokens": 4}}


def test_result_prompt_reply_and_run_agree(monkeypatch, capsys):
    db, _ = _seed_show(monkeypatch, run=True, usage=MEASURED)
    seen = []
    for ident in (PROMPT, RESPONSE, "s@2", "run-1"):
        assert _result(db, ident, "--json", "--full") == 0
        seen.append(json.loads(capsys.readouterr().out))
    assert seen[0] == seen[1] == seen[2] == seen[3]
    assert seen[0]["prompt_id"] == PROMPT and seen[0]["response"] == "complete answer"
    assert _result(db, "s@1", "--json") == 0
    assert "response" not in json.loads(capsys.readouterr().out)


@pytest.mark.parametrize("ident", [PROMPT, RESPONSE, "s@2", "run-1"])
def test_foreign_reply_indistinguishable_from_unknown(monkeypatch, capsys, ident):
    db, _ = _seed_show(monkeypatch, owner="fixture-other", run=True)
    assert _result(db, ident) == 1
    foreign = capsys.readouterr()
    assert _result(db, "rec-000000000099") == 1
    assert capsys.readouterr() == foreign
    assert "unknown_id" in foreign.err


@pytest.mark.parametrize("kwargs", [{"verified": False}, {"acked": 0}])
def test_partial_reply_shows_hold_without_body(monkeypatch, capsys, kwargs):
    db, _ = _seed_show(monkeypatch, **kwargs)
    assert _result(db, PROMPT, "--full") == 3
    out = capsys.readouterr().out
    assert "unverified" in out and "recovery locator: s@1" in out
    assert "complete answer" not in out


def test_short_result_keeps_reported_usage_and_unknowns(monkeypatch, capsys):
    db, _ = _seed_show(monkeypatch, usage=MEASURED)
    assert _result(db) == 0
    out = capsys.readouterr().out
    assert "input 10, output 3, cache 4" in out and "hand-back: complete answer" in out
    assert "peerhub result rec-000000000001 --full" in out
    db, _ = _seed_show(monkeypatch)
    assert _result(db) == 0
    assert "input unknown, output unknown, cache unknown" in capsys.readouterr().out


def _chain(monkeypatch, *, failed=False, fault=False):
    task = batch.Task("lookup", "cx", "Check facts", None, None, False, task_class="lookup")
    follow_up = batch.Task("follow-up", "cx", "Confirm facts", None, None, False, task_class="lookup", after=task.task_id)
    monkeypatch.setattr(batch_cmd, "_load_tasks", lambda *args: [task, follow_up])
    committed = {}

    def publish(name, raw):
        if name == "final.json" and fault:
            raise OSError("injected failure before final commit")
        committed[name] = raw

    monkeypatch.setattr(batch, "claim_chain", lambda *args: nullcontext(SimpleNamespace(publish=publish)))
    result = dict(task_id="lookup", status="COMPLETED", certainty="TERMINAL", response="facts",
                  record_id=PROMPT, requested_record_id=PROMPT, stream_id="s", response_record_id=RESPONSE,
                  response_position=2, scope="not_requested", **reply_evidence(terminal=True, answer_loss=False))
    if failed:
        result = dict(task_id="lookup", status="FAILED", reason="quota_blocked")
    monkeypatch.setattr(batch, "run_batch",
                        lambda tasks, **kwargs: {"tasks": [dict(result, task_id=tasks[0].task_id)]})
    monkeypatch.setattr(batch.subprocess, "Popen", lambda *args, **kwargs: pytest.fail("unexpected process start"))
    rc = main(["--db", "unused-b19.db", "batch", "run", "unused.json",
               "--batch-id", "b19", "--chain", "--max-parallel", "1"])
    return rc, committed


def test_no_marker_before_final_json(monkeypatch, capsys):
    rc, committed = _chain(monkeypatch, fault=True)
    assert rc == 4
    assert "step-1.json" in committed and "final.json" not in committed
    output = capsys.readouterr()
    assert output.out == ""
    assert "storage_corrupt" in output.err
    assert not any(line == "DONE" or line.startswith("STOP:") for line in output.err.splitlines())


def test_marker_once_through_wrapper(monkeypatch, capsys):
    rc, committed = _chain(monkeypatch)
    assert rc == 0
    producer = capsys.readouterr()
    assert producer.out.encode("ascii") == committed["final.json"]
    # The host wrapper forwards the producer log without emitting another marker.
    print(producer.err, end="")
    assert capsys.readouterr().out.splitlines() == ["DONE"]


def test_last_log_marker(monkeypatch, capsys):
    rc, committed = _chain(monkeypatch, failed=True)
    assert rc == 1
    output = capsys.readouterr()
    assert output.out.encode("ascii") == committed["final.json"]
    assert output.err.splitlines() == ["STOP: quota_blocked"]


def test_successful_ask_marker(capsys):
    from peerhub.cli.terminal_marker import emit_terminal_marker

    # I00 invokes this seam from the ask producer after settlement.
    log = StringIO("settled ask\n")
    log.seek(0, 2)
    emit_terminal_marker(completed=True, log=log)
    assert log.getvalue().splitlines() == ["settled ask", "DONE"]
    assert capsys.readouterr().out == ""


def test_wait_guide(capsys):
    assert main(["guide"]) == 0
    guide = capsys.readouterr().out
    assert "background batch" in guide
    assert "peerhub batch run <manifest> --batch-id ID --max-parallel n --receipt-only" in guide
    assert "Use the --response-out path you supplied" in guide
    assert "peerhub show" not in guide
    assert "peerhub wait" not in guide and "poll" not in guide
    assert len(guide.replace("\r\n", "\n").encode("utf-8")) <= 1600
