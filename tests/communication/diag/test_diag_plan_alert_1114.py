"""#1114: display-only ALERT for a cc/cx plan change and for a complete response with every configured pool ABSENT."""
from __future__ import annotations

import json
import sqlite3
from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path

from peerhub.cli.diag_plan_view import plan_alerts, plan_decision, plan_json_fields, render_plan_text
from peerhub.extensions.diag_quota import plan_history

NOW = datetime(2026, 12, 14, 2, 0, tzinfo=timezone.utc).timestamp()
T1 = datetime(2026, 12, 12, 12, 56, tzinfo=timezone.utc).timestamp()
T2 = datetime(2026, 12, 14, 1, 5, tzinfo=timezone.utc).timestamp()
NR = "not reported by provider"


def _pool(peer: str, pool: str, state: str, reason: str | None = None) -> dict[str, object]:
    return {"kind": "quota", "subject_ref": peer, "resource_pool_ref": f"quota:{peer}:{pool}", "stored_state": state,
            "payload": {"reason": reason} if reason else {}}


def _failure(peer: str) -> dict[str, object]:
    return {"kind": "quota", "subject_ref": peer, "resource_pool_ref": None, "stored_state": "UNKNOWN",
            "payload": {"reason": "probe failed"}}


def test_plan_change_alert_names_previous_plan_and_since():
    alerts = plan_alerts([], {"cx": [(T2 + 60, "free"), (T2, "free"), (T1, "pro")]}, NOW)
    assert [(a["code"], a["subject"], a["kind"]) for a in alerts] == [
        ("cx_plan_changed", "cx", "plan pro -> free since 12-14 01:05Z")]


def test_same_plan_and_old_change_raise_no_alert():
    assert plan_alerts([], {"cx": [(T2, "pro"), (T1, "pro")], "cc": []}, NOW) == []
    assert plan_alerts([], {"cx": [(T2, "free"), (T1, "pro")]}, T2 + 8 * 86400) == []


def test_all_pools_absent_on_complete_response_alerts_for_every_peer():
    items = [_pool(peer, pool, "ABSENT", f"{NR}; plan=unknown") for peer, pool in
             (("cc", "5H"), ("cc", "7D"), ("cx", "X-7D"), ("ag", "G-X"))]
    alerts = plan_alerts(items, {}, NOW)
    assert {a["code"]: a["kind"] for a in alerts} == {
        "cc_pools_absent": "5H, 7D not reported (subscription lapsed?)",
        "cx_pools_absent": "X-7D not reported (subscription lapsed?)",
        "ag_pools_absent": "G-X not reported (subscription lapsed?)"}


def test_partial_or_failed_response_raises_no_absent_alert():
    partial = [_pool("cx", "X-7D", "ABSENT", NR), _pool("cx", "X-30D", "MEASURED")]
    failed = [_pool("cc", "5H", "ABSENT", NR), _failure("cc")]
    unknown_pool = [_pool("ag", "G-X", "UNKNOWN")]
    assert plan_alerts(partial + failed + unknown_pool, {}, NOW) == []


def _decision(rows: list[dict[str, object]], frame: dict[str, object] | None = None):
    data = {"read_at": NOW, "profiles": {}, "pools": []}
    return plan_decision(data, frame=frame, admission={}, deferred_kinds=frozenset(), version="t", plan_alert_rows=rows)


def test_alert_line_and_json_shape():
    rows = plan_alerts([_pool("cx", "X-7D", "ABSENT", NR)], {"cx": [(T2, "free"), (T1, "pro")]}, NOW)
    decision = _decision(rows, frame={"alerts": []})
    text = render_plan_text(decision, admission_lines=[])
    assert "ALERT cx: plan pro -> free since 12-14 01:05Z -> " in text
    assert "ALERT cx: X-7D not reported (subscription lapsed?) -> " in text
    alerts = plan_json_fields(decision)["alerts"]
    assert set(alerts[0]) == {"code", "subject", "kind", "severity", "action"}
    json.dumps(alerts)


def test_no_alert_rows_keep_decision_unchanged():
    assert _decision([], frame={"alerts": []})["alerts"] == []
    assert _decision([], frame=None)["alerts"] is None


def test_plan_history_reads_account_and_quota_plans(tmp_path: Path):
    db = tmp_path / "obs.db"
    with closing(sqlite3.connect(db)) as conn:
        conn.execute("CREATE TABLE observations (capture_seq INTEGER PRIMARY KEY, subject_ref TEXT, kind TEXT, state TEXT, "
                     "payload_json TEXT, effective_at_us INTEGER)")
        rows = [("cx", "quota", "ABSENT", {"reason": f"{NR}; plan=pro"}, T1),
                ("cx", "account", "MEASURED", {"plan": "pro", "plan_status": "reported"}, T1 + 10),
                ("cx", "quota", "ABSENT", {"reason": f"{NR}; plan=free"}, T2),
                ("cx", "quota", "ABSENT", {"reason": f"{NR}; plan=unknown"}, T2 + 5),
                ("cc", "account", "UNKNOWN", {"plan": "max", "plan_status": "reported"}, T2)]
        conn.executemany("INSERT INTO observations (subject_ref, kind, state, payload_json, effective_at_us) VALUES (?,?,?,?,?)",
                         [(s, k, st, json.dumps(p), int(t * 1_000_000)) for s, k, st, p, t in rows])
        conn.commit()
    history = plan_history(db)
    assert [plan for _, plan in history["cx"]] == ["free", "pro", "pro"]
    assert history["cc"] == []
    assert plan_history(tmp_path / "missing.db") == {}
