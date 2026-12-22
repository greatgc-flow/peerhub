"""Published rates and measured benchmark cards at the profile and view boundaries."""
from __future__ import annotations

from datetime import date, datetime, timedelta, timezone
import json
from pathlib import Path
from typing import Any

import pytest

from peerhub.cli import diag_cmd, monitor, store_select
from peerhub.cli.app import main
from peerhub.cli.diag_plan_view import value_choices
from peerhub.cli.monitor_view import render_grouped_frame
from peerhub.cli.profile_cost_view import RATE_MAX_AGE_DAYS, RATE_NOTE, cost_fields, plan_cost_lines
from peerhub.core.peer_kinds import QUOTA_CAPABLE_PEERS
from peerhub.extensions.adapters import profiles
from peerhub.extensions.dispatch_policy import StartDecision, WorkspacePact
from tests.communication.diag.test_diag_plan_budget import _quota_report
from tests.communication.diag.test_monitor_pool_health import frame, pool_cells, reading

RATE = {"input": 5, "cached": .5, "output": 25, "unit": "credits",
        "source": "https://example.test/pricing", "checked": "2026-10-01"}
BENCH = {"checked": "2026-11-01", "model": "fixture-pro", "effort": "medium", "task": "Parser review",
         "score": "111/115", "seconds": 22, "cost": .04, "evidence": "bench/parser"}
RESOLVED_BENCH = {**BENCH, "score_pct": 111 * 100 / 115}


def _layer(model: str = "fixture-pro", **entry: Any) -> dict[str, Any]:
    return {"profiles": {"cx.standard": {"selection_mode": "pinned", "model": model, "pools": ["X-7D"],
                                         "pools_source": "fixture", "reasoning_effort": "medium", **entry}},
            "model_rates": {"fixture-pro": RATE}}


def _listed(layer: dict[str, Any]) -> dict[str, Any]:
    return profiles.list_profiles_from_layers([("packaged", layer)], include_cost=True)[0]


def test_longest_prefix():
    layer = _layer("fixture-pro-high")
    layer["profiles"]["ag.standard"] = layer["profiles"].pop("cx.standard")
    del layer["profiles"]["ag.standard"]["reasoning_effort"]
    layer["model_rates"] = {"fixture": {**RATE, "output": 100}, "fixture-pro": RATE}
    assert _listed(layer)["rate"]["model"] == "fixture-pro"
    assert _listed(layer)["cost_effort"] == "high"
    layer["model_rates"]["fixture-pro-high"] = {**RATE, "output": 40}
    assert _listed(layer)["rate"]["model"] == "fixture-pro-high"
    assert _listed(layer)["rate"]["output"] == 40


def test_non_ag_model_requires_exact_rate():
    layer = _layer("fixture-pro-max")
    assert _listed(layer)["rate"] is None
    layer["model_rates"]["fixture-pro-max"] = {**RATE, "output": 40}
    assert _listed(layer)["rate"]["output"] == 40


def test_layer_override_and_bench_binding():
    packaged = _layer(bench=BENCH)
    global_ = {"model_rates": {"fixture-pro": {"output": 30, "checked": date(2026, 11, 2)}}}
    workspace = {"model_rates": {"fixture-pro": {"output": 35, "source": "https://example.test/workspace"}}}
    layers = [("packaged", packaged), ("global", global_), ("workspace", workspace)]
    [profile] = profiles.list_profiles_from_layers(layers, include_cost=True)
    assert profile["rate"] == {**RATE, "model": "fixture-pro", "output": 35, "checked": "2026-11-02",
                               "source": "https://example.test/workspace"}
    assert profile["bench"] == RESOLVED_BENCH
    workspace["profiles"] = {"cx.standard": {"reasoning_effort": "high"}, "cx.old": {"alias_of": "cx.standard"}}
    assert all(profile["bench"] is None for profile in profiles.list_profiles_from_layers(layers, include_cost=True))
    assert packaged["profiles"]["cx.standard"]["bench"] == BENCH


def test_bench_requires_effective_model_and_effort():
    layer = _layer(bench=BENCH)
    layer["profiles"]["cx.high"] = {"alias_of": "cx.standard", "effort_override": "high", "bench": BENCH}
    layer["profiles"]["cx.other"] = {**layer["profiles"]["cx.standard"], "model": "other-model"}
    listed = {row["profile"]: row for row in profiles.list_profiles_from_layers([("packaged", layer)], include_cost=True)}
    assert listed["cx.standard"]["bench"] == RESOLVED_BENCH
    assert listed["cx.high"]["cost_effort"] == "high" and listed["cx.high"]["bench"] is None
    assert listed["cx.other"]["bench"] is None
    read_at = datetime(2026, 11, 1, tzinfo=timezone.utc).timestamp()
    cost = plan_cost_lines({name: cost_fields(row, read_at) for name, row in listed.items()})[0]
    assert "standard@medium 0.04 111/115 | (credits/M output rate) high@high 25" in cost
    assert "other@medium -" in cost


@pytest.mark.parametrize(("section", "key", "value"), [
    ("rate", "input", True), ("rate", "cached", float("inf")), ("rate", "output", -1),
    ("rate", "unit", "tokens"), ("rate", "source", "file:///pricing"), ("rate", "source", []),
    ("rate", "checked", "2026-02-30"), ("bench", "cost", float("nan")), ("bench", "seconds", -1),
    ("bench", "score", True), ("bench", "evidence", ""), ("bench", "checked", "20261101"),
    ("bench", "score", "110/100"), ("bench", "score", "0/0"), ("bench", "model", ""), ("bench", "effort", "auto"),
])
def test_bad_values_refused(section, key, value):
    layer = _layer(bench={**BENCH, key: value} if section == "bench" else BENCH)
    if section == "rate":
        layer["model_rates"]["fixture-pro"] = {**RATE, key: value}
    with pytest.raises(ValueError, match=rf"\b{key}\b"):
        _listed(layer)


def test_unknown_model():
    for model in ("fixture-prov2-high", "fixture-pro-preview", "unknown"):
        profile = _listed(_layer(model))
        assert profile["rate"] is None and profile["bench"] is None
        assert plan_cost_lines({profile["profile"]: cost_fields(profile)})[0].startswith("COST cx standard@medium - |")


def test_old_rate_boundary():
    profile = _listed(_layer())
    checked = datetime.fromisoformat(RATE["checked"]).replace(tzinfo=timezone.utc)
    at = checked + timedelta(days=RATE_MAX_AGE_DAYS)
    assert cost_fields(profile, at.timestamp())["rate"]["old"] is False
    aged = cost_fields(profile, (at + timedelta(days=1)).timestamp())
    assert aged["rate"]["old"] is True
    assert "standard@medium 25 old" in plan_cost_lines({"cx.standard": aged})[0]


def test_no_cross_unit_ordering():
    def cost(output, unit):
        return {"rate": {**RATE, "output": output, "unit": unit}, "bench": None}

    assert plan_cost_lines({"cx.high": cost(100, "credits"), "cx.dollar": cost(1, "usd"),
                            "cx.low": cost(20, "credits"), "cc.low": cost(.25, "usd")}) == [
        "COST cx (credits/M output rate) low@default 20 | high@default 100 | (usd/M output rate) dollar@default 1",
        f"COST cc (usd/M output rate) low@default 0.25 | {RATE_NOTE}",
    ]


def test_output_rate_ties_sort_by_effort():
    assert plan_cost_lines({name: {"rate": RATE, "cost_effort": effort} for name, effort in
                            (("cx.a", "high"), ("cx.z", "medium"))}) == [
        f"COST cx (credits/M output rate) z@medium 25 | a@high 25 | {RATE_NOTE}",
    ]


@pytest.mark.parametrize(("adaptive", "expand"), [(False, False), (True, False), (False, True)])
def test_bounded_terminal_keeps_pools(cost_cli, monkeypatch, adaptive, expand):
    payload = _decision_monitor(monkeypatch)
    layout = {"view": "plain", "unicode": False, "width": 100, "adaptive": adaptive, "expand": expand}
    height = 8 if expand else 7
    baseline = render_grouped_frame({**payload, "_decision_board": None}, **layout, height=height)
    wide = render_grouped_frame(payload, **layout)
    assert "DECIDE" in wide and "standard@medium" in wide
    if expand:
        assert "input 5 | cached 0.5 | output 25" in wide and RATE["source"] in wide
        assert BENCH["evidence"] in wide and BENCH["checked"] in wide
    short = render_grouped_frame(payload, **layout, height=height)
    assert " HOST " not in short and " LEAD " not in short
    for pool in ("X-7D", "C-7D"):
        assert pool_cells(short, pool) == pool_cells(baseline, pool) != []


@pytest.fixture
def cost_cli(monkeypatch):
    layer = _layer(bench=BENCH)
    layer["profiles"]["cx.raw"] = {**layer["profiles"]["cx.standard"]}
    del layer["profiles"]["cx.raw"]["bench"]
    monkeypatch.setattr(profiles, "_load_layers", lambda *_: [("workspace", layer)])
    monkeypatch.setattr(profiles, "dispatch_exclusions", lambda *_: {})
    monkeypatch.setattr(store_select, "report_missing_store", lambda *a, **kw: False)
    monkeypatch.setattr("peerhub.extensions.diag_quota.read_quota_snapshot", _quota_report)
    monkeypatch.setattr("peerhub.extensions.diag_quota.plan_history", lambda *_: {})
    monkeypatch.setattr("peerhub.extensions.diag_running.sample_load", lambda *a, **kw: {})
    monkeypatch.setattr("peerhub.extensions.dispatch_policy.WorkspacePact.configured", lambda: None)
    monkeypatch.setattr("peerhub.extensions.profile_stats.read_profile_stats",
                        lambda db, workspace, catalog, **kw: [{"n": 0, "stale": False} for _ in catalog])
    monkeypatch.setattr(diag_cmd, "_plan_frame", lambda *a, **kw: {"alerts": []})
    monkeypatch.setattr(diag_cmd, "_ag_self_update_alerts", lambda: [])
    monitor._cached_profiles.cache_clear()
    monitor._monitor_exclusions.cache_clear()
    yield layer
    monitor._cached_profiles.cache_clear()
    monitor._monitor_exclusions.cache_clear()


def test_plan_cost_and_json_fields(cost_cli, capsys):
    argv = ["--db", __file__, "diag", "--plan"]
    assert main(argv) == 0
    text = capsys.readouterr().out
    [line] = [line for line in text.splitlines() if line.startswith("DECIDE")]
    assert line.startswith("DECIDE cx standard@medium 96.5217% 0.04 cr/task 22s")
    assert line.endswith("below score bar") and "COST " not in text
    assert main([*argv, "--json"]) == 0
    plan = json.loads(capsys.readouterr().out)
    standard = plan["profiles"]["cx.standard"]
    assert standard["rate"] == {**RATE, "model": "fixture-pro", "old": False}
    assert standard["bench"] == RESOLVED_BENCH and plan["profiles"]["cx.raw"]["bench"] is None
    assert plan["rate_note"] == RATE_NOTE
    assert plan["pick"]["profile"] == "cx.raw"
    # Change the benchmark and verify it stays out of the existing choice.
    del cost_cli["profiles"]["cx.standard"]["bench"]
    assert main([*argv, "--json"]) == 0
    assert json.loads(capsys.readouterr().out)["pick"] == plan["pick"]
    cost_cli["model_rates"]["fixture-pro"] = {**RATE, "output": -1}
    assert main([*argv, "--json"]) == 0
    failed_cost = capsys.readouterr()
    assert json.loads(failed_cost.out)["pick"] == plan["pick"]
    assert "profile costs unavailable" in failed_cost.err


def test_value_quality_bar_and_monitor_mark(cost_cli, capsys, monkeypatch):
    entries = cost_cli["profiles"]
    entries["cx.full"] = {**entries["cx.standard"], "bench": {**BENCH, "score": "115/115", "cost": 2}}
    argv = ["--db", __file__, "diag", "--plan"]
    pick = [*argv, "--pick", "--by", "value"]
    assert main(pick) == 0
    out = capsys.readouterr().out
    assert out.startswith("PICK cx.full by=value 2 credits/task score=100% (cheapest at >=100%)")
    assert "below score bar 1" in out and "no bench 1" in out
    assert main([*pick, "--min-score", "95", "--json"]) == 0
    report = json.loads(capsys.readouterr().out)
    assert report["pick"]["profile"] == "cx.standard"
    assert report["pick"]["reason"] == "cheapest at >=95%"
    assert report["pick"]["effort"] == "medium" and report["pick"]["cost"] == .04
    assert report["pick"]["score_pct"] == RESOLVED_BENCH["score_pct"]
    assert main(argv) == 0
    plan = capsys.readouterr().out
    assert "DECIDE cx full@medium* 100% 2 cr/task" in plan and "PICK  cx.full" in plan
    payload = frame(reading("cx", "X-7D", .62, -3))
    payload["store_selection"] = {"path": __file__, "source": "explicit"}
    with monkeypatch.context() as patch:
        patch.setattr(monitor, "_usable_rows", lambda *_: [])
        prepared = monitor._human_payload(payload, view="plain", links=False)
        decision = prepared["_value_decision"]
        assert decision.profiles["cx.full"] == {"state": "winner", "block_reason": None}
        assert decision.profiles["cx.standard"] == {"state": "blocked", "block_reason": "below score bar"}
        assert decision.profiles["cx.raw"]["block_reason"] == "no bench"

        def no_read(*args, **kwargs):
            pytest.fail("render must reuse the prepared value decision")

        patch.setattr("peerhub.extensions.diag_quota.read_quota_snapshot", no_read)
        patch.setattr(WorkspacePact, "configured", no_read)
        for width in (80, 100):
            text = render_grouped_frame(prepared, view="plain", width=width, expand=True)
            assert "cx *" in text and "full@medium" in text and "NEXT   cx.full" in text


@pytest.mark.parametrize("score", [57, "57%", "57/100", "171/300"])
def test_value_score_boundary_includes_exact_percentage(cost_cli, capsys, score):
    cost_cli["profiles"]["cx.standard"]["bench"] = {**BENCH, "score": score}
    assert main(["--db", __file__, "diag", "--plan", "--pick", "--by", "value", "--min-score", "57", "--json"]) == 0
    assert json.loads(capsys.readouterr().out)["pick"]["score_pct"] == 57


@pytest.mark.parametrize("bad", ["rate", "bench"])
def test_value_rejects_invalid_cost_config(cost_cli, capsys, bad):
    if bad == "rate":
        cost_cli["model_rates"]["fixture-pro"] = {**RATE, "output": -1}
    else:
        cost_cli["profiles"]["cx.standard"]["bench"] = {**BENCH, "cost": -1}
    argv = ["--db", __file__, "diag", "--plan", "--pick", "--by", "value"]
    assert main(argv) == 1
    response = capsys.readouterr()
    assert not response.out and "[profile_config_error]" in response.err
    assert main([*argv, "--json"]) == 1
    error = json.loads(capsys.readouterr().out)["error"]
    assert error["code"] == "profile_config_error"
    assert (".output" if bad == "rate" else "bench.cost") in error["message"]


def test_monitor_displays_cost_config_error(cost_cli, monkeypatch):
    cost_cli["model_rates"]["fixture-pro"] = {**RATE, "output": -1}
    payload = frame(reading("cx", "X-7D", .62, -3))
    payload["store_selection"] = {"path": __file__, "source": "explicit"}
    monkeypatch.setattr(monitor, "_usable_rows", lambda *_: [])
    text = monitor._render_human_frame(payload, view="plain", width=100, height=None, color=False, expand=True)
    assert "Profile costs unavailable" in text and "model_rates.fixture-pro.output" in text
    assert pool_cells(text, "X-7D")
    assert "model_rates.fixture-pro.output" in monitor.monitor_json_payload(payload)["profile_cost_error"]


def test_value_reports_pact_deferral(cost_cli, capsys, monkeypatch):
    class ClosedPact:
        def preview(self, kinds):
            return {kind: StartDecision(False, "host at capacity") for kind in kinds}

    monkeypatch.setattr(WorkspacePact, "configured", lambda: ClosedPact())
    argv = ["--db", __file__, "diag", "--plan", "--pick"]
    assert main(argv) == 0
    pace = capsys.readouterr().out
    assert main([*argv, "--by", "value"]) == 0
    assert "host at capacity" in capsys.readouterr().out and "host at capacity" in pace
    assert main([*argv, "--by", "value", "--json"]) == 0
    result = json.loads(capsys.readouterr().out)
    assert result["pact_reasons"] == ["host at capacity"] and result["skipped"] == {"deferred": 2}


@pytest.mark.parametrize("guard", ["excluded", "top tier", "compatibility alias", "blocked pool"])
def test_value_respects_existing_eligibility(cost_cli, capsys, monkeypatch, guard):
    entries = cost_cli["profiles"]
    standard = entries["cx.standard"]
    standard["bench"] = {**BENCH, "score": 100, "cost": 2}
    cheap = {**standard, "bench": {**standard["bench"], "cost": .01}}
    name = "cx.cheap"
    if guard == "excluded":
        name = "cc.cheap"
        cheap["pools"] = ["C-7D"]
        monkeypatch.setattr(profiles, "dispatch_exclusions", lambda *_: {"cc": [Path("models.toml")]})
    elif guard == "top tier":
        cheap["top_tier"] = True
    elif guard == "compatibility alias":
        cheap = {"alias_of": "cx.standard", "bench": cheap["bench"]}
    else:
        name = "cc.cheap"
        cheap["pools"] = ["F-7D"]
        report = _quota_report()
        items = report.sections["observations"].data["items"]
        for item in items:
            if item.get("resource_pool_ref") == "quota:cc:F-7D":
                item["payload"]["remaining_fraction"] = 0
        monkeypatch.setattr("peerhub.extensions.diag_quota.read_quota_snapshot", lambda *a, **kw: report)
    entries[name] = cheap
    assert main(["--db", __file__, "diag", "--plan", "--pick", "--by", "value", "--json"]) == 0
    result = json.loads(capsys.readouterr().out)
    assert result["pick"]["profile"] == "cx.standard" and result["skipped"][guard] == 1
    payload = frame(reading("cx", "X-7D", .62, -3), reading("cc", "F-7D", .5, 0))
    payload["store_selection"] = {"path": __file__, "source": "explicit"}
    monkeypatch.setattr(monitor, "_usable_rows", lambda *_: [])
    decision = monitor._human_payload(payload, view="plain", links=False)["_value_decision"]
    assert decision.winner_names == {"cx.standard"}
    assert decision.profiles[name] == {"state": "blocked", "block_reason": guard}


def _decision_monitor(monkeypatch, *items, ceiling=None):
    payload = frame(*(items or (reading("cx", "X-7D", .624, -5.26), reading("cc", "C-7D", .215, 7))))
    payload["groups"].update({"system": {"status": "OK", "data": {"cpu_busy_pct": 93, "ram_free_gb": 5.8}},
                              "activity": {"status": "OK", "data": {"leads": [
                                  {"session": {"context_tokens": 187000, "context_at": 10}}]}}})
    payload["store_selection"] = {"path": __file__, "source": "explicit"}
    payload["_pace_ceiling"] = ceiling
    monkeypatch.setattr(monitor, "_usable_rows", lambda *_: [])
    return monitor._human_payload(payload, view="plain", links=False)


def test_decision_views_share_pick_reason_and_numbers(cost_cli, capsys, monkeypatch):
    entries = cost_cli["profiles"]
    entries["cx.full"] = {**entries["cx.standard"], "bench": {**BENCH, "score": 100, "cost": 2, "seconds": 145}}
    prepared = _decision_monitor(monkeypatch)
    monkeypatch.setattr(diag_cmd, "_plan_frame", lambda *a, **kw: {"alerts": [], "groups": prepared["groups"]})
    argv = ["--db", __file__, "diag", "--plan"]
    assert main([*argv, "--json"]) == 0
    plan = json.loads(capsys.readouterr().out)
    board = prepared["_decision_board"]
    expected = board["families"][0]["candidates"][0]
    assert plan["decision"]["next"] == board["next"] == plan["pick"]["profile"] == "cx.full"
    first = plan["decision"]["families"][0]["candidates"][0]
    assert first == {key: expected[key] for key in first}
    assert (first["score"], first["cost"], first["unit"], first["seconds"], first["left_pct"], first["reason"]) == (
        100, 2, "credits", 145, 62.4, "ok")
    assert plan["decision"]["host"] == board["host"] == {"cpu_pct": 93, "ram_free_gib": 5.8, "hold_new_lanes": True}
    assert plan["decision"]["lead"] == board["lead"] == {"context_tokens": 187000}

    assert main(argv) == 0
    plan_text = capsys.readouterr().out
    monitor_text = render_grouped_frame(prepared, view="plain", unicode=False, width=120)
    for cell in ("full@medium", "100%", "2 cr", "2m25s", "X-7D", "62.4%", "-5.26pp", "ok, resets"):
        assert cell in monitor_text and cell in plan_text
    assert "hold new lanes" in monitor_text and "187k context" in monitor_text
    assert "hold new lanes" in plan_text and "187k context" in plan_text
    assert "NEXT   cx.full" in monitor_text and "PICK  cx.full" in plan_text
    assert "COST" not in monitor_text and "COST" not in plan_text
    assert len([line for line in plan_text.splitlines() if line.startswith("DECIDE")]) == len(
        plan_cost_lines(plan["profiles"]))


@pytest.mark.parametrize(("left", "age", "bench", "reason", "stale"), [
    (0, 0, True, "pool out", False), (.624, 3600, True, "stale reading", True),
    (.624, 0, False, "no bench", False),
], ids=["pool-out", "stale", "no-bench"])
def test_decision_blockers(cost_cli, capsys, monkeypatch, left, age, bench, reason, stale):
    from tests.communication.diag.test_diag_plan_339 import _report

    if bench:
        cost_cli["profiles"]["cx.standard"]["bench"] = {**BENCH, "score": 100}
    else:
        del cost_cli["profiles"]["cx.standard"]["bench"]
    item = reading("cx", "X-7D", left, -5.26 if left > 0 else 20, age=age)
    monkeypatch.setattr("peerhub.extensions.diag_quota.read_quota_snapshot", lambda *a, **kw: _report(item))
    prepared = _decision_monitor(monkeypatch, item)
    assert main(["--db", __file__, "diag", "--plan", "--json"]) == 0
    row = json.loads(capsys.readouterr().out)["decision"]["families"][0]["candidates"][0]
    assert row["reason"] == reason and row["aged"] == stale
    assert reason in render_grouped_frame(prepared, view="plain", unicode=False, width=120)
    if not bench:
        assert all(row[field] is None for field in ("score", "cost", "seconds"))


@pytest.mark.parametrize(("offset", "blocked"), [(1, True), (0, False), (-1, False)],
                         ids=["over-ceiling", "at-expiry", "ceiling-expired"])
def test_pace_ceiling_matches_decision_and_pick(cost_cli, capsys, monkeypatch, offset, blocked):
    from peerhub.cli.decision_options import PaceCeiling

    cost_cli["profiles"]["cx.standard"]["bench"] = {**BENCH, "score": 100}
    until = _quota_report().read_at + offset
    flags = ["--max-pace-pp", "CX=-6", "--pace-until", datetime.fromtimestamp(until, timezone.utc).isoformat()]
    argv = ["--db", __file__, "diag", "--plan"]
    assert main([*argv, *flags, "--json"]) == 0
    plan = json.loads(capsys.readouterr().out)
    assert main([*argv, *flags, "--pick", "--by", "value", "--json"]) == 0
    pick = json.loads(capsys.readouterr().out)
    assert main([*argv, *flags, "--pick"]) == 0
    assert ("over ceiling -6pp" in capsys.readouterr().out) == blocked
    monitor_payload = _decision_monitor(monkeypatch, ceiling=PaceCeiling({"cx": -6}, until))
    board = monitor_payload["_decision_board"]
    assert plan["decision"]["next"] == board["next"] == (None if blocked else "cx.standard")
    row = plan["decision"]["families"][0]["candidates"][0]
    assert row["reason"] == ("over ceiling -6pp" if blocked else "ok")
    assert (pick["pick"] is None) == blocked
    assert row["reason"] in render_grouped_frame(monitor_payload, view="plain", unicode=False, width=100)


def test_decision_narrow_plain_and_expanded(cost_cli, monkeypatch):
    cost_cli["profiles"]["cx.standard"]["bench"] = {**BENCH, "score": 100}
    payload = _decision_monitor(monkeypatch)
    narrow = render_grouped_frame(payload, view="plain", unicode=False, width=44)
    assert narrow.isascii() and all(len(line) < 44 for line in narrow.splitlines())
    assert "cx * standard@medium ok" in narrow and "raw@medium" not in narrow
    expanded = render_grouped_frame(payload, view="plain", unicode=False, expand=True, width=100)
    assert "raw@medium" in expanded and "no bench" in expanded
    assert RATE["source"] in expanded and RATE["checked"] in expanded


def test_short_decision_keeps_every_family_before_details(cost_cli, monkeypatch):
    from peerhub.cli.monitor_layout import FRAME_TRAILING_ROWS

    standard = cost_cli["profiles"]["cx.standard"]
    standard["bench"] = {**BENCH, "score": 100}
    cost_cli["profiles"]["cc.standard"] = {**standard, "pools": ["C-7D"]}
    payload = _decision_monitor(monkeypatch)
    options = {"view": "plain", "unicode": False, "width": 100}
    tall = render_grouped_frame(payload, **options)
    short = render_grouped_frame(payload, **options, height=len(tall.splitlines()) + FRAME_TRAILING_ROWS - 2)
    for peer in ("cx", "cc"):
        assert any(line.startswith(f" {peer} ") and "standard@medium" in line for line in short.splitlines()), short
    assert " HOST " not in short and " LEAD " not in short
    assert all(pool_cells(short, pool) == pool_cells(tall, pool) != [] for pool in ("X-7D", "C-7D"))


def test_monitor_cli_applies_family_ceiling(cost_cli, capsys, monkeypatch):
    cost_cli["profiles"]["cx.standard"]["bench"] = {**BENCH, "score": 100}
    payload = frame(reading("cx", "X-7D", .624, -5.26))
    payload["status"] = "OK"
    monkeypatch.setattr(monitor, "_usable_rows", lambda *_: [])
    monkeypatch.setattr("peerhub.extensions.monitor_read_model.render_monitor_frame", lambda *a, **kw: payload)
    argv = ["--db", __file__, "monitor", "--snapshot", "--group", "capacity", "--view", "plain", "--compact"]
    assert main([*argv, "--max-pace-pp", "10", "--max-pace-pp", "CX=-6"]) == 0
    blocked = capsys.readouterr().out
    assert "over ceiling -6pp" in blocked and "NEXT   ?" in blocked
    assert main([*argv, "--max-pace-pp", "10"]) == 0
    assert "NEXT   cx.standard" in capsys.readouterr().out


@pytest.mark.parametrize("flags", [
    ["--max-pace-pp", "nan"], ["--max-pace-pp", "CX=5", "--max-pace-pp", "cx=6"],
    ["--pace-until", "2026-12-22T12:00:00Z"], ["--max-pace-pp", "5", "--pace-until", "2026-12-22T12:00:00"],
])
def test_invalid_pace_ceiling_is_a_usage_error(flags, capsys):
    with pytest.raises(SystemExit) as exc:
        main(["diag", "--plan", *flags])
    assert exc.value.code == 2
    assert "pace-" in capsys.readouterr().err


def test_value_no_qualifier_reports_bench_rate_and_best_score(cost_cli, capsys):
    argv = ["--db", __file__, "diag", "--plan", "--pick", "--by", "value"]
    assert main(argv) == 0
    out = capsys.readouterr().out
    assert out.startswith("PICK none by=value") and "best score=96.5217%" in out
    assert "below score bar 1" in out and "no bench 1" in out
    cost_cli["model_rates"].clear()
    assert main([*argv, "--min-score", "0", "--json"]) == 0
    report = json.loads(capsys.readouterr().out)
    assert report["pick"] is None and report["best_score_pct"] == RESOLVED_BENCH["score_pct"]
    assert report["skipped"] == {"no bench": 1, "no rate": 1}


def _ranked(names: list[tuple[str, str, str, float, float]]) -> list[str]:
    candidates = [{"profile": name, "pool": pool} for name, pool, _, _, _ in names]
    facts = {name: {"rate": {"unit": unit}, "bench": {**RESOLVED_BENCH, "score_pct": 100, "cost": cost, "seconds": seconds}}
             for name, _, unit, cost, seconds in names}
    return [pick["profile"] for pick in value_choices(candidates, facts).winners]


def test_value_keeps_pace_order_between_pool_families_and_units():
    assert _ranked([("cx.first", "quota:cx:X-7D", "credits", 100, 22), ("cc.cheap", "quota:cc:C-7D", "usd", .01, 22),
                    ("cx.usd", "quota:cx:X-7D", "usd", .001, 22), ("cx.chosen", "quota:cx:X-5H", "credits", 80, 22),
                    ("cc.other", "quota:cc:F-7D", "usd", .001, 22)]) == ["cx.chosen", "cc.cheap", "cc.other"]


def test_value_ranks_family_before_applying_score_bar_within_it():
    candidates = [{"profile": name, "pool": pool} for name, pool in
                  (("cx.pace", "quota:cx:X-7D"), ("cc.qualifies", "quota:cc:C-7D"), ("cx.qualifies", "quota:cx:X-5H"))]
    facts = {row["profile"]: {"rate": RATE, "bench": {**RESOLVED_BENCH, "score_pct": score}}
             for row, score in zip(candidates, (80, 100, 100), strict=True)}
    decision = value_choices(candidates, facts)
    assert [pick["profile"] for pick in decision.winners] == ["cx.qualifies", "cc.qualifies"]
    assert decision.skipped == {"below score bar": 1}


def test_value_ties_use_seconds_then_id():
    assert _ranked([("cx.slow", "quota:cx:X-7D", "credits", 2, 60), ("cx.zfast", "quota:cx:X-7D", "credits", 2, 22),
                    ("cx.afast", "quota:cx:X-5H", "credits", 2, 22)]) == ["cx.afast"]


def test_explicit_pace_matches_default_pick(cost_cli, capsys):
    argv = ["--db", __file__, "diag", "--plan", "--pick"]
    assert main(argv) == 0
    expected = capsys.readouterr()
    assert main([*argv, "--by", "pace"]) == 0
    assert capsys.readouterr() == expected


@pytest.mark.parametrize("args", [("show", "cx.standard"), ("list",)])
def test_profile_commands_report_cost(cost_cli, capsys, args):
    argv = ["--db", __file__, "profile", *args]
    assert main(argv) == 0
    text = capsys.readouterr().out
    assert RATE["source"] in text and RATE["checked"] in text
    assert BENCH["evidence"] in text and BENCH["score"] in text
    assert main([*argv, "--json"]) == 0
    data = json.loads(capsys.readouterr().out)
    profile = next(p for p in data["profiles"] if p["profile"] == "cx.standard") if args[0] == "list" else data
    assert profile["rate"]["unit"] == "credits" and profile["bench"] == RESOLVED_BENCH


def test_packaged_cli_profiles_have_rates():
    packaged = profiles.packaged_profile_layer()
    catalog = profiles.list_profiles_from_layers([("packaged", packaged)], include_cost=True)
    cli = [profile for profile in catalog if profile["profile"].partition(".")[0] in QUOTA_CAPABLE_PEERS]
    assert cli and not [profile["profile"] for profile in cli if profile["rate"] is None]


def test_cost_docs():
    docs = Path(__file__).resolve().parents[3] / "docs"
    assert all(term in (docs / "commands.md").read_text(encoding="utf-8")
               for term in ("DECIDE", "`profiles[].rate`", "`profiles[].bench`"))
    assert '[model_rates."<model id>"]' in (docs / "config-hierarchy.md").read_text(encoding="utf-8")
