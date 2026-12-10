"""#339: `peerhub diag --plan` - read-only per-pool spend/hold/rest/blocked from stored observations."""
from __future__ import annotations

import hashlib
import json
import socket
import sqlite3
import subprocess
import sys
import time
from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path

import pytest

from peerhub.cli.app import main
from peerhub._console import visible_len
from peerhub.cli.view import PLAN_BUDGET_COLUMN, render_plan
from peerhub.extensions.diag_read_model import plan_action, plan_data
from peerhub.core.load_limits import ResourceSample, format_load, load_snapshot
from peerhub.core.quota_policy import QUOTA_TTL_SECONDS
from peerhub.extensions.diag import DiagnosticReport, Section
from tests.communication.harness.observation import ObservationHarness

NOW = 1794134880.0  # 2026-11-08 10:48Z
DAY, HOUR = 86400.0, 3600.0
PLAN_TEXT_TOKEN_BUDGET = 450
PLAN_TEXT_CHARS_PER_TOKEN = 3  # Character budget proxy for the sample's punctuation-heavy output.


# --- action classification (pure) ----------------------------------------------------------------

@pytest.mark.parametrize("left,pace,forecast,action", [
    (None, None, "unknown", "blocked"),        # unknown / n/a evidence
    (0.0, 30.0, "exhausted", "blocked"),       # out
    (0.0, None, "unknown", "blocked"),         # 0% left even without a projection
    (55.0, -5.0, "expired", "hold"),           # window already reset: left is not current
    (40.0, 2.0, "threat", "rest"),             # forecast exhausts before reset
    (40.0, -12.0, "threat", "rest"),           # forecast wins over a spend-sized PACE
    (40.0, 20.0001, "on_pace", "rest"),        # just above +20 (owner 2026-11-22: up to +20 is fine)
    (40.0, 20.0000000001, "on_pace", "rest"),
    (40.0, 20.0, "on_pace", "hold"),           # boundary +20 is still hold
    (40.0, 10.0001, "on_pace", "hold"),        # +10 used to be rest
    (40.0, 0.0, "on_pace", "hold"),
    (40.0, -9.9999, "on_pace", "hold"),        # just above -10
    (40.0, -9.9999999999, "on_pace", "hold"),
    (40.0, -10.0, "on_pace", "spend"),         # boundary -10 is spend
    (40.0, -10.0000000001, "on_pace", "spend"),
    (90.0, -30.0, "insufficient", "spend"),
    (80.0, -20.0, "stale", "hold"),            # old headroom requires a refresh
    (40.0, None, "unknown", "hold"),           # left known, PACE unknown
])
def test_plan_action_branches_and_boundaries(left, pace, forecast, action):
    got, reason = plan_action(left, pace, forecast)
    assert got == action and reason
    if forecast == "stale":
        assert "refresh" in reason


# --- report-level rows ---------------------------------------------------------------------------

def _item(peer, pool, remaining, *, span, elapsed, state="MEASURED", reason=None, age=10.0):
    measured = NOW - age
    start = measured - elapsed
    payload = {"remaining_fraction": remaining, "window_started_at": start, "resets_at": start + span}
    if reason is not None:
        payload = {"reason": reason}
    return {"kind": "quota", "subject_ref": peer, "resource_pool_ref": f"quota:{peer}:{pool}", "state": state,
            "age_seconds": age, "ttl_seconds": QUOTA_TTL_SECONDS, "observed_at": datetime.fromtimestamp(measured, timezone.utc).isoformat(),
            "payload": payload}


def _report(*items):
    return DiagnosticReport("OK", NOW, {}, {"observations": Section("observations", "OK", {"items": list(items)}),
                                            "resource_pools": Section("resource_pools", "OK", {"pools": []})})


def _by_pool(report):
    return {(p["peer"], p["pool"]): p for p in plan_data(report, {"path": "x", "source": "explicit"})["pools"]}


def test_plan_cli_uses_ascii_glyphs_on_strict_ascii_stdout():
    from tests.communication.harness.pkg_env import REPO, clean_env

    # Drive the real CLI with a read-only report fixture and a strict subprocess stdout.
    script = """
from peerhub.cli import store_select
from peerhub.core.load_limits import ResourceSample, load_snapshot
from peerhub.extensions import diag_quota, diag_running
from peerhub.extensions.adapters import profiles
from tests.communication.diag.test_diag_plan_339 import _report, _item, HOUR
store_select.report_missing_store = lambda *args, **kwargs: False
diag_quota.read_quota_snapshot = lambda *args, **kwargs: _report(
    _item("ag", "G-5H", None, span=5 * HOUR, elapsed=HOUR, state="ERROR", reason="probe error"))
diag_running.sample_load = lambda *args, **kwargs: load_snapshot({}, ResourceSample())
profiles.list_profiles = lambda *args, **kwargs: []
from peerhub.cli.app import main
raise SystemExit(main(["--db", "caf\\u00e9.db", "diag", "--plan", "--all"]))
"""
    result = subprocess.run([sys.executable, "-c", script], cwd=REPO, capture_output=True,
                            env=clean_env({"PYTHONIOENCODING": "ascii:strict"}), timeout=15)
    assert result.returncode == 0, result.stderr
    output = result.stdout.decode("ascii")
    assert "caf?.db" in output and "unknown (refresh: peerhub observation refresh --peers ag)" in output


def test_target_rate_is_left_over_hours_to_reset():
    # 84% left, 6d21h to reset -> 84 / 165 = 0.509 %/h (field example in #339), unrounded in JSON
    row = _by_pool(_report(_item("cc", "C-7D", .84, span=7 * DAY, elapsed=3 * HOUR - 10)))[("cc", "C-7D")]
    assert row["left_pct"] == pytest.approx(84.0)
    assert row["resets_in_seconds"] == pytest.approx(7 * DAY - 3 * HOUR)
    assert row["target_pct_per_hour"] == pytest.approx(84.0 / 165.0)
    assert row["binding"] == "C-7D"


def test_tiny_positive_observed_reserve_does_not_block_the_plan():
    report = _report(_item("ag", "G-5H", 1e-18, span=5 * HOUR, elapsed=2 * HOUR))
    row = _by_pool(report)[("ag", "G-5H")]
    assert row["left_pct"] == 1e-18 * 100
    assert row["forecast"] == "threat"
    assert row["action"] == "rest"
    assert "<0.01%" in render_plan(report)


def test_plan_exposes_reported_left_resolution_without_rounding_or_guessing():
    cc = _item("cc", "C-7D", 0.97, span=7 * DAY, elapsed=2 * DAY)
    alias = _item("other-cc", "C-5H", 0.89, span=5 * HOUR, elapsed=2 * HOUR)
    ag = _item("ag", "G-7D", 0.868362728273391724, span=7 * DAY, elapsed=2 * DAY)
    for item in (cc, alias):
        item["payload"]["remaining_step"] = 0.01
    report = _report(cc, alias, ag)
    raw = json.loads(json.dumps(plan_data(report, {})))
    by_peer = {p["peer"]: p for p in raw["pools"]}
    assert by_peer["cc"]["remaining_step"] == by_peer["other-cc"]["remaining_step"] == 0.01
    assert by_peer["ag"]["left_pct"] == ag["payload"]["remaining_fraction"] * 100
    assert "remaining_step" not in by_peer["ag"]
    text = render_plan(report)
    assert "97%" in text and "86.84%" in text
    assert text.splitlines().count("LEFT step 1%: C-5H, C-7D") == 1
    assert "LEFT step" not in render_plan(report, peers=frozenset({"ag"}))


def test_g_pools_are_labelled_gemini_in_plan_facts():
    row = _by_pool(_report(_item("ag", "G-7D", 0.97, span=7 * DAY, elapsed=2 * DAY)))[("ag", "G-7D")]
    assert row["family"] == "gemini"


def test_plan_json_preserves_numeric_precision_and_aligns_help_and_na_pools_label(capsys):
    from peerhub.cli.app import main
    from peerhub.core.load_limits import PLAN_NA_POOLS_LABEL

    assert PLAN_NA_POOLS_LABEL == "in-flight n/a pools:"
    data = plan_data(_report(
        _item("ag", "3P-5H", 0.721234567890123, span=5 * HOUR, elapsed=2 * HOUR),
        _item("ag", "3P-7D", 0.394910603761673, span=7 * DAY, elapsed=2.5 * DAY),
        _item("cx", "X-7D", 0.851234567890123, span=7 * DAY, elapsed=3.3 * DAY),
    ), {"path": "x", "source": "explicit"})
    by_pool = {p["pool"]: p for p in data["pools"]}
    assert by_pool["3P-7D"]["left_pct"] == 0.394910603761673 * 100
    assert by_pool["3P-5H"]["action"] == "rest" and by_pool["3P-5H"]["health"]["state"] == "ok" and by_pool["3P-5H"]["health"]["pace_band"] == "spend"
    raw_json = json.dumps(data)
    assert "39.49106" in raw_json and "72.12345" in raw_json
    from peerhub.extensions.diag_read_model import plan_gaps, plan_pools
    report = _report(
        _item("ag", "3P-5H", 0.721234567890123, span=5 * HOUR, elapsed=2 * HOUR),
        _item("ag", "3P-7D", 0.000000123456789, span=7 * DAY, elapsed=2.5 * DAY),
        _item("cx", "X-7D", 0.851234567890123, span=7 * DAY, elapsed=3.3 * DAY),
    )
    raw_pools = plan_pools(report)
    load = {"ram_free_gb": 5.999999123, "cpu_busy_pct": 79.999999, "active": 3}
    exact = json.loads(json.dumps(plan_data(report, {}, load)))
    assert exact["pools"] == [row for _, row, _ in raw_pools]
    assert exact["gaps"] == plan_gaps(raw_pools) and exact["load"] == load
    tiny = next(row for row in exact["pools"] if row["pool"] == "3P-7D")
    assert tiny["left_pct"] == 0.000000123456789 * 100 > 0
    assert tiny["health"]["reserve"] == "low"
    with pytest.raises(SystemExit) as exc:
        main(["diag", "--help"])
    assert exc.value.code == 0
    help_out = capsys.readouterr().out
    assert "target_pct_per_hour" in help_out and "PACE(pp)" in help_out and "--class" in help_out
    assert "JSON preserves numeric precision." in Path("docs/commands.md").read_text(encoding="utf-8")


def test_spare_5h_is_capped_by_its_7d_pool():
    # G-5H looks spare (84%, under pace) but G-7D runs over pace: both rows rest, binding G-7D.
    rows = _by_pool(_report(_item("ag", "G-5H", .84, span=5 * HOUR, elapsed=2 * HOUR),
                            _item("ag", "G-7D", .45, span=7 * DAY, elapsed=2.5 * DAY)))
    assert rows[("ag", "G-7D")]["pace_pt"] > 10
    assert rows[("ag", "G-5H")]["action"] == rows[("ag", "G-7D")]["action"] == "rest"
    assert rows[("ag", "G-5H")]["binding"] == rows[("ag", "G-7D")]["binding"] == "G-7D"
    assert "G-7D" in rows[("ag", "G-5H")]["reason"]
    assert rows[("ag", "G-5H")]["reason"].count("G-7D") == 1  # the decided window is not repeated as "; binding G-7D"


def test_empty_5h_gates_a_spare_7d():
    rows = _by_pool(_report(_item("ag", "G-5H", 0.0, span=5 * HOUR, elapsed=2 * HOUR),
                            _item("ag", "G-7D", .80, span=7 * DAY, elapsed=3.5 * DAY)))
    assert rows[("ag", "G-7D")]["action"] == rows[("ag", "G-5H")]["action"] == "blocked"
    assert rows[("ag", "G-7D")]["binding"] == "G-5H"
    assert "G-5H" in rows[("ag", "G-7D")]["reason"]


@pytest.mark.parametrize("state", ["UNKNOWN", "ABSENT"])
def test_unknown_or_na_5h_does_not_gate_its_7d(state):
    rows = _by_pool(_report(_item("cx", "X-5H", None, span=5 * HOUR, elapsed=HOUR, state=state),
                            _item("cx", "X-7D", .90, span=7 * DAY, elapsed=3.5 * DAY)))
    assert rows[("cx", "X-5H")]["action"] == "blocked"   # its own evidence is unknown
    assert rows[("cx", "X-7D")]["action"] == "spend" and rows[("cx", "X-7D")]["binding"] == "X-7D"


def test_expired_5h_does_not_block():
    # Stored 10 min ago, the 5H window reset 5 min ago: its 10% left is no longer current.
    rows = _by_pool(_report(_item("cx", "X-5H", .10, span=5 * HOUR, elapsed=5 * HOUR - 300, age=600.0),
                            _item("cx", "X-7D", .90, span=7 * DAY, elapsed=3.5 * DAY)))
    assert rows[("cx", "X-5H")]["forecast"] == "expired" and rows[("cx", "X-5H")]["action"] == "hold"
    assert rows[("cx", "X-7D")]["action"] == "spend" and rows[("cx", "X-7D")]["binding"] == "X-7D"
    assert "X-5H" not in rows[("cx", "X-7D")]["reason"]


@pytest.mark.parametrize("reason,shown", [
    ("not reported by provider; plan=prolite", "n/a (plan omits)"),
    ("disabled by provider: 3P quota switched off", "n/a (disabled by provider)"),
])
def test_not_applicable_window_is_na_and_never_gates(reason, shown):
    rows = _by_pool(_report(_item("cx", "X-5H", None, span=5 * HOUR, elapsed=HOUR, state="ABSENT", reason=reason),
                            _item("cx", "X-7D", .90, span=7 * DAY, elapsed=3.5 * DAY)))
    na = rows[("cx", "X-5H")]
    assert na["action"] == "n/a" and na["reason"] == shown and "refresh" not in na["reason"]
    assert rows[("cx", "X-7D")]["action"] == "spend" and rows[("cx", "X-7D")]["binding"] == "X-7D"
    out = render_plan(_report(_item("cx", "X-5H", None, span=5 * HOUR, elapsed=HOUR, state="ABSENT", reason=reason)),
                      width=100, store_path="p", store_source="env")
    assert f"n/a: cx X-5H {shown.removeprefix('n/a ')}" in out and "blocked" not in out


@pytest.mark.parametrize("reason,action", [("not reported by provider; plan=unknown", "n/a"),
                                           ("disabled by provider: weekly limit reached", "blocked")])
def test_aged_plan_omission_stays_na_but_aged_disabled_bucket_needs_refresh(reason, action):
    # Owner rule: a window the plan omits stays n/a after its TTL; a provider-disabled bucket is temporary (#328).
    rows = _by_pool(_report(_item("cc", "C-5H", None, span=5 * HOUR, elapsed=HOUR, state="ABSENT",
                                  reason=reason, age=600.0)))
    assert rows[("cc", "C-5H")]["action"] == action


def test_legend_fits_default_width():
    out = render_plan(_report(), width=100, store_path="p", store_source="default")
    assert len(out.splitlines()[0]) <= 100 and "pool group, then profile id" in out.splitlines()[0]


def test_plan_wraps_left_step_legend_at_requested_width():
    rows = [_item(peer, pool, .8, span=7 * DAY, elapsed=DAY) for peer, pool in (("cc", "C-7D"), ("cx", "X-7D"))]
    for row in rows:
        row["payload"]["remaining_step"] = .01
    report = _report(*rows)
    wide = render_plan(report, width=120).splitlines()
    narrow = render_plan(report, width=20).splitlines()
    (legend,) = [line for line in wide if line.startswith("LEFT step")]
    start = next(i for i, line in enumerate(narrow) if line.startswith("LEFT step"))
    assert len(narrow[start:]) > 1 and all(len(line) <= 20 for line in narrow[start:])
    assert " ".join(narrow[start:]) == legend


def test_5h_never_drives_spend_over_a_holding_7d():
    rows = _by_pool(_report(_item("cc", "C-5H", .95, span=5 * HOUR, elapsed=4 * HOUR),
                            _item("cc", "C-7D", .50, span=7 * DAY, elapsed=3.5 * DAY)))
    assert rows[("cc", "C-5H")]["action"] == rows[("cc", "C-7D")]["action"] == "hold"


def test_unrelated_families_do_not_bind_each_other():
    rows = _by_pool(_report(_item("ag", "G-7D", .90, span=7 * DAY, elapsed=3.5 * DAY),
                            _item("ag", "A-7D", 0.0, span=7 * DAY, elapsed=3.5 * DAY)))
    assert rows[("ag", "G-7D")]["action"] == "spend" and rows[("ag", "A-7D")]["action"] == "blocked"


def test_json_shape():
    data = plan_data(_report(_item("cx", "X-7D", .15, span=7 * DAY, elapsed=4 * DAY)), {"path": "p", "source": "env"})
    assert set(data) == {"schema_version", "status", "read_at", "store_selection", "legend", "pools", "gaps",
                         "reset_credits", "reset_credit_legend", "early_restarts"}
    assert data["store_selection"] == {"path": "p", "source": "env"}
    (row,) = data["pools"]
    assert {"peer", "pool", "resource_pool_ref", "left_pct", "resets_in_seconds", "target_pct_per_hour",
            "pace_pt", "forecast", "binding", "action", "reason"} <= row.keys()
    assert row["action"] in {"spend", "hold", "rest", "blocked"}
    json.dumps(data)


def test_plain_table_columns_and_legend():
    out = render_plan(_report(_item("cx", "X-7D", .15, span=7 * DAY, elapsed=4 * DAY)), width=120,
                      store_path="D:/w/.peerhub/core.db", store_source="explicit")
    lines = out.splitlines()
    assert "order: pool group, then profile id" in lines[0]
    assert "D:/w/.peerhub/core.db (explicit)" in lines[1]
    assert any(line.startswith("rest: cx X-7D") for line in lines)


def test_plan_profiles_footer_wraps_within_the_sample_text_budget():
    families = {"ag": "G", "cc": "C", "cx": "X"}
    windows = {"5H": 5 * HOUR, "7D": 7 * DAY}
    items = [_item(peer, f"{family}-{window}", .8, span=span, elapsed=span / 2)
             for peer, family in families.items() for window, span in windows.items()]
    profiles = {f"{family}-{window}": [f"{peer}.effort", f"{peer}.standard"]
                for peer, family in families.items() for window in windows}
    width = 100
    load = load_snapshot({}, ResourceSample())
    out = render_plan(_report(*reversed(items)), width=width, store_path="D:/w/.peerhub/core.db",
                      store_source="explicit", load=load, profiles_by_pool=profiles)
    lines = out.splitlines()
    names = [line.split()[0] for line in lines if "fit unknown" in line]
    assert names == sorted({name for group in profiles.values() for name in group})
    assert sum(" | RESET " in line for line in lines) == len(items)
    assert lines[-1] == format_load(load)
    assert len(out.encode()) <= 2048


# --- CLI: read-only, no refresh, no provider call -------------------------------------------------

def _seed(db: Path) -> None:
    now = time.time()
    rows = [("cc", "quota:cc:C-7D", .90, now - 3.5 * DAY, now + 3.5 * DAY),
            ("cx", "quota:cx:X-7D", .15, now - 4 * DAY, now + 3 * DAY)]
    ts = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(now - 5))
    with closing(sqlite3.connect(db)) as c:
        for i, (peer, pool, rf, start, reset) in enumerate(rows):
            c.execute("INSERT INTO observations (observation_id, subject_ref, resource_pool_ref, kind, source, state, payload_json, "
                      "observed_at, captured_at, effective_at_us) VALUES (?,?,?,?,?,?,?,?,?,?)",
                      (f"o{i}", peer, pool, "quota", "test", "MEASURED",
                       json.dumps({"remaining_fraction": rf, "window_started_at": start, "resets_at": reset}), ts, ts, int(now * 1e6)))
        c.commit()


@pytest.fixture
def plan_store(tmp_path, monkeypatch):
    db = Path(ObservationHarness(tmp_path / "ws").db_path)
    _seed(db)

    def forbid(*_a, **_k):
        raise AssertionError("diag --plan must not refresh or call a provider")
    # Class-level guards: provider CLIs are subprocesses, provider APIs are sockets; refresh needs one of them.
    monkeypatch.setattr(subprocess.Popen, "__init__", forbid)
    monkeypatch.setattr(socket.socket, "connect", forbid)
    # HOST reads GPUs through nvidia-smi, a local probe rather than a provider; keep it out of this guard.
    monkeypatch.setattr("peerhub.extensions.monitor_system.probe_gpus", lambda **_k: {
        "gpu_status": "unavailable", "gpu_observed_at": None, "gpu_reason": "utility_unavailable", "gpus": []})
    monkeypatch.setenv("COLUMNS", "200")
    return db


def test_cli_plan_json_is_read_only(plan_store, capsys):
    before = hashlib.sha256(plan_store.read_bytes()).hexdigest()
    assert main(["--db", str(plan_store), "diag", "--plan", "--json"]) == 0
    data = json.loads(capsys.readouterr().out)
    rows = {p["pool"]: p for p in data["pools"]}
    assert rows["C-7D"]["action"] == "spend" and rows["X-7D"]["action"] in {"rest", "blocked"}
    assert data["store_selection"] == {"path": str(plan_store), "source": "explicit"}
    assert hashlib.sha256(plan_store.read_bytes()).hexdigest() == before


def test_cli_plan_reads_observation_override_without_a_selected_store(plan_store, capsys):
    missing = plan_store.with_name("missing.db")
    command = ["--db", str(missing), "diag", "--plan", "--json"]
    assert main([*command, "--observation-db", str(plan_store)]) == 0
    plan = json.loads(capsys.readouterr().out)
    assert plan["load"]["active"] is None
    assert any(pool["pool"] == "C-7D" for pool in plan["pools"])
    assert main(command) == 5
    assert not missing.exists()


def test_cli_plan_table(plan_store, capsys):
    assert main(["--db", str(plan_store), "diag", "--plan", "--all"]) == 0
    out = capsys.readouterr().out
    assert PLAN_BUDGET_COLUMN in out and "C-7D" in out and "spend" in out


def test_cli_brief_plan_prints_usable_rows_and_one_blocked_line(monkeypatch, capsys):
    from peerhub.extensions import diag_quota

    report = _report(_item("cc", "C-7D", .9, span=7 * DAY, elapsed=3.5 * DAY),
                     _item("cx", "X-7D", 0, span=7 * DAY, elapsed=4 * DAY),
                     _item("ag", "G-7D", 0, span=7 * DAY, elapsed=4 * DAY))
    monkeypatch.setattr(diag_quota, "read_quota_snapshot", lambda *a, **kw: report)
    monkeypatch.setattr("peerhub.cli.store_select.report_missing_store", lambda *a, **kw: False)
    argv = ["--db", "unused.db", "diag", "--plan"]
    assert main([*argv, "--brief"]) == 0
    captured = capsys.readouterr()
    row, blocked = captured.out.splitlines()
    assert row == "cc C-7D LEFT 90% spend"
    assert blocked.removeprefix("blocked: ").split(", ") == ["ag G-7D", "cx X-7D"]
    assert captured.err == ""


def test_cli_brief_plan_empty_filter_keeps_existing_evidence(monkeypatch, capsys):
    from peerhub.extensions import diag_quota

    report = _report(_item("cc", "C-7D", .9, span=7 * DAY, elapsed=3.5 * DAY, state="STALE", age=3600))
    monkeypatch.setattr(diag_quota, "read_quota_snapshot", lambda *a, **kw: report)
    monkeypatch.setattr("peerhub.cli.store_select.report_missing_store", lambda *a, **kw: False)
    assert main(["--db", "unused.db", "diag", "--plan", "--brief"]) == 0
    assert capsys.readouterr().out.splitlines() == [
        "no eligible or blocked pools: stale (see peerhub diag --plan)", "blocked: -",
    ]


@pytest.mark.parametrize(("groups", "reason"), [
    ([], "no pool rows in scope"),
    ([("unknown", "no_observation")], "missing quota evidence"),
    ([("unknown", "probe_failed")], "unknown"),
    ([("excluded", "no_observation"), ("stale", "reading_aged"), ("rest", None), ("n/a", None)],
     "excluded, n/a, rest, stale"),
])
def test_brief_plan_explains_why_no_pools_are_shown(groups, reason):
    from peerhub.cli.diag_cmd import render_plan_brief

    pools = [{"peer": "cx", "pool": "X-7D", "group": group, "quota_reason": quota_reason}
             for group, quota_reason in groups]
    assert render_plan_brief({"pools": pools}).splitlines() == [
        f"no eligible or blocked pools: {reason} (see peerhub diag --plan)", "blocked: -",
    ]


@pytest.mark.parametrize("status,error,code", [("PARTIAL", None, 4), ("FAILED", "SchemaVersionError: v99", 6)])
def test_cli_plan_exit_codes(plan_store, capsys, monkeypatch, status, error, code):
    from peerhub.extensions.diag import ReadonlyDiag
    monkeypatch.setattr(ReadonlyDiag, "render", lambda self, sections, **kw: DiagnosticReport(status, NOW, {}, {}, error))
    assert main(["--db", str(plan_store), "diag", "--plan", "--json"]) == code
    assert json.loads(capsys.readouterr().out)["status"] == status
    assert main(["--db", str(plan_store), "diag", "--plan"]) == code


def test_cli_plan_rejects_subcommands():
    with pytest.raises(SystemExit) as exc:
        main(["--db", "unused.db", "diag", "--plan", "quota"])
    assert exc.value.code == 2


def test_plan_thresholds_have_one_source_and_the_legend_and_docs_derive_from_it():
    from peerhub.core.quota_policy import PLAN_REST_PACE_PT, PLAN_SPEND_PACE_PT
    from peerhub.extensions.diag_read_model import PLAN_LEGEND

    assert (PLAN_SPEND_PACE_PT, PLAN_REST_PACE_PT) == (10.0, 20.0)
    assert f"spend PACE<=-{PLAN_SPEND_PACE_PT:.0f}" in PLAN_LEGEND
    assert f"rest PACE>+{PLAN_REST_PACE_PT:.0f}" in PLAN_LEGEND
    index = (Path(__file__).resolve().parents[3] / "docs" / "commands.md").read_text(encoding="utf-8")  # diag --plan home
    assert f"(PACE <= -{PLAN_SPEND_PACE_PT:.0f})" in index and f"(PACE > +{PLAN_REST_PACE_PT:.0f} or" in index
