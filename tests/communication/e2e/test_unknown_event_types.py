"""#1154 (e): unknown provider event types that withhold a reply are named in the ask result, `monitor open` and `explain`."""
from __future__ import annotations

import json
import sqlite3
import sys
from contextlib import closing

import pytest

from peerhub.cli.app import main
from peerhub.extensions.ask import ask
from tests.communication.fakes import FakeRuntimeTarget

NAMES = ["future.event", "item:future_item"]


def test_started_only_cx_items_are_named_in_ask_and_result(tmp_path, monkeypatch, capsys):
    from peerhub.extensions import ask as ask_module
    from peerhub.extensions.adapters import CliRuntimeTarget

    events = [{"type": "thread.started", "thread_id": "session-1"}, {"type": "turn.started"},
              {"type": "item.started", "item": {"id": "i1", "type": "sub_agent_activity"}},
              {"type": "item.started", "item": {"id": "i2", "type": "future_item"}},
              {"type": "turn.completed"}]
    stdout = "\n".join(map(json.dumps, events))
    monkeypatch.setenv("PEERHUB_OWNER", "5db0d5514e7a4712a717863b68406d7b")
    monkeypatch.setattr(ask_module, "build_ask_target", lambda kind, workspace, **_: CliRuntimeTarget(
        kind, workspace, command=[sys.executable, "-c", f"print({stdout!r})"], writable=True))
    monkeypatch.setattr("peerhub.cli.monitor_refresh.refresh_dispatch_quota", lambda *_: None)
    prefix = ["--db", str(tmp_path / "core.db")]
    assert main([*prefix, "ask", "cx", "question", "--writable", "-w", str(tmp_path), "--json"]) == 1
    result = json.loads(capsys.readouterr().out)
    assert result["status"] == "uncertain" and result["reason"] == "worker_output_invalid"
    assert main([*prefix, "result", result["requested_record_id"], "--json"]) == 3
    held = json.loads(capsys.readouterr().out)
    assert held["status"] == "held" and held["reason"] == "worker_output_invalid"
    for message in (result["detail"]["error"], held["error"]):
        assert "item:future_item, item:sub_agent_activity" in message


def _withheld_ask(db, names=NAMES):
    terminal = {"response": "stored text", "reply_complete": False, "reply_completeness_version": 4}
    if names:
        terminal["unknown_event_types"] = names
    runtime = FakeRuntimeTarget().script_deliver(("started", "a"), ("terminal", terminal))
    return ask(db, "cx", "question", runtime=runtime)


def test_ask_result_carries_unknown_event_types_only_when_recorded(tmp_path):
    withheld = _withheld_ask(tmp_path / "a.db")
    assert withheld["reply_complete"] is False and withheld["unknown_event_types"] == NAMES
    assert "unknown_event_types" not in _withheld_ask(tmp_path / "b.db", names=None)


def test_monitor_open_shows_unknown_event_types(tmp_path, capsys):
    db = tmp_path / "core.db"
    record_id = _withheld_ask(db)["record_id"]
    capsys.readouterr()
    assert main(["--db", str(db), "monitor", "open", record_id, "--json"]) == 0
    assert json.loads(capsys.readouterr().out)["unknown_event_types"] == NAMES
    assert main(["--db", str(db), "monitor", "open", record_id]) == 0
    out = capsys.readouterr()
    assert out.out.strip() == '"question"'  # the prompt stays the only stdout
    assert "unknown_event_types: future.event, item:future_item" in out.err
    clean = _withheld_ask(tmp_path / "clean.db", names=None)["record_id"]
    capsys.readouterr()
    assert main(["--db", str(tmp_path / "clean.db"), "monitor", "open", clean, "--json"]) == 0
    assert "unknown_event_types" not in json.loads(capsys.readouterr().out)


def test_monitor_open_text_mode_is_silent_on_stderr_for_a_clean_ask(tmp_path, capsys):
    db = tmp_path / "core.db"
    record_id = _withheld_ask(db, names=None)["record_id"]
    capsys.readouterr()
    assert main(["--db", str(db), "monitor", "open", record_id]) == 0
    out = capsys.readouterr()
    assert out.out.strip() == '"question"' and out.err == ""


def test_monitor_open_cleans_and_caps_stored_names(tmp_path, capsys):
    from peerhub.extensions.adapters.event_parser import MAX_UNKNOWN_EVENT_TYPE_CHARS, MAX_UNKNOWN_EVENT_TYPES

    db = tmp_path / "core.db"
    record_id = _withheld_ask(db, names=["x\x1b]0;t\x07"])["record_id"]
    capsys.readouterr()
    assert main(["--db", str(db), "monitor", "open", record_id]) == 0
    err = capsys.readouterr().err
    assert "\x1b" not in err and "\x07" not in err and "x?]0;t?" in err
    flood = _withheld_ask(tmp_path / "flood.db", names=["z" * 500] * 20 + [f"n{i}" for i in range(20)])["record_id"]
    capsys.readouterr()
    assert main(["--db", str(tmp_path / "flood.db"), "monitor", "open", flood, "--json"]) == 0
    names = json.loads(capsys.readouterr().out)["unknown_event_types"]
    assert 0 < len(names) <= MAX_UNKNOWN_EVENT_TYPES and all(len(n) <= MAX_UNKNOWN_EVENT_TYPE_CHARS for n in names)


def test_explain_unknown_event_types_names_the_recovery_steps(capsys):
    assert main(["explain", "unknown-event-types"]) == 0
    text = " ".join(capsys.readouterr().out.split())  # the renderer wraps lines
    for needle in ("unknown event types", "peerhub profile check", "python -m tools.event_shape_probe --yes --peer PEER",
                   "peerhub ask PEER --stream STREAM --request-id REQUEST_ID --fresh --json",
                   "without re-execution", "only diagnostics", "withheld text stays hidden"):
        assert needle in text, needle


@pytest.mark.parametrize(("proof", "fields", "link", "issue", "finding"), [
    (False, {"unknown_event_types": NAMES}, None, "unsupported_event", "Reply text was found and withheld."),
    (False, {}, None, "detail_unavailable", "Reply text was found and withheld."),
    (False, {"reply_issue": "outside_allowlist", "unknown_event_types": NAMES}, None, "detail_unavailable",
     "Reply text was found and withheld."),
    (False, {"empty_response": True}, None, "detail_unavailable", "No reply text was found."),
    (False, {"empty_response": False}, None, "detail_unavailable", "Whether reply text was found is unavailable."),
    (False, {"response": " "}, None, "detail_unavailable", "Whether reply text was found is unavailable."),
    (True, {"unknown_event_types": NAMES}, None, "detail_unavailable", "Whether reply text was found is unavailable."),
    (True, {"reply_issue": "capture_gap"}, "mismatch", "detail_unavailable", "Whether reply text was found is unavailable."),
])
def test_stored_reply_issue_fallback_uses_only_terminal_evidence(tmp_path, monkeypatch, capsys, proof, fields, link, issue, finding):
    from peerhub.extensions import ask as ask_module

    db = tmp_path / "core.db"
    terminal = dict(response="OK" if not fields.get("empty_response") else "", reply_complete=proof,
                    reply_completeness_version=4)
    terminal.update(fields)
    runtime = FakeRuntimeTarget().script_deliver(("started", "a"), ("terminal", terminal))
    monkeypatch.setattr(ask_module, "CliRuntimeTarget", lambda *a, **kw: runtime)
    monkeypatch.setattr("peerhub.cli.monitor_refresh.refresh_dispatch_quota", lambda *_: None)
    args = ["--db", str(db), "ask", "cx", "question", "--writable", "--workspace", str(tmp_path),
            "--stream", "s", "--request-id", "r", "--json"]
    fresh_rc = main(args)
    fresh = json.loads(capsys.readouterr().out)
    if proof:
        assert fresh_rc == 0 and fresh["response"] == "OK"
        with closing(sqlite3.connect(db)) as conn, conn:
            conn.execute("UPDATE bridge_deliveries SET response_record_id=? WHERE delivery_id=?",
                         (fresh["requested_record_id"] if link == "mismatch" else None, fresh["delivery_id"]))
    else:
        assert fresh_rc == 1
    with closing(sqlite3.connect(db)) as conn:
        data_version = conn.execute("PRAGMA data_version").fetchone()
        previous_terminal = conn.execute("SELECT result_json FROM bridge_deliveries").fetchall()
        assert main(args) == 1
        replay = json.loads(capsys.readouterr().out)
        assert conn.execute("PRAGMA data_version").fetchone() == data_version
        assert conn.execute("SELECT result_json FROM bridge_deliveries").fetchall() == previous_terminal
    for result in (replay,) if proof else (fresh, replay):
        assert result["reply_issue"] == issue and result["response"] is None
        assert result["response_output_error"].endswith(finding)
    assert runtime.count("deliver") == 1


@pytest.mark.parametrize("complete", [True, False])
def test_version_four_proof_still_uses_the_old_terminal_keys(bridge_h, complete):
    from peerhub._reply_completeness import reply_proof_sql, reply_verification
    from tests.communication.bridge_helpers import bseed

    terminal = {"reply_completeness_version": 4, "reply_complete": complete, "response": "OK"}
    if not complete:
        terminal["reply_issue"] = "capture_gap"
    (record,) = bseed(bridge_h)
    runtime = FakeRuntimeTarget().script_deliver(("started", "a"), ("terminal", terminal))
    bridge_h.delivery_cycle("b", "s", runtime)
    with closing(sqlite3.connect(bridge_h.db_path)) as conn:
        row = conn.execute(f"SELECT result_json, {reply_proof_sql('result_json')} "
                           "FROM bridge_deliveries WHERE record_id=?", (record.record_id,)).fetchone()
    stored = json.loads(row[0])
    old_reader = {key: stored[key] for key in ("reply_completeness_version", "reply_complete", "response")}
    assert "reply_issue" not in old_reader
    assert reply_verification(old_reader) == row[1] == ("complete" if complete else "incomplete")
    assert stored.get("reply_issue") == terminal.get("reply_issue")
    token = bridge_h.acquire_claim("b", "s", "bridge-1")
    assert bridge_h.finalize_terminal(token, terminal).outcome == "duplicate"
