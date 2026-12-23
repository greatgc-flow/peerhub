"""#1278: the plan, the summary, `diag quota` and the monitor state one truth about a quota pool."""
from __future__ import annotations

import json
import re
import time
from pathlib import Path

import pytest

from peerhub.cli import diag_cmd, diag_plan_view, monitor
from peerhub.cli.app import main
from peerhub.extensions import diag_quota
from peerhub.extensions.diag_readiness import compose
from peerhub.extensions.dispatch_policy import PACT_PATH_ENV
from tests.communication.diag.test_diag_plan_339 import NOW, _report
from tests.communication.diag.test_diag_plan_retry import _at, _window
from tests.communication.e2e.test_cli_diag_reset_credits import payload, seed
from tests.communication.harness.observation import ObservationHarness

pytestmark = [pytest.mark.unit]

DB = str(Path(__file__))
C_RESET, F_RESET = _at("10:22:41", 10), _at("06:00:00", 11)
PARENT_RESET_TEXT = "in 1d23h (11-10 10:22Z)"
PROFILES = {"cc.standard": ["C-7D"], "cc.fable": ["C-7D", "F-7D"], "ag.default": ["G-5H", "G-7D"],
            "cx.default": ["X-7D"]}
CC = {name: PROFILES[name] for name in ("cc.standard", "cc.fable")}
LEGEND = "(rest: PICK skips it, it blocks no ask; wait: empty, gated or unknown)"


def _c7(left=.22, **kwargs):
    return _window("cc", "C-7D", left, reset=C_RESET, **kwargs)


def _f7(left=.4, **kwargs):
    return _window("cc", "F-7D", left, reset=F_RESET, **kwargs)


def _aged(window, *args, **kwargs):
    return window(*args, age=2000.0, observed=NOW - 2000, **kwargs)


def _store():
    """The store of the design's runs: cc C-7D runs out early, ag is picked, cx is aged."""
    return [_c7(), _f7(), _window("ag", "G-7D", .8053, elapsed=.08),
            _window("ag", "G-5H", .8, reset=_at("13:00:00")),
            _window("cx", "X-7D", .76, reset=_at("18:00:00", 14), observed=NOW - 2000, age=2000.0)]


def _patch(monkeypatch, items, profiles=PROFILES, tiers=()):
    def diagnostic_profiles(catalog=None, **_kwargs):
        by_pool: dict[str, list[str]] = {}
        for name, pools in profiles.items():
            for pool in pools:
                by_pool.setdefault(pool, []).append(name)
            if catalog is not None:
                catalog.append({"profile": name, "card": None, "mapped_pools": pools, "mapping": "verified",
                                "fields": {}, "tier": "top" if name in tiers else "standard"})
        return dict(profiles), {pool: sorted(names) for pool, names in by_pool.items()}

    monkeypatch.delenv(PACT_PATH_ENV, raising=False)
    monkeypatch.setattr("peerhub.cli.store_select.report_missing_store", lambda *a, **k: False)
    monkeypatch.setattr("peerhub.extensions.diag_quota.read_quota_snapshot", lambda *a, **k: _report(*items))
    monkeypatch.setattr("peerhub.extensions.diag_quota.plan_history", lambda *_: {})
    monkeypatch.setattr("peerhub.extensions.diag_running.sample_load", lambda *a, **k: {})
    monkeypatch.setattr("peerhub.extensions.adapters.profiles.dispatch_exclusions", lambda *a, **k: {})
    monkeypatch.setattr(diag_cmd, "_diagnostic_profiles", diagnostic_profiles)
    monkeypatch.setattr(diag_cmd, "_ag_self_update_alerts", lambda: [])


def _cli(capsys, *argv, db=DB) -> str:
    assert main(["--db", db, *argv]) == 0
    return capsys.readouterr().out


def _plan(monkeypatch, capsys, items, *argv, frame=False, **kwargs) -> str:
    _patch(monkeypatch, items, **kwargs)
    if not frame:
        monkeypatch.setattr(diag_cmd, "_plan_frame", lambda *a, **k: {})
    else:
        observations = [{**row, "peer_id": row["subject_ref"], "pool_ref": row["resource_pool_ref"],
                         "stored_state": row["state"], "last_measurements": row["payload"]} for row in items]
        profiles = kwargs.get("profiles", PROFILES)
        catalog = [{"profile": name, "fields": {"pools": {"value": pools}}} for name, pools in profiles.items()]
        monkeypatch.setattr(monitor, "_cached_profiles", lambda *a: catalog)
        monkeypatch.setattr("peerhub.extensions.monitor_read_model.render_monitor_frame", lambda *a, **k: {
            "schema_version": "2.0", "status": "OK", "read_at": NOW, "errors": {}, "alerts": [],
            "_human_observations": observations,
            "groups": {"capacity": {"status": "OK", "data": {"observations": observations}}}})
    return _cli(capsys, "diag", "--plan", *argv)


def _summary(monkeypatch, capsys, items, **kwargs) -> dict[str, dict[str, object]]:
    out = json.loads(_plan(monkeypatch, capsys, items, "--json", "--monitor", "summary", **kwargs))
    return {row[0]: dict(zip(out["pool_cols"], row, strict=True)) for row in out["pools"]}


def _row(text: str, label: str) -> tuple[str, str | None]:
    """A POOL row and the note under it."""
    lines = text.splitlines()
    index = next(i for i, line in enumerate(lines) if re.match(rf" *{label} ", line))
    indent = len(lines[index]) - len(lines[index].lstrip())
    under = lines[index + 1]
    return lines[index], under.strip() if under.startswith(" " * (indent + 2)) else None


def _quota(monkeypatch, capsys, items, *argv) -> dict[str, dict[str, object]]:
    _patch(monkeypatch, [{**item, "source": "probe"} for item in items])
    monkeypatch.setattr(time, "time", lambda: NOW)
    report = json.loads(_cli(capsys, "diag", "quota", "--json", *argv))
    return {item["resource_pool_ref"]: item for group in report["pools"] for item in group["items"]}


# ---- the plan ------------------------------------------------------------------------------------------------------

def test_the_pool_row_shows_the_usable_share_its_reset_and_the_parent(monkeypatch, capsys):
    row, note = _row(_plan(monkeypatch, capsys, _store()), "cc F-7D")
    assert " 22% " in row and PARENT_RESET_TEXT in row, row
    assert note == "limited by C-7D (own 40%)"


def test_the_summary_without_a_frame_shows_the_usable_share(monkeypatch, capsys):
    row = _summary(monkeypatch, capsys, _store())["quota:cc:F-7D"]
    assert (row["left_pct"], row["resets_at"]) == (22.0, "2026-11-10T10:22:41Z")


def test_the_summary_action_is_the_plan_rows_with_and_without_a_frame(monkeypatch, capsys):
    framed = _summary(monkeypatch, capsys, _store(), frame=True)
    actions = {ref.removeprefix("quota:"): row["action"] for ref, row in framed.items()}
    assert [actions[ref] for ref in ("cc:C-7D", "cc:F-7D", "ag:G-5H", "ag:G-7D")] == ["rest", "rest", "ok", "ok"]
    plain = _summary(monkeypatch, capsys, _store())
    text = _plan(monkeypatch, capsys, _store())
    for ref in ("quota:cc:C-7D", "quota:cc:F-7D", "quota:ag:G-5H", "quota:ag:G-7D"):
        peer, pool = ref.split(":")[1:]
        assert framed[ref]["action"] == _row(text, f"{peer} {pool}")[0].split()[-1]
        assert [framed[ref][key] for key in ("left_pct", "action")] == [plain[ref][key] for key in ("left_pct", "action")]


def test_guard_the_aged_row_keeps_the_monitors_refresh(monkeypatch, capsys):
    assert _summary(monkeypatch, capsys, _store(), frame=True)["quota:cx:X-7D"]["action"] == "refresh"
    text = _plan(monkeypatch, capsys, _store())
    assert _row(text, "cx X-7D")[0].endswith("hold | peerhub observation refresh --peers cx")


@pytest.mark.parametrize("items,state,note", [
    pytest.param([_aged(_c7, 0), _f7()], "ok", "C-7D aged (last 0%); not applied", id="aged-parent"),
    pytest.param([_aged(_c7, 0), _aged(_f7)], "aged", "C-7D aged (last 0%); not applied", id="both-aged"),
    pytest.param([{**_window("cc", "C-7D", .4, elapsed=.5), "projection_samples": 3},
                  _window("cc", "F-7D", .4, elapsed=.9)], "fast", "limited by C-7D", id="parent-worsens-only"),
    pytest.param([_c7(0), _f7()], "blocked", "C-7D out (own 40%)", id="parent-out"),
])
def test_the_note_under_a_scoped_row(monkeypatch, capsys, items, state, note):
    row, under = _row(_plan(monkeypatch, capsys, items, profiles=CC), "cc F-7D")
    assert (row.split()[2], under) == (state, note), row


@pytest.mark.parametrize("skipped,line", [
    pytest.param(None, "SKIP  quota pace calls for rest 2", id="from-the-run"),
    pytest.param({"quota pace calls for rest": 3, "compatibility alias": 2, "account scope mismatch": 2,
                  "unverified mapping": 1},
                 "SKIP  quota pace calls for rest 3, account scope mismatch 2 +3 more", id="widest-reasons"),
    pytest.param({"deferred": 2, "excluded": 1, "top tier": 1, "no quota pool": 1},
                 "SKIP  deferred 2, excluded 1, no quota pool 1 +1 more", id="at-most-three"),
])
def test_a_pick_names_why_profiles_were_skipped(monkeypatch, capsys, skipped, line):
    if skipped is not None:
        real = diag_plan_view.plan_decision
        monkeypatch.setattr(diag_plan_view, "plan_decision",
                            lambda data, **kwargs: {**real(data, **kwargs), "pick_blockers": skipped})
    lines = _plan(monkeypatch, capsys, _store()).splitlines()
    assert lines[-2] == line and len(line) <= 80
    assert lines[-3].startswith("PICK  ag.default") and lines[-1].startswith("USABLE ")


def test_the_legend_explains_rest_and_wait_only_when_a_row_says_them(monkeypatch, capsys):
    assert LEGEND in _plan(monkeypatch, capsys, _store()).splitlines()
    unknown = [_window("ag", "G-7D", .5, elapsed=.5, state="UNKNOWN")]
    text = _plan(monkeypatch, capsys, unknown, profiles={"ag.default": ["G-7D"]})
    assert _row(text, "ag G-7D")[0].split()[-1] == "wait" and LEGEND in text.splitlines()
    calm = _plan(monkeypatch, capsys, [_window("ag", "G-7D", .5, elapsed=.5)], profiles={"ag.default": ["G-7D"]})
    assert LEGEND not in calm and "SKIP" not in calm


def test_guard_next_still_waits_on_the_rows_own_reset(monkeypatch, capsys):
    """F-7D rests by its own pace; the lower C-7D is out and resets first."""
    real = diag_plan_view.plan_decision
    monkeypatch.setattr(diag_plan_view, "plan_decision",
                        lambda data, **kwargs: real(data, **{**kwargs, "later": None}))
    items = [_c7(0), _window("cc", "F-7D", .1, reset=F_RESET, age=10.0, observed=NOW - 10)]
    step = json.loads(_plan(monkeypatch, capsys, items, "--json", profiles=CC, tiers=("cc.standard",)))["next"]
    assert (step["action"], step["pool"]) == ("wait", "quota:cc:F-7D"), step
    assert step["reason"].startswith("resets in 2d19h"), step


def test_guard_a_reset_row_keeps_its_share(monkeypatch, capsys):
    items = [_window("cc", "C-7D", .22, reset=NOW - 60), _f7()]
    assert " 22% " in _row(_plan(monkeypatch, capsys, items, profiles=CC), "cc C-7D")[0]


def test_guard_the_ceiling_decides_pick_as_before(monkeypatch, capsys):
    assert "\nPICK  -  " in _plan(monkeypatch, capsys, _store(), "--max-pace-pp", "10")
    assert "\nPICK  ag.default " in _plan(monkeypatch, capsys, _store(), "--max-pace-pp", "15")


def test_guard_plan_diag_quota_and_readiness_give_one_share(monkeypatch, capsys):
    plan = json.loads(_plan(monkeypatch, capsys, _store(), "--json"))
    row = next(pool for pool in plan["pools"] if pool["resource_pool_ref"] == "quota:cc:F-7D")
    assert (row["effective_left_pct"], row["own_left_pct"]) == (22.0, 40.0)
    item = _quota(monkeypatch, capsys, _store())["quota:cc:F-7D"]
    assert (item["effective"]["remaining_fraction"], item["measurements"]["remaining_fraction"]) == (.22, .4)
    profiles = [{"id": name, "pools": [f"quota:cc:{pool}" for pool in pools], "mapping": "verified",
                 "binding": f"{name}/m/e", "policy": None} for name, pools in CC.items()]
    observations = [{**item, "observation_id": item["resource_pool_ref"], "capture_seq": 1,
                     "captured_at": item["observed_at"]} for item in (_c7(), _f7())]
    pool = compose(profiles, observations, [], NOW, complete=True)["pools"]["quota:cc:F-7D"]
    assert (pool["remaining"], pool["own_remaining"]) == (.22, .4)


# ---- diag quota ----------------------------------------------------------------------------------------------------

@pytest.mark.parametrize("items", [
    pytest.param([_window("cc", "C-7D", .22, reset=NOW - 60), _f7()], id="parent-reset"),
    pytest.param([_c7(), _window("cc", "F-7D", .4, reset=NOW - 60)], id="own-reset"),
])
def test_diag_quota_applies_no_cap_across_a_reset(monkeypatch, capsys, items):
    assert "effective" not in _quota(monkeypatch, capsys, items)["quota:cc:F-7D"]


@pytest.mark.parametrize("argv", [
    pytest.param(("--pool", "quota:cc:F-7D"), id="pool-filter"),
    pytest.param(("--max-age-seconds", "600"), id="age-filter"),
])
def test_diag_quota_keeps_the_cap_of_a_filtered_out_parent(monkeypatch, capsys, argv):
    parent = {**_c7(), "age_seconds": 700.0}
    shown = _quota(monkeypatch, capsys, [parent, _f7()], *argv)
    assert list(shown) == ["quota:cc:F-7D"]
    assert shown["quota:cc:F-7D"]["effective"]["remaining_fraction"] == .22


def test_diag_quota_takes_no_cap_from_a_historical_parent(monkeypatch, capsys):
    row = {"subject_ref": "cc", "account_scope": None, "state": "MEASURED", "age_seconds": 1.0}
    groups = {ref: [{**row, "resource_pool_ref": ref, "measurements": {"remaining_fraction": left},
                     "window": {"resets_at": NOW + 3600}}]
              for ref, left in (("quota:cc:C-7D", .22), ("quota:cc:F-7D", .4))}
    diag_quota._limit_scoped(groups, NOW)
    assert groups["quota:cc:F-7D"][0].pop("effective")["remaining_fraction"] == .22
    groups["quota:cc:C-7D"][0]["historical_only"] = True
    diag_quota._limit_scoped(groups, NOW)
    assert "effective" not in groups["quota:cc:F-7D"][0]


def test_guard_diag_quota_takes_no_cap_from_an_aged_parent_or_another_account(monkeypatch, capsys):
    aged = {**_c7(), "state": "STALE"}  # the shown state decides, whatever its TTL says
    assert "effective" not in _quota(monkeypatch, capsys, [aged, _f7()])["quota:cc:F-7D"]
    parent, child = _c7(), _f7()
    parent["payload"]["account_scope"], child["payload"]["account_scope"] = "a" * 64, "b" * 64
    assert "effective" not in _quota(monkeypatch, capsys, [parent, child])["quota:cc:F-7D"]


# ---- reset credits and words ---------------------------------------------------------------------------------------

def test_reset_credits_cannot_be_read_as_quota_left(tmp_path, capsys):
    harness = ObservationHarness(tmp_path / "ws")
    db = str(harness.db_path)
    empty = _cli(capsys, "diag", "quota", db=db)
    assert "reset credits" not in empty and "" not in empty.rstrip("\n").split("\n")
    seed(harness.db_path, [("cx", "MEASURED", payload()), ("cy", "UNKNOWN", {"evidence_ref": "e", "reason": "absent"})],
         captured=time.time() - 120)
    lines = _cli(capsys, "diag", "quota", db=db).splitlines()
    head = lines.index("reset credits (spare window restarts; not quota left)")
    assert lines[head - 1] == ""
    assert re.fullmatch(r"  cx +MEASURED +age=\S+ +reset_credits=0 nearest=-", lines[head + 1]), lines[head + 1]
    assert re.fullmatch(r"  cy +UNKNOWN +age=\S+ +reset_credits=UNKNOWN", lines[head + 2]), lines[head + 2]
    assert "Reset credits cx:0 available" in _cli(capsys, "diag", db=db)


def test_the_commands_glossary_names_the_quota_words():
    text = (Path(__file__).parents[3] / "docs" / "commands.md").read_text(encoding="utf-8")
    assert "### Quota words" in text
    section = text.split("### Quota words", 1)[1].split("\n## ", 1)[0]
    for word in ("`use`", "`ok`", "`hold`", "`rest`", "`wait`", "`fast`", "usable share", "own share", "reset credits"):
        assert word in section, word
