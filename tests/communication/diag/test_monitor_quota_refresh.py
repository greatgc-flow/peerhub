import io
import json
import os
import sqlite3
import time
from contextlib import closing, nullcontext
from pathlib import Path
from threading import Event

import pytest

from peerhub._console import ANSI_ESCAPE
from peerhub.cli import monitor, monitor_layout, monitor_view, monitor_refresh
from peerhub.extensions import diag_quota, quota_capture
from peerhub.cli.app import main
from peerhub.extensions.diag_quota import format_quota_table
from peerhub.cli.quota_format import format_left_percent
from peerhub.extensions.observation_model import QUOTA_MAX_AGE_SECONDS, QUOTA_NOTICE_AGE_SECONDS

LEFT_72 = format_left_percent(.72)


def _reading(age, **fields):
    return {"peer_id": "cc", "kind": "quota", "pool_ref": "quota:cc:C-7D", "state": "MEASURED",
            "age_seconds": age, "ttl_seconds": 300, "measurements": {"remaining_fraction": .72}, **fields}


def _frame(items):
    return {"status": "OK", "read_at": 1_800_000_000,
            "groups": {"capacity": {"status": "OK", "data": {"observations": items}}}}


@pytest.mark.parametrize("view", ["plain", "rich"])
@pytest.mark.parametrize("width", [39, 100])
@pytest.mark.parametrize("age,notice", [
    (None, "no quota evidence"), (QUOTA_NOTICE_AGE_SECONDS, ""),  # #877 e317: no rows, one missing-quota line
    (QUOTA_NOTICE_AGE_SECONDS + 1, "quota 1h old"), (5 * 3600, "quota 5h old"),
    (86400, "quota 1d old"), (8 * 86400, "quota: no reading"),
])
def test_stale_notice_and_refresh_command_are_separate_pool_notes(age, notice, view, width):
    payload = _frame([] if age is None else [_reading(age)])
    for expand in (False, True):
        rendered = monitor_view.render_grouped_frame(payload, view=view, width=width, height=12, expand=expand)
        rows = ANSI_ESCAPE.sub("", rendered).splitlines()
        if notice:
            assert rows.count(notice) == 1
            command = "next: peerhub observation refresh"
            assert " ".join(rows[rows.index(notice) + 1:]).count(command) == 1
            if notice == "no quota evidence":
                assert "quota: no reading" not in rows
            elif notice != "quota: no reading":
                assert command + " --peers cc" in " ".join(rows)
        else:
            assert "quota 1h old" not in rendered


@pytest.mark.parametrize("view", ["plain", "rich"])
@pytest.mark.parametrize("width", [39, 100])
@pytest.mark.parametrize("expand", [False, True])
@pytest.mark.parametrize("age,show_note", [(180, True), (QUOTA_MAX_AGE_SECONDS - 1, True), (QUOTA_MAX_AGE_SECONDS, False)])
def test_timeout_note_uses_recent_measured_pools(age, show_note, view, width, expand):
    reading = _reading(age, state="STALE" if age >= 300 else "MEASURED", stored_state="MEASURED")
    timeout = _reading(20, pool_ref=None, state="ERROR", measurements=None, reason="claude_usage_timeout")
    text = monitor_view.render_grouped_frame(_frame([reading, timeout]), view=view, width=width, expand=expand)
    if show_note:
        assert " ".join(text.split()).count(f"cc probe timeout (last observed {age // 60}m ago)") == 1
        assert LEFT_72 in text and "cc probe error" not in text
    else:
        assert "cc probe timeout (last observed" not in text


def test_diag_quota_uses_the_same_notice():
    report = {"source_db": "db", "status": "OK", "overall": "UNKNOWN", "error": None,
              "pools": [], "reset_credits": []}
    assert format_quota_table(report).splitlines()[0] == "quota: no reading -> peerhub observation refresh"


@pytest.fixture
def quota_age_connection(monkeypatch):
    from peerhub.extensions import observation

    connect = sqlite3.connect
    with closing(connect(":memory:", isolation_level=None)) as store:
        store.executescript(observation._DDL)
        for trigger in observation._TRIGGERS:
            store.execute(trigger)

        def open_snapshot(*args, **kwargs):
            conn = connect(":memory:", isolation_level=None)
            store.backup(conn)
            return conn

        monkeypatch.setattr(sqlite3, "connect", open_snapshot)
        yield store


def _store_quota(store, now, peer, name, age, state, payload, *, skew=0):
    from peerhub.extensions.observation_model import epoch_to_iso

    pool = f"quota:{peer}:{name}"
    store.execute("INSERT INTO resource_pools(resource_pool_id,provider,kind) VALUES (?, ?, 'QUOTA')", (pool, peer))
    if state is not None:
        captured = now - age
        store.execute("INSERT INTO observations(observation_id,subject_ref,kind,resource_pool_ref,source,state,"
                      "payload_json,observed_at,captured_at,effective_at_us) VALUES (?, ?, 'quota', ?, ?, ?, ?, ?, ?, ?)",
                      (pool, peer, pool, peer, state, json.dumps(payload), epoch_to_iso(captured + skew),
                       epoch_to_iso(captured), captured * 1_000_000))


@pytest.fixture
def quota_age_store(quota_age_connection, weekly_age):
    from peerhub.extensions.observation_model import NOT_REPORTED_REASON

    now = 1_800_000_000
    for peer, family, offset, short_state in [
        ("cc", "C", 0, "ABSENT"), ("cx", "X", 30, "ERROR"), ("ag", "A", 60, None),
    ]:
        _store_quota(quota_age_connection, now, peer, f"{family}-7D", (weekly_age or 0) - offset,
                     "MEASURED" if weekly_age is not None else None, {"remaining_fraction": .72, "resets_at": now + 86400})
        reason = {"reason": NOT_REPORTED_REASON} if short_state == "ABSENT" else {"condition": "provider_probe_error"}
        _store_quota(quota_age_connection, now, peer, f"{family}-5H", 8 * 86400 + 3600, short_state, reason)
    return now


def test_monitor_quota_rows_include_adapters_and_skip_non_provider_peers(quota_age_connection):
    from peerhub.extensions.monitor_read_model import render_monitor_frame

    quota_age_connection.execute("CREATE TABLE peers(peer_id TEXT, display_name TEXT, adapter_ref TEXT)")
    quota_age_connection.executemany("INSERT INTO peers VALUES (?, ?, ?)", [
        ("user", "User", None), ("cc", "Claude", "claude"), ("review-worker", "Reviewer", "codex"),
    ])
    frame = render_monitor_frame(__file__, ["peers"], read_at=1_800_000_000)
    peers = frame["groups"]["peers"]["data"]["peers"]
    assert {peer["peer_id"]: peer["provider_kind"] for peer in peers} == {"cc": "cc", "review-worker": "cx", "user": None}
    for width in (44, 100):
        text = monitor_view.render_grouped_frame(frame, view="plain", width=width, expand=True)
        assert "review-worker" in text and "user" not in text and "review-workerquota" not in text
        if width >= 48:
            assert "review-worker quota:" in text


@pytest.mark.parametrize("mismatch", [False, True])
def test_monitor_and_profile_check_share_current_version_evidence(quota_age_connection, monkeypatch, capsys, mismatch):
    from peerhub.extensions import monitor_read_model, profile_stats
    from peerhub.extensions.adapters import common
    from peerhub.extensions.adapters.profiles import packaged_defaults_meta

    expected = packaged_defaults_meta()["observed_versions"]
    cached = {peer: {"version": version} for peer, version in expected.items()}
    if mismatch:
        cached["cc"] = {"failure": "timed_out", "timeout_s": 3}
        cached["cx"] = {"version": "0.0.1"}

    def unexpected(*_args, **_kwargs):
        pytest.fail("Current cache evidence must not start a CLI probe or write a cache entry")

    for module in (monitor_read_model, profile_stats):
        monkeypatch.setattr(module, "real_command", lambda peer, _sys_dir: [peer])
    monkeypatch.setattr(common, "command_identity", lambda argv, _env: ((argv[0], "", 0, 0, 1, 1),))
    monkeypatch.setattr(common, "probe_cache_path", lambda _namespace, identity, _env: Path(identity[0][0]))
    monkeypatch.setattr(common, "probe_cache_lock", unexpected)
    monkeypatch.setattr(common, "read_probe_cache", lambda path: (1.0, cached[path.name]))
    monkeypatch.setattr(common, "write_probe_cache", unexpected)
    monkeypatch.setattr(profile_stats, "run_version_probe", unexpected)
    monkeypatch.setattr(profile_stats, "_installed_catalog", lambda *_: ({}, "test unavailable"))
    monkeypatch.setattr(profile_stats, "read_profile_stats", lambda *_args, **_kwargs: [])

    now = 1_800_000_000
    old = {"status": "needs_recheck", "reasons": [f"{peer}: version_drift" for peer in expected],
           "checks": {f"{peer}_version": "drift" for peer in expected}}
    _store_quota(quota_age_connection, now, "cx", "X-7D", 10, "MEASURED",
                 {"remaining_fraction": .70, "facts_report": old})
    db = str(Path(__file__).resolve())
    frame = monitor_read_model.render_monitor_frame(db, ["capacity"], read_at=now)
    assert main(["--db", db, "profile", "check", "--json"]) == 0  # observed-version drift is a warning
    checked = json.loads(capsys.readouterr().out)
    # #1154: each drifted family is its own a6 alert (subject = the peer) carrying both versions, the same facts as profile check
    drift = {peer: (found["installed"], found["expected"]) for peer, found in checked["version_drift"].items()}
    shown = {a["peer"]: (a["installed"], a["tested"]) for a in frame["alerts"] if a["code"] == "a6" and a.get("fact") == "version_drift"}
    assert [a["subject"] for a in frame["alerts"] if a["code"] == "a6"] == list(drift) == (["cx"] if mismatch else [])
    assert shown == drift
    if mismatch:
        assert checked["installed_versions"]["cc"] is None and checked["version_failures"]["cc"] == "timed_out"
        report = monitor_read_model._current_version_facts(old, None)
        assert report["checks"]["cc_version"] == "unknown"
        assert report["installed_versions"] == checked["installed_versions"]


@pytest.mark.parametrize("groups", [["capacity"], ["coverage"]])
def test_stored_relative_reset_stops_aging_the_live_status(quota_age_connection, groups):
    from peerhub.extensions.monitor_read_model import render_monitor_frame

    now = 1_800_000_000
    _store_quota(quota_age_connection, now, "cx", "X-7D", 10, "MEASURED", {"remaining_fraction": .58})
    _store_quota(quota_age_connection, now, "cc", "C-7D", 60, "MEASURED",
                 {"remaining_fraction": .72, "reset_in_seconds": 95}, skew=-30)
    snapshot = render_monitor_frame(__file__, groups, human=True, read_at=now)
    assert "oldest quota age 1m" in monitor_view.render_grouped_frame(
        {**snapshot, "_live_refresh": {"heartbeat": 0}}, width=120).splitlines()[1]
    for frame in ({**snapshot, "display_elapsed_seconds": 6},
                  render_monitor_frame(__file__, groups, human=True, read_at=now + 6)):
        screen = monitor_view.render_grouped_frame({**frame, "_live_refresh": {"heartbeat": 0}},
                                                   width=120, expand=True)
        assert "oldest quota age 16s" in screen.splitlines()[1]
        if groups == ["capacity"]:
            assert "C-7D" not in screen


def test_json_minimum_and_alerts_retire_relative_resets(quota_age_connection):
    from peerhub.core.quota_policy import QUOTA_TTL_SECONDS
    from peerhub.extensions.monitor_read_model import render_monitor_frame

    now = 1_800_000_000
    _store_quota(quota_age_connection, now, "cc", "C-7D", 0, "MEASURED",
                 {"remaining_fraction": 0, "reset_in_seconds": 10})

    before = render_monitor_frame(__file__, ["capacity"], read_at=now + 9)
    assert before["min_quota"] == {"pool": "cc C-7D", "left_pct": 0, "state": "out", "aged": False}
    assert any(alert["kind"] == "pool_out" and alert["subject"] == "cc C-7D" for alert in before["alerts"])
    for age, evidence in ((10, "MEASURED"), (20, "MEASURED"), (QUOTA_TTL_SECONDS + 1, "STALE")):
        after = render_monitor_frame(__file__, ["capacity"], read_at=now + age)
        assert after["groups"]["capacity"]["data"]["observations"][0]["state"] == evidence
        assert after["min_quota"] is None
        assert all(alert["kind"] != "pool_out" for alert in after["alerts"])


def test_newer_probe_failure_cannot_retain_a_relative_reading_past_its_reset(quota_age_connection):
    from peerhub.extensions.monitor_read_model import render_monitor_frame
    from peerhub.extensions.observation_model import epoch_to_iso

    now = 1_800_000_000
    _store_quota(quota_age_connection, now, "cc", "C-7D", 60, "MEASURED",
                 {"remaining_fraction": .72, "reset_in_seconds": 95}, skew=-30)
    stamp = epoch_to_iso(now - 10)
    quota_age_connection.execute(
        "INSERT INTO observations(observation_id,subject_ref,kind,resource_pool_ref,source,state,"
        "payload_json,observed_at,captured_at,effective_at_us) VALUES "
        "('failed','cc','quota','quota:cc:C-7D','cc','ERROR',?,?,?,?)",
        (json.dumps({"condition": "provider_probe_error", "reason": "claude_usage_timeout"}),
         stamp, stamp, (now - 10) * 1_000_000),
    )
    snapshot = render_monitor_frame(__file__, ["capacity"], human=True, read_at=now)
    assert LEFT_72 in monitor_view.render_grouped_frame(snapshot, view="plain")
    redraw = {**snapshot, "display_elapsed_seconds": 6}
    assert LEFT_72 not in monitor_view.render_grouped_frame(redraw, view="plain")


@pytest.mark.parametrize("scoped", [False, True])
@pytest.mark.parametrize(("captured", "observed_overflow"), [
    pytest.param(False, False, id="observed"),
    pytest.param(True, False, id="captured"),
    pytest.param(True, True, id="observed-utc-overflow"),
])
def test_recovered_quota_absence_keeps_its_own_clocks(quota_age_connection, scoped, captured, observed_overflow):
    from peerhub.extensions.monitor_read_model import render_monitor_frame
    from peerhub.extensions.observation import ObservationStore
    from peerhub.extensions.observation_model import NOT_REPORTED_REASON, EvidenceState, Observation, epoch_to_iso

    now = 1_800_000_000
    pool = "quota:cc:C-7D"
    scope = "account-v1:" + "a" * 64
    facts = {"account_scope": scope} if scoped else {}
    observed_at = "0001-01-01T00:00:00+01:00" if observed_overflow else epoch_to_iso(now - 67)
    captured_at = epoch_to_iso(now - 60) if captured else None
    _store_quota(quota_age_connection, now, "cc", "C-7D", 0, None, {})
    for name, state, observed, recorded, detail in (
        ("absence", EvidenceState.ABSENT, observed_at, captured_at,
         {"reason": NOT_REPORTED_REASON}),
        ("retry", EvidenceState.ERROR, epoch_to_iso(now - 22), epoch_to_iso(now - 10),
         {"condition": "fixture_failure"}),
    ):
        ObservationStore.append(quota_age_connection, Observation(
            observation_id=name, subject_ref="cc", resource_pool_ref=pool, kind="quota", source="fixture",
            state=state, observed_at=observed, captured_at=recorded, payload={**facts, **detail},
        ))

    snapshot = render_monitor_frame(__file__, ["capacity"], human=True, read_at=now, sample_system=False,
                                    quota_scope=(lambda _: scope) if scoped else None)
    absence, = snapshot["_human_observations"]
    assert absence["state"] == "ABSENT"
    age = 60 if captured else 67
    assert absence["age_seconds"] == age
    assert absence["observed_at"] == observed_at
    assert absence["captured_at"] == captured_at
    assert absence["effective_at_us"] == (now - age) * 1_000_000
    assert absence["freshness_basis"] == ("captured_at" if captured else "observed_at")
    assert absence["skew_seconds"] == (-7 if captured and not observed_overflow else None)


@pytest.mark.parametrize("weekly_age, expected_age, expected_notice", [
    (3780, "1h03m", "quota 1h old"), (570, "9m30s", None), (None, "?", "quota: no reading"),
])
@pytest.mark.parametrize("groups", [["capacity"], ["coverage"]])
def test_monitor_quota_age_uses_measured_pool_readings(quota_age_store, weekly_age, groups, expected_age, expected_notice):
    from peerhub.extensions.monitor_read_model import render_monitor_frame

    snapshot = render_monitor_frame(__file__, groups, human=True, read_at=quota_age_store)
    for expand in (False, True):
        screen = monitor_view.render_grouped_frame({**snapshot, "_live_refresh": {"heartbeat": 0}},
                                                   width=100, expand=expand)
        rows = screen.splitlines()
        assert rows[1].endswith(f"oldest quota age {expected_age}")
        if expected_notice is None:
            assert "quota 1h old" not in rows and "quota: no reading" not in rows
        else:
            assert rows.count(expected_notice) == 1
            notes = [line for line in rows[2:] if line.startswith("next: peerhub observation refresh")]
            assert len(notes) == 1
            if weekly_age is not None and groups == ["capacity"]:
                assert "--peers" in notes[0] and "C-7D" in notes[0]


@pytest.mark.parametrize("weekly_age, expected_notice", [
    (3780, "quota 1h old"), (570, None), (None, "quota: no reading"),
])
def test_diag_quota_age_uses_measured_pool_readings(quota_age_store, weekly_age, expected_notice):
    from peerhub.extensions.diag_quota import quota_report

    report = quota_report(__file__, read_at=quota_age_store)
    rows = format_quota_table(report).splitlines()
    if expected_notice is None:
        assert rows[0].startswith("quota/rate-limit evidence")
    else:
        assert rows[0].startswith(f"{expected_notice} -> peerhub observation refresh")
        if weekly_age is not None:
            assert "--peers" in rows[0] and "C-7D" in rows[0]
    assert any("UNKNOWN" in row and "(no measurement)" in row for row in rows)


def test_scoped_timeout_uses_history_without_rewriting_the_snapshot(monkeypatch):
    from peerhub.extensions import monitor_read_model, observation
    from peerhub.extensions.observation_model import epoch_to_iso

    now = 1_800_000_000
    conn = sqlite3.connect(":memory:", isolation_level=None)
    conn.executescript(observation._DDL)
    for trigger in observation._TRIGGERS:
        conn.execute(trigger)
    pool = "quota:cc:C-7D"
    conn.execute("INSERT INTO resource_pools(resource_pool_id,provider,kind) VALUES (?, 'cc', 'QUOTA')", (pool,))
    for age, state, payload in [
        (420, "MEASURED", {"remaining_fraction": .72, "resets_at": now + 3600}),
        (20, "ERROR", {"condition": "provider_probe_error", "reason": "timeout"}),
    ]:
        conn.execute("INSERT INTO observations(observation_id, subject_ref, kind, resource_pool_ref, source, state, "
                     "payload_json, observed_at, captured_at, effective_at_us) VALUES (?, 'cc', 'quota', ?, 'cc', ?, ?, ?, ?, ?)",
                     (state, pool, state, json.dumps(payload), epoch_to_iso(now - age), epoch_to_iso(now - age), (now - age) * 1_000_000))

    monkeypatch.setattr(monitor_read_model.sqlite3, "connect", lambda *args, **kwargs: conn)
    snapshot = monitor_read_model.render_monitor_frame(__file__, ["capacity"], human=True, read_at=now)
    latest, = snapshot["groups"]["capacity"]["data"]["observations"]
    assert latest["state"] == "ERROR" and latest["measurements"] is None
    for expand in (False, True):
        text = monitor_view.render_grouped_frame(snapshot, width=100, expand=expand)
        assert LEFT_72 in text and " ".join(text.split()).count("cc probe timeout (last observed 7m ago)") == 1
    assert latest["state"] == "ERROR" and latest["measurements"] is None


class _Terminal(io.StringIO):
    def isatty(self):
        return True


@pytest.mark.parametrize("options,disabled,age,expected", [
    ([], False, None, True), ([], False, monitor_refresh.QUOTA_TTL_SECONDS + 1, True),
    ([], False, monitor_refresh.QUOTA_TTL_SECONDS, False),
    (["--no-probe"], False, None, False), ([], True, None, False),
])
def test_finite_watch_retains_automatic_collection_cadence(monkeypatch, options, disabled, age, expected, dispatch_worker):
    monkeypatch.setattr("sys.stdout", _Terminal())
    monkeypatch.setattr("peerhub._console.enable_vt", lambda: False)
    monkeypatch.setattr("peerhub.cli.store_select.report_missing_store", lambda *a, **kw: False)
    monkeypatch.setattr("peerhub.extensions.monitor_read_model.render_monitor_frame", lambda *a, **kw: _frame([]))
    monkeypatch.setattr(diag_quota, "quota_items", lambda *a, **kw: [] if age is None else [
        {"kind": "quota", "subject_ref": "cc", "age_seconds": age}])
    monkeypatch.setattr(quota_capture, "quota_refresh_lock", lambda db, **kw: nullcontext(True), raising=False)
    monkeypatch.delenv("PEERHUB_MONITOR_PROBE", raising=False)
    if disabled:
        monkeypatch.setenv("PEERHUB_MONITOR_PROBE", "off")
    calls = []
    monkeypatch.setattr("peerhub.extensions.quota_capture.refresh_quota",
                        lambda db, peers, **kw: calls.append((peers, kw)) or {"status": "OK"})
    assert main(["--db", __file__, "monitor", "--group", "capacity", "--peers", "cc", "--cycles", "2",
                 "--interval-seconds", "0.001", *options]) == 0
    assert bool(calls) is expected


@pytest.fixture
def dispatch_worker(monkeypatch):
    start = monitor_refresh.Thread.start

    def start_and_finish(worker):
        start(worker)
        worker.join(5)
        assert not worker.is_alive()

    monkeypatch.setattr(monitor_refresh.Thread, "start", start_and_finish)


def test_dispatch_skips_when_guard_is_busy_or_peer_refreshed(monkeypatch, dispatch_worker):
    monkeypatch.setattr(monitor_refresh, "refresh_with_profile_pools", lambda *a, **kw: pytest.fail("unexpected refresh"))
    attempts = []

    def guard(db, *, wait):
        attempts.append(wait)
        return nullcontext(len(attempts) > 1)

    monkeypatch.setattr(quota_capture, "quota_refresh_lock", guard)
    freshness = iter([True, True])  # contention, then fresh once the lock is acquired
    monkeypatch.setattr(diag_quota, "has_recent_quota", lambda db, peer, **kw: next(freshness))
    monitor_refresh.refresh_dispatch_quota(Path(__file__), "cc")
    monitor_refresh.refresh_dispatch_quota(Path(__file__), "cc")
    monitor_refresh.refresh_dispatch_quota(Path(__file__), "cc")
    assert attempts == [False, False, False]
    assert list(freshness) == []


@pytest.mark.parametrize("rollups", [True, False])
@pytest.mark.parametrize("age,latest_age,expected", [
    (QUOTA_MAX_AGE_SECONDS, None, True),
    (QUOTA_MAX_AGE_SECONDS + .000001, None, False),
    (30, -1, False),
    (30, 10, True),
])
def test_dispatch_freshness_reads_only_latest_quota_for_the_peer(monkeypatch, rollups, age, latest_age, expected):
    from peerhub.extensions import diag, observation
    from peerhub.extensions.observation_model import EvidenceState, Observation, epoch_to_iso

    now = 1_800_000_000.0
    conn = sqlite3.connect(":memory:", isolation_level=None)
    conn.row_factory = sqlite3.Row
    conn.executescript(observation._DDL)
    if rollups:
        for sql in observation._TRIGGERS:
            conn.execute(sql)
    else:
        conn.execute("DROP TABLE observation_rollups")

    def append(identifier, peer, kind, age_s):
        observation.ObservationStore.append(conn, Observation(
            observation_id=identifier, subject_ref=peer, kind=kind, source="test", state=EvidenceState.ERROR,
            payload={"condition": "test_error"}, observed_at=epoch_to_iso(now - age_s)))

    append("other-peer", "cx", "quota", 0)
    append("other-kind", "cc", "account", 0)
    append("quota", "cc", "quota", age)
    if latest_age is not None:
        append("newest-quota", "cc", "quota", latest_age)
    monkeypatch.setattr(diag, "_default_factory", lambda _: conn)
    monkeypatch.setattr(diag_quota, "quota_report", lambda *a, **kw: pytest.fail("built a quota report"))
    assert diag_quota.has_recent_quota(__file__, "cc", read_at=now) is expected


@pytest.mark.parametrize("failure", ["reader", "collector"])
def test_dispatch_refresh_failure_is_quiet(monkeypatch, capsys, failure, dispatch_worker):
    calls = []

    def fail(*args, **kwargs):
        calls.append(failure)
        raise ValueError("invalid quota profile configuration")

    monkeypatch.setattr(quota_capture, "quota_refresh_lock", lambda db, **kw: nullcontext(True))
    monkeypatch.setattr(diag_quota, "has_recent_quota", fail if failure == "reader" else lambda *a, **kw: False)
    monkeypatch.setattr(monitor_refresh, "refresh_with_profile_pools", fail)
    monitor_refresh.refresh_dispatch_quota(Path(__file__), "cc")
    assert calls == [failure]
    assert capsys.readouterr() == ("", "")


def test_dispatch_does_not_wait_for_a_blocked_collector(monkeypatch, tmp_path):
    from peerhub.core.store import CoreStore

    db = tmp_path / "quota.db"
    CoreStore(db)
    collecting, release, done = Event(), Event(), Event()

    def collect(*args, **kwargs):
        collecting.set()
        release.wait(5)
        done.set()

    monkeypatch.setattr(monitor_refresh, "refresh_with_profile_pools", collect)
    try:
        with monkeypatch.context() as patch:
            patch.setattr(monitor_refresh.Thread, "join", lambda *a, **k: pytest.fail("dispatch joined the probe"))
            monitor_refresh.refresh_dispatch_quota(db, "cc")
        assert collecting.wait(1) and not done.is_set()
        with quota_capture.quota_refresh_lock(db, wait=False) as acquired:
            assert not acquired
        monitor_refresh.refresh_dispatch_quota(db, "claude")
        assert not done.is_set()
    finally:
        release.set()
    assert done.wait(1)
    with quota_capture.quota_refresh_lock(db) as acquired:
        assert acquired


def test_live_watch_rechecks_after_acquiring_guard(monkeypatch):
    from argparse import Namespace

    readings = []

    def guard(db):
        readings.append({"subject_ref": "cc", "age_seconds": 30})
        return nullcontext(True)

    monkeypatch.setattr(diag_quota, "quota_items", lambda *_: readings)
    monkeypatch.setattr(quota_capture, "quota_refresh_lock", guard)
    monkeypatch.setattr(monitor_refresh, "refresh_with_profile_pools", lambda *a, **kw: pytest.fail("duplicate refresh"))
    assert monitor_refresh.refresh_monitor_quota(Namespace(db=__file__, peers=["cc"], sys_dir=None)) is None


@pytest.mark.parametrize("command", [["monitor", "--snapshot", "--group", "capacity"],
                                     ["diag", "quota"], ["diag"]])
def test_snapshot_and_diag_never_refresh_on_a_tty(monkeypatch, command):
    from peerhub.extensions.diag import DiagnosticReport, Section

    terminal = _Terminal()
    monkeypatch.setattr("sys.stdout", terminal)
    monkeypatch.setattr("peerhub._console.enable_vt", lambda: False)
    monkeypatch.setattr("peerhub.cli.store_select.report_missing_store", lambda *a, **kw: False)
    monkeypatch.setattr("peerhub.extensions.monitor_read_model.render_monitor_frame", lambda *a, **kw: _frame([]))
    monkeypatch.setattr("peerhub.extensions.quota_capture.refresh_quota", lambda *a, **kw: pytest.fail("refresh in reader"))
    monkeypatch.setattr(quota_capture, "quota_refresh_lock", lambda *a: pytest.fail("lock in reader"))
    rep = DiagnosticReport(status="OK", read_at=1_800_000_000, snapshot={}, sections={
        "observations": Section("observations", "OK", {"items": []}),
        "resource_pools": Section("resource_pools", "OK", {"pools": []}),
    })
    monkeypatch.setattr("peerhub.extensions.diag.ReadonlyDiag.render", lambda *a, **kw: rep)
    assert main(["--db", __file__, *command]) == 0
    expected = "Threats: unknown" if command == ["diag"] else "quota: no reading -> peerhub observation refresh"
    if command[0] == "monitor":
        expected = "no quota evidence\nnext: peerhub observation refresh"  # #877 e317: one missing-quota line
    assert expected in terminal.getvalue()


def test_automatic_collection_retries_only_the_timed_out_peer(monkeypatch):
    from peerhub.extensions.quota_probes.common import fail_closed
    from peerhub.extensions.observation_model import EvidenceState

    class Store:
        def __init__(self, *args, **kwargs):
            pass

        def persist(self, obs):
            pass

    monkeypatch.setattr(quota_capture, "ObservationStore", Store)
    monkeypatch.setattr(quota_capture, "_read_latest_facts_report", lambda store: None)
    calls = []

    def poll(ids, instance_id, profile_id, **options):
        calls.append(instance_id)
        timeout = instance_id == "cc"
        return [fail_closed(ids, instance_id, profile_id, EvidenceState.ERROR if timeout else EvidenceState.ABSENT,
                             1_800_000_000, 300, peer=instance_id,
                             extra={"reason": "claude_usage_timeout"} if timeout else None)]

    result = quota_capture.refresh_quota(__file__, ["cc", "cx"], pollers={"cc": poll, "cx": poll},
                                         version_checker=lambda kind: None, retry_timeouts=True)
    assert sorted(calls) == ["cc", "cc", "cx"]
    assert [item["state"] for item in result["observations"]] == ["ERROR", "ABSENT"]


@pytest.mark.parametrize("raised", [False, True])
def test_busy_quota_timeout_has_a_scaled_deadline_and_a_display_reason(monkeypatch, raised):
    from peerhub.cli.view import _probe_line
    from peerhub.core.load_limits import BUSY_PROBE_TIMEOUT_FACTOR, CPU_BUSY_WARN_PCT, ResourceSample
    from peerhub.extensions.observation_model import QUOTA_PROBE_LOAD_DELAY
    from peerhub.extensions.quota_probes.common import fail_closed
    from peerhub.extensions.observation_model import EvidenceState

    class Store:
        def __init__(self, *args, **kwargs):
            pass

        def persist(self, obs):
            pass

    monkeypatch.setattr(quota_capture, "ObservationStore", Store)
    monkeypatch.setattr(quota_capture, "_read_latest_facts_report", lambda store: None)
    deadlines = []

    def poll(ids, instance_id, profile_id, *, deadline_sec, **options):
        deadlines.append(deadline_sec)
        if raised:
            raise TimeoutError
        return [fail_closed(ids, instance_id, profile_id, EvidenceState.ERROR, 1_800_000_000, 300,
                             peer=instance_id, extra={"reason": "claude_usage_timeout"})]

    result = quota_capture.refresh_quota(__file__, ["cc"], deadline_sec=10, pollers={"cc": poll},
                                         version_checker=lambda kind: None,
                                         resource_reader=lambda: ResourceSample(cpu_busy_pct=CPU_BUSY_WARN_PCT))
    assert deadlines == [10 * BUSY_PROBE_TIMEOUT_FACTOR]
    (observation,) = result["observations"]
    assert observation["payload"]["reason"] == QUOTA_PROBE_LOAD_DELAY
    assert "cc:delayed by load" in _probe_line([observation])
    monitor_item = _reading(10, pool_ref=None, state="ERROR", reason=QUOTA_PROBE_LOAD_DELAY)
    for expanded in (False, True):
        screen = monitor_view.render_grouped_frame(_frame([monitor_item]), expand=expanded)
        assert "cc probe delayed by load" in screen and "probe error" not in screen


def test_pid_lock_reaps_dead_owner_and_bounds_wait_for_live_owner(tmp_path, monkeypatch):
    from peerhub.core.workspace import quota_refresh_lock_path

    db = tmp_path / "custom.db"
    lock_file = quota_refresh_lock_path(db)
    lock_file.parent.mkdir(parents=True)
    lock_file.write_text(str(os.getpid()), encoding="ascii")
    os.utime(lock_file, (1_700_000_000, 1_700_000_000))
    monkeypatch.setattr(quota_capture, "QUOTA_LOCK_WAIT_SECONDS", .02)
    with quota_capture.quota_refresh_lock(db) as locked:
        assert not locked
    monkeypatch.setattr("psutil.pid_exists", lambda pid: pid == os.getpid())
    lock_file.write_text(str(os.getpid() + 1), encoding="ascii")
    with quota_capture.quota_refresh_lock(db) as locked:
        assert locked
        assert lock_file.read_text(encoding="ascii") == str(os.getpid())
        with quota_capture.quota_refresh_lock(db, wait=False) as second:
            assert not second
        with quota_capture.quota_refresh_lock(db) as second:
            assert not second
    with quota_capture.quota_refresh_lock(db) as locked:
        assert locked


@pytest.mark.parametrize("os_lock_acquired", [False, True])
def test_nonblocking_guard_never_sleeps_for_os_lock_or_live_pid(monkeypatch, os_lock_acquired):
    from time import monotonic
    from types import SimpleNamespace
    from unittest.mock import MagicMock

    lock = MagicMock()
    lock.open.return_value = io.BytesIO(b"123")
    monkeypatch.setattr(quota_capture, "quota_refresh_lock_path", lambda _: lock)
    monkeypatch.setattr(quota_capture, "_try_file_lock", lambda _: os_lock_acquired)
    monkeypatch.setattr("psutil.pid_exists", lambda pid: pid == 123)
    monkeypatch.setattr(quota_capture, "time", SimpleNamespace(monotonic=monotonic,
                                                              sleep=lambda _: pytest.fail("dispatch polled the lock")))
    with quota_capture.quota_refresh_lock(__file__, wait=False) as locked:
        assert not locked


def _probe_store(monkeypatch, probes):
    """In-memory store; `probes` are (age_s, capture_id, [states]) rows of one cc probe each."""
    from peerhub.extensions import diag, observation
    from peerhub.extensions.observation_model import EvidenceState, Observation, epoch_to_iso

    now = time.time()
    conn = sqlite3.connect(":memory:", isolation_level=None)
    conn.row_factory = sqlite3.Row
    conn.executescript(observation._DDL)
    for sql in observation._TRIGGERS:
        conn.execute(sql)
    for age, capture, states in probes:
        for number, state in enumerate(states):
            pool = f"quota:cc:P{number}" if state == "MEASURED" else None
            if pool:
                conn.execute("INSERT OR IGNORE INTO resource_pools(resource_pool_id,provider,kind) VALUES (?, 'cc', 'QUOTA')", (pool,))
            payload = {"quota_capture_id": capture, "condition": "probe_failed", "reason": "quota_probe_delayed_by_load"} if state == "ERROR" else {
                "quota_capture_id": capture, "remaining_fraction": .5, "resets_at": now + 999}
            observation.ObservationStore.append(conn, Observation(
                observation_id=f"{capture}-{number}", subject_ref="cc", kind="quota", resource_pool_ref=pool,
                source="claude_cli_usage", state=EvidenceState(state), payload=payload, observed_at=epoch_to_iso(now - age),
                captured_at=epoch_to_iso(now - age)))
    monkeypatch.setattr(diag, "_default_factory", lambda _: conn)
    return now


def test_probe_failures_count_whole_failed_probes_until_a_reading(monkeypatch):
    now = _probe_store(monkeypatch, [(10, "c4", ["ERROR", "ERROR"]), (40, "c3", ["ERROR"]), (70, "c2", ["ERROR", "MEASURED"]),
                               (100, "c1", ["ERROR"])])
    assert diag_quota.quota_probe_failures(__file__, "cc", read_at=now) == (2, 10.0)  # c2 measured a pool: it breaks the run
    assert diag_quota.quota_probe_failures(__file__, "cx", read_at=now) == (0, None)


@pytest.mark.parametrize("age,streak,backed_off", [
    (30, 1, True), (monitor_refresh.QUOTA_REFRESH_COOLDOWN_SECONDS + 1, 1, False),
    (100, 2, True), (monitor_refresh.PARTIAL_REFRESH_MAX_COOLDOWN_SECONDS + 1, 9, False)])
def test_probe_waits_grow_with_consecutive_failures(monkeypatch, age, streak, backed_off):
    # Spread older failures 5 s apart behind the newest one, all inside the read window.
    _probe_store(monkeypatch, [(age + 5 * n, f"c{n}", ["ERROR"]) for n in range(streak)])
    assert monitor_refresh.probe_backed_off(__file__, "cc") is backed_off


def test_a_good_reading_ends_the_wait(monkeypatch):
    _probe_store(monkeypatch, [(5, "c2", ["MEASURED"]), (30, "c1", ["ERROR"])])
    assert monitor_refresh.probe_backed_off(__file__, "cc") is False


def _job_args():
    from types import SimpleNamespace

    return SimpleNamespace(db=__file__, timeout=30, sys_dir=None)


@pytest.mark.parametrize("failed,launches", [(True, 0), (False, 1)])
def test_monitor_job_does_not_stack_a_probe_on_a_recent_failure(monkeypatch, failed, launches):
    """#1245: another process's failed probe in the store holds this process back instead of probing again."""
    _probe_store(monkeypatch, [(20, "c1", ["ERROR"])] if failed else [])
    monkeypatch.setattr(monitor_refresh, "read_quota_readings", lambda *args: [])
    monkeypatch.setattr(quota_capture, "quota_refresh_lock", lambda db, **kw: nullcontext(True))
    calls = []
    monkeypatch.setattr(monitor_refresh, "refresh_with_profile_pools",
                        lambda *a, **kw: calls.append(a[1]) or {"status": "OK", "observations": []})
    job = monitor_refresh.RefreshJob(_job_args(), ("cc",), {"cc": {"quota:cc:C-7D"}}, retry=("cc",))
    job._run(_job_args(), {"cc": {"quota:cc:C-7D"}}, ("cc",))
    assert len(calls) == launches
    assert job.backed_off == (("cc",) if failed else ())
    assert (job.result is None) is failed


@pytest.mark.parametrize("failed,launches", [(True, 0), (False, 1)])
def test_scripted_monitor_does_not_stack_a_probe_on_a_recent_failure(monkeypatch, failed, launches):
    from types import SimpleNamespace

    _probe_store(monkeypatch, [(20, "c1", ["ERROR"])] if failed else [])
    monkeypatch.setattr(diag_quota, "quota_items", lambda *a, **kw: [])
    monkeypatch.setattr(quota_capture, "quota_refresh_lock", lambda db, **kw: nullcontext(True))
    calls = []
    monkeypatch.setattr(monitor_refresh, "refresh_with_profile_pools", lambda *a, **kw: calls.append(a) or {"status": "OK"})
    args = SimpleNamespace(db=__file__, peers=["cc"], sys_dir=None, timeout=30)
    monitor_refresh.refresh_monitor_quota(args)
    assert len(calls) == launches


def test_scripted_monitor_skips_only_the_backed_off_peers(monkeypatch):
    from types import SimpleNamespace

    _probe_store(monkeypatch, [(20, "c1", ["ERROR"])])
    monkeypatch.setattr(diag_quota, "quota_items", lambda *a, **kw: [])
    monkeypatch.setattr(quota_capture, "quota_refresh_lock", lambda db, **kw: nullcontext(True))
    calls = []
    monkeypatch.setattr(monitor_refresh, "refresh_with_profile_pools", lambda db, peers, **kw: calls.append(list(peers)) or {})
    monitor_refresh.refresh_monitor_quota(SimpleNamespace(db=__file__, peers=["cc", "cx"], sys_dir=None, timeout=30))
    assert calls == [["cx"]]


def test_unreadable_store_and_future_failure_never_delay_a_probe(monkeypatch, tmp_path):
    assert diag_quota.quota_probe_failures(tmp_path / "missing.db", "cc") == (0, None)
    _probe_store(monkeypatch, [(-3600, "c1", ["ERROR"])])
    assert monitor_refresh.probe_backed_off(__file__, "cc") is False


@pytest.mark.parametrize("commit_behavior", ["commits", "fails", "fails_once"])
def test_automatic_retry_waits_from_collection_completion(tmp_path, monkeypatch, commit_behavior):
    from types import SimpleNamespace

    from peerhub.core.store import CoreStore
    from peerhub.extensions.observation_model import EvidenceState
    from peerhub.extensions.quota_probes import common

    db = tmp_path / "quota.db"
    CoreStore(db)
    now = time.time()
    launches = []
    monkeypatch.setattr(time, "time", lambda: now)

    def usage(**options):
        nonlocal now
        launches.append(now)
        started = int(now)
        now += 75
        return [common.fail_closed(options["ids"], options["instance_id"], "default", EvidenceState.ERROR,
                                   started, 60, extra={"reason": "claude_usage_unparseable"})]

    def collect(db_path, peers, **options):
        return quota_capture.refresh_quota(db_path, list(peers), pollers={"cc": usage},
                                           version_checker=lambda _: None, account_pollers={}, **options)

    commit = quota_capture._commit_quota

    def slow_commit(*args, **kwargs):
        nonlocal now
        now += 20
        if commit_behavior == "fails" or (commit_behavior == "fails_once" and len(launches) == 1):
            raise sqlite3.OperationalError("fixture commit failure")
        return commit(*args, **kwargs)

    monkeypatch.setattr(quota_capture, "_commit_quota", slow_commit)
    monkeypatch.setattr(monitor_refresh, "refresh_with_profile_pools", collect)
    args = SimpleNamespace(db=db, peers=["cc"], sys_dir=None, timeout=90)
    monitor_refresh.refresh_monitor_quota(args)
    monitor_refresh.refresh_monitor_quota(args)
    assert len(launches) == 1
    now += monitor_refresh.QUOTA_REFRESH_COOLDOWN_SECONDS - 20 + 1
    monitor_refresh.refresh_monitor_quota(args)
    assert len(launches) == 2
    now += monitor_refresh.QUOTA_REFRESH_COOLDOWN_SECONDS - 20 + 1
    monitor_refresh.refresh_monitor_quota(args)
    assert len(launches) == 2
    now += monitor_refresh.QUOTA_REFRESH_COOLDOWN_SECONDS
    monitor_refresh.refresh_monitor_quota(args)
    assert len(launches) == 3


@pytest.mark.parametrize("scripted", [False, True])
def test_due_failure_overrides_freshness_and_alias_recovery_clears_it(tmp_path, monkeypatch, scripted, dispatch_worker):
    from types import SimpleNamespace

    from peerhub.core.store import CoreStore
    from peerhub.extensions.observation import ObservationStore
    from peerhub.extensions.observation_model import EvidenceState, Observation, ResourcePool, epoch_to_iso

    db = tmp_path / "quota.db"
    CoreStore(db)
    store = ObservationStore(db)
    now = float(int(time.time()))
    store.persist(Observation(observation_id="failed", subject_ref="cc", kind="quota", source="claude_cli_usage",
                              state=EvidenceState.ERROR, payload={"condition": "provider_probe_error", "reason": "claude_usage_timeout"},
                              observed_at=epoch_to_iso(now - 65)))

    def measure(peer, kind, pool, stamp):
        store.register_resource_pool(ResourcePool(resource_pool_id=pool, provider=kind, kind="QUOTA"))
        store.persist(Observation(observation_id=f"fresh-{peer}", subject_ref=peer, kind="quota", resource_pool_ref=pool,
                                  source="test", state=EvidenceState.MEASURED, observed_at=epoch_to_iso(stamp),
                                  payload={"remaining_fraction": .5, "resets_at": now + 1800}))

    measure("cx", "cx", "quota:cx:X-7D", now - 1)
    assert diag_quota.quota_probe_failures(db, "claude", read_at=now) == (1, 65)
    assert "cx" in monitor_refresh._recent_quota_peers(db, 300)
    calls = []

    def collect(db_path, peers, **options):
        calls.append(tuple(peers))
        measure("claude", "cc", "quota:cc:C-7D", now)
        return {"status": "OK"}

    monkeypatch.setattr(monitor_refresh, "refresh_with_profile_pools", collect)
    for _ in range(2):
        if scripted:
            monitor_refresh.refresh_monitor_quota(SimpleNamespace(db=db, peers=["claude", "cc", "cx"],
                                                                 sys_dir=None, timeout=30))
        else:
            monitor_refresh.refresh_dispatch_quota(db, "claude")
    assert calls == [("claude",)]
    assert diag_quota.quota_probe_failures(db, "cc") == (0, None)


def test_automatic_quota_retry_uses_the_portable_probe_account(tmp_path, monkeypatch):
    from types import SimpleNamespace

    from peerhub.core.peer_kinds import quota_account_scope
    from peerhub.core.store import CoreStore
    from peerhub.extensions.observation import ObservationStore
    from peerhub.extensions.observation_model import EvidenceState, Observation, epoch_to_iso

    db = tmp_path / "quota.db"
    CoreStore(db)
    store = ObservationStore(db)
    workspace = tmp_path / "project"
    monkeypatch.setenv("PEERHUB_CLAUDE_CONFIG_DIR", "fixture-login")
    scope = quota_account_scope("cc", config_root=workspace / "fixture-login", probe=True)
    unrelated = quota_account_scope("cc", config_root=tmp_path / "fixture-login", probe=True)
    assert scope and unrelated and scope != unrelated
    now = time.time()
    monkeypatch.setattr(time, "time", lambda: now)
    for peer, account_scope, age, state in (("cc", scope, 20, EvidenceState.ERROR),
                                             ("claude", unrelated, 1, EvidenceState.MEASURED)):
        payload = {"account_scope": account_scope}
        if state == EvidenceState.MEASURED:
            payload["remaining_fraction"] = .5
        else:
            payload["condition"] = "fixture"
        store.persist(Observation(observation_id=peer, subject_ref=peer, kind="quota", source="test", state=state,
                                  observed_at=epoch_to_iso(now - age), payload=payload))
    calls = []
    monkeypatch.setattr(monitor_refresh, "refresh_with_profile_pools",
                        lambda db, peers, **kw: calls.append(tuple(peers)) or {"status": "OK"})
    args = SimpleNamespace(db=db, peers=["claude"], sys_dir=workspace / "_sys", timeout=30)
    assert monitor_refresh.refresh_monitor_quota(args) is None
    assert calls == []
    now += 41
    monitor_refresh.refresh_monitor_quota(args)
    assert calls == [("claude",)]


def test_short_cli_process_exits_with_stalled_dispatch_collector(tmp_path):
    import subprocess
    import sys

    db = tmp_path / "quota.db"
    script = """
import sys
from pathlib import Path
from threading import Event
from peerhub.cli import app, monitor_refresh
from peerhub.core.store import CoreStore

db = Path(sys.argv[1])
CoreStore(db)
started = Event()
def collect(*args, **kwargs):
    print('collector started', flush=True)
    started.set()
    Event().wait(20)
monitor_refresh.refresh_with_profile_pools = collect
monitor_refresh.refresh_dispatch_quota(db, 'cc')
if not started.wait(5):
    raise RuntimeError('collector did not start')
raise SystemExit(app.main(['--version']))
"""
    result = subprocess.run([sys.executable, "-c", script, str(db)], capture_output=True, text=True, timeout=8)
    assert result.returncode == 0, result.stderr
    assert "collector started" in result.stdout


@pytest.mark.parametrize("outcome", ["spawn", "response", "tree_exit"])
def test_automatic_cc_failure_payload_has_safe_phase_timing_and_caller(tmp_path, monkeypatch, outcome):
    import subprocess
    from argparse import Namespace
    from types import SimpleNamespace

    from peerhub.core.store import CoreStore
    from peerhub.extensions.observation import ObservationStore
    from peerhub.extensions.quota_probes import claude, common

    db = tmp_path / "core.db"
    CoreStore(db)
    now = 1.0
    scratch_paths = []
    monkeypatch.setattr(claude, "time", SimpleNamespace(monotonic=lambda: now))

    def communicate(timeout):
        nonlocal now
        now += timeout
        raise subprocess.TimeoutExpired(["private-path"], timeout, output="private-output")

    def spawn(*a, cwd, **k):
        nonlocal now
        scratch_paths.append(Path(cwd))
        now += 2.0
        if outcome == "spawn":
            raise PermissionError(13, "private-error", "private-path")
        return SimpleNamespace(communicate=communicate)

    monkeypatch.setattr(common, "launch_command", lambda *_: ["fixture-claude"])
    monkeypatch.setattr(common, "spawn_probe", spawn)
    monkeypatch.setattr(common, "finish_probe", lambda *_: outcome != "tree_exit")
    monkeypatch.setattr(quota_capture, "_probe_cli_version", lambda *a, **kw: None)
    monkeypatch.setattr(quota_capture, "default_account_pollers", lambda *a: {})
    monkeypatch.setattr(quota_capture, "probe_timeout_factor", lambda _: 2)
    if outcome == "tree_exit":
        import tempfile

        # The launcher deliberately retains this directory, so lease it from the test's own scratch.
        monkeypatch.setattr(tempfile, "tempdir", str(tmp_path))
    result = monitor_refresh.refresh_monitor_quota(Namespace(db=db, peers=["cc"], sys_dir=None, timeout=15))
    payload = result["observations"][0]["payload"]
    if outcome == "response":
        assert payload["reason"] == "quota_probe_delayed_by_load"
    detail = payload["probe_failure"]
    assert detail["caller"] == "monitor_scripted"
    assert detail["phase"] == outcome
    assert detail["elapsed_ms"] == (2000 if outcome == "spawn" else 30000)
    assert detail["timeout_ms"] == 30000
    if outcome == "spawn":
        assert detail["errno"] == 13
    else:
        assert detail["response_budget_ms"] == 28000
    if outcome == "tree_exit":
        scratch, = scratch_paths
        assert scratch.is_relative_to(tmp_path)
        assert scratch.is_dir()
    assert "private-" not in json.dumps(payload)
    assert ObservationStore(db).latest("cc", "quota").observation.payload["probe_failure"] == detail


def test_quota_refresh_sanitizes_injected_probe_failure(tmp_path):
    from peerhub.core.store import CoreStore
    from peerhub.extensions.observation import ObservationStore
    from peerhub.extensions.observation_model import EvidenceState
    from peerhub.extensions.quota_probes.common import fail_closed

    db = tmp_path / "core.db"
    CoreStore(db)
    safe = {"caller": "dispatch", "phase": "spawn", "elapsed_ms": 0, "timeout_ms": 86_400_000, "errno": 13}

    def poll(**options):
        failure = {**safe, "private_field": "synthetic-private-path", "detail": "synthetic-private-text",
                   "response_budget_ms": 86_400_001, "winerror": True}
        return [fail_closed(options["ids"], options["instance_id"], options["profile_id"], EvidenceState.ERROR,
                            1_800_000_000, 60, extra={"probe_failure": failure, "reason": "synthetic-private-reason",
                                       "warning": "synthetic-private-warning"})]

    result = quota_capture.refresh_quota(db, ["cc"], pollers={"cc": poll}, version_checker=lambda _: None,
                                         account_pollers={})
    assert "synthetic-private" not in json.dumps(result)
    assert result["observations"][0]["payload"]["probe_failure"] == safe
    assert ObservationStore(db).latest("cc", "quota").observation.payload["probe_failure"] == safe
