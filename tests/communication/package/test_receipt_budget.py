"""Offline pins for the B18 single-result receipt and implementer hand-back."""
from __future__ import annotations

import json
import shlex
import sqlite3
import sys
from contextlib import closing
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from peerhub._reply_completeness import reply_evidence
from peerhub.cli import ask_receipts
from peerhub.cli.app import build_parser, main
from peerhub.cli.ask_receipts import emit_receipt
from peerhub.core.migrations import get_migration_registry
from peerhub.extensions import ask, bridge_schema
from peerhub.extensions.adapters import CliRuntimeTarget, ag
from peerhub.extensions.adapters.event_parser import MAX_EVENT_BYTES, IncrementalEventParser
from peerhub.extensions.adapters.process import BoundedProcess, ProcessResult
from peerhub.extensions.adapters.telemetry import parse_provider_usage
from peerhub.extensions.ask_budgets import read_phase_usage
from peerhub.extensions.runtime_contract import RuntimeTargetError
from peerhub.extensions.usage_normalization import validate_provider_usage
from tests.communication.e2e.test_wait_job_views import PROMPT, RESPONSE, _seed_show, _show


SUCCESS = b'{"batch_id":null,"rows":[{"task_id":null,"status":"delivered","scope":"not_requested","verdict":null,"score":null,"report":null,"inspect":false,"stream":"s","response_record_id":"rec-000000000002","response_position":2,"evidence_ref":"rec-000000000001"}]}\n'
FAILURE = b'{"batch_id":null,"rows":[{"task_id":null,"status":"error","scope":"not_requested","verdict":null,"score":null,"report":null,"inspect":true,"stream":null,"response_record_id":null,"response_position":null,"reason":"quota_blocked","evidence_ref":null,"next_action":"check_quota"}]}\n'
LOCATOR_OVERFLOW = b'{"batch_id":null,"rows":[{"task_id":null,"status":"delivered","scope":"not_requested","verdict":null,"score":null,"report":null,"inspect":true,"stream":null,"response_record_id":null,"response_position":null,"evidence_ref":"rec-000000000001","next_action":"fetch"}]}\n'
ROOT = Path(__file__).resolve().parents[3]

FAKE_WORKER = """
import json, os, sys
user = json.loads(os.environ['FIXTURE_USER_SETTINGS'])
project = json.loads(os.environ['FIXTURE_PROJECT_SETTINGS'])
settings = user | project
assert settings['write_guard'] and settings['skill'] == 'fixture-skill'
assert settings['connector'] == 'deferred'
if settings['merge']:
    os.dup2(sys.stdout.fileno(), sys.stderr.fileno())
print(settings['startup_hook'], file=sys.stderr, flush=True)
print(json.dumps({'response': 'é' * settings['size'], 'conversation_id': 'fake-session'}, ensure_ascii=False), flush=True)
"""


def _result(**changes):
    return dict(
        dict(status="delivered", certainty="TERMINAL", record_id=PROMPT, requested_record_id=PROMPT,
             response_record_id=RESPONSE, response_position=2, stream_id="s", response="OK",
             **reply_evidence(terminal=True, answer_loss=False)),
        **changes,
    )


def _render(capsysbinary, result, rc=0, *options):
    args = build_parser().parse_args(["ask", "cx", "fixture", "--receipt-only", *options])
    assert emit_receipt(args, result, rc) == rc
    captured = capsysbinary.readouterr()
    assert captured.err == b""
    return captured.out


def _review_at_size(size):
    model = json.loads(SUCCESS)
    row, = model["rows"]
    suffix = 'é\n"\\'
    row.update(verdict="AGREE", score=90, report=suffix)
    initial = json.dumps(model, ensure_ascii=True, separators=(",", ":")).encode("utf-8") + b"\n"
    report = "x" * (size - len(initial)) + suffix
    return report, f"VERDICT: AGREE\nSCORE: 90/100\nREPORT\n{report}\nEND REPORT\n"


def _seed(monkeypatch, **options):
    monkeypatch.setattr("peerhub.extensions.caller.host_id", lambda: "fixture-host")
    return _seed_show(monkeypatch, **options)


def test_golden_success(capsysbinary):
    assert len(SUCCESS) == 256
    assert _render(capsysbinary, _result()) == SUCCESS


def test_golden_failure(capsysbinary):
    assert len(FAILURE) == 280
    assert _render(capsysbinary, {"status": "error", "reason": "quota_blocked"}, 2) == FAILURE


def test_golden_locator_overflow(monkeypatch, capsysbinary):
    stream = "x" * 1024
    db, _ = _seed(monkeypatch, stream=stream)
    assert len(LOCATOR_OVERFLOW) == 267
    receipt = _render(capsysbinary, _result(stream_id=stream))
    assert receipt == LOCATOR_OVERFLOW
    row, = json.loads(receipt)["rows"]
    assert _show(db, row["evidence_ref"]) == 0
    result = json.loads(capsysbinary.readouterr().out)
    assert (result["stream"], result["response_record_id"], result["response_position"]) == (stream, RESPONSE, 2)


def test_exact_byte_boundary(capsysbinary):
    report, reply = _review_at_size(1000)
    receipt = _render(capsysbinary, _result(response=reply), 0, "--class", "review")
    assert len(receipt) == 1000
    assert json.loads(receipt)["rows"][0]["report"] == report


def test_unicode_overflow(monkeypatch, capsysbinary):
    _, reply = _review_at_size(1001)
    db, trace = _seed(monkeypatch, reply=reply)
    receipt = _render(capsysbinary, _result(response=reply), 0, "--class", "review")
    row, = json.loads(receipt)["rows"]
    assert len(receipt) <= 1000
    assert (row["report"], row["score"], row["inspect"], row["next_action"]) == (None, None, True, "fetch")
    assert _show(db, row["evidence_ref"]) == 0
    assert json.loads(capsysbinary.readouterr().out)["response"] == reply
    assert sum("WHERE p.record_id=" in sql for sql in trace) == 1


def test_overflow_preserves_objection_scope_and_recovery(capsysbinary):
    report = "x" * 740
    reply = f"VERDICT: OBJECT\nSCORE: 30/100\nREPORT\n{report}\nEND REPORT\n"
    receipt = _render(capsysbinary, _result(response=reply, stream_id="x" * 240,
                                            scope_breach={"status": "observed", "count": 0},
                                            next_action="resume_report_only"), 1, "--class", "review")
    assert len(receipt) <= 1000
    row, = json.loads(receipt)["rows"]
    assert (row["scope"], row["verdict"], row["report"], row["next_action"]) == (
        "observed_clean", "OBJECT", None, "resume_report_only",
    )


def test_pre_store_cause_keeps_action_without_checkout_paths(capsysbinary):
    result = dict(status="error", cause="tool_denied", reason="oversized " * 1000,
                  next_action="check_quota", rules_source="source path", rules_target="worker path",
                  record_id=PROMPT, requested_record_id=PROMPT, prompt_stored=False)
    row, = json.loads(_render(capsysbinary, result, 2))["rows"]
    assert row["reason"] == "tool_denied" and row["next_action"] == "check_quota"
    assert row["evidence_ref"] is None
    assert "rules_source" not in row and "rules_target" not in row


def test_timed_out_receipt(monkeypatch, capsysbinary):
    monkeypatch.setattr("subprocess.Popen", lambda *a, **kw: pytest.fail("unexpected process start"))
    result = _result(status="uncertain", certainty="STARTED", response=None,
                     response_record_id=None, response_position=None,
                     timeout_event={"kind": "total", "limit_seconds": 17.0, "termination_confirmed": None})
    row, = json.loads(_render(capsysbinary, result, 1))["rows"]
    assert row["evidence_ref"] == PROMPT and row["inspect"] is True
    assert row["timeout_event"]["termination_confirmed"] is None


@pytest.mark.parametrize("field", ["timeout_event", "extra_detail"])
def test_overflow_drops_extra_receipt_fields(monkeypatch, capsysbinary, field):
    format_receipt = ask_receipts.format_receipt

    def format_with_extra(results):
        receipt = json.loads(format_receipt(results))
        receipt["rows"][0][field] = {"kind": "é" * 1_000}
        return json.dumps(receipt)

    monkeypatch.setattr(ask_receipts, "format_receipt", format_with_extra)
    result = _result(status="uncertain", certainty="STARTED", response=None,
                     cause="timeout_total", next_action="resume_report_only")
    receipt = _render(capsysbinary, result, 1)
    assert len(receipt) <= 1_000
    row, = json.loads(receipt)["rows"]
    assert field not in row
    assert (row["status"], row["reason"], row["evidence_ref"], row["next_action"], row["inspect"]) == (
        "uncertain", "timeout_total", PROMPT, "resume_report_only", True,
    )


@pytest.mark.parametrize("mode", ["split", "merged", "oversized"])
def test_fake_worker_terminal_receipt(monkeypatch: pytest.MonkeyPatch, capsysbinary: pytest.CaptureFixture[bytes],
                                      mode: str) -> None:
    monkeypatch.setenv("PEERHUB_AG_TRANSPORT", "argv")
    monkeypatch.setattr(ag, "require_read_only_probe", lambda *_: None)  # the fake CLI is not a probed agy
    monkeypatch.setattr(ag, "require_read_only_stream", lambda *_: None)  # argv fakes cannot show toolPermission
    start, wait, parse = BoundedProcess.start, BoundedProcess.wait, IncrementalEventParser.parse
    starts: list[BoundedProcess] = []
    reads: list[ProcessResult] = []
    parses: list[IncrementalEventParser] = []

    def counted_start(process: BoundedProcess, *, suspended: bool = False) -> BoundedProcess:
        starts.append(process)
        return start(process, suspended=suspended)

    def counted_wait(process: BoundedProcess) -> ProcessResult:
        result = wait(process)
        reads.append(result)
        return result

    def counted_parse(parser: IncrementalEventParser) -> str:
        parses.append(parser)
        return parse(parser)

    monkeypatch.setattr(BoundedProcess, "start", counted_start)
    monkeypatch.setattr(BoundedProcess, "wait", counted_wait)
    monkeypatch.setattr(IncrementalEventParser, "parse", counted_parse)
    warning = "Warning: synthetic CPU"
    user_settings = dict(startup_hook=warning, write_guard=True, skill="fixture-skill", connector="deferred", merge=False, size=1)
    project_settings = dict(merge=mode == "merged", size=MAX_EVENT_BYTES if mode == "oversized" else 2)
    runtime = CliRuntimeTarget(
        "ag", ROOT, command=[sys.executable, "-B", "-c", FAKE_WORKER], max_bytes=512,
        env_extra={"FIXTURE_USER_SETTINGS": json.dumps(user_settings), "FIXTURE_PROJECT_SETTINGS": json.dumps(project_settings),
                   "PYTHONIOENCODING": "utf-8"},
    )
    record = SimpleNamespace(body="synthetic request", record_id=PROMPT, metadata={}, stream_id="s")

    def deliver(*args: object, **options: object) -> dict[str, Any]:
        try:
            started, terminal = runtime.deliver("fixture", record, [])
        except RuntimeTargetError as failure:
            return _result(status="uncertain", certainty="STARTED", response=None, response_record_id=None,
                           reason=failure.reason, worker_exit=failure.worker_exit)
        assert started[0] == "started" and terminal[0] == "terminal"
        result = _result(**terminal[1])
        assert result["response"] == "éé"
        return result

    monkeypatch.setattr(ask, "ask", deliver)
    rc = main(["--db", "unused-e16.db", "ask", "ag", "synthetic request", "--receipt-only"])
    assert rc == (0 if mode == "split" else 1)
    receipt, stderr = capsysbinary.readouterr()
    row, = json.loads(receipt)["rows"]
    assert len(receipt) <= 1000 and receipt.count(b"\n") == 1
    assert row["worker_exit"] == {"exit_code": 0, "stdout_truncated": mode == "oversized",
                                  "output_truncated": mode == "oversized", "display_truncated": False}
    assert row["evidence_ref"] == PROMPT
    (captured,) = reads
    assert len(starts) == len(parses) == 1
    assert (warning.encode() in captured.stderr, captured.stdout.startswith(warning.encode())) == (
        mode != "merged", mode == "merged",
    )
    if rc:
        assert row["reason"] == ("worker_output_invalid" if mode == "merged" else "worker_output_truncated")
        assert row["next_action"] == "inspect_output"
        assert warning.encode() not in receipt
        assert len(stderr.splitlines()) == 1 and row["reason"].encode() in stderr
    else:
        assert not stderr


def test_readiness_and_work_attempt_meters() -> None:
    attempts = [
        ("readiness", 1, {"input_tokens": 25, "cached_input_tokens": 0, "output_tokens": 5}),
        ("readiness", 2, None),
        ("work", 1, {"input_tokens": 1000, "cached_input_tokens": 800, "output_tokens": 40}),
    ]
    with closing(sqlite3.connect(":memory:")) as conn:
        conn.row_factory = sqlite3.Row
        get_migration_registry()[0].apply(conn)
        for table in ("bridge_deliveries", "bridge_evidence"):
            conn.execute(next(ddl for ddl in bridge_schema._DDL if ddl.startswith(f"CREATE TABLE IF NOT EXISTS {table} (")))
        conn.execute("ALTER TABLE bridge_deliveries ADD COLUMN session_handle TEXT")
        conn.execute("ALTER TABLE bridge_deliveries ADD COLUMN session_snapshot_json TEXT")
        for seq, (phase, attempt, usage) in enumerate(attempts, 1):
            position = 1 if phase == "readiness" else 2
            record_id, delivery_id = f"rec-{position:012x}", f"delivery-{seq}"
            if attempt == 1:
                conn.execute(
                    "INSERT INTO records(record_id,stream_id,author_peer_id,position,kind,body_json,metadata_json,"
                    "idempotency_key,payload_digest,created_at,appended_at) VALUES (?,'s','user',?,'prompt','null',?,?,'','','')",
                    (record_id, position, json.dumps({"usage_phase": phase}), record_id),
                )
            conn.execute(
                "INSERT INTO bridge_deliveries(delivery_id,seq,stream_id,peer_id,record_id,record_position,"
                "attempt,certainty,claim_generation,session_handle,session_snapshot_json) VALUES (?,?,'s','cx',?,?,?,?,1,?,?)",
                (delivery_id, seq, record_id, position, attempt, "STARTED" if usage is None else "TERMINAL",
                 f"session-{seq}", '{"mode":"fresh"}'),
            )
            if usage is None:
                continue
            output = json.dumps({"type": "turn.completed", "usage": usage})
            normalized = validate_provider_usage(parse_provider_usage("cx", output), "cx")
            conn.execute("INSERT INTO bridge_evidence(delivery_id,stream_id,peer_id,kind,detail) "
                         "VALUES (?,'s','cx','session_telemetry',?)",
                         (delivery_id, json.dumps({"provider_kind": "cx", "usage": normalized})))
        ids = ["delivery-1", "delivery-2", "delivery-3"]
        meters = {delivery_id: read_phase_usage(conn, delivery_id) for delivery_id in ids}
        conn.execute("UPDATE bridge_deliveries SET result_json='{}',acked=1 WHERE certainty='TERMINAL'")
        for delivery in conn.execute("SELECT * FROM bridge_deliveries WHERE acked=1"):
            recovered = ask._read_delivery_result(conn, delivery)
            assert recovered["phase_usage"] == meters[delivery["delivery_id"]]
    assert list(meters.values()) == [
        {"phase": "readiness", "attempt": 1, "delivery_id": "delivery-1",
         "meter": dict(input_tokens=25, cached_input_tokens=0, uncached_input_tokens=25, output_tokens=5)},
        {"phase": "readiness", "attempt": 2, "delivery_id": "delivery-2",
         "meter": dict(input_tokens=None, cached_input_tokens=None, uncached_input_tokens=None, output_tokens=None)},
        {"phase": "work", "attempt": 1, "delivery_id": "delivery-3",
         "meter": dict(input_tokens=1000, cached_input_tokens=800, uncached_input_tokens=200, output_tokens=40)},
    ]


@pytest.mark.parametrize("scope", ["owner", "generation"])
def test_foreign_locator(monkeypatch, capsysbinary, scope):
    db, _ = _seed(monkeypatch, owner="fixture-other" if scope == "owner" else "fixture-reader",
                  generation="old" if scope == "generation" else "g1")
    assert _show(db) == 1
    foreign = capsysbinary.readouterr()
    assert json.loads(foreign.out) == {"reason": "unknown_id", "records_returned": 0}
    assert _show(db, "rec-000000000099") == 1
    assert capsysbinary.readouterr() == foreign


def test_peer_first_routing_recipe():
    text = (ROOT / "docs/collaboration.md").read_text(encoding="utf-8")
    assert ("Route repository work to a peer with the required grant. Use a native seat when no "
            "qualified peer is available, and record the reason.") in text


def test_handback_template_budget(monkeypatch, capsysbinary):
    text = (ROOT / "docs/roles/implementer.md").read_text(encoding="utf-8")
    template = text.split("<!-- hand-back template -->\n\n```text\n", 1)[1].split("```", 1)[0]
    command = next(line.split("`")[3] for line in text.splitlines() if line.startswith("For `evidence_ref`, use"))
    db, _ = _seed(monkeypatch)
    monkeypatch.chdir(ROOT)
    relative_db = db.relative_to(ROOT).as_posix()
    locator = command.replace("peerhub ", f'peerhub --db "{{padding}}/../{relative_db}" ', 1).replace("PROMPT_ID", PROMPT)
    pad_bytes = 240 - len(locator.format(padding="").encode("utf-8"))
    locator = locator.format(padding="é" * (pad_bytes // 2) + "x" * (pad_bytes % 2))
    values = dict(status="é" * 48, verification="é" * 419 + r"\n", next_action="é" * 300,
                  evidence_ref=locator)
    assert [len(value.encode("utf-8")) for value in values.values()] == [96, 840, 600, 240]
    rendered = template.format(**values)
    assert len(rendered.encode("utf-8")) <= 2000 and rendered.endswith("\n")
    assert rendered.splitlines() == [f"{key}: {value}" for key, value in values.items()]
    args = build_parser().parse_args(shlex.split(rendered.splitlines()[-1].removeprefix("evidence_ref: "))[1:])
    assert Path(args.db).resolve() == db
    assert _show(args.db, getattr(args, "id", getattr(args, "record_id", None))) == 0
    assert json.loads(capsysbinary.readouterr().out)["requested_record_id"] == PROMPT
