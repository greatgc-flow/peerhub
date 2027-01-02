"""#1283: when nothing is pickable, `diag --plan` says the earliest time PICK would choose a profile."""
from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path

import pytest

from peerhub.cli import diag_cmd
from peerhub.cli.app import main
from peerhub.core.quota_policy import QUOTA_TTL_SECONDS
from peerhub.extensions.diag_read_model import plan_pools, plan_report_after
from peerhub.extensions.dispatch_policy import PACT_PATH_ENV
from peerhub.extensions.quota_projection import observation_measured_at
from tests.communication.diag.test_diag_plan_339 import DAY, HOUR, NOW, _report

pytestmark = [pytest.mark.unit]

WEEK, SHORT = 7 * DAY, 5 * HOUR
AGE = 240.0
DB = str(Path(__file__))


def _at(clock: str, day: int = 8) -> float:
    return datetime.fromisoformat(f"2026-11-{day:02d}T{clock}+00:00").timestamp()


def _iso(seconds: float) -> str:
    return datetime.fromtimestamp(seconds, timezone.utc).isoformat().replace("+00:00", "Z")


def _window(peer, pool, left, *, elapsed=None, reset=None, start=None, observed=NOW - AGE, age=AGE, state="MEASURED"):
    """One reading; give the window by the share elapsed at the reading, its reset or its start."""
    span = SHORT if pool.endswith("5H") else WEEK
    if start is None:
        start = observed - elapsed * span if reset is None else reset - span
    payload = {"remaining_fraction": left, "window_started_at": start, "resets_at": start + span}
    return {"kind": "quota", "subject_ref": peer, "resource_pool_ref": f"quota:{peer}:{pool}", "state": state,
            "age_seconds": age, "ttl_seconds": QUOTA_TTL_SECONDS, "observed_at": _iso(observed),
            "payload": payload if state == "MEASURED" else {}}


def _five(left=.8, reset=_at("13:00:00"), **kwargs):
    return _window("ag", "G-5H", left, reset=reset, **kwargs)


def _seven(left=.8, elapsed=.08, **kwargs):
    return _window("ag", "G-7D", left, elapsed=elapsed, **kwargs)


def _plus22(**kwargs):
    return _seven(.77, .01, **kwargs)


def _issue_1283():
    return _seven(.72, .1683)


AG = {"ag.default": ["G-5H", "G-7D"]}
CEILING = ("--max-pace-pp", "10")


def _run(monkeypatch, capsys, items, *argv, profiles=AG, tiers=(), aliases=(), read_at=NOW, frame=None) -> str:
    def diagnostic_profiles(catalog=None, **_kwargs):
        by_pool: dict[str, list[str]] = {}
        for name, pools in profiles.items():
            for pool in pools:
                by_pool.setdefault(pool, []).append(name)
            if catalog is not None:
                catalog.append({"profile": name, "card": None, "mapped_pools": pools, "mapping": "verified",
                                "fields": {"alias_of": {"value": "cc.fable"}} if name in aliases else {},
                                "tier": "top" if name in tiers else "standard",
                                **({"rate": None, "bench": None} if frame else {})})
        return dict(profiles), {pool: sorted(names) for pool, names in by_pool.items()}

    def snapshot(*_args, **_kwargs):
        report = _report(*items)
        return type(report)(report.status, read_at, report.snapshot, report.sections)

    monkeypatch.delenv(PACT_PATH_ENV, raising=False)
    monkeypatch.setattr("peerhub.cli.store_select.report_missing_store", lambda *a, **k: False)
    monkeypatch.setattr("peerhub.extensions.diag_quota.read_quota_snapshot", snapshot)
    monkeypatch.setattr("peerhub.extensions.diag_quota.plan_history", lambda *_: {})
    monkeypatch.setattr("peerhub.extensions.diag_running.sample_load", lambda *a, **k: {})
    monkeypatch.setattr("peerhub.extensions.adapters.profiles.dispatch_exclusions", lambda *a, **k: {})
    monkeypatch.setattr(diag_cmd, "_diagnostic_profiles", diagnostic_profiles)
    monkeypatch.setattr(diag_cmd, "_plan_frame", lambda *a, **k: frame or {})
    monkeypatch.setattr(diag_cmd, "_ag_self_update_alerts", lambda: [])
    assert main(["--db", DB, "diag", "--plan", *argv]) == 0
    return capsys.readouterr().out


def _data(monkeypatch, capsys, items, *argv, **kwargs):
    return json.loads(_run(monkeypatch, capsys, items, "--json", *argv, **kwargs))


def _next(monkeypatch, capsys, items, *argv, **kwargs):
    return _data(monkeypatch, capsys, items, *argv, **kwargs)["next"]


def _assert_wait(step, ref, at, words="not before "):
    assert (step["action"], step["pool"], step.get("not_before")) == ("wait", f"quota:{ref}", _iso(at)), step
    assert step["reason"].startswith(words), step


@pytest.mark.parametrize("items,argv,ref,at", [
    pytest.param([_five(), _seven()], CEILING, "ag:G-7D", _at("14:05:36"), id="ceiling"),
    pytest.param([_five(reset=_at("14:08:00")), _seven()], CEILING, "ag:G-7D", _at("14:05:36"),
                 id="moved-window-still-open"),
    pytest.param([_five(0, _at("14:48:00")), _seven()], CEILING, "ag:G-5H", _at("14:48:00"), id="empty-short-later"),
    pytest.param([_five(0, _at("11:48:00")), _seven()], CEILING, "ag:G-7D", _at("14:05:36"), id="empty-short-sooner"),
    pytest.param([_five(), _plus22()], (), "ag:G-7D", _at("14:05:36"), id="rest-by-pace"),
    pytest.param([_five(reset=_at("14:08:00")), _plus22()], (), "ag:G-7D", _at("14:05:36"), id="rest-gates-short"),
    pytest.param([_five(), _issue_1283()], CEILING, "ag:G-7D", _at("03:15:32.160001", 9), id="1283-ceiling"),
    pytest.param([_five(), _issue_1283()], (), "ag:G-7D", _at("03:15:32.160001", 9), id="1283-forecast"),
    pytest.param([_five(), _seven()], (*CEILING, "--pace-until", "2026-11-08T11:48:00+00:00"), "ag:G-7D",
                 _at("11:48:00"), id="pace-until"),
    pytest.param([_five(0, _at("11:00:00")), _seven()], (*CEILING, "--pace-until", "2026-11-08T11:48:00+00:00"),
                 "ag:G-7D", _at("11:48:00"), id="fallback-skips-a-reset-blocker"),
    pytest.param([_five(), _seven(), _window("ag", "3P-5H", .5, reset=NOW - 60)], CEILING, "ag:G-7D",
                 _at("14:05:36"), id="elapsed-pool-no-profile-uses"),
])
def test_next_waits_for_the_earliest_pickable_time(monkeypatch, capsys, items, argv, ref, at):
    _assert_wait(_next(monkeypatch, capsys, items, *argv), ref, at)


@pytest.mark.parametrize("age", [AGE, 0.0], ids=["older-than-frame", "at-frame"])
def test_pace_until_uses_the_pool_before_its_real_reset(monkeypatch, capsys, age):
    until = NOW + HOUR
    item = _five(.5, until + 60, observed=NOW - age, age=age)
    step = _next(monkeypatch, capsys, [item], "--max-pace-pp=-60", "--pace-until", _iso(until),
                 profiles={"ag.default": ["G-5H"]})
    _assert_wait(step, "ag:G-5H", until)


def test_pace_until_waits_for_the_pace_of_a_used_late_start_window(monkeypatch, capsys):
    observed, start, until = (_at(clock) for clock in ("10:44:00", "10:46:00", "11:00:00"))
    item = _five(.5, None, start=start, observed=observed)
    profiles = {"ag.default": ["G-5H"]}
    plan = _data(monkeypatch, capsys, [item], *CEILING, "--pace-until", _iso(until), profiles=profiles)
    assert plan["pick"] is None
    _assert_wait(plan["next"], "ag:G-5H", _at("13:07:48.571429"))

    replay = plan_report_after(_report(item), until).sections["observations"].data["items"]
    later = _data(monkeypatch, capsys, replay, profiles=profiles)
    assert later["pools"][0]["routing_pace_pt"] == pytest.approx(50 - 100 * 16 / 302)
    assert later["pick"] is None


def test_an_empty_late_start_window_blocks_a_second_reporter_until_reset(monkeypatch, capsys):
    observed, start, until = (_at(clock) for clock in ("10:44:00", "10:46:00", "11:00:00"))
    reset = start + SHORT
    profiles = {"ag.default": ["G-5H"]}
    items = [_five(0, None, start=start, observed=observed),
             _other_reporter(_five(.5, _at("13:00:00"), observed=observed))]

    step = _next(monkeypatch, capsys, items, *CEILING, "--pace-until", _iso(until), profiles=profiles)
    _assert_wait(step, "ag:G-5H", reset, "resets ")

    report = _report(*items)
    for at, pickable in ((reset - 0.000001, False), (reset, True)):
        replay = plan_report_after(report, at).sections["observations"].data["items"]
        assert (_data(monkeypatch, capsys, replay, profiles=profiles)["pick"] is not None) == pickable


def test_unused_late_start_window_is_pickable_now_and_in_replay(monkeypatch, capsys):
    observed = NOW - AGE
    item = _five(1., None, start=observed + 3, observed=observed)
    profiles = {"ag.default": ["G-5H"]}
    plan = _data(monkeypatch, capsys, [item], "--max-pace-pp=0", profiles=profiles)
    assert plan["pick"]["profile"] == "ag.default"
    assert plan["pools"][0]["left_pct"] == 100
    until = _at("11:00:00")
    step = _next(monkeypatch, capsys, [item], "--max-pace-pp=-1", "--pace-until", _iso(until), profiles=profiles)
    _assert_wait(step, "ag:G-5H", until)


@pytest.mark.parametrize("expiry,clock", [
    ("2026-11-08T11:48:45.750Z", "11:49Z"),
    ("2026-11-09T23:59:59.750Z", "11-10 00:00Z"),
])
def test_pace_until_does_not_print_before_its_expiry(monkeypatch, capsys, expiry, clock):
    items = [_seven(.5, .5)]
    argv = ("--max-pace-pp=-50", "--pace-until", expiry)
    profiles = {"ag.default": ["G-7D"]}
    step = _next(monkeypatch, capsys, items, *argv, profiles=profiles)
    assert step["action"] == "wait"
    assert datetime.fromisoformat(step["not_before"]) == datetime.fromisoformat(expiry)
    output = _run(monkeypatch, capsys, items, *argv, profiles=profiles)
    assert f"next: ag G-7D not before {clock} " in output.splitlines()[-1]


def test_retry_ignores_a_refill_captured_after_the_source_reading(monkeypatch, capsys):
    observed, refill, captured, read_at = (_at(clock) for clock in ("10:28:00", "10:30:00", "10:30:03", "10:30:05"))
    item = _five(.88, _at("15:00:00"), observed=observed, age=read_at - captured)
    item["captured_at"] = _iso(captured)
    item["payload"]["pace_since"] = {"at": refill, "remaining_fraction": 1.0}

    plan = _data(monkeypatch, capsys, [item], "--max-pace-pp=0", "--pace-until", _iso(_at("12:00:00")),
                 profiles={"ag.default": ["G-5H"]}, read_at=read_at)
    (row,) = plan["pools"]
    assert row["routing_pace_pt"] == pytest.approx(2 + 2 / 3)
    assert "pace_since" not in row
    assert plan["pick"] is None
    _assert_wait(plan["next"], "ag:G-5H", _at("10:36:00"))


def test_replay_uses_a_full_pool_at_reset():
    reset = NOW + HOUR
    report = _report(_five(.5, reset))
    replay = plan_report_after(report, reset)
    (item,) = replay.sections["observations"].data["items"]
    assert observation_measured_at(item) == report.read_at
    assert item["payload"]["window_started_at"] == report.read_at
    (_, row, health), = plan_pools(replay)
    assert row["left_pct"] == 100
    assert health["state"] == "ok"


def test_text_and_json_name_the_time_and_the_refresh(monkeypatch, capsys):
    items = [_five(), _issue_1283()]
    reason = "not before 03:16Z (in 16h27m) if nothing more is used"
    assert _next(monkeypatch, capsys, items, *CEILING)["reason"] == reason
    assert _run(monkeypatch, capsys, items, *CEILING).splitlines()[-1] == (
        f"USABLE 0/1 profiles; next: ag G-7D {reason}; then peerhub observation refresh --peers ag")


def test_a_reset_that_is_enough_keeps_the_reset_words(monkeypatch, capsys):
    items = [_five(0, _at("11:48:30")), _seven(.5, .5)]
    step = _next(monkeypatch, capsys, items)
    assert step == {"action": "wait", "pool": "quota:ag:G-5H", "reason": "resets in 1h00m (11:49Z)",
                    "not_before": "2026-11-08T11:48:30Z"}
    assert _run(monkeypatch, capsys, items).splitlines()[-1] == (
        "USABLE 0/1 profiles; next: ag G-5H resets in 1h00m (11:49Z)")


def test_retry_uses_fractional_ceiling_crossing(monkeypatch, capsys):
    start = _at("09:00:00.250")
    item = _five(.5, None, start=start)
    options = {"profiles": {"ag.default": ["G-5H"]}}
    at = start + 2.5 * HOUR
    step = _next(monkeypatch, capsys, [item], "--max-pace-pp=0", **options)
    assert datetime.fromisoformat(step["not_before"]).timestamp() == at
    assert "not before 11:31Z" in step["reason"]


def test_retry_reset_still_requires_ceiling_to_expire(monkeypatch, capsys):
    at = _at("11:48:30")
    items = [_five(0, at), _seven(.5, .5)]
    step = _next(monkeypatch, capsys, items, "--max-pace-pp=-20", "--pace-until", _iso(at))
    _assert_wait(step, "ag:G-5H", at)
    assert "the ceiling is not renewed" in step["reason"]


def test_brief_shows_the_same_refill_baseline_as_full_plan(monkeypatch, capsys):
    from tools.quota_report import build_report

    item = _seven(.8, .5)
    item["payload"]["pace_since"] = {"at": NOW - AGE - HOUR, "remaining_fraction": .85}
    options = {"profiles": {"ag.default": ["G-7D"]}}
    full = _run(monkeypatch, capsys, [item], **options)
    brief = _run(monkeypatch, capsys, [item], "--brief", **options)
    note = next(line.strip() for line in full.splitlines() if "paced from" in line)
    assert note in brief
    (plan_row,) = _data(monkeypatch, capsys, [item], **options)["pools"]
    payload = item["payload"]
    sample = {**payload, "pool": item["resource_pool_ref"], "state": item["state"],
              "used_fraction": .2, "window_start": payload["window_started_at"], "measured_at": NOW - AGE}
    (report_row,) = build_report([sample], now=NOW)["open_7d"]
    assert report_row["pace_since"] == plan_row["pace_since"]
    assert report_row["pace_pp"] == plan_row["routing_pace_pt"]


def test_lead_cache_line_is_in_plan_json_and_directly_below_host(monkeypatch, capsys):
    from peerhub.cli import diag_plan_view

    note = "LEAD abcd1234 210k, cache expired 40m ago: hand off, start fresh (next ~$1.68)"
    monkeypatch.setattr(diag_plan_view, "lead_cache_line", lambda *_: note)
    items = [_five(), _seven()]
    frame = {"read_at": NOW}
    plan = _data(monkeypatch, capsys, items, frame=frame)
    assert plan["decision"]["lead"]["cache_line"] == note
    summary = _data(monkeypatch, capsys, items, "--monitor", "summary", frame=frame)
    assert note not in json.dumps(summary)
    host, lead, *_ = _run(monkeypatch, capsys, items, frame=frame).splitlines()
    assert host.startswith("HOST") and "context" not in host
    assert lead == note


def test_top_tier_names_the_parent_window(monkeypatch, capsys):
    items = [_window("cc", "F-7D", .9, elapsed=.5), _window("cc", "C-7D", .8, elapsed=.08),
             _window("cc", "C-5H", .8, reset=_at("13:00:00"))]
    step = _next(monkeypatch, capsys, items, *CEILING, "--tier", "top", tiers=("cc.fable",), aliases=("cc.deepthink",),
                 profiles={"cc.fable": ["C-5H", "F-7D", "C-7D"], "cc.deepthink": ["C-5H", "C-7D"]})
    _assert_wait(step, "cc:C-7D", _at("14:05:36"))


def test_the_earliest_profile_wins_over_an_earlier_reset(monkeypatch, capsys):
    items = [_window("cx", "X-7D", .8, elapsed=.08), _window("cx", "X-5H", .8, reset=_at("13:00:00")),
             _five(), _issue_1283()]
    step = _next(monkeypatch, capsys, items, *CEILING, profiles={**AG, "cx.default": ["X-5H", "X-7D"]})
    _assert_wait(step, "cx:X-7D", _at("14:05:36"))


def test_a_reading_without_pace_is_named_when_the_ceiling_expires(monkeypatch, capsys):
    item = _seven()
    del item["payload"]["window_started_at"]
    step = _next(monkeypatch, capsys, [item], *CEILING, "--pace-until", "2026-11-08T11:48:00+00:00",
                 profiles={"ag.default": ["G-7D"]})
    _assert_wait(step, "ag:G-7D", _at("11:48:00"))


@pytest.mark.parametrize("seven", [pytest.param(_seven, id="ceiling"), pytest.param(_issue_1283, id="1283")])
def test_pick_has_a_profile_at_the_time_and_none_before(monkeypatch, capsys, seven):
    items = [_five(), seven()]
    step = _next(monkeypatch, capsys, items, *CEILING)
    assert "not_before" in step, step
    at = datetime.fromisoformat(step["not_before"]).timestamp()
    weekly = items[1]["payload"]

    def later(observed):
        same = _window("ag", "G-7D", weekly["remaining_fraction"], start=weekly["window_started_at"],
                       observed=observed)
        return _data(monkeypatch, capsys, [_five(reset=observed + 2 * HOUR, observed=observed), same], *CEILING,
                     read_at=observed + AGE)["pick"]

    assert later(at) is not None
    assert later(at - 0.000001) is None


def test_summary_and_brief_json_carry_the_same_next(monkeypatch, capsys):
    items = [_five(), _seven()]
    full = _next(monkeypatch, capsys, items, *CEILING)
    _assert_wait(full, "ag:G-7D", _at("14:05:36"))
    for argv, limit in ((("--monitor", "summary"), 2000), (("--brief",), 6000)):
        out = _run(monkeypatch, capsys, items, "--json", *argv, *CEILING)
        assert len(out.encode()) <= limit and json.loads(out)["next"] == full


def test_an_empty_window_without_pace_is_tried_at_its_reset(monkeypatch, capsys):
    items = [_five(0, None, start=NOW - AGE + 60), _seven(.5, .5)]  # its start is after the reading: no PACE
    step = _next(monkeypatch, capsys, items)
    _assert_wait(step, "ag:G-5H", _at("15:45:00"), "resets ")


def test_light_use_in_both_late_start_windows_retries_at_ceiling_expiry(monkeypatch, capsys):
    observed, start, until = (_at(clock) for clock in ("10:44:00", "10:44:03", "10:45:00"))
    items = [_five(.99, None, start=start, observed=observed, age=5),
             _seven(.99, start=start, observed=observed, age=5)]
    step = _next(monkeypatch, capsys, items, *CEILING, "--pace-until", _iso(until), read_at=observed + 5)
    _assert_wait(step, "ag:G-7D", until)


def test_fallback_reset_clock_rounds_up_without_a_window_start(monkeypatch, capsys):
    item = _five(0, _at("15:45:00.500"))
    del item["payload"]["window_started_at"]
    profiles = {"ag.default": ["G-5H"]}
    step = _next(monkeypatch, capsys, [item], profiles=profiles)
    assert step == {"action": "wait", "pool": "quota:ag:G-5H", "reason": "resets in 4h57m (15:46Z)"}
    assert _run(monkeypatch, capsys, [item], profiles=profiles).splitlines()[-1].endswith(step["reason"])


def test_the_pool_with_the_unknown_pace_is_named_under_a_ceiling(monkeypatch, capsys):
    weekly = _seven()
    del weekly["payload"]["window_started_at"]
    items = [weekly, _five(.5)]  # G-5H routes on the weekly PACE and has less left
    step = _next(monkeypatch, capsys, items, *CEILING, "--pace-until", "2026-11-08T11:48:00+00:00")
    _assert_wait(step, "ag:G-7D", _at("11:48:00"))


def test_a_ceiling_of_another_peer_adds_no_try(monkeypatch, capsys):
    from peerhub.cli import diag_plan_view

    scan, tries = diag_plan_view.plan_pick_scan, []

    def counted(data, **kwargs):
        tries.append(data["read_at"])
        return scan(data, **kwargs)

    monkeypatch.setattr(diag_plan_view, "plan_pick_scan", counted)
    items = [_five(), _seven(.01, .5)]

    def run(*argv):
        tries.clear()
        _next(monkeypatch, capsys, items, *argv)
        return list(tries)

    own = run("--max-pace-pp=ag=-6")
    assert own and run("--max-pace-pp=ag=-6", "--max-pace-pp=cx=30", "--max-pace-pp=cc=40") == own


def _other_reporter(item):
    """The same account pool, read by a second peer."""
    return {**item, "subject_ref": "ag2"}


@pytest.mark.parametrize("other,at,words", [
    pytest.param(_five(0, _at("13:00:00"), observed=NOW - AGE - 30), _at("13:00:00"), "not before ",
                 id="its-zero-resets-later"),
    # used 50% at 10% elapsed: the forecast calls for rest until 47.6% of the window, 12:36:51
    pytest.param(_five(.5, None, start=_at("10:14:00")), _at("12:36:51.428572"), "not before ", id="it-rests-after-the-reset"),
])
def test_a_second_reporter_of_the_account_is_waited_for(monkeypatch, capsys, other, at, words):
    items = [_five(0, _at("12:00:00")), _other_reporter(other), _seven(.5, .5)]
    _assert_wait(_next(monkeypatch, capsys, items), "ag:G-5H", at, words)


@pytest.mark.parametrize("items,argv", [
    pytest.param([_five(), _seven(age=2000.0, observed=NOW - 2000)], CEILING, id="aged-over-ceiling"),
    pytest.param([_five(0, _at("11:48:00")), _seven(.5, .5, age=2000.0, observed=NOW - 2000)], (), id="aged-weekly"),
    pytest.param([_five(0, _at("11:48:00")), _seven(state="UNKNOWN")], (), id="unknown-pool"),
    pytest.param([_five(), _seven(.01, .5)], ("--max-pace-pp=-6",), id="ceiling-not-reachable"),
    pytest.param([_five(), _seven(1.0, 0)], ("--max-pace-pp=-6",), id="unused-window-is-not-moved"),
])
def test_no_time_is_given_without_evidence_for_it(monkeypatch, capsys, items, argv):
    step = _next(monkeypatch, capsys, items, *argv)
    assert "not_before" not in step and step["action"] != "use", step
