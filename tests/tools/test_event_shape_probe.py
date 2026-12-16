"""Parsing and verdict logic of the event-shape probe, from canned ask JSON; nothing is launched."""
import json
import subprocess
from pathlib import PureWindowsPath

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


def _no_launch(*_args, **_kwargs):
    pytest.fail("a refused run must not launch a live ask")


def test_main_refuses_without_yes(capsys, monkeypatch):
    monkeypatch.setattr(probe, "probe_family", _no_launch)
    monkeypatch.delenv("CI", raising=False)
    assert probe.main([]) == 2
    assert "--yes" in capsys.readouterr().err


def test_main_refuses_in_ci(capsys, monkeypatch):
    monkeypatch.setattr(probe, "probe_family", _no_launch)
    monkeypatch.setenv("CI", "1")
    assert probe.main(["--yes"]) == 2
    assert "CI" in capsys.readouterr().err


def test_failure_for_names_launch_exception_not_malformed_json():
    assert probe.failure_for("<ask did not complete: TimeoutExpired>", subprocess.TimeoutExpired("x", 1), NONCES) \
        == "ask_error=TimeoutExpired"
    assert probe.failure_for("", FileNotFoundError(), NONCES) == "ask_error=FileNotFoundError"
    assert probe.failure_for("", None, NONCES) == "ask_json_malformed"
    assert probe.failure_for(_text(), None, NONCES) is None


def test_sanitize_replaces_paths_in_every_form_and_masks_secrets(monkeypatch):
    scratch = PureWindowsPath("C:/Temp/peerhub-shape-cx-ab12")
    home = PureWindowsPath("C:/Users/Someone")
    monkeypatch.setattr(probe.Path, "home", classmethod(lambda cls: home))
    data = {
        "raw": f"opened {scratch}\\ws\\a.txt and {home}\\.codex",
        "slash": "opened c:/temp/peerhub-shape-cx-ab12/ws/a.txt and C:/USERS/someone/.codex",
        "note": "header Bearer abcdef123456 end",
    }
    out = json.dumps(probe.sanitize(data, scratch))
    for leak in ("peerhub-shape-cx-ab12", "Someone", "someone", "abcdef123456"):
        assert leak not in out
    # backslash form (JSON-escaped on dump) and forward-slash form, for each path
    assert out.count("<SCRATCH>") == 2 and out.count("<HOME>") == 2
    assert "***MASKED***" in out
