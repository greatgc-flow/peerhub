"""#1154 a and d: per-family version drift and `reply_complete=false` spike alerts (diag --plan, monitor, explain)."""
from __future__ import annotations

import json
import sqlite3
from typing import Any

import pytest

from peerhub._reply_completeness import REPLY_COMPLETENESS_VERSION
from peerhub.cli.diag_plan_view import plan_decision, plan_json_fields, render_plan_text
from peerhub.cli.lessons import lesson_by_id, load_lessons, render_lesson
from peerhub.cli.monitor_view import render_grouped_frame
from peerhub.extensions import monitor_alerts, monitor_spike
from peerhub.extensions.monitor_queries import ALERT_WINDOW_S
from tests.communication.diag.test_monitor_compact_view import compact_frame  # noqa: F401  (the shared compact fixture)
from peerhub.extensions.monitor_spike import (
    SPIKE_CONSECUTIVE, SPIKE_MIN_ASKS, SPIKE_RATIO_PCT, SPIKE_ROW_CAP, SPIKE_WINDOW_S, read_reply_spikes, reply_spikes)

pytestmark = [pytest.mark.unit, pytest.mark.diag]

NOW = 1_790_812_800.0
DRIFT_REPORT = {"status": "needs_recheck", "reasons": ["cx: version_drift", "ag: unknown_pool"],
                "installed_versions": {"cc": "2.1.346", "cx": "0.178.0", "ag": "1.5.30"},
                "observed_versions": {"cc": "2.1.346", "cx": "0.177.4", "ag": "1.5.30"}}
PLAN_DATA = {"read_at": NOW, "profiles": {}, "pools": []}


def row(peer: str, ago: float, complete: bool, reason: str | None = None) -> tuple[Any, ...]:
    """(peer_id, adapter_ref, ended_epoch, proof, reason); `ago` is seconds before NOW."""
    return (peer, None, NOW - ago, "complete" if complete else "incomplete", reason)


def alerts(**kw: Any) -> list[dict[str, Any]]:
    args: dict[str, Any] = {"asks": [], "pools": [], "accounts": [], "facts_report": None, "failures": [], "now": NOW}
    args.update(kw)
    return monitor_alerts.build_alerts(**args)


def test_each_drifted_family_is_its_own_alert_with_both_versions():
    report = {**DRIFT_REPORT, "reasons": ["ag: version_drift", "cc: version_drift", "cx: version_drift"],
              "installed_versions": {"cc": "2.1.348", "cx": "0.178.0", "ag": "1.5.31"},
              "observed_versions": {"cc": "2.1.346", "cx": "0.177.4", "ag": "1.5.30"}}
    got = alerts(facts_report=report)
    assert [(a["id"], a["code"], a["subject"], a["kind"], a["severity"]) for a in got] == [
        ("a6:ag", "a6", "ag", "version_drift 1.5.31 != 1.5.30 (event shape unverified)", "low"),
        ("a6:cc", "a6", "cc", "version_drift 2.1.348 != 2.1.346 (event shape unverified)", "low"),
        ("a6:cx", "a6", "cx", "version_drift 0.178.0 != 0.177.4 (event shape unverified)", "low")]
    assert {(a["peer"], a["installed"], a["tested"]) for a in got} == {
        ("ag", "1.5.31", "1.5.30"), ("cc", "2.1.348", "2.1.346"), ("cx", "0.178.0", "0.177.4")}


def test_other_facts_reasons_stay_one_combined_alert():
    got = alerts(facts_report=DRIFT_REPORT)
    assert [(a["id"], a["kind"], a["subject"]) for a in got] == [
        ("a6:cx", "version_drift 0.178.0 != 0.177.4 (event shape unverified)", "cx"),
        ("a6:ag: unknown_pool", "facts", "ag: unknown_pool")]


def test_drift_clears_when_installed_equals_tested(monkeypatch):
    from peerhub.extensions import monitor_read_model as mrm
    from peerhub.extensions.adapters.common import CliVersion

    installed = {"cx": "0.0.1"}
    monkeypatch.setattr(mrm, "real_command", lambda peer, _sys: [f"fake-{peer}"])
    monkeypatch.setattr(mrm, "read_cached_cli_version",
                        lambda command, _env: CliVersion(version=installed.get(command[0].removeprefix("fake-"), "0.0.1"), cached_at=NOW))
    tested = mrm.packaged_defaults_meta()["observed_versions"]["cx"]
    drifted = mrm._current_version_facts({"status": "ok"}, None)
    assert "cx: version_drift" in drifted["reasons"] and drifted["installed_versions"]["cx"] == "0.0.1"
    assert [a["tested"] for a in alerts(facts_report=drifted) if a.get("peer") == "cx"] == [tested]
    installed["cx"] = tested  # the baseline refresh lands: installed equals the packaged observed version
    clear = mrm._current_version_facts({"status": "ok"}, None)
    assert clear["installed_versions"]["cx"] == tested and "cx: version_drift" not in clear["reasons"]
    assert not [a for a in alerts(facts_report=clear) if a.get("peer") == "cx"]


def test_thresholds_have_one_source():
    assert (SPIKE_CONSECUTIVE, SPIKE_WINDOW_S, SPIKE_MIN_ASKS, SPIKE_RATIO_PCT) == (3, 900, 3, 30)
    assert SPIKE_ROW_CAP > 0
    assert monitor_spike.SPIKE_RULE_TEXT == (
        f"the newest {SPIKE_CONSECUTIVE} asks of a family within {ALERT_WINDOW_S // 60} minutes, or more than "
        f"{SPIKE_RATIO_PCT}% of at least {SPIKE_MIN_ASKS} asks in {SPIKE_WINDOW_S // 60} minutes")


def test_consecutive_rule():
    rows = [row("cx", 10, False), row("cx", 20, False), row("cx", 30, False), row("cx", 40, True)]
    (spike,) = reply_spikes(rows, NOW)
    assert spike["peer"] == "cx" and spike["rule"] == "ratio"  # 3/4 in 15m also holds the ratio rule
    older = [row("cx", 10, False), row("cx", 20, False), row("cx", 30, False), row("cx", 1000, True)]
    assert reply_spikes(older, NOW)[0]["rule"] == "ratio"
    # outside the ratio window but inside the alert window: only the consecutive rule can hold
    slow = [row("cx", 1000, False), row("cx", 1100, False), row("cx", 1200, False), row("cx", 1300, True)]
    (spike,) = reply_spikes(slow, NOW)
    assert (spike["rule"], spike["incomplete"], spike["total"], spike["window_s"]) == ("consecutive", 3, 3, None)
    assert monitor_spike.spike_text(spike) == "reply_incomplete 3/3 last asks (top: unknown)"
    assert reply_spikes([row("cx", 1000, False), row("cx", 1100, True), row("cx", 1200, False)], NOW) == []
    assert reply_spikes([row("cx", ALERT_WINDOW_S + 1, False)] * 3, NOW) == []  # an old incident fades


def test_ratio_rule_and_minimum_count():
    rows = [row("cc", 10 * i, i % 2 == 0) for i in range(1, 7)]  # 3 of 6 false (50%) but never 3 in a row
    (spike,) = reply_spikes(rows, NOW)
    assert (spike["rule"], spike["incomplete"], spike["total"], spike["window_s"]) == ("ratio", 3, 6, SPIKE_WINDOW_S)
    assert monitor_spike.spike_text(spike) == "reply_incomplete 3/6 in 15m (top: unknown)"
    assert reply_spikes([row("cc", 10, False), row("cc", 20, True)], NOW) == []  # below the minimum count
    at_limit = [row("cc", 10 * i, i <= 7) for i in range(1, 11)]  # exactly 30% false: not "more than"
    assert reply_spikes(at_limit, NOW) == []
    over = [row("cc", 10 * i, i <= 6) for i in range(1, 11)]  # 40% false, not consecutive at the newest
    assert reply_spikes(over, NOW)[0]["incomplete"] == 4


def test_top_reason_and_mixed_families():
    rows = [row("cx", 5, False, "tool_call"), row("cx", 15, False, "other"), row("cx", 25, False, "tool_call"),
            row("cc", 5, True), row("cc", 15, True), row("cc", 25, True),
            row("ag", 5, False), row("ag", 15, False), row("ag", 25, True), row("oa", 5, False)]
    spikes = reply_spikes(rows, NOW)
    assert [(s["peer"], s["top_reason"]) for s in spikes] == [("cx", "tool_call"), ("ag", "unknown")]
    assert spikes[1]["incomplete"] == 2 and spikes[1]["total"] == 3  # 2/3 false but the newest 2 only: ratio rule


def test_adapter_ref_decides_the_family():
    rows = [("work", "cx", NOW - 5.0 * i, "incomplete", None) for i in (1, 2, 3)]
    assert [s["peer"] for s in reply_spikes(rows, NOW)] == ["cx"]


def test_spike_alert_names_drift():
    spikes = reply_spikes([row("cx", 10 * i, i == 6) for i in range(1, 7)], NOW)
    (spike,) = [a for a in alerts(facts_report=DRIFT_REPORT, spikes=spikes) if a["code"] == "a8"]
    assert spike["id"] == "a8:cx" and spike["severity"] == "high" and spike["subject"] == "cx"
    assert spike["kind"] == "reply_incomplete 5/6 in 15m (top: unknown), version_drift 0.178.0 != 0.177.4"
    assert spike["drift"] == {"installed": "0.178.0", "tested": "0.177.4"} and spike["top_reason"] == "unknown"
    clean = [a for a in alerts(spikes=spikes) if a["code"] == "a8"]
    assert clean[0]["kind"] == "reply_incomplete 5/6 in 15m (top: unknown)" and "drift" not in clean[0]


def _store(rows: list[tuple[str, str, int, str, str | None]]) -> sqlite3.Connection:
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    conn.execute("CREATE TABLE peers (peer_id TEXT PRIMARY KEY, adapter_ref TEXT)")
    conn.execute("CREATE TABLE bridge_deliveries (delivery_id TEXT PRIMARY KEY, seq INTEGER, peer_id TEXT, certainty TEXT, "
                 "result_json TEXT, terminal_at TEXT)")
    conn.execute("INSERT INTO peers VALUES ('cx', 'cx'), ('cc', 'cc')")
    for seq, (peer, certainty, ago, result, _) in enumerate(rows, 1):
        ended = time_text(NOW - ago)
        conn.execute("INSERT INTO bridge_deliveries VALUES (?,?,?,?,?,?)", (f"d{seq}", seq, peer, certainty, result, ended))
    return conn


def time_text(epoch: float) -> str:
    from datetime import datetime, timezone
    return datetime.fromtimestamp(epoch, timezone.utc).strftime("%Y-%m-%dT%H:%M:%S+00:00")


def _result(complete: bool | None, reason: str | None = None) -> str:
    body: dict[str, Any] = {"response": "x"}
    if complete is not None:
        body.update(reply_complete=complete, reply_completeness_version=REPLY_COMPLETENESS_VERSION)
    if reason:
        body["reason"] = reason
    return json.dumps(body)


def test_stored_deliveries_raise_the_spike():
    rows = [("cx", "TERMINAL", 400, _result(True), None),
            ("cx", "TERMINAL", 300, _result(False, "tool_call"), None), ("cx", "TERMINAL", 200, _result(False, "tool_call"), None),
            ("cx", "TERMINAL", 100, _result(False), None), ("cx", "STARTED", 50, _result(False), None),
            ("cx", "TERMINAL", 10, "not json", None), ("cc", "TERMINAL", 10, _result(True), None)]
    with _store(rows) as conn:
        spikes, state = read_reply_spikes(conn, NOW)
    (spike,) = spikes
    assert state == "read"
    assert (spike["peer"], spike["incomplete"], spike["top_reason"]) == ("cx", 3, "tool_call")
    assert spike["total"] == 5  # the unverified row counts as an ask but is not reply_complete=false; STARTED is not terminal


def test_the_read_is_one_bounded_statement():
    rows = [("cx", "TERMINAL", 10, _result(False), None)] * (SPIKE_ROW_CAP + 50)
    statements: list[str] = []
    with _store(rows) as conn:
        conn.set_trace_callback(statements.append)
        spikes, _state = read_reply_spikes(conn, NOW)
    assert spikes is not None and spikes[0]["total"] <= SPIKE_ROW_CAP
    assert len([s for s in statements if s.lstrip().upper().startswith(("SELECT", "WITH"))]) == 1
    assert read_reply_spikes(sqlite3.connect(":memory:"), NOW) == ([], "read")  # no deliveries table: nothing to read


def _frame(spikes: list[dict[str, Any]] | None = None) -> dict[str, Any]:
    return {"alerts": alerts(facts_report=DRIFT_REPORT, spikes=spikes)}


def test_diag_plan_text_and_json_show_drift_and_spike():
    spikes = reply_spikes([row("cx", 10 * i, i == 6) for i in range(1, 7)], NOW)
    decision = plan_decision(PLAN_DATA, frame=_frame(spikes), admission={}, deferred_kinds=frozenset(), version="t")
    text = render_plan_text(decision, admission_lines=[])
    assert ("ALERT cx: reply_incomplete 5/6 in 15m (top: unknown), version_drift 0.178.0 != 0.177.4 "
            "-> peerhub explain a8") in text
    assert "ALERT cx: version_drift 0.178.0 != 0.177.4 (event shape unverified) -> peerhub explain a6" in text
    assert "ALERT ag: unknown_pool: facts -> peerhub explain a6" in text
    by_id = {alert["code"] + alert["subject"]: alert for alert in plan_json_fields(decision)["alerts"]}
    drift = by_id["a6cx"]
    assert (drift["peer"], drift["installed"], drift["tested"], drift["fact"]) == ("cx", "0.178.0", "0.177.4", "version_drift")
    assert by_id["a8cx"]["incomplete"] == 5 and by_id["a8cx"]["total"] == 6 and by_id["a8cx"]["window_s"] == SPIKE_WINDOW_S
    json.dumps(plan_json_fields(decision))
    assert "peer" not in by_id["a6ag: unknown_pool"]


def test_compact_monitor_shows_fact_alerts(compact_frame):
    compact_frame["alerts"] = [*_frame(reply_spikes([row("cx", 10 * i, False) for i in range(1, 4)], NOW))["alerts"],
                               {"code": "a5", "kind": "token_expiring", "subject": "ag", "age_s": None, "severity": "low"}]
    frame = compact_frame
    compact = render_grouped_frame(frame, view="plain", unicode=False, width=200)
    assert "ATTN 4" in compact.splitlines()[0]
    assert "version_drift 0.178.0 != 0.177.4 (event shape unverified): cx" in compact
    assert "reply_incomplete 3/3 in 15m (top: unknown), version_drift 0.178.0 != 0.177.4: cx | age - | high" in compact
    assert "token_expiring" not in compact and "unknown_pool" not in compact  # other low alerts stay in --expand
    expanded = render_grouped_frame(frame, view="plain", unicode=False, width=200, expand=True)
    assert "token_expiring: ag" in expanded and "unknown_pool" in expanded


def test_one_incomplete_of_three_asks():
    # the brief's rule: more than 30% of at least 3 asks, so 1 of 3 (33%) fires
    (spike,) = reply_spikes([row("cx", 10, False), row("cx", 20, True), row("cx", 30, True)], NOW)
    assert (spike["rule"], spike["incomplete"], spike["total"]) == ("ratio", 1, 3)


def test_newest_means_latest_terminal_at_not_highest_seq():
    # seq 1 ended last (complete); seq 2..4 are incomplete but ended earlier, outside the ratio window
    rows = [("cx", "TERMINAL", 1000, _result(True), None), ("cx", "TERMINAL", 1100, _result(False), None),
            ("cx", "TERMINAL", 1200, _result(False), None), ("cx", "TERMINAL", 1300, _result(False), None)]
    with _store(rows) as conn:
        assert read_reply_spikes(conn, NOW) == ([], "read")
    assert reply_spikes([row("cx", 1300, False), row("cx", 1000, True), row("cx", 1200, False), row("cx", 1100, False)], NOW) == []
    assert reply_spikes([row("cx", 1000, False), row("cx", 1100, False), row("cx", 1200, False), row("cx", 1300, True)], NOW)


def test_a_failed_spike_read_is_disclosed(tmp_path, monkeypatch):
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    conn.execute("CREATE TABLE peers (peer_id TEXT PRIMARY KEY, adapter_ref TEXT)")
    conn.execute("CREATE TABLE bridge_deliveries (delivery_id TEXT PRIMARY KEY, seq INTEGER, peer_id TEXT, certainty TEXT, "
                 "terminal_at TEXT)")  # no result_json column: the query cannot run
    assert read_reply_spikes(conn, NOW) == (None, "error")

    from peerhub.extensions import monitor_read_model as mrm
    from tests.communication.diag.test_monitor_activity import _bridge_store  # pyright: ignore[reportPrivateUsage]
    h = _bridge_store(tmp_path)
    monkeypatch.setattr(mrm, "read_reply_spikes", lambda *_a: (None, "error"))
    out = mrm.render_monitor_frame(h.db_path, ["capacity", "activity"], read_at=2000.0, liveness=lambda *a, **k: True)
    assert out["alert_sources"]["spikes"] == "error" and out["alert_sources"]["reasons"]["spikes"]
    assert out["errors"]["spikes"] and out["status"] == "PARTIAL"
    assert [a["code"] for a in out["alerts"]] == ["a6"] and out["alerts"][0]["subject"].startswith("spikes: ")


def test_a_capped_spike_read_is_disclosed():
    rows = [("cx", "TERMINAL", 10, _result(False), None)] * (SPIKE_ROW_CAP + 1)
    with _store(rows) as conn:
        spikes, state = read_reply_spikes(conn, NOW)
    assert state == "truncated" and spikes and spikes[0]["peer"] == "cx"
    old = [("cx", "TERMINAL", ALERT_WINDOW_S + 100, _result(False), None)] * (SPIKE_ROW_CAP + 1)
    with _store(old) as conn:
        assert read_reply_spikes(conn, NOW)[1] == "read"  # the oldest row is outside the window: nothing was cut


def test_spike_text_is_one_clean_line():
    spikes = [{"peer": "cx", "rule": "ratio", "incomplete": 3, "total": 3, "window_s": SPIKE_WINDOW_S,
               "top_reason": "bad\nreason\x1b[31m" + "x" * 80}]
    report = {**DRIFT_REPORT, "installed_versions": {"cx": "9" * 60}, "observed_versions": {"cx": "1" * 60}}
    (alert,) = [a for a in alerts(facts_report=report, spikes=spikes) if a["code"] == "a8"]
    assert "\n" not in alert["kind"] and "\x1b" not in alert["kind"] and "\x1b" not in alert["top_reason"]
    assert len(alert["top_reason"]) <= 64 and len(alert["drift"]["installed"]) <= 40 and len(alert["drift"]["tested"]) <= 40


def _real_deliveries(tmp_path, count: int, *, complete: bool, peer: str = "cx", start: float | None = None):
    """Deliveries written by the real bridge store writer (finalize_terminal), one stream each; `start` sets the clock."""
    from tests.communication.harness.clock import ManualClock
    from tests.communication.bridge.test_retained_sessions import _ProviderTelemetryRuntime  # pyright: ignore[reportPrivateUsage]
    from tests.communication.bridge_helpers import bseed, more_stream
    from tests.communication.harness.bridge import BridgeHarness
    h = BridgeHarness(tmp_path / "ws", ManualClock(start) if start is not None else None)
    for i in range(count):
        stream = f"s{i}"
        (prompt,) = bseed(h, peers=("a", peer), stream=stream) if i == 0 else more_stream(h, stream, peers=("a", peer))
        token = h.acquire_claim(peer, stream, h.bridge.owner_id)
        did = h.bridge.begin_attempt(token, prompt)
        h.bridge._resolve_session(token, _ProviderTelemetryRuntime(peer), h.store.read_records(stream, 0, 1)[0], did)  # pyright: ignore[reportPrivateUsage]
        h.bridge.transition(token, did, "STARTED", "started")
        h.finalize_terminal(token, {"response": "x", "reply_complete": complete,
                                    "reply_completeness_version": REPLY_COMPLETENESS_VERSION}, did)
    return h


def test_the_real_store_writer_output_is_read(tmp_path):
    from datetime import datetime, timezone
    h = _real_deliveries(tmp_path, 3, complete=False)
    conn = sqlite3.connect(h.db_path)
    conn.row_factory = sqlite3.Row
    try:
        (stored,) = conn.execute("SELECT MAX(terminal_at) FROM bridge_deliveries").fetchone()
        # the harness clock is fake; read as of 10 s after the real stored terminal_at text
        now = datetime.strptime(stored, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc).timestamp() + 10
        spikes, state = read_reply_spikes(conn, now)
    finally:
        conn.close()
    assert state == "read" and [(s["peer"], s["incomplete"], s["total"]) for s in spikes or []] == [("cx", 3, 3)]


def test_cli_diag_plan_json_raises_a8_without_launching_a_provider(tmp_path, monkeypatch, capsys):
    import subprocess
    from peerhub.cli.app import main
    from peerhub.extensions.observation import ObservationStore
    import time
    h = _real_deliveries(tmp_path, 3, complete=False, start=time.time() - 5)
    ObservationStore(h.db_path)
    launched: list[str] = []
    real_popen = subprocess.Popen

    def spy(args, *a, **k):
        launched.append(" ".join(args) if isinstance(args, (list, tuple)) else str(args))
        return real_popen(args, *a, **k)

    monkeypatch.setattr(subprocess, "Popen", spy)
    main(["--db", str(h.db_path), "diag", "--plan", "--json"])
    plan = json.loads(capsys.readouterr().out)
    (spike,) = [a for a in plan["alerts"] if a["code"] == "a8"]
    assert (spike["peer"], spike["incomplete"], spike["total"]) == ("cx", 3, 3) and spike["severity"] == "high"
    assert plan["alert_sources"]["spikes"] == "read"
    assert not [cmd for cmd in launched if any(name in cmd.lower() for name in ("codex", "claude", "agy"))]


def test_explain_a8_names_the_recovery_recipe():
    (lesson,) = lesson_by_id("a8")
    text = " ".join(render_lesson(lesson).split())
    assert lesson["id"] == "monitor-states"
    assert "peerhub ask PEER --stream STREAM --request-id REQUEST_ID --json" in text
    assert "peerhub result PROMPT_ID" in text
    assert "shows only diagnostics and does not re-execute. Withheld text stays hidden." in text
    assert monitor_spike.SPIKE_RULE_TEXT in text
    assert any(item["id"] == "monitor-states" for item in load_lessons())
