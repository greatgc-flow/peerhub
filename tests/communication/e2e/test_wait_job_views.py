"""Offline pins for B19's show handler and the CLI chain producer."""
from __future__ import annotations

import json
import sqlite3
from contextlib import closing, nullcontext
from io import StringIO
from pathlib import Path
from types import SimpleNamespace

import pytest

from peerhub._reply_completeness import reply_evidence
from peerhub.cli import batch_cmd, job_views
from peerhub.cli.app import main
from peerhub.core.migrations import get_migration_registry
from peerhub.core.models import json_digest
from peerhub.extensions import ask, batch, bridge_schema, delivery_reads, run_worker
from peerhub.extensions.bridge import Bridge
from peerhub.extensions.run_launcher import request_key
from tests.communication.e2e import test_ask_own_prompt as own_prompt
from tests.communication.fakes import CrashInjected, FakeRuntimeTarget

PROMPT = "rec-000000000001"
RESPONSE = "rec-000000000002"


def _show(db, record_id=PROMPT, *flags):
    return main(["--db", str(db), "show", "ask", record_id, "--full", *flags])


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
               stream="s", reply="complete answer", phase=None, malformed_usage=False, acked=1, tmp_path=None,
               comparison=None, newer_delivery=False, newer_owner=None, has_reply=True,
               result_json=None, terminal_fields=None, certainty="TERMINAL", lifecycle_event=None,
               session=None, failure_evidence=(), run_request_key=None,
               committed_prompt="private prompt", mutate_bridge=None):
    db = Path(__file__)
    if tmp_path is not None:
        db = (tmp_path / "core.db").resolve()
        db.write_bytes(b"")
    monkeypatch.setenv("PEERHUB_OWNER", "fixture-reader")
    for name in ("CLAUDE_CODE_SESSION_ID", "CODEX_THREAD_ID"):
        monkeypatch.delenv(name, raising=False)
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
            (PROMPT, "user", 1, "prompt", committed_prompt, None,
             {"workspace_generation": generation, "usage_phase": phase}),
            (RESPONSE, "cx", 2, "response", reply, PROMPT, dict(proof, delivery_id="d", execution_id="e")),
            ("rec-000000000003", "cx", 3, "response", "unlinked answer", PROMPT, {}),
        ):
            if record_id == RESPONSE and not has_reply:
                continue
            conn.execute(
                "INSERT INTO records(record_id,stream_id,author_peer_id,position,kind,body_json,reply_to,"
                "metadata_json,targets_json,idempotency_key,payload_digest,created_at,appended_at) VALUES (?,?,?,?,?,?,?,?,?,?,'','','')",
                (record_id, stream, author, position, kind, json.dumps(body), parent, json.dumps(metadata),
                 '["cx"]' if kind == "prompt" else "[]",
                 (run_request_key or record_id) if kind == "prompt" else record_id),
            )
        conn.execute(
            "INSERT INTO bridge_deliveries(delivery_id,seq,stream_id,peer_id,record_id,record_position,"
            "attempt,certainty,claim_generation,execution_id,result_json,response_record_id,acked) "
            "VALUES ('d',1,?,'cx',?,1,1,?,1,'e',?,?,?)",
            (stream, PROMPT, certainty,
             result_json if result_json is not None else json.dumps(dict(proof, response=reply, **(terminal_fields or {}))),
             RESPONSE if has_reply else None, acked),
        )
        conn.execute("INSERT INTO bridge_evidence(delivery_id,stream_id,peer_id,kind,detail) VALUES ('d',?,'cx','caller',?)",
                     (stream, json.dumps(dict(v=1, owner=owner, session=session))))
        conn.executemany(
            "INSERT INTO bridge_evidence(delivery_id,stream_id,peer_id,kind,detail) VALUES ('d',?,'cx',?,?)",
            [(stream, kind, json.dumps(detail)) for kind, detail in failure_evidence],
        )
        if run_request_key or comparison is not None:
            conn.execute(next(ddl for ddl in bridge_schema._DDL if ddl.startswith("CREATE TABLE IF NOT EXISTS bridge_invocations (")))
            conn.execute("INSERT INTO bridge_invocations VALUES ('d',1,?,'cx',1,NULL,NULL)", (stream,))
        if lifecycle_event:
            conn.execute("INSERT INTO bridge_evidence(delivery_id,stream_id,peer_id,kind,detail) VALUES ('d',?,'cx',?,'{}')",
                         (stream, lifecycle_event))
        if comparison is not None:
            scope = dict(invocation_no=1, claim_generation=1, workspace_generation=generation,
                         workspace_id="worktree", collector_id="writer")
            events = [("d", "about_to_invoke", dict(invocation_no=1, claim_generation=1, caller=dict(v=1, owner=owner))),
                      ("d", "workspace_progress_v1", dict(scope, progress="invoked"))]
            if comparison:
                proof = dict(scope, before_at_s=10, after_at_s=20, **comparison)
                events.append(("d", "workspace_comparison_v1", dict(proof, digest=json_digest(proof))))
            else:
                late = dict(scope, before_at_s=30, after_at_s=40, comparison_complete=True, changed_count=1,
                            changed_count_lower_bound=1, paths=["later.txt"], paths_omitted=0)
                events.append(("other-delivery", "workspace_comparison_v1", dict(late, digest=json_digest(late))))
            conn.executemany("INSERT INTO bridge_evidence(delivery_id,stream_id,peer_id,kind,detail) VALUES (?,?, 'cx',?,?)",
                             [(delivery, stream, kind, json.dumps(detail)) for delivery, kind, detail in events])
        if phase:
            usage = {"scope": "delivery", "coverage": {"state": "MEASURED"},
                     "normalized": {"provider_input_tokens": 20, "cached_input_tokens": 0, "output_tokens": 4}}
            telemetry = {"provider_kind": "cx", "usage": None if malformed_usage else usage}
            conn.execute(
                "INSERT INTO bridge_evidence(delivery_id,stream_id,peer_id,kind,detail) "
                "VALUES ('d',?,'cx','session_telemetry',?)",
                (stream, json.dumps(telemetry)),
            )
        if newer_delivery or newer_owner is not None:
            conn.execute(
                "INSERT INTO bridge_deliveries(delivery_id,seq,stream_id,peer_id,record_id,record_position,"
                "attempt,certainty,claim_generation,acked,result_json) VALUES ('later',2,?,'cx',?,1,2,?,2,0,?)",
                (stream, PROMPT, "TERMINAL" if newer_owner is not None else "MAY_HAVE_STARTED",
                 json.dumps(reply_evidence(terminal=True, answer_loss=True)) if newer_owner is not None else None),
            )
            conn.execute("INSERT INTO bridge_evidence(delivery_id,stream_id,peer_id,kind,detail) VALUES ('later',?,'cx','caller',?)",
                         (stream, json.dumps(dict(v=1, owner=newer_owner if newer_owner is not None else owner))))
        if mutate_bridge is not None:
            mutate_bridge(conn)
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


@pytest.mark.parametrize("has_reply,acked", [(True, 1), (False, 1), (True, 0), (False, 0)])
def test_show_requires_reply_proof(monkeypatch, capsys, has_reply, acked):
    db, trace = _seed_show(monkeypatch, verified=False, has_reply=has_reply, acked=acked,
                           terminal_fields={"reply_issue": "non_json_output"})
    assert _show(db, PROMPT, "--json") == 3
    output = capsys.readouterr()
    assert output.err == ""
    assert json.loads(output.out) == {
        "requested_record_id": PROMPT, "status": "held", "reason": "reply_incomplete",
        "reply_issue": "non_json_output", "response": None,
    }
    assert trace.count("BEGIN") == 1
    assert _result(db, PROMPT, "--full", "--json") == 3
    output = capsys.readouterr()
    assert "complete answer" not in output.out + output.err
    result = json.loads(output.out)
    assert result["reply_issue"] == "non_json_output" and "response" not in result
    assert _result(db, PROMPT) == 3
    output = capsys.readouterr()
    assert "Provider stdout contained a line outside the JSON event stream." in output.out
    assert "complete answer" not in output.out + output.err


def test_held_prompt_latest_attempt_seeks_by_record_id(monkeypatch):
    db, trace = _seed_show(monkeypatch, verified=False, has_reply=False, acked=0)
    with closing(ask.open_ask_snapshot(db)) as conn:
        conn.execute("PRAGMA query_only=OFF")
        for ddl in bridge_schema._DDL:
            if ddl.startswith("CREATE INDEX ") and " ON bridge_deliveries(" in ddl:
                conn.execute(ddl)
        conn.executemany(
            "INSERT INTO bridge_deliveries(delivery_id,seq,stream_id,peer_id,record_id,record_position,"
            "attempt,certainty,claim_generation) VALUES (?,?,'s','cx',?,?,1,'NOT_STARTED',1)",
            ((f"delivery-{seq}", seq, f"prompt-{seq}", seq) for seq in range(4, 4096)),
        )
        conn.commit()
        conn.execute("PRAGMA query_only=ON")
        trace.clear()
        row, _ = job_views._verified_response(conn, PROMPT, "g1", aliases=False, held_prompt=True)
        assert row is not None
        (query,) = (sql for sql in trace if "FROM bridge_deliveries latest" in sql)
        plan = [step[3] for step in conn.execute("EXPLAIN QUERY PLAN " + query)]
        assert any("SEARCH latest" in step and "idx_bd_record_peer_attempt (record_id=?)" in step
                   for step in plan), plan


@pytest.mark.parametrize("finding_fields,sentence", [
    ({"response": "synthetic reply"}, "Reply text was found and withheld."),
    ({"empty_response": True}, "No reply text was found."),
], ids=["found", "absent"])
def test_result_reports_stored_reply_text_finding(monkeypatch, capsys, finding_fields, sentence):
    terminal = dict(reply_evidence(terminal=True, answer_loss=True), **finding_fields)
    db, _ = _seed_show(monkeypatch, verified=False, has_reply=False, acked=0, result_json=json.dumps(terminal))
    assert _result(db, PROMPT) == 3
    output = capsys.readouterr()
    assert sentence in output.out
    assert "synthetic reply" not in output.out + output.err


@pytest.mark.parametrize("terminal_fields,issue", [
    ({"unknown_event_types": ["item:hook"]}, "unsupported_event"),
    ({"reply_issue": "unrecognized_code"}, "detail_unavailable"),
    ({"reply_issue": None, "unknown_event_types": ["item:hook"]}, "detail_unavailable"),
])
def test_held_prompt_and_result_share_legacy_diagnosis(monkeypatch, capsys, terminal_fields, issue):
    db, _ = _seed_show(monkeypatch, verified=False, has_reply=False, acked=0, terminal_fields=terminal_fields)
    assert _result(db, PROMPT, "--json") == 3
    assert json.loads(capsys.readouterr().out)["reply_issue"] == issue
    assert _show(db, PROMPT, "--json") == 3
    assert json.loads(capsys.readouterr().out)["reply_issue"] == issue


@pytest.mark.parametrize("fields", [
    {"verified": True, "acked": 0},
    {"verified": True, "has_reply": False},
    {"result_json": '{"reply_complete":0}'},
    {"result_json": '{"reply_complete":"false"}'},
    {"result_json": '{"reply_complete":false,"reply_complete":true}'},
    {"result_json": '{"reply_complete":false,"reply_completeness_version":"4"}'},
    {"result_json": "{}"},
    {"result_json": '{"reply_complete":false'},
    {"certainty": "NOT_STARTED", "terminal_fields": {"reason": "quota_workspace"}},
    {"certainty": "MAY_HAVE_STARTED"},
    {"owner": "fixture-other"},
    {"owner": None},
    {"generation": "old"},
    {"newer_owner": "fixture-other"},
    {"newer_delivery": True},
    {"terminal_fields": {"error": {}}},
    {"terminal_fields": {"partial_response": True}},
    {"terminal_fields": {"reason": "workspace_changed"}},
    {"terminal_fields": {"reason": "workspace_check_unavailable"}},
    {"terminal_fields": {"termination_confirmed": False}},
    {"terminal_fields": {"status": "uncertain"}},
    {"terminal_fields": {"timeout_event": {"kind": "total"}}},
    {"lifecycle_event": "runtime_disconnect"},
])
def test_show_ineligible_attempt_is_unknown(monkeypatch, capsys, fields):
    db, _ = _seed_show(monkeypatch, **({"verified": False} | fields))
    assert _show(db, PROMPT, "--json") == 1
    output = capsys.readouterr()
    assert json.loads(output.out) == {"reason": "unknown_id", "records_returned": 0}
    assert "unknown_id" in output.err


def test_show_verified_attempt_survives_a_newer_unfinished_attempt(monkeypatch, capsys):
    db, _ = _seed_show(monkeypatch, newer_delivery=True)
    assert _show(db, PROMPT, "--json") == 0
    assert json.loads(capsys.readouterr().out)["response_record_id"] == RESPONSE


def test_show_held_reply_id_is_unknown(monkeypatch, capsys):
    db, _ = _seed_show(monkeypatch, verified=False)
    assert _show(db, RESPONSE, "--json") == 1
    assert json.loads(capsys.readouterr().out) == {"reason": "unknown_id", "records_returned": 0}


def test_result_diagnoses_unacknowledged_true_proof_without_claiming_text(monkeypatch, capsys):
    db, _ = _seed_show(monkeypatch, acked=0)
    assert _result(db, PROMPT, "--json") == 3
    assert json.loads(capsys.readouterr().out)["reply_issue"] == "detail_unavailable"
    assert _result(db, PROMPT) == 3
    output = capsys.readouterr()
    assert "Whether reply text was found is unavailable." in output.out
    assert "complete answer" not in output.out + output.err


def test_show_full_recovers_reply_locator(monkeypatch, capsys):
    monkeypatch.setattr("peerhub.extensions.caller.host_id", lambda: "fixture-host")
    stream = "x" * 1024
    db, _ = _seed_show(monkeypatch, stream=stream)
    assert _show(db) == 0
    output = json.loads(capsys.readouterr().out)
    assert (output["stream"], output["response_record_id"], output["response_position"]) == (stream, RESPONSE, 2)


@pytest.mark.parametrize("verified", [True, False])
def test_show_generation_changes_during_read(monkeypatch, capsys, verified):
    db, _ = _seed_show(monkeypatch, verified=verified)
    snapshots = iter(["g1", "g2"])
    monkeypatch.setattr(delivery_reads, "running_workspace_generation", lambda db: next(snapshots))
    assert _show(db) == 1
    assert json.loads(capsys.readouterr().out) == {"reason": "scope_changed", "records_returned": 0}


def test_show_held_exit_is_documented(capsys):
    with pytest.raises(SystemExit) as exc:
        main(["show", "ask", "--help"])
    assert exc.value.code == 0
    assert "exit 3" in " ".join(capsys.readouterr().out.split())
    commands = Path("docs/commands.md").read_text(encoding="utf-8")
    assert "status=held" in commands and "polling" in commands and "exit 3" in commands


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
    assert "Wait for the host job receipt. Notices vary." in guide
    assert "Lost caller? `peerhub diag running` (same store)." in guide
    assert "peerhub batch run <manifest> --batch-id ID --max-parallel n --receipt-only" in guide
    assert "up to 8 tasks" in guide and "Larger batch? Omit --receipt-only" in guide
    assert "Ask --response-out FILE? Read FILE." in guide
    assert "`peerhub result ID --full` uses receipt response_record_id." in guide
    assert "peerhub show" not in guide
    assert "peerhub wait" not in guide and "poll" not in guide
    assert len(guide.replace("\r\n", "\n").encode("utf-8")) <= 1600


@pytest.mark.parametrize("identifier", [PROMPT, RESPONSE, "s@1", "s@2"])
def test_result_verified_aliases_share_the_same_reply(monkeypatch, capsys, identifier):
    db, trace = _seed_show(monkeypatch)
    assert main(["--db", str(db), "result", identifier, "--json"]) == 0
    brief = json.loads(capsys.readouterr().out)
    assert brief == {"prompt_id": PROMPT, "response_record_id": RESPONSE, "locator": "s@2",
                     "status": "verified", "hand_back": "complete answer", "usage": None}
    assert main(["--db", str(db), "result", "--full", identifier, "--json"]) == 0
    full = json.loads(capsys.readouterr().out)
    assert full == {**brief, "response": "complete answer"}
    assert not any(statement.startswith(("UPDATE", "INSERT", "DELETE")) for statement in trace)


@pytest.mark.parametrize("identifier", ["rec-000000000003", "s@3", "s@9223372036854775808", "s@²", "s@0"])
def test_result_rejects_unverified_or_malformed_alias_without_leak(monkeypatch, capsys, identifier):
    db, _ = _seed_show(monkeypatch)
    assert main(["--db", str(db), "result", identifier, "--full", "--json"]) == 1
    output = capsys.readouterr()
    assert json.loads(output.out) == {"reason": "unknown_id", "records_returned": 0}
    assert "private prompt" not in output.err and "unlinked answer" not in output.err


@pytest.mark.parametrize("owner,generation,verified", [
    ("fixture-other", "g1", True), ("fixture-reader", "old", True), ("fixture-reader", "g1", False),
])
def test_result_proof_rejects_foreign_generation_or_unverified_reply(monkeypatch, capsys, owner, generation, verified):
    db, _ = _seed_show(monkeypatch, owner=owner, generation=generation, verified=verified)
    assert main(["--db", str(db), "result", RESPONSE, "--full", "--json"]) == 1
    assert json.loads(capsys.readouterr().out) == {"reason": "unknown_id", "records_returned": 0}


def test_result_prints_terminal_safe_text_and_preserves_json(monkeypatch, capsys):
    reply = "\x1b[31mfirst\x1b[0m\nsecond"
    db, _ = _seed_show(monkeypatch, reply=reply)
    assert main(["--db", str(db), "result", PROMPT, "--full"]) == 0
    printed = capsys.readouterr().out
    assert "\x1b" not in printed and "first\nsecond" in printed
    assert main(["--db", str(db), "result", PROMPT, "--full", "--json"]) == 0
    assert json.loads(capsys.readouterr().out)["response"] == reply


def test_result_reuses_the_same_durable_attempt_meter_for_each_alias(monkeypatch, capsys):
    db, _ = _seed_show(monkeypatch, phase="work")
    for identifier in (PROMPT, RESPONSE, "s@1", "s@2"):
        assert main(["--db", str(db), "result", identifier, "--json"]) == 0
        assert json.loads(capsys.readouterr().out)["usage"] == {
            "phase": "work", "delivery_id": "d", "attempt": 1,
            "meter": {"input_tokens": 20, "cached_input_tokens": 0, "uncached_input_tokens": 20,
                      "output_tokens": 4},
        }


def test_result_keeps_verified_reply_when_the_optional_meter_is_malformed(monkeypatch, capsys):
    db, _ = _seed_show(monkeypatch, phase="work", malformed_usage=True)
    assert main(["--db", str(db), "result", PROMPT, "--full", "--json"]) == 0
    fields = json.loads(capsys.readouterr().out)
    assert fields["response"] == "complete answer"
    assert fields["usage"]["delivery_id"] == "d"
    assert set(fields["usage"]["meter"].values()) == {None}


@pytest.mark.parametrize("complete", [True, False], ids=["complete", "partial"])
def test_held_result_projects_only_saved_comparison(monkeypatch, capsys, complete):
    from peerhub.extensions import workspace_changes

    def unexpected(*args, **kwargs):
        pytest.fail("result started a provider or captured the current workspace")

    monkeypatch.setattr(ask, "build_ask_target", unexpected)
    monkeypatch.setattr(workspace_changes, "snapshot", unexpected)
    paths = [f"file-{n:02}.txt" for n in range(20)]
    db, _ = _seed_show(monkeypatch, verified=False, comparison={"comparison_complete": complete,
                       "changed_count": 85 if complete else None, "changed_count_lower_bound": 85,
                       "paths": paths, "paths_omitted": 65})
    assert _result(db, PROMPT, "--json", "--full") == 3
    saved = json.loads(capsys.readouterr().out)
    assert saved["status"] == "held" and "response" not in saved
    evidence = saved["workspace_comparison"]
    assert evidence["changed_count"] == (85 if complete else None)
    assert evidence["paths"] == paths and evidence["paths_omitted"] == 65
    assert evidence["changed_count_lower_bound"] == 85
    assert _result(db, PROMPT) == 3
    rendered = capsys.readouterr().out
    assert "85 changed paths (65 paths omitted). Inspect the workspace." in rendered
    assert ("at least 85" in rendered) is not complete
    assert "complete answer" not in rendered
    assert _result(db, RESPONSE, "--json", "--full") == 1
    assert json.loads(capsys.readouterr().out) == {"reason": "unknown_id", "records_returned": 0}


def test_interrupted_comparison_stays_unknown_on_result_replay(monkeypatch, capsys):
    from peerhub.extensions import workspace_changes

    db, _ = _seed_show(monkeypatch, verified=False, comparison={})
    def replay():
        return _result(db, PROMPT, "--json", "--full")

    assert replay() == 3
    first = json.loads(capsys.readouterr().out)
    assert first["workspace_comparison"] == {"status": "unknown", "reason": "interrupted_or_unproven", "changed_count": None}

    def unexpected(*args, **kwargs):
        pytest.fail("replay started a provider or captured the later writer's edits")

    monkeypatch.setattr(ask, "build_ask_target", unexpected)
    monkeypatch.setattr(workspace_changes, "snapshot", unexpected)
    assert replay() == 3
    assert json.loads(capsys.readouterr().out) == first


def test_held_run_comparison_uses_receipt_delivery_even_after_retry(monkeypatch, capsys, tmp_path):
    run_id = _seed_run(tmp_path / "core.db", "held")
    _update_run(tmp_path, run_id, receipt_ref="bridge:1")
    db, _ = _seed_show(monkeypatch, verified=False, newer_delivery=True, tmp_path=tmp_path,
                       run_request_key=request_key(run_id),
                       comparison={"comparison_complete": True, "changed_count": 1, "changed_count_lower_bound": 1,
                                   "paths": ["changed.txt"], "paths_omitted": 0})
    assert _result(db, PROMPT, "--json", "--full") == 3
    assert "workspace_comparison" not in json.loads(capsys.readouterr().out)
    assert _result(db, run_id, "--json", "--full") == 3
    held = json.loads(capsys.readouterr().out)
    assert held["locator"] == "s@1" and held["workspace_comparison"]["changed_count"] == 1
    assert "response" not in held


RUN = "run"  # replaced by the run ID the real RunStore returns
RUN_INTENT = json.dumps({"peer": "cx", "prompt": "private prompt"})


def _seed_run(db, state="completed", *, caller="fixture-reader", generation="g1", receipt="bridge:1", invocation=None, intent=RUN_INTENT):
    """Drive a real RunStore beside core.db through its public lifecycle."""
    scope = run_worker.RunScope(caller, generation)
    with closing(sqlite3.connect(db.parent / "runs.db")) as conn:
        store = run_worker.RunStore(conn)
        run_id = store.submit(scope, "request-1", "s", intent)
        if state != "pending":
            claim = store.claim(scope, run_id)
            assert claim is not None
            if state != "claimed" or invocation is not None:
                invocation = 1 if invocation is None else invocation
                assert store.reserve_invocation(claim, invocation)
                if state == "completed":
                    assert store.complete(claim, invocation, receipt)
                elif state == "held":
                    assert store.recover(claim)
    return run_id


def _result(db, identifier, *flags):
    return main(["--db", str(db), "result", identifier, *flags])


@pytest.fixture
def result_owner(monkeypatch):
    monkeypatch.setenv("PEERHUB_OWNER", "fixture-reader")
    monkeypatch.delenv("CLAUDE_CODE_SESSION_ID", raising=False)
    monkeypatch.delenv("CODEX_THREAD_ID", raising=False)


@pytest.mark.parametrize("identifier", [PROMPT, "s@1"])
def test_result_reports_stored_worker_failure(monkeypatch, capsys, identifier):
    error = "\x1b[31mContent filter stopped the worker.\x1b[0m\r\n" + "x" * 250
    db, _ = _seed_show(monkeypatch, has_reply=False, acked=0, certainty="STARTED",
                       result_json="null", failure_evidence=(
                           ("runtime_error", dict(reason="worker_exit_error", error=error)),
                           ("processes_dead", {"reason": "processes_dead"}),
                       ))
    bounded = "Content filter stopped the worker. " + "x" * 162 + "..."
    assert len(bounded) == 200
    assert _result(db, identifier, "--json") == 3
    result = json.loads(capsys.readouterr().out)
    assert result["certainty"] == "started"
    assert result["reason"] == "worker_exit_error" and result["error"] == bounded
    assert "peerhub diag running" in result["next_action"]
    assert _result(db, identifier) == 3
    output = capsys.readouterr().out
    assert "worker_exit_error" in output and bounded in output and "started" in output
    assert "\x1b" not in output and "peerhub diag running" in output


@pytest.mark.parametrize("scenario,state,certainty,invocation,session,owner", [
    ("worker-failure", "held", "STARTED", 1, None, "fixture-reader"),
    ("uncertain", "held", "MAY_HAVE_STARTED", 1, None, "fixture-reader"),
    ("never-invoked", "held", "NOT_STARTED", 0, None, "fixture-reader"),
    ("other-owner-drained", "completed", "STARTED", 1, "shared-session", "fixture-worker"),
])
def test_result_run_keeps_main_payload(monkeypatch, capsys, tmp_path, scenario, state, certainty, invocation,
                                       session, owner):
    run_id = _seed_run(tmp_path / "core.db", state, caller=session or "fixture-reader", invocation=invocation)
    evidence = {
        "worker-failure": (("runtime_error", {"reason": "worker_exit_error", "error": "Worker failed"}),),
        "uncertain": (("start_uncertain", {"error": "Start unconfirmed"}),),
        "never-invoked": (),
        "other-owner-drained": (("runtime_error", {"reason": "worker_exit_error", "error": "Private detail"}),),
    }
    db, _ = _seed_show(monkeypatch, tmp_path=tmp_path, owner=owner, session=session, has_reply=False, acked=0,
                       certainty=certainty, result_json="null", failure_evidence=evidence[scenario],
                       run_request_key=request_key(run_id) if invocation else None)
    if session:
        monkeypatch.setenv("CLAUDE_CODE_SESSION_ID", session)
        monkeypatch.setenv("PEERHUB_OWNER", owner)
    # These are the two held payloads from origin/main.
    expected = ({"prompt_id": PROMPT, "locator": "s@1", "status": "held", "verification": "unverified",
                 "reply_issue": "detail_unavailable"} if state == "completed" else
                {"run_id": run_id, "stream": "s", "locator": run_id, "status": "held",
                 "state": state, "verification": "unverified"})
    assert _result(db, run_id, "--json") == 3
    output = capsys.readouterr()
    assert json.loads(output.out) == expected and output.err == ""
    assert _result(db, run_id) == 3
    output = capsys.readouterr()
    assert output.out.splitlines() == (
        ["held unverified s@1", "No complete reply was verified. The specific cause is unavailable. "
         "Whether reply text was found is unavailable."] if state == "completed" else
        [f"held {state} {run_id} stream s"])
    assert output.err == ""
    if session:
        monkeypatch.setenv("PEERHUB_OWNER", "fixture-reader")
        assert _result(db, run_id, "--json") == 3
        assert json.loads(capsys.readouterr().out) == {
            "run_id": run_id, "stream": "s", "locator": run_id, "status": "held",
            "state": state, "verification": "unverified",
        }


@pytest.mark.parametrize("by_position", [False, True])
def test_result_certainty_includes_attempt_before_failed_retry(capsys, tmp_path, result_owner, by_position):
    db = tmp_path / "core.db"
    first = own_prompt.failed_retry(db, FakeRuntimeTarget())
    identifier = "s@1" if by_position else first["record_id"]
    assert _result(db, identifier, "--json") == 3
    result = json.loads(capsys.readouterr().out)
    assert (result["certainty"], result["error"]) == ("unknown", "missing executable")


@pytest.mark.parametrize("prior_owner", [None, "fixture-reader", "fixture-other"])
def test_result_open_invocation_hides_earlier_error(monkeypatch, capsys, tmp_path, result_owner, prior_owner):
    db = tmp_path / "core.db"
    runtime = FakeRuntimeTarget()
    if prior_owner is not None:
        with monkeypatch.context() as patch:
            patch.setenv("PEERHUB_OWNER", prior_owner)
            own_prompt.failed_a(db, runtime)

    def stop_during_invoke():
        raise CrashInjected("open invocation")

    runtime.script_deliver(("call", stop_during_invoke))
    with pytest.raises(CrashInjected):
        own_prompt.send(db, "A", runtime=runtime)
    assert own_prompt.attempts_of_a(db) == [(1, "NOT_STARTED", 0)]
    assert own_prompt.rows(db, "SELECT invocation_no FROM bridge_invocations ORDER BY invocation_no") == (
        [(1,), (2,)] if prior_owner is not None else [(1,)])
    assert own_prompt.rows(db, "SELECT invocation_no FROM bridge_invocation_resolutions") == ([(1,)] if prior_owner is not None else [])
    assert _result(db, own_prompt.record(db, "A"), "--json") == 3
    result = json.loads(capsys.readouterr().out)
    assert (result["certainty"], result["reason"], result["error"]) == ("unknown", None, None)


@pytest.mark.parametrize("cancel", [False, True])
def test_result_closure_supersedes_launch_failure(capsys, tmp_path, result_owner, cancel):
    db = tmp_path / "core.db"
    runtime = FakeRuntimeTarget()
    first = own_prompt.failed_a(db, runtime)
    if cancel:
        own_prompt.append(db, "control.cancel", "cancel")
    assert own_prompt.send(db, "B", runtime=runtime)["status"] == "delivered"
    assert _result(db, first["record_id"], "--json") == 3
    result = json.loads(capsys.readouterr().out)
    reason = "cancelled_before_invoke" if cancel else "request_superseded"
    assert (result["certainty"], result["reason"], result["error"]) == ("not_started", reason, None)


@pytest.mark.parametrize("settled", [False, True])
def test_result_reports_refusal_message(monkeypatch, capsys, tmp_path, result_owner, settled):
    db = tmp_path / "core.db"
    message = "\x1b[31mProvider declined.\x1b[0m\r\n" + "x" * 250
    runtime = FakeRuntimeTarget().script_deliver(("started", "exec"), ("refusal", {
        "outcome": "NOT_EXECUTED", "reason": "auth_failure", "message": message,
    }))
    if settled:
        assert own_prompt.send(db, "A", runtime=runtime)["status"] == "not_executed"
    else:
        original_fire = Bridge._fire

        def stop_after_refusal(self, point):
            if point == "bridge.after_refusal_evidence":
                raise CrashInjected(point)
            return original_fire(self, point)

        with monkeypatch.context() as patch, pytest.raises(CrashInjected):
            patch.setattr(Bridge, "_fire", stop_after_refusal)
            own_prompt.send(db, "A", runtime=runtime)
    assert bool(own_prompt.rows(db, "SELECT acked FROM bridge_deliveries")[0][0]) == settled
    assert _result(db, own_prompt.record(db, "A"), "--json") == 3
    result = json.loads(capsys.readouterr().out)
    assert (result["certainty"], result["reason"], result["error"]) == (
        "started", "auth_failure", "Provider declined. " + "x" * 178 + "...")


def test_result_foreign_attempt_only_increases_uncertainty(monkeypatch, capsys, tmp_path, result_owner):
    db = tmp_path / "core.db"
    runtime = FakeRuntimeTarget()
    with monkeypatch.context() as patch:
        patch.setenv("PEERHUB_OWNER", "fixture-other")
        runtime.script_deliver(("timeout", 5, None, "Private attempt detail"))
        first = own_prompt.send(db, "A", runtime=runtime)
        assert first["status"] == "uncertain"
        own_prompt.reconcile(db, first)

    own_prompt.failed_a(db, runtime)
    assert own_prompt.attempts_of_a(db) == [(1, "MAY_HAVE_STARTED", 0), (2, "NOT_STARTED", 0)]
    for identifier in (first["record_id"], "s@1"):
        assert _result(db, identifier, "--json") == 3
        output = capsys.readouterr()
        result = json.loads(output.out)
        assert (result["certainty"], result["reason"], result["error"]) == ("unknown", None, "missing executable")
        assert "peerhub explain ask_uncertain" in result["next_action"]
        assert "Private attempt detail" not in output.out + output.err


@pytest.mark.parametrize(("certainty", "expected", "evidence", "error"), [
    ("NOT_STARTED", "not_started", (("prespawn_failure", {"error": "Launch unavailable"}),), "Launch unavailable"),
    ("MAY_HAVE_STARTED", "unknown", (), None),
])
def test_result_distinguishes_certainty_from_missing_reason(monkeypatch, capsys, certainty, expected, evidence, error):
    db, _ = _seed_show(monkeypatch, has_reply=False, acked=0, certainty=certainty, result_json="null",
                       failure_evidence=evidence)
    assert _result(db, PROMPT, "--json") == 3
    result = json.loads(capsys.readouterr().out)
    assert (result["certainty"], result["reason"], result["error"]) == (expected, None, error)
    assert _result(db, PROMPT) == 3
    output = capsys.readouterr().out
    assert "No reason recorded" in output
    assert (error or "No error text recorded") in output


def test_result_keeps_failure_evidence_within_caller_scope(monkeypatch, capsys):
    db, _ = _seed_show(monkeypatch, owner="fixture-other", verified=False, certainty="STARTED",
                       failure_evidence=(("runtime_error", {"reason": "worker_exit_error", "error": "Private detail"}),))
    for identifier in (PROMPT, "rec-000000000099"):
        assert _result(db, identifier, "--json") == 1
        output = capsys.readouterr()
        assert json.loads(output.out) == {"reason": "unknown_id", "records_returned": 0}
        assert "another caller" in output.err and "earlier session" in output.err
        assert "Private detail" not in output.err
        if identifier == PROMPT:
            foreign = output
        else:
            assert output == foreign


def test_result_owner_takes_precedence_over_session(monkeypatch, capsys):
    db, _ = _seed_show(monkeypatch, session="session-original")
    monkeypatch.setenv("CLAUDE_CODE_SESSION_ID", "session-restarted")
    assert _result(db, PROMPT, "--full", "--json") == 0
    output = json.loads(capsys.readouterr().out)
    assert output["response"] == "complete answer" and "certainty" not in output
    monkeypatch.setenv("CLAUDE_CODE_SESSION_ID", "session-original")
    monkeypatch.setenv("PEERHUB_OWNER", "fixture-other")
    assert _result(db, PROMPT, "--full", "--json") == 1
    assert json.loads(capsys.readouterr().out) == {"reason": "unknown_id", "records_returned": 0}


@pytest.mark.parametrize("identifier", [PROMPT, RESPONSE, "s@2", RUN])
def test_result_run_id_matches_the_other_identifiers(monkeypatch, capsys, tmp_path, identifier):
    run_id = _seed_run(tmp_path / "core.db")
    db, trace = _seed_show(monkeypatch, phase="work", tmp_path=tmp_path, run_request_key=request_key(run_id))
    assert _result(db, run_id if identifier == RUN else identifier, "--full", "--json") == 0
    fields = json.loads(capsys.readouterr().out)
    assert fields == {"prompt_id": PROMPT, "response_record_id": RESPONSE, "locator": "s@2", "status": "verified",
                      "hand_back": "complete answer", "response": "complete answer", "usage": {
                          "phase": "work", "delivery_id": "d", "attempt": 1,
                          "meter": {"input_tokens": 20, "cached_input_tokens": 0, "uncached_input_tokens": 20,
                                    "output_tokens": 4}}}
    assert not any(statement.startswith(("UPDATE", "INSERT", "DELETE")) for statement in trace)


@pytest.mark.parametrize("run_scope", [("fixture-other", "g1"), ("fixture-reader", "old")])
def test_result_foreign_run_is_unknown(monkeypatch, capsys, tmp_path, run_scope):
    db, _ = _seed_show(monkeypatch, tmp_path=tmp_path)
    run_id = _seed_run(db, caller=run_scope[0], generation=run_scope[1])
    assert _result(db, run_id, "--full", "--json") == 1
    foreign = capsys.readouterr()
    assert _result(db, "0" * 32, "--full", "--json") == 1
    assert capsys.readouterr() == foreign
    assert foreign.err == ("[unknown_id] no prompt, reply, STREAM@POSITION or run matches this ID; "
                           "next: peerhub explain unknown_id\n")
    assert "complete answer" not in foreign.out + foreign.err


@pytest.mark.parametrize("identifier", [PROMPT, RESPONSE, "s@2"])
def test_result_foreign_reply_indistinguishable_from_unknown(monkeypatch, capsys, tmp_path, identifier):
    db, _ = _seed_show(monkeypatch, owner="fixture-other", tmp_path=tmp_path)
    _seed_run(db)
    assert _result(db, identifier, "--json") == 1
    foreign = capsys.readouterr()
    assert _result(db, "rec-000000000099", "--json") == 1
    assert capsys.readouterr() == foreign


def test_result_run_id_without_run_store_is_unknown(monkeypatch, capsys, tmp_path):
    db, _ = _seed_show(monkeypatch, tmp_path=tmp_path)
    assert _result(db, "0" * 32, "--json") == 1
    assert json.loads(capsys.readouterr().out) == {"reason": "unknown_id", "records_returned": 0}
    assert not (tmp_path / "runs.db").exists()


@pytest.mark.parametrize("state,receipt,owner", [
    ("claimed", "bridge:1", "fixture-reader"), ("held", "bridge:1", "fixture-reader"),
    ("completed", "bridge:99", "fixture-reader"), ("completed", "receipt:1", "fixture-reader"),
    ("completed", "bridge:01", "fixture-reader"), ("completed", "bridge:1", "fixture-other"),
])
def test_result_unsettled_or_unproven_run_holds_its_locator(monkeypatch, capsys, tmp_path, state, receipt, owner):
    run_id = _seed_run(tmp_path / "core.db", state, receipt=receipt)
    db, _ = _seed_show(monkeypatch, owner=owner, tmp_path=tmp_path, run_request_key=request_key(run_id))
    assert _result(db, run_id, "--full", "--json") == 3
    assert json.loads(capsys.readouterr().out) == {
        "run_id": run_id, "stream": "s", "locator": run_id, "status": "held",
        "state": state, "verification": "unverified"}
    assert _result(db, run_id, "--full") == 3
    printed = capsys.readouterr().out
    assert printed.splitlines() == [f"held {state} {run_id} stream s"]


def test_result_pending_run_submitted_by_cli_holds_its_locator(monkeypatch, capsys, tmp_path):
    db, _ = _seed_show(monkeypatch, tmp_path=tmp_path)
    (tmp_path / "workspace.generation").write_text("g1\n", encoding="utf-8")
    monkeypatch.setenv(run_worker.ENABLE_ENV, "1")
    assert main(["--db", str(db), "run", "submit", "s", "--request-key", "k", "--ask-json", "{}"]) == 0
    run_id = capsys.readouterr().out.strip()
    assert _result(db, run_id, "--json") == 3
    assert json.loads(capsys.readouterr().out) == {"run_id": run_id, "stream": "s", "locator": run_id,
                                                 "status": "held", "state": "pending", "verification": "unverified"}


@pytest.mark.parametrize("kwargs", [{"verified": False}, {"acked": 0}])
@pytest.mark.parametrize("identifier", [PROMPT, "s@1", RUN])
def test_result_holds_partial_or_unacknowledged_reply_without_content(monkeypatch, capsys, tmp_path, kwargs,
                                                                      identifier):
    run_id = _seed_run(tmp_path / "core.db")
    db, _ = _seed_show(monkeypatch, tmp_path=tmp_path, run_request_key=request_key(run_id), **kwargs)
    identifier = run_id if identifier == RUN else identifier
    assert _result(db, identifier, "--full", "--json") == 3
    expected = {"prompt_id": PROMPT, "locator": "s@1", "status": "held", "verification": "unverified",
                "reply_issue": "detail_unavailable"}
    if identifier in (PROMPT, "s@1"):
        expected.update(certainty="started", reason=None, error=None, next_action=None)
    assert json.loads(capsys.readouterr().out) == expected
    assert _result(db, identifier, "--full") == 3
    assert "complete answer" not in capsys.readouterr().out
    assert _result(db, RESPONSE, "--full", "--json") == 1


@pytest.mark.parametrize("phase,malformed,usage", [
    ("work", False, "input=20 cached=0 output=4"),
    ("work", True, "input=unknown cached=unknown output=unknown"),
    (None, False, "input=unknown cached=unknown output=unknown"),
])
@pytest.mark.parametrize("identifier", [PROMPT, RUN])
def test_short_result_keeps_reported_usage_and_unknowns(monkeypatch, capsys, tmp_path, phase, malformed, usage,
                                                        identifier):
    run_id = _seed_run(tmp_path / "core.db")
    db, _ = _seed_show(monkeypatch, phase=phase, malformed_usage=malformed, tmp_path=tmp_path,
                       run_request_key=request_key(run_id))
    identifier = run_id if identifier == RUN else identifier
    assert _result(db, identifier) == 0
    assert capsys.readouterr().out.splitlines() == [f"verified s@2 prompt {PROMPT} {usage}", "complete answer"]

def _update_run(folder, run_id, **fields):
    assignments = ", ".join(f"{column}=?" for column in fields)
    with closing(sqlite3.connect(folder / "runs.db")) as conn, conn:
        conn.execute(f"UPDATE runs SET {assignments} WHERE run_id=?", (*fields.values(), run_id))


def _assert_sparse_run_hold(db, run_id, capsys):
    assert _result(db, run_id, "--full", "--json") == 3
    output = capsys.readouterr()
    assert json.loads(output.out) == {"run_id": run_id, "stream": "s", "locator": run_id, "status": "held",
                                      "state": "completed", "verification": "unverified"}
    assert output.err == ""
    assert _result(db, run_id, "--full") == 3
    assert capsys.readouterr() == (f"held completed {run_id} stream s\n", "")


def _another_verified_turn(conn):
    other_prompt, other_reply = "rec-000000000004", "rec-000000000005"
    conn.execute(
        "INSERT INTO records(record_id,stream_id,author_peer_id,position,kind,body_json,reply_to,"
        "metadata_json,targets_json,idempotency_key,payload_digest,created_at,appended_at) "
        "SELECT ?,stream_id,author_peer_id,4,kind,body_json,NULL,metadata_json,targets_json,'ask:other','','','' "
        "FROM records WHERE record_id=?", (other_prompt, PROMPT),
    )
    conn.execute(
        "INSERT INTO records(record_id,stream_id,author_peer_id,position,kind,body_json,reply_to,"
        "metadata_json,idempotency_key,payload_digest,created_at,appended_at) "
        "SELECT ?,stream_id,author_peer_id,5,kind,?, ?,json_set(metadata_json,'$.delivery_id','other'),?,'','','' "
        "FROM records WHERE record_id=?",
        (other_reply, json.dumps("another answer"), other_prompt, other_reply, RESPONSE),
    )
    conn.execute(
        "INSERT INTO bridge_deliveries(delivery_id,seq,stream_id,peer_id,record_id,record_position,"
        "attempt,certainty,claim_generation,execution_id,result_json,response_record_id,acked) "
        "SELECT 'other',2,stream_id,peer_id,?,4,1,certainty,1,execution_id,"
        "json_set(result_json,'$.response','another answer'),?,acked FROM bridge_deliveries WHERE delivery_id='d'",
        (other_prompt, other_reply),
    )
    conn.execute(
        "INSERT INTO bridge_evidence(delivery_id,stream_id,peer_id,kind,detail) "
        "SELECT 'other',stream_id,peer_id,kind,detail FROM bridge_evidence WHERE delivery_id='d' AND kind='caller'"
    )
    conn.execute("INSERT INTO bridge_invocations VALUES ('other',1,'s','cx',1,NULL,NULL)")


def test_result_run_rejects_another_verified_same_stream_receipt(monkeypatch, capsys, tmp_path):
    run_id = _seed_run(tmp_path / "core.db")
    db, _ = _seed_show(monkeypatch, tmp_path=tmp_path, run_request_key=request_key(run_id),
                       mutate_bridge=_another_verified_turn)
    assert _result(db, run_id, "--full", "--json") == 0
    assert json.loads(capsys.readouterr().out)["response"] == "complete answer"
    assert _result(db, "s@4", "--full", "--json") == 0
    assert json.loads(capsys.readouterr().out)["response"] == "another answer"
    _update_run(tmp_path, run_id, receipt_ref="bridge:2")
    _assert_sparse_run_hold(db, run_id, capsys)


@pytest.mark.parametrize("case,reservation", [
    ("missing", None), ("sentinel", 0), ("malformed", "invalid"), ("out-of-range", 2**63 * 1.0),
    ("stale", 1), ("unknown", 42), ("wrong-delivery", 2), ("reused", 2),
])
def test_result_run_requires_its_reserved_invocation(monkeypatch, capsys, tmp_path, case, reservation):
    run_id = _seed_run(tmp_path / "core.db")

    def mutate(conn):
        if case == "stale":
            conn.execute("INSERT INTO bridge_invocations VALUES ('d',2,'s','cx',1,NULL,NULL)")
        if case in ("wrong-delivery", "reused"):
            _another_verified_turn(conn)

    db, _ = _seed_show(monkeypatch, tmp_path=tmp_path, run_request_key=request_key(run_id), mutate_bridge=mutate)
    fields = {"invocation_id": reservation}
    if case == "reused":
        fields["receipt_ref"] = "bridge:2"
    _update_run(tmp_path, run_id, **fields)
    _assert_sparse_run_hold(db, run_id, capsys)


@pytest.mark.parametrize("case", ["key", "peer", "prompt", "malformed", "shape", "digest", "missing", "normalized"])
def test_result_run_requires_generated_key_and_committed_intent(monkeypatch, capsys, tmp_path, case):
    committed = "private\nprompt\nend"
    intents = {"peer": {"peer": "other", "prompt": committed},
               "prompt": {"peer": "cx", "prompt": "different"},
               "shape": {"peer": "cx", "prompt": committed, "unrecognized": True}}
    normalized = {"peer": "cx", "prompt": "\ufeffprivate\r\nprompt\rend"}
    run_id = _seed_run(tmp_path / "core.db", intent=json.dumps(intents.get(case, normalized)))
    db, _ = _seed_show(monkeypatch, tmp_path=tmp_path, committed_prompt=committed,
                       run_request_key="ask:other" if case == "key" else request_key(run_id))
    if case == "normalized":
        assert _result(db, run_id, "--full", "--json") == 0
        assert json.loads(capsys.readouterr().out)["response"] == "complete answer"
        # The same retained turn must still hold if the submitted prompt differs after normalization.
        _update_run(tmp_path, run_id, ask_json=json.dumps({**normalized, "prompt": "\ufeffprivate\r\nprompt"}),
                    ask_digest=None)
    elif case == "malformed":
        _update_run(tmp_path, run_id, ask_json="{", ask_digest=None)
    elif case == "missing":
        with closing(sqlite3.connect(tmp_path / "runs.db")) as conn, conn:
            conn.execute("UPDATE runs SET ask_json=X'' WHERE run_id=?", (run_id,))
    elif case == "digest":
        _update_run(tmp_path, run_id, ask_digest="wrong digest")
    _assert_sparse_run_hold(db, run_id, capsys)


@pytest.mark.parametrize("mutation", [
    "UPDATE bridge_invocations SET stream_id='other'",
    "UPDATE bridge_invocations SET peer_id='other'",
    "UPDATE bridge_deliveries SET peer_id='other'",
    "UPDATE records SET targets_json='[\"cx\",\"other\"]' WHERE kind='prompt'",
    "UPDATE records SET targets_json='{' WHERE kind='prompt'",
    "UPDATE records SET body_json='{' WHERE kind='prompt'",
])
def test_result_run_binding_failure_discloses_only_run_hold(monkeypatch, capsys, tmp_path, mutation):
    run_id = _seed_run(tmp_path / "core.db")

    def mutate(conn):
        conn.execute("DROP TRIGGER records_immutable_update")
        conn.execute(mutation)

    db, _ = _seed_show(monkeypatch, tmp_path=tmp_path, phase="work", run_request_key=request_key(run_id),
                       failure_evidence=(("runtime_error", {"error": "private error"}),),
                       comparison={"comparison_complete": True, "changed_count": 1, "changed_count_lower_bound": 1,
                                   "paths": ["private.txt"], "paths_omitted": 0},
                       mutate_bridge=mutate)
    _assert_sparse_run_hold(db, run_id, capsys)


def test_result_run_binding_keeps_reads_side_effect_free(monkeypatch, capsys, tmp_path):
    run_id = _seed_run(tmp_path / "core.db")
    db, trace = _seed_show(monkeypatch, tmp_path=tmp_path, run_request_key=request_key(run_id))
    runs = tmp_path / "runs.db"
    with closing(sqlite3.connect(runs)) as conn, conn:
        conn.execute("ALTER TABLE runs DROP COLUMN ask_digest")
    before = {path.name: path.read_bytes() for path in tmp_path.iterdir()}
    assert _result(db, run_id, "--full", "--json") == 0
    assert json.loads(capsys.readouterr().out)["response"] == "complete answer"
    generations = iter(("g1", "g2"))
    with monkeypatch.context() as patch:
        patch.setattr(delivery_reads, "running_workspace_generation", lambda db: next(generations))
        assert _result(db, run_id, "--full", "--json") == 1
        output = capsys.readouterr()
        assert json.loads(output.out) == {"reason": "scope_changed", "records_returned": 0}
        assert "[scope_changed]" in output.err
    assert {path.name: path.read_bytes() for path in tmp_path.iterdir()} == before
    assert not any(statement.startswith(("UPDATE", "INSERT", "DELETE")) for statement in trace)

    # A historical row still needs to match its committed prompt.
    _update_run(tmp_path, run_id, ask_json=json.dumps({"peer": "cx", "prompt": "different"}))
    _assert_sparse_run_hold(db, run_id, capsys)
    assert _result(db, "0" * 32, "--json") == 1
    capsys.readouterr()
    runs.unlink()
    assert _result(db, run_id, "--json") == 1
    assert json.loads(capsys.readouterr().out) == {"reason": "unknown_id", "records_returned": 0}
    assert not runs.exists()
