"""One captured read projected through the offline public entry points."""
import json
from pathlib import Path

from peerhub.cli.app import main
from peerhub.cli import monitor
from peerhub.cli.monitor_view import decision_payload, render_grouped_frame
from peerhub.extensions.monitor_alerts import merge_activity_frame
from peerhub.extensions.monitor_read_model import render_monitor_frame
from tests.communication.diag.test_diag_plan_339 import DAY, NOW, _item, _report
from tests.communication.harness.bridge import BridgeHarness


def test_monitor_shared_facts(monkeypatch, capsys):
    rows = [_item("cc", "C-7D", .624125, span=7 * DAY, elapsed=3 * DAY),
            _item("cc", "F-7D", .81, span=7 * DAY, elapsed=2 * DAY),
            _item("cx", "X-1D", None, span=DAY, elapsed=7200, state="ABSENT", reason="not reported by provider")]
    observations = [{**row, "peer_id": row["subject_ref"], "pool_ref": row["resource_pool_ref"],
                     "stored_state": row["state"], "last_measurements": row["payload"]}
                    for row in rows]
    profiles = [{"profile": "cc.standard", "fields": {"pools": {"value": ["C-7D"]}}},
                {"profile": "cc.fable", "fields": {"pools": {"value": ["C-7D", "F-7D"]}}}]
    tally = {"verified_busy": 1, "verified_live": 2, "coverage": "partial", "unregistered": 1}
    activity = {"status": "OK", "data": {"counts": {"running": 4},
                "_run_health": {"run": 3, "overdue": 1, "orphan": 0}, "_lead_tally": tally}}
    raw = {"schema_version": "2.0", "status": "PARTIAL", "read_at": NOW,
           "store": {"database_size_bytes": 459591680}, "errors": {"scope_cap": "truncated"},
           "alerts": [], "alert_sources": {"activity": "read"}, "_human_observations": observations,
           "groups": {"activity": activity, "context": {"status": "OK", "data": {"_lead_tally": tally}},
                      "capacity": {"status": "OK", "data": {"observations": observations}}}}

    def read(_db, groups, **_kw):
        return {**raw, "groups": {group: raw["groups"][group] for group in groups if group in raw["groups"]}}

    monkeypatch.setattr("peerhub.extensions.monitor_read_model.render_monitor_frame", read)
    monkeypatch.setattr("peerhub.extensions.diag_quota.read_quota_snapshot", lambda *a, **kw: _report(*rows))
    monkeypatch.setattr("peerhub.extensions.diag_running.sample_load", lambda *a, **kw: {"active": 2, "peers": {}})
    monkeypatch.setattr("peerhub.cli.store_select.report_missing_store", lambda *a, **kw: False)
    monkeypatch.setattr(monitor, "_cached_profiles", lambda *a: profiles)
    monkeypatch.setattr(monitor, "monitor_auto_probe", lambda _args: False)
    exists = monitor.Path.exists
    monkeypatch.setattr(monitor.Path, "exists", lambda path: path.name == "synthetic.db" or exists(path))
    argv = ["--db", "synthetic.db"]
    assert main([*argv, "monitor", "--snapshot", "--json"]) == 0
    snapshot = json.loads(capsys.readouterr().out)
    assert snapshot["schema_version"] == "2.0" and snapshot["status"] == "PARTIAL"
    assert snapshot["groups"]["activity"] == {"status": "OK", "data": {"counts": {"running": 4}}}
    assert snapshot["groups"]["context"] == {"status": "OK", "data": {}}
    decision = snapshot["decision"]
    assert decision["store"]["database_size_bytes"] == snapshot["store"]["database_size_bytes"] == 459591680
    assert "_human_observations" not in snapshot
    assert decision["db_read"] == {"state": "ok", "affected": [], "history_sampled": True}
    assert decision["runs"]["open"] == 4 and decision["leads"] == tally
    assert decision["runs"]["run"] == 3
    assert decision["plan_absent"] == 1
    child = next(pool for pool in decision["pools"] if pool["ref"].endswith(":F-7D"))
    assert child["parent"] == "quota:cc:C-7D" and child["left_pct"] == .624125 * 100
    assert child["own_left_pct"] == 81

    assert main([*argv, "monitor", "--snapshot", "--group", "activity", "--json"]) == 0
    legacy, key, rest = capsys.readouterr().out.partition(',"decision":')
    projected, end = json.JSONDecoder().raw_decode(rest)
    assert key and projected["leads"] == tally
    assert (legacy + rest[end:]).encode("utf-8") == (
        b'{"schema_version":"2.0","status":"PARTIAL","read_at":1794134880.0,'
        b'"store":{"database_size_bytes":459591680},"errors":{"scope_cap":"truncated"},'
        b'"alerts":[],"alert_sources":{"activity":"read"},"groups":{"activity":{"status":"OK","data":'
        b'{"counts":{"running":4}}}},"selected_groups":["activity"],'
        b'"available_groups":["overview","activity","peers","execution","sessions","usage","context","capacity",'
        b'"runtime","coverage","store","system"],"preference":{"status":"OK","source":"command","reason":null},'
        b'"store_selection":{"path":' + json.dumps(str(Path("synthetic.db").resolve())).encode("ascii")
        + b',"source":"explicit"}}\n'
    )

    assert main([*argv, "monitor", "--snapshot", "--group", "context", "--json"]) == 0
    context = json.loads(capsys.readouterr().out)
    assert context["groups"]["context"]["data"] == {} and context["decision"]["leads"] == tally

    assert main([*argv, "monitor", "--cycles", "1", "--json"]) == 0
    for line in capsys.readouterr().out.splitlines():
        assert json.loads(line)["snapshot"]["decision"] == decision

    assert main([*argv, "diag", "--plan", "--json", "--monitor", "summary"]) == 0
    output = capsys.readouterr().out
    assert len(output.encode("utf-8")) <= 2000
    summary = json.loads(output)
    assert summary["run"] == [2, None] and summary["run_open"] == 4
    assert summary["leads"] == [1, 2] and summary["lead_coverage"] == "partial"
    assert main([*argv, "diag", "--plan", "--json"]) == 0
    planned = {row["resource_pool_ref"]: row for row in json.loads(capsys.readouterr().out)["pools"]}
    words = {"spend": "use", "hold": "ok", "rest": "rest", "blocked": "wait"}
    for row in summary["pools"]:
        decoded = dict(zip(summary["pool_cols"], row, strict=True))
        expected = next(pool for pool in decision["pools"] if pool["ref"] == decoded["ref"])
        for key in ("ref", "parent", "left_pct", "pace_pp", "state"):
            assert decoded[key] == expected[key]
        assert decoded["action"] == ("refresh" if expected["action"] == "refresh"
                                     else words[planned[decoded["ref"]]["action"]])

    static = {**raw, "configured_profiles": profiles}
    text = render_grouped_frame(static, view="plain", unicode=False, width=118)
    assert "C-7D" in text and "F-7D" in text and "62.41%" in text
    changed_activity = {**raw, "groups": {"activity": {**activity, "data": {
        **activity["data"], "_lead_tally": {**tally, "verified_busy": 0}, "counts": {"running": 2}}}},
        "errors": {}, "read_at": NOW + 5}
    merged = merge_activity_frame({**raw, "decision": decision}, changed_activity)
    newer = monitor.monitor_json_payload({**merged, "store_selection": snapshot["store_selection"],
                                          "observation_store": {"path": "other.db"}})["decision"]
    assert newer["leads"]["verified_busy"] == 0 and newer["runs"]["open"] == 2
    assert newer["runs"]["read_at"] == NOW + 5 and newer["read_at"] == NOW
    assert newer["pools"] == decision["pools"] and newer["separate_observation_store"]


def test_reader_keeps_decision_facts_private(tmp_path):
    harness = BridgeHarness(tmp_path / "workspace")
    frame = render_monitor_frame(str(harness.db_path), ["activity"], read_at=NOW)
    data = frame["groups"]["activity"]["data"]
    assert data["_run_health"]["run"] == 0 and data["_lead_tally"]["verified_live"] == 0
    wire = decision_payload(frame, [])
    assert wire["decision"]["runs"]["run"] == 0 and wire["decision"]["leads"]["verified_live"] == 0
    assert wire["groups"]["activity"]["data"] == {
        key: value for key, value in data.items() if key not in {"_run_health", "_lead_tally"}
    }
