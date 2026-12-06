"""Offline pins for the B18 single-result receipt and implementer hand-back."""
from __future__ import annotations

import json
import shlex
from pathlib import Path

import pytest

from peerhub._reply_completeness import reply_evidence
from peerhub.cli import ask_receipts
from peerhub.cli.app import build_parser
from peerhub.cli.ask_receipts import emit_receipt
from tests.communication.e2e.test_wait_job_views import PROMPT, RESPONSE, _seed_show, _show


SUCCESS = b'{"batch_id":null,"rows":[{"task_id":null,"status":"delivered","scope":"not_requested","verdict":null,"score":null,"report":null,"inspect":false,"stream":"s","response_record_id":"rec-000000000002","response_position":2,"evidence_ref":"rec-000000000001"}]}\n'
FAILURE = b'{"batch_id":null,"rows":[{"task_id":null,"status":"error","scope":"not_requested","verdict":null,"score":null,"report":null,"inspect":true,"stream":null,"response_record_id":null,"response_position":null,"reason":"quota_blocked","evidence_ref":null,"next_action":"check_quota"}]}\n'
LOCATOR_OVERFLOW = b'{"batch_id":null,"rows":[{"task_id":null,"status":"delivered","scope":"not_requested","verdict":null,"score":null,"report":null,"inspect":true,"stream":null,"response_record_id":null,"response_position":null,"evidence_ref":"rec-000000000001","next_action":"fetch"}]}\n'
ROOT = Path(__file__).resolve().parents[3]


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
    initial = json.dumps(model, ensure_ascii=False, separators=(",", ":")).encode("utf-8") + b"\n"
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
                  next_action="copy_cc_rules", rules_source="source path", rules_target="worker path",
                  record_id=PROMPT, requested_record_id=PROMPT, prompt_stored=False)
    row, = json.loads(_render(capsysbinary, result, 2))["rows"]
    assert row["reason"] == "tool_denied" and row["next_action"] == "copy_cc_rules"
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
