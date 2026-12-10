"""The static monitor and its opt-in plan projection."""
from __future__ import annotations

import json
import sqlite3
from typing import Any

import pytest

from peerhub.cli import app, monitor, store_select
from peerhub.cli.monitor_layout import cell_width
from peerhub.cli.monitor_legend import FRAME_SECTION_ORDER, SCOPED_SECTION_ORDER
from peerhub.cli.monitor_view import render_grouped_frame
from peerhub.extensions import diag_quota, diag_running, monitor_quota, monitor_read_model, monitor_system
from peerhub.extensions.diag import DiagnosticReport
from peerhub.extensions.monitor_sessions import read_session_groups
from tests.communication.diag.test_monitor_activity_view import NOW, SOURCES_READ
from tests.communication.diag.test_monitor_expand_rich import detail_payload

WARNINGS: dict[str, dict[str, Any]] = {
    "stopped": {"refresh_state": "STOPPED agy /usage consumed model tokens"},
    "stale": {"_quota_probe_notes": ["quota refresh overdue"]},
    "probe": {"refresh_warnings": ["cx:probe_timeout"]},
    "partial": {"status": "PARTIAL", "errors": {"activity": "OperationalError"},
                "alert_sources": {**SOURCES_READ, "activity": "truncated"}},
    "db": {"_store_note": "PEERHUB_DB overrides the workspace store"},
    "policy": {"_dispatch_policy": "dispatch excludes ag"},
}


def _actors() -> list[dict[str, Any]]:
    return [
        {"role": "lead", "label": "문서", "state": "busy", "used_tokens": 160_000, "limit_tokens": 200_000},
        {"role": "peer", "label": "cx review", "state": "resumed", "used_tokens": 80_000, "limit_tokens": 200_000,
         "activity": {"last_seen": NOW - 5}, "binding": {"model": "mock-cx"}},
    ]


def _payload() -> dict[str, Any]:
    payload = detail_payload()
    payload.pop("_nearest_store_path", None)
    payload["store_selection"] = {"path": "D:/fixture/.peerhub/store.db", "source": "env"}
    payload["groups"]["context"]["data"]["actors"] = _actors()
    return payload


@pytest.mark.parametrize("width", [40, 80, 100])
@pytest.mark.parametrize("expand", [False, True])
@pytest.mark.parametrize("rich", [False, True])
@pytest.mark.parametrize("case", [*WARNINGS, "all"])
def test_two_physical_header_lines(width: int, expand: bool, rich: bool, case: str) -> None:
    payload = _payload()
    for warning in WARNINGS.values() if case == "all" else (WARNINGS[case],):
        payload.update(warning)
    frame = render_grouped_frame(payload, width=width, expand=expand, view="rich" if rich else "plain",
                                 unicode=rich, links=rich, color=rich, text_encoding=None if rich else "cp949")
    lines = frame.splitlines()
    assert all(cell_width(line) < width for line in lines)
    assert "ATTN" in lines[0] and "[DB:env]" in lines[1]
    assert ["Z" in line for line in lines[:2]] == [width >= 80, width < 80]
    assert all("PeerHub Monitor" not in line for line in lines[2:])
    assert "PACE(pp)=EVN-LEFT" not in frame and "ok enough | low" not in frame and "LEFT step" not in frame
    if expand:
        assert "ATTN details" in lines[2]
        assert frame.index("ATTN details") < frame.index("D:/fixture") < frame.index("POOLS")
        if case in {"all", "stale", "policy"}:
            assert any(phrase in frame for phrase in ("quota refresh overdue", "dispatch excludes ag"))
    if not rich:
        frame.encode("cp949")
        if expand:
            bar = {40: "######|##.....", 80: "#####|##.....", 100: "############|#####.........."}[width]
            assert any(line.startswith(" cc C-7D ") and bar in line and "63%" in line for line in lines)


@pytest.mark.parametrize("expand,adaptive", [(False, False), (True, False), (False, True)])
def test_six_row_view_reserves_context_ahead_of_history(expand: bool, adaptive: bool) -> None:
    lines = render_grouped_frame(_payload(), width=40, height=7, view="plain", unicode=False,
                                 expand=expand, adaptive=adaptive).splitlines()
    assert len(lines) <= 6
    assert "ATTN" in lines[0] and "[DB:env]" in lines[1]
    if expand or adaptive:  # #799: a frame without a key reader is the top of its document (D1: POOLS last)
        assert any(line.startswith(" cc C-7D") for line in lines) and "rows hidden" in lines[-1]
    else:  # design 08 D1: the compact frame keeps every heading with its count, POOLS last
        assert any(line.startswith("SESSIONS") for line in lines)
    assert not any("RECENT" in line for line in lines)


def test_zero_alerts_and_wide_cx_row() -> None:
    payload = _payload()
    payload.update(alerts=[], alert_sources=SOURCES_READ)
    frame = render_grouped_frame(payload, width=100, view="plain", unicode=False, expand=True)
    assert frame.startswith("OK")
    assert "ATTN details | 0 alerts" in frame
    assert any("peer cx review" in row and "80k/200k" in row and "mock-cx" in row for row in frame.splitlines())
    assert "alerts" not in FRAME_SECTION_ORDER and "alerts" not in SCOPED_SECTION_ORDER


def _session_store() -> sqlite3.Connection:
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    conn.executescript("""
        CREATE TABLE bridge_session_history(
            session_handle, stream_id, peer_id, session_generation, runtime_kind,
            binding, state, resumable, last_seen, created_at, tombstoned_at, vendor_session_id);
        CREATE TABLE bridge_session_monitor_stats(
            session_handle, binding_json, latest_telemetry_seq, reuse_count, fresh_count);
        CREATE TABLE bridge_evidence(seq, kind, stream_id, peer_id, detail);
    """)
    conn.executemany("INSERT INTO bridge_session_history VALUES (?, 'review', 'cx', ?, 'cx', '{}', "
                     "'retained', 1, 5, 1, NULL, NULL)", ((f"session-{i}", i) for i in range(1, 102)))
    return conn


def test_bounded_session_page_continues_without_repeating_rows() -> None:
    conn = _session_store()
    first: dict[str, Any] = {}
    second: dict[str, Any] = {}
    try:
        read_session_groups(conn, ["context"], first, {}, "fixture.db", None)
        page = first["context"]["data"]["session_page"]
        assert page == {"returned": 100, "total": 101, "next_before": 2}
        read_session_groups(conn, ["context"], second, {}, "fixture.db", None, session_before=page["next_before"])
        assert second["context"]["data"]["session_page"] == {"returned": 1, "total": 101, "next_before": None}
        assert [row["handle"] for row in second["context"]["data"]["sessions"]] == ["session-1"]
    finally:
        conn.close()


def test_plan_monitor_and_snapshot_share_frozen_evidence(monkeypatch: pytest.MonkeyPatch,
                                                        capsys: pytest.CaptureFixture[str]) -> None:
    frozen = _payload()
    frozen["groups"]["system"] = {"status": "OK", "data": {"ram_free_gb": 18, "cpu_busy_pct": 33,
        "gpu_status": "partial", "gpu_observed_at": NOW, "gpu_reason": "unavailable_field",
        "gpus": [{"index": 0, "name": "Fixture GPU", "utilization_pct": None,
                  "vram_used_mib": 8192, "vram_total_mib": 12288}]}}
    frozen["groups"]["context"]["data"]["session_page"] = {"returned": 100, "total": 101, "next_before": "scoped-cursor"}
    reads: list[tuple[str, dict[str, Any]]] = []

    def read(db_path: str, groups: list[str], **options: Any) -> dict[str, Any]:
        reads.append((db_path, options))
        return {**frozen, "selected_groups": groups}

    monkeypatch.setattr(monitor_read_model, "render_monitor_frame", read)
    monkeypatch.setattr(diag_quota, "read_quota_snapshot", lambda *_a, **_kw: DiagnosticReport("OK", NOW, {}, {}))
    monkeypatch.setattr(diag_running, "sample_load", lambda *_a, **_kw: {"ram_free_gb": 18, "cpu_busy_pct": 33})
    monkeypatch.setattr(monitor_system, "probe_gpus", lambda: pytest.fail("unexpected GPU probe"))
    monkeypatch.setattr(app, "select_store", lambda *_a, **_kw: store_select.StoreSelection("work.db", "explicit"))
    monkeypatch.setattr(store_select, "report_missing_store", lambda *_a, **_kw: False)
    monkeypatch.setattr(monitor, "_lead_reader", lambda **_kw: ([], {}))

    assert app.main(["diag", "--plan", "--json"]) == 0
    default = json.loads(capsys.readouterr().out)
    # Design 08 D4: one read of the decision groups gives HOST and the alerts; the snapshot stays out of the plan.
    assert "monitor" not in default and len(reads) == 1 and default["host"]["gpus"][0]["vram_total_gib"] == 12
    for option in ("--pick", "--brief"):
        assert app.main(["diag", "--plan", option]) == 0
        capsys.readouterr()
    assert len(reads) == 1

    assert app.main(["monitor", "--snapshot", "--json"]) == 0
    snap = json.loads(capsys.readouterr().out)
    assert app.main(["diag", "--plan", "--json", "--monitor", "--observation-db", "observations.db"]) == 0
    plan = json.loads(capsys.readouterr().out)
    assert {key: value for key, value in plan.items() if key not in {"monitor", "decision"}} == {
        key: value for key, value in default.items() if key != "decision"}
    assert default["decision"]["separate_observation_store"] is False
    assert plan["decision"] == plan["monitor"]["decision"]
    assert plan["decision"]["separate_observation_store"] is True
    for key in ("schema_version", "selected_groups", "groups", "alerts", "alert_sources", "errors"):
        assert plan["monitor"][key] == snap[key]
    assert reads[-1][0] == "work.db"
    assert reads[-1][1]["observation_db"].endswith("observations.db")
    assert reads[-1][1]["read_at"] == NOW
    assert reads[-1][1]["load"] == plan["load"]
    cursor = snap["groups"]["context"]["data"]["session_page"]["next_before"]
    assert app.main(["monitor", "--snapshot", "--json", "--session-before", str(cursor)]) == 0
    assert reads[-1][1]["session_before"] == "scoped-cursor"

def test_projection_reads_context_and_quota_from_their_selected_stores(monkeypatch: pytest.MonkeyPatch) -> None:
    work = _session_store()
    observation = sqlite3.connect(":memory:")
    work.execute("UPDATE bridge_session_history SET session_handle = 'work-only' WHERE rowid = 101")
    work.commit()
    observation.execute("PRAGMA application_id = 12")
    sources: list[str] = []
    read_quota = monitor_quota.read_quota_groups

    def connect(database: str, **_options: Any) -> sqlite3.Connection:
        assert "mode=ro" in database
        if "observations.db" in database:
            sources.append("observations")
            return observation
        sources.append("work")
        return work

    def quota(conn: sqlite3.Connection, groups: list[str], output: dict[str, Any],
              errors: dict[str, str], now: float) -> monitor_quota.QuotaSnapshot:
        assert conn.execute("PRAGMA application_id").fetchone()[0] == 12
        return read_quota(conn, groups, output, errors, now)

    monkeypatch.setattr(sqlite3, "connect", connect)
    monkeypatch.setattr(monitor_quota, "read_quota_groups", quota)
    monkeypatch.setattr(monitor_system.psutil, "cpu_percent", lambda **_kw: pytest.fail("extra CPU sample"))
    monkeypatch.setattr(monitor_system, "probe_gpus", lambda: {
        "gpu_status": "unavailable", "gpu_observed_at": None, "gpu_reason": "utility_unavailable", "gpus": [],
    })
    frame = monitor_read_model.render_monitor_frame(
        "work.db", ["context", "capacity", "system"], read_at=NOW, observation_db="observations.db",
        load={"ram_free_gb": 18, "cpu_busy_pct": 33},
    )
    assert sources == ["work", "observations"]
    context = frame["groups"]["context"]["data"]
    assert context["sessions"][0]["handle"] == "work-only"
    actor = context["actors"][0]
    assert actor["role"] == "peer" and actor["handle"] == "work-only" and actor["generation"] == 101
    assert actor["reason"] == "missing_registration" and actor["used_tokens"] is None
    assert actor["resume"]["resumable"] is True
    assert context["lead_coverage"] is None
    system = frame["groups"]["system"]["data"]
    assert system["ram_free_gb"] == 18 and system["cpu_busy_pct"] == 33 and system["gpus"] == []
