"""#1154 (e): unknown provider event types that withhold a reply are named in the ask result, `monitor open` and `explain`."""
from __future__ import annotations

import json

from peerhub.cli.app import main
from peerhub.extensions.ask import ask
from tests.communication.fakes import FakeRuntimeTarget

NAMES = ["future.event", "item:future_item"]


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
                   "peerhub ask PEER --stream STREAM --request-id REQUEST_ID --fresh --json", "without re-execution"):
        assert needle in text, needle
