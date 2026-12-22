"""Regression coverage for the facts a caller reads before choosing a peer."""
import json
from pathlib import Path

import pytest

from peerhub.cli.app import main
from peerhub.cli.monitor import _render_human_frame
from peerhub.core.quota_policy import PLAN_MIN_CLASS_SAMPLES
from peerhub.extensions.diag_read_model import EXCLUDED_LABEL, PLAN_ORDER
from tests.communication.diag.test_diag_plan_339 import DAY, HOUR, _item, _report


def test_plan_choice_uses_policy_freshness_cards_and_class(capsys, monkeypatch):
    def profile(name, card):
        fields = {k: {"value": v, "source": "workspace"} for k, v in
                  (("pools", ["X-7D", "X-5H"]), ("model", "fixture"), ("pools_source", "unverified"))}
        return {"profile": name, "fields": fields,
                "card": {k: {"value": v} for k, v in card.items()} if card is not None else None}

    profiles = [profile("cx.z", None), profile("cx.a", {"avoid_for": "long jobs"})]
    stale = _item("cx", "X-5H", .937, span=5 * HOUR, elapsed=HOUR, state="STALE", age=HOUR)
    weekly = _item("cx", "X-7D", .8, span=7 * DAY, elapsed=DAY)
    banned = _item("ag", "G-7D", .997, span=7 * DAY, elapsed=DAY)
    report = _report(banned, weekly, stale)
    monkeypatch.setattr("peerhub.extensions.diag_quota.read_quota_snapshot", lambda *a, **kw: report)
    monkeypatch.setattr("peerhub.extensions.adapters.profiles.list_profiles", lambda *a, **kw: profiles)
    monkeypatch.setattr("peerhub.extensions.adapters.profiles.dispatch_exclusions",
                        lambda: {"ag": [Path("owner/models.toml")]})

    def stats(db, workspace, catalog, *, task_class):
        assert task_class == "review" and [p["profile"] for p in catalog] == ["cx.z", "cx.a"] and workspace == Path.cwd()
        return [{"profile": p["profile"], "replies": {"usable": n, "failed": 0, "open": 100, "refused": 10},
                 "usable_pct": 100} for p, n in zip(profiles, (PLAN_MIN_CLASS_SAMPLES - 1, PLAN_MIN_CLASS_SAMPLES))]

    monkeypatch.setattr("peerhub.extensions.profile_stats.read_profile_stats", stats)
    argv = ["--db", __file__, "diag", "--plan"]
    assert main(argv + ["--class", "review", "--all"]) == 0
    text = capsys.readouterr().out
    assert PLAN_ORDER in text.splitlines()[0] and f"{EXCLUDED_LABEL}: ag" in text
    assert "stale (refresh: peerhub observation refresh --peers cx): cx X-5H" in text
    assert "94%" not in text and text.count(" | RESET ") == 1
    assert text.index("cx.a ") < text.index("cx.z ") and text.count("fit unknown") == 1
    assert "/ avoid: long jobs" in text and "also uses X-5H stale" in text
    assert "pool mapping unverified" in text and text.count(" | usable ") == 1
    assert f"usable 100% ({PLAN_MIN_CLASS_SAMPLES})" in text
    assert main(argv + ["--all"]) == 0 and " | usable " not in capsys.readouterr().out
    assert main(argv + ["--class", "review", "--json"]) == 0
    data = json.loads(capsys.readouterr().out)
    assert data["min_class_samples"] == PLAN_MIN_CLASS_SAMPLES and data["task_class"] == "review"
    assert data["exclude_peers"] == {"ag": [str(Path("owner/models.toml"))]}
    groups = {r["pool"]: r["group"] for r in data["pools"]}
    assert groups == {"G-7D": EXCLUDED_LABEL, "X-7D": "eligible", "X-5H": "stale"}
    assert data["profiles"]["cx.a"]["finished"] == PLAN_MIN_CLASS_SAMPLES
    assert "usable_pct" not in data["profiles"]["cx.z"]


@pytest.mark.parametrize("peer", ["codex", "reviewer", "claude"])
def test_plan_peer_filter_uses_builtin_or_registered_kind_for_policy_and_profiles(peer, capsys, monkeypatch):
    import sqlite3

    from peerhub.extensions import ask

    def registration(_):
        conn = sqlite3.connect(":memory:")
        conn.execute("CREATE TABLE peers(peer_id,adapter_ref)")
        conn.executemany("INSERT INTO peers VALUES (?,?)", [("reviewer", "codex"), ("claude", "cx")])
        return conn

    def profile(kind, pool):
        fields = {k: {"value": v, "source": "workspace"} for k, v in
                  (("pools", [pool]), ("model", "fixture"), ("pools_source", "unverified"))}
        return {"profile": f"{kind}.fixture", "fields": fields, "card": {"use_for": {"value": "review work"}}}

    monkeypatch.setattr(ask, "open_ask_snapshot", registration)
    monkeypatch.setattr("peerhub.extensions.adapters.profiles.list_profiles",
                        lambda *a, **kw: [profile("cx", "X-7D"), profile("cc", "C-7D")])
    monkeypatch.setattr("peerhub.extensions.diag_quota.read_quota_snapshot", lambda *a, **kw: _report(
        _item("cx", "X-7D", .8, span=7 * DAY, elapsed=DAY)))
    exclusions = {}
    monkeypatch.setattr("peerhub.extensions.adapters.profiles.dispatch_exclusions", lambda: exclusions)

    args = ["--db", __file__, "diag", "--plan", "--peer", peer]
    assert main(args + ["--all"]) == 0
    text = capsys.readouterr().out
    assert "unknown (refresh: peerhub observation refresh --peers cx): cx X-7D" in text
    assert "cc C-7D" not in text
    exclusions.update(cx=[Path("models.toml")], cc=[Path("models.toml")])
    assert main(args + ["--all"]) == 0
    assert f"{EXCLUDED_LABEL}: cx" in capsys.readouterr().out.splitlines()
    assert main([*args, "--json"]) == 0
    data = json.loads(capsys.readouterr().out)
    assert data["pools"] == []  # preserve exact account scoping
    assert set(data["profiles"]) == {"cx.fixture"}
    assert data["profiles"]["cx.fixture"]["excluded"] is True
    assert data["profiles"]["cx.fixture"]["card"]["use_for"] == "review work"


def test_profile_list_and_both_monitor_layouts_show_exclusions(capsys, monkeypatch):
    from peerhub.cli.monitor import _monitor_exclusions

    monkeypatch.setattr("peerhub.extensions.adapters.profiles.dispatch_exclusions",
                        lambda *args: {"cx": [Path("models.toml")]})
    monkeypatch.setenv("COLUMNS", "400")
    _monitor_exclusions.cache_clear()
    try:
        assert main(["--db", str(Path(__file__) / "missing.db"), "profile", "list"]) == 0
        # A table row has several columns; the rate section below repeats the bare profile ID as a heading.
        rows = [line for line in capsys.readouterr().out.splitlines() if line.startswith("cx.") and " " in line]
        assert rows and all(EXCLUDED_LABEL in line for line in rows)
        for expand in (False, True):
            frame = _render_human_frame({"status": "OK", "groups": {}, "selected_groups": [],
                                         "store_selection": {"path": str(Path(__file__) / "missing.db")}},
                                        view="plain", width=120, height=None, color=False, expand=expand)
            assert f"{EXCLUDED_LABEL}: cx" in frame
    finally:
        _monitor_exclusions.cache_clear()


@pytest.mark.parametrize(("command", "phrases"), [
    (["batch", "run"], ("up to N", "Inline the material", "every target starts in an empty folder", "<peer>")),
    (["ask"], ("Other files stay writable", "Post-write check", "independent vote or new task needs a new stream ID")),
])
def test_dispatch_help_names_the_effect(command, phrases, capsys):
    with pytest.raises(SystemExit) as exc:
        main([*command, "--help"])
    assert exc.value.code == 0
    help_text = " ".join(capsys.readouterr().out.split())
    for phrase in phrases:
        assert phrase in help_text


def test_quota_distinguishes_historical_stale_zero_and_unreported(monkeypatch):
    from peerhub.extensions.diag_quota import format_quota_table, quota_report
    from tests.communication.diag.test_diag_plan_339 import NOW

    def reading(peer, pool, remaining, age, **kw):
        item = _item(peer, pool, remaining, span=30 * DAY, elapsed=DAY, age=age, **kw)
        return {**item, "source": "fixture", "effective_at_us": int((NOW - age) * 1e6)}

    report = _report(reading("cx", "X-30D", .93, DAY, state="STALE"), reading("cx", "X-7D", .6, 0),
                     reading("cc", "C-7D", 0, 0), reading("ag", "G-7D", .12, DAY, state="STALE"),
                     reading("cx", "X-5H", None, 0, state="ABSENT", reason="not reported by provider"),
                     {"kind": "account", "subject_ref": "cx", "state": "MEASURED",
                      "payload": {"plan": "pro", "plan_status": "reported"}})
    monkeypatch.setattr("peerhub.extensions.diag_quota.read_quota_snapshot", lambda *a, **kw: report)
    data = quota_report(__file__, read_at=NOW)
    items = {group["resource_pool_ref"]: group["items"][0] for group in data["pools"]}
    assert items["quota:cx:X-30D"]["historical_only"]
    assert "historical_only" not in items["quota:ag:G-7D"]
    text = format_quota_table(data)
    assert "historical only; last observed remaining_fraction=0.93" in text
    assert ("last observed remaining_fraction=0.12 used_fraction=0.88 (derived)"
            " | refresh: peerhub observation refresh --peers ag") in text
    assert "remaining_fraction=0 " in text and "not reported by provider" in text


def test_monitor_counts_deliveries_and_telemetry_scopes_separately():
    from peerhub.cli.monitor_sections import group_lines

    scopes = [{"certainty": {"started": 1, "terminal": 7}}, {"certainty": {"terminal": 3}}]
    execution, _ = group_lines("execution", {"data": {"scopes": scopes}}, width=120, unicode=False)
    assert "11 deliveries across 2 scopes" in execution[0]
    usage, _ = group_lines("usage", {"data": {"coverage_by_scope": [{"complete": True}, {"complete": False}]}},
                           width=120, unicode=False)
    assert "Telemetry coverage: 1/2 sampled peer/stream scopes complete" in usage
