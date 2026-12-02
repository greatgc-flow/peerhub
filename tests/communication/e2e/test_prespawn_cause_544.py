"""#544: a failed delivery names its cause in `ask`, the batch row and `monitor`; alerts carry an id that `monitor open` resolves."""
from __future__ import annotations

import json
import sqlite3
import time
from pathlib import Path

import pytest

from peerhub.extensions import batch
from peerhub.extensions.ask import ask
from tests.communication.fakes import FakeRuntimeTarget

REPO = Path(__file__).resolve().parents[3]  # a git checkout: the ask records its workspace HEAD as evidence
CAUSE = "cannot spawn agy: access is denied"


def _failed_ask(db: Path, workspace: Path) -> dict:
    runtime = FakeRuntimeTarget().script_deliver(("prespawn_error", CAUSE))
    return ask(db, "cx", "question", runtime=runtime, workspace=workspace)


def test_a_prespawn_failure_names_its_cause_in_the_ask_error(tmp_path):
    result = _failed_ask(tmp_path / "core.db", REPO)
    assert result["status"] == "failed_not_started" and result["certainty"] == "NOT_STARTED"
    assert result["error"] == {"code": "delivery_failed", "message": CAUSE}


def test_a_delivered_ask_keeps_error_none(tmp_path):
    runtime = FakeRuntimeTarget().script_deliver(("started", "a"), ("terminal", {"response": "ok"}))
    assert ask(tmp_path / "core.db", "cx", "question", runtime=runtime)["error"] is None


def test_batch_row_shows_the_cause_and_bounds_it():
    failed = {"status": "failed_not_started", "certainty": "NOT_STARTED", "response": None,
              "error": {"code": "delivery_failed", "message": CAUSE}}
    assert batch._cause(failed) == CAUSE
    assert batch._cause({"error": {"code": "delivery_failed", "message": "Execution ended as failed_not_started."}}) is None
    assert batch._cause({"error": None}) is None and batch._cause(None) is None
    long = batch._cause({"error": {"message": "line one\n  line two " + "x" * 500}})
    assert long is not None and "\n" not in long and len(long) == batch.CAUSE_CHARS and long.endswith("...")
    text = batch.render_text({"batch_id": "b", "max_parallel": 1, "tasks": [
        {"task_id": "t", "peer": "ag", "status": "FAILED", "reason": "not_started", "cause": CAUSE, "request_id": "r"}]})
    assert f"    cause: {CAUSE}" in text.splitlines()


def test_batch_cause_belongs_to_the_tasks_own_record():
    error = {"code": "delivery_failed", "message": CAUSE}
    own = {"status": "failed_not_started", "record_id": "rec-B", "requested_record_id": "rec-B", "error": error}
    earlier = {"status": "pending_earlier_record", "processed_status": "failed_not_started", "record_id": "rec-A",
               "requested_record_id": "rec-B", "error": error}
    assert batch._cause(own) == CAUSE
    assert batch._cause(earlier) == "waiting on earlier record rec-A of this stream"
    assert CAUSE not in (batch._cause(earlier) or "")
    other = {**own, "status": "uncertain", "record_id": "rec-A"}  # another ask's record without the progress marker
    assert batch._cause(other) is None
    assert batch._cause({"status": "pending_earlier_record", "error": error}) is None  # no record id to show


def test_batch_cause_strips_every_terminal_control_sequence():
    for dirty in ("configuration unreadable\x1b[2K", "configuration unreadable\x9b2K", "configuration\x9d0;title\x07 unreadable",
                  "configuration\x00 unreadable\x08\x7f\x85"):
        line = batch._cause({"error": {"message": dirty}})
        assert line is not None and line.startswith("configuration") and not any(
            ord(c) < 32 or 0x7f <= ord(c) <= 0x9f for c in line), dirty
    assert batch._cause({"error": {"message": "configuration unreadable\x1b[2K"}}) == "configuration unreadable"


def test_batch_worker_row_carries_the_cause(tmp_path):
    from tests.communication.test_batch_run import builder
    from peerhub.core.load_limits import ResourceSample

    task = batch.Task("t", "cc", "mode:cause\n", None, None, False, 30.0)
    report = batch.run_batch([task], batch_id="b1", max_parallel=1, db=str(tmp_path / "x.db"),
                             argv_builder=builder(tmp_path), resource_reader=ResourceSample)
    (row,) = report["tasks"]
    assert (row["status"], row["reason"], row["cause"]) == ("FAILED", "not_started", CAUSE)


def _evidence_kinds(db: Path) -> list[str]:
    with sqlite3.connect(db) as conn:
        return [kind for (kind,) in conn.execute("SELECT kind FROM bridge_evidence ORDER BY seq")]


def test_monitor_does_not_read_the_workspace_head_evidence_as_unsure(tmp_path):
    """The ask records `workspace_head` after the failed delivery; it is bookkeeping, not a sign the run may have started."""
    from peerhub.extensions.monitor_queries import _BOOKKEEPING_KINDS  # pyright: ignore[reportPrivateUsage]
    from peerhub.extensions.monitor_read_model import render_monitor_frame

    db = tmp_path / "core.db"
    _failed_ask(db, REPO)
    assert "workspace_head" in _evidence_kinds(db) and "workspace_head" in _BOOKKEEPING_KINDS
    frame = render_monitor_frame(str(db), ["activity"], read_at=time.time() + 5)
    states = [row["state"] for row in frame["groups"]["activity"]["data"]["asks"]]
    assert states and "unsure" not in states


def test_alerts_carry_an_ask_and_a_stable_id(tmp_path):
    from peerhub.extensions.monitor_alerts import alert_ask, build_alerts

    row = {"state": "error", "peer": "cx", "name": "s1", "age_s": 30.0, "ended_at": 990.0, "ask": "rec-0123456789ab"}
    alerts = build_alerts(asks=[row], pools=[{"pool": "X-7D", "state": "out"}], accounts=[], facts_report=None, failures=[], now=1000.0)
    by_code = {alert["code"]: alert for alert in alerts}
    assert by_code["a1"]["ask"] == "rec-0123456789ab" and by_code["a1"]["id"] == "a1:rec-0123456789ab"
    assert "ask" not in by_code["a3"] and by_code["a3"]["id"] == "a3:X-7D"
    assert alert_ask(alerts, "a1:rec-0123456789ab") == ("rec-0123456789ab", "")
    assert alert_ask(alerts, "a1")[0] is None  # a bare code names no alert
    assert alert_ask(alerts, "a3:X-7D")[0] is None and "no ask" in alert_ask(alerts, "a3:X-7D")[1]
    assert "share the id" in alert_ask([*alerts, alerts[0]], alerts[0]["id"])[1]


@pytest.mark.parametrize("bare", ["a1", "a3"])
def test_monitor_open_resolves_an_alert_id_and_hints_for_a_bare_code(tmp_path, capsys, bare):
    from peerhub.cli.app import main

    db = tmp_path / "core.db"
    result = _failed_ask(db, REPO)
    asks = json.loads(_snapshot(db, capsys))["alerts"]
    named = [alert for alert in asks if alert["code"] == "a1"]
    assert named and named[0]["ask"] == result["record_id"] and named[0]["id"] == f"a1:{result['record_id']}"
    capsys.readouterr()
    assert main(["--db", str(db), "monitor", "open", named[0]["id"], "--json"]) == 0
    assert json.loads(capsys.readouterr().out)["prompt"] == "question"
    assert main(["--db", str(db), "monitor", "open", bare]) == 1
    err = capsys.readouterr().err
    assert "ask_not_found" in err and "alert code" in err and "alerts[].id" in err


def test_monitor_open_reads_the_alert_groups_so_a_non_ask_alert_names_no_ask(tmp_path, capsys, monkeypatch):
    from peerhub.cli.app import main
    from peerhub.extensions import monitor_read_model

    db = tmp_path / "core.db"
    _failed_ask(db, REPO)
    pool_out = {"code": "a3", "kind": "pool_out", "subject": "X-7D", "age_s": None, "severity": "high", "id": "a3:X-7D"}
    asked: list[list[str]] = []

    def frame(db_path, groups, **_):
        asked.append(list(groups))
        return {"alerts": [pool_out] if "capacity" in groups else []}

    monkeypatch.setattr(monitor_read_model, "render_monitor_frame", frame)
    assert main(["--db", str(db), "monitor", "open", "a3:X-7D"]) == 1
    err = capsys.readouterr().err
    assert "names no ask" in err and "no current alert" not in err and "capacity" in asked[0] and "activity" in asked[0]


def _snapshot(db: Path, capsys) -> str:
    from peerhub.cli.app import main

    assert main(["--db", str(db), "monitor", "--snapshot", "--json", "--group", "activity"]) == 0
    return capsys.readouterr().out
