"""Parsing and verdict logic of the event-shape probe, from canned ask JSON; nothing is launched."""
import json

import pytest

from tools import event_shape_probe as probe

NONCES = ["aaaa1111", "bbbb2222"]


def _ask(**over):
    base = {"status": "delivered", "reply_complete": True, "usage": {"input_tokens": 3},
            "response": "| file | nonce |\n| a | aaaa1111 |\n| b | bbbb2222 |"}
    return {**base, **over}


def _text(**over):
    return json.dumps(_ask(**over))


def test_pass():
    assert probe.verdict_from_text(_text(), NONCES) is None
    assert probe.verdict_from_text(_text(status="ok"), NONCES) is None


def test_reply_complete_false():
    assert probe.verdict_from_text(_text(reply_complete=False, response=None), NONCES) == "reply_complete=false"


def test_nonce_missing():
    assert probe.verdict_from_text(_text(response="| a | aaaa1111 |"), NONCES) == "nonce_missing"
    assert probe.verdict_from_text(_text(response=None), NONCES) == "nonce_missing"


def test_usage_missing():
    assert probe.verdict_from_text(_text(usage=None), NONCES) == "usage_missing"


def test_non_delivered_status():
    assert probe.verdict_from_text(_text(status="uncertain"), NONCES) == "status=uncertain"


def test_first_failing_check_wins():
    assert probe.verdict_from_text(_text(reply_complete=False, usage=None), NONCES) == "reply_complete=false"


@pytest.mark.parametrize("text", ["", "not json", "[1]", "null"])
def test_malformed_json(text):
    assert probe.verdict_from_text(text, NONCES) == "ask_json_malformed"


def test_verdict_line_and_summary():
    rows = [{"peer": "cx", "installed": "0.178.0", "tested": "0.177.4", "failure": "reply_complete=false"},
            {"peer": "cc", "installed": "2.1.348", "tested": "2.1.346", "failure": None}]
    summary = probe.summarize(rows)
    assert summary["result"] == "FAIL"
    assert probe.render(summary).splitlines() == [
        "cx 0.178.0 (tested 0.177.4): FAIL reply_complete=false",
        "cc 2.1.348 (tested 2.1.346): PASS",
        "RESULT: FAIL"]
    assert probe.summarize(rows[1:])["result"] == "PASS"
    assert probe.summarize([])["result"] == "FAIL"
    assert probe.verdict_line("ag", None, "1.5.30", None) == "ag UNKNOWN (tested 1.5.30): PASS"


def test_refuses_without_yes_and_in_ci():
    assert "--yes" in probe.refusal({}, False)
    assert "CI" in probe.refusal({"CI": "true"}, True)
    assert probe.refusal({"CI": "true"}, False) is not None
    assert probe.refusal({}, True) is None


def test_main_refuses_without_yes(capsys, monkeypatch):
    monkeypatch.delenv("CI", raising=False)
    assert probe.main([]) == 2
    assert "--yes" in capsys.readouterr().err


def test_main_refuses_in_ci(capsys, monkeypatch):
    monkeypatch.setenv("CI", "1")
    assert probe.main(["--yes"]) == 2
    assert "CI" in capsys.readouterr().err
