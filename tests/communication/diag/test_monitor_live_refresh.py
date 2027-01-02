"""Offline coverage of the interactive quota scheduler, redraws and probe shutdown."""
from __future__ import annotations

import argparse
import json
import os
import re
import sqlite3
import subprocess
from contextlib import closing, nullcontext
from dataclasses import dataclass, field
from datetime import datetime, timezone
from io import StringIO
from pathlib import Path
from threading import Barrier, Event, get_ident
from time import monotonic, perf_counter_ns
from types import SimpleNamespace
from typing import Any

import pytest

from peerhub import _console
from peerhub.cli import monitor, monitor_layout, monitor_links, monitor_view, monitor_refresh
from peerhub.extensions import quota_capture
from peerhub.cli.app import main
from peerhub.extensions import monitor_read_model
from peerhub.extensions.observation_model import EvidenceState
from peerhub.extensions.quota_probes import common, poll_claude_usage
from tests.communication.diag import test_monitor_g12_acceptance as acceptance
from tests.communication.diag.test_monitor_activity_view import NOW, pool
from tests.communication.diag.test_monitor_plain_golden import GOLDEN_GUIDE_URL, _payload, full_payload


def _reading(peer: str, pool: str, age: float) -> dict[str, object]:
    return {"kind": "quota", "subject_ref": peer, "resource_pool_ref": f"quota:{peer}:{pool}",
            "stored_state": "MEASURED", "age_seconds": age, "payload": {"remaining_fraction": .5}}


def _result(peer: str, pool: str) -> dict[str, str]:
    return {"kind": "quota", "subject_ref": peer, "resource_pool_ref": f"quota:{peer}:{pool}", "state": "MEASURED"}


def test_live_title_ignores_pools_that_are_not_required():
    older = pool("cx", "X-30D", .50)
    older["age_seconds"] = 120
    payload = _payload([], [pool("cx", "X-7D", .50), older])
    live = payload["_live_refresh"] = {"heartbeat": 0, "selected_pools": {"cx": {"quota:cx:X-7D"}}}
    assert "oldest quota age 10s" in monitor_view.render_grouped_frame(payload).splitlines()[1]
    live["selected_pools"] = {"cx": set()}
    assert "oldest quota age 2m" in monitor_view.render_grouped_frame(payload).splitlines()[1]


@pytest.mark.parametrize("expanded", [False, True])
def test_no_probe_title_uses_plan_retirement_and_selected_peers(monkeypatch, expanded):
    older = pool("cx", "X-30D", .0)
    current = pool("cx", "X-7D", .50)
    other_peer = pool("cc", "C-7D", .60)
    older.update(state="STALE", age_seconds=1200, source="probe:cx", effective_at_us=(NOW - 1200) * 1_000_000)
    current.update(source="probe:cx", effective_at_us=(NOW - 10) * 1_000_000)
    other_peer.update(age_seconds=90)
    observations = [older, current, other_peer]
    payload = _payload([], observations, _human_observations=observations, selected_groups=["capacity"])
    payload["groups"]["capacity"]["data"]["accounts"] = [{"peer_id": "cx", "plan": "pro", "state": "MEASURED"}]
    single_peer = _payload([], [older, current], groups={
        "capacity": {"status": "OK", "data": {"observations": [older, current],
            "accounts": payload["groups"]["capacity"]["data"]["accounts"]}},
    })
    snapshot = monitor_view.render_grouped_frame(single_peer, view="plain", expand=expanded)
    assert "X-7D" in snapshot and "X-30D" not in snapshot
    if expanded:
        assert re.search(r"  age 10s [·|] captured", snapshot)

    from peerhub.cli import monitor_refresh

    frames = []
    monkeypatch.setattr("sys.stdout.isatty", lambda: True)
    monkeypatch.setattr(_console, "enable_vt", lambda: True)
    monkeypatch.setattr(_console.FrameOutput, "write", lambda self, frame: frames.append(frame))
    monkeypatch.setattr(_console.FrameOutput, "geometry", staticmethod(lambda: (120, 40)))
    monkeypatch.setattr("peerhub.cli.store_select.report_missing_store", lambda *a, **kw: False)
    monkeypatch.setattr(monitor_read_model, "render_monitor_frame", lambda *a, **kw: payload)
    monkeypatch.setattr(monitor_refresh, "read_quota_readings", lambda *args: [
        _reading("cx", "X-30D", 1200), _reading("cx", "X-7D", 10), _reading("cc", "C-7D", 90)])
    monkeypatch.setattr(monitor, "monotonic", lambda: 100.0)

    def stop(_seconds):
        raise KeyboardInterrupt

    monkeypatch.setattr(monitor, "sleep", stop)
    assert main(["--db", __file__, "monitor", "--group", "capacity", "--peers", "cx", "--no-probe",
                 "--view", "plain", "--cycles", "0", *(["--expand"] if expanded else [])]) == 0
    assert "oldest quota age 10s" in frames[0].splitlines()[1]
    assert "X-30D" not in frames[0]


def test_per_peer_due_at_lead_with_missing_and_partial_pools():
    from peerhub.cli.monitor_refresh import RefreshSchedule
    from peerhub.core.quota_policy import QUOTA_TTL_SECONDS
    from peerhub.extensions.observation_model import FreshnessPolicy

    lead = monitor_refresh.CLAUDE_REFRESH_LEAD_SECONDS
    due = QUOTA_TTL_SECONDS - lead
    assert FreshnessPolicy().ttl_for("quota") == QUOTA_TTL_SECONDS
    assert 120 < lead < QUOTA_TTL_SECONDS
    configured = {"cc": {"quota:cc:C-7D", "quota:cc:C-5H"}, "cx": {"quota:cx:X-7D"}}
    schedule = RefreshSchedule(configured)
    now = 500.0
    readings = [_reading("cc", "C-7D", due - 1), _reading("cc", "C-5H", 5), _reading("cx", "X-7D", 20)]
    schedule.update(readings, now)
    assert schedule.due(now) == ()
    assert schedule.due(now + 1) == ("cc",)
    assert schedule.next_in(now) == 1
    finish = now + 1 + lead / 2
    schedule.update([_reading("cc", "C-7D", 0), _reading("cc", "C-5H", 0), _reading("cx", "X-7D", finish - now + 20)], finish)
    assert schedule.due(finish) == ()

    # A successful cx refresh cannot reset cc's backoff. The missing cc window is due immediately.
    cx_due = monitor_refresh.MONITOR_QUOTA_MAX_AGE_SECONDS
    schedule.update([_reading("cc", "C-7D", 5), _reading("cx", "X-7D", cx_due)], finish)
    assert schedule.due(finish) == ("cc", "cx")
    schedule.update([_reading("cc", "C-7D", 0), _reading("cx", "X-7D", 0)], finish)
    schedule.completed(("cc", "cx"), {"status": "PARTIAL", "observations": [
        _result("cc", "C-7D"), _result("cx", "X-7D"),
    ]}, finish)
    cooldown = monitor_refresh.QUOTA_REFRESH_COOLDOWN_SECONDS
    assert schedule.next_in(finish) == cooldown
    assert schedule.due(finish + cooldown - 1) == ()
    assert schedule.due(finish + cooldown) == ("cc",)
    assert schedule.due(finish + cx_due) == ("cc", "cx")

    finish += cx_due + 1
    schedule.update([_reading("cc", "C-7D", 0), _reading("cc", "C-5H", 0), _reading("cx", "X-7D", 0)], finish)
    schedule.completed(("cc", "cx"), {"status": "PARTIAL", "observations": [
        {"subject_ref": "cc", "kind": "quota", "state": "ERROR"}, _result("cx", "X-7D"),
    ]}, finish)
    assert schedule.retry_in(finish) == cooldown
    assert schedule.due(finish + cooldown) == ("cc",)
    assert schedule.due(finish + cooldown + 1) == ("cc",)


def test_prior_fresh_window_does_not_make_partial_probe_complete():
    from peerhub.cli.monitor_refresh import RefreshSchedule

    schedule = RefreshSchedule({"cc": {"quota:cc:C-7D", "quota:cc:C-5H"}, "cx": {"quota:cx:X-7D"}})
    now = 100.0
    schedule.update([_reading("cc", "C-7D", 0), _reading("cc", "C-5H", 80), _reading("cx", "X-7D", 0)], now)
    # Some partial provider replies return a subset of measured windows without an explicit error row.
    schedule.completed(("cc", "cx"), {"status": "OK", "observations": [
        _result("cc", "C-7D"), _result("cx", "X-7D"),
    ]}, now)
    assert schedule.due(now + monitor_refresh.QUOTA_REFRESH_COOLDOWN_SECONDS) == ("cc",)


@pytest.mark.parametrize("expand", [False, True])
def test_slow_failed_refresh_ages_the_same_committed_value(expand):
    from peerhub.core.quota_policy import QUOTA_TTL_SECONDS

    row = pool("cc", "C-7D", .5)
    row.update(age_seconds=monitor_refresh.MONITOR_QUOTA_MAX_AGE_SECONDS, ttl_seconds=QUOTA_TTL_SECONDS)
    payload = _payload([], [row])
    payload["_live_refresh"] = {"heartbeat": 0, "peers": ["cc"], "elapsed": 0}

    def rendered():
        return monitor_view.render_grouped_frame(payload, view="plain", unicode=False, width=100, expand=expand)

    def pool_state(frame):
        return next(line.split()[2] for line in frame.splitlines() if line.startswith(" cc C-7D"))

    assert pool_state(rendered()) == "ok"
    payload["display_elapsed_seconds"] = monitor_refresh.MONITOR_REFRESH_LEAD_SECONDS
    payload["_live_refresh"]["elapsed"] = monitor_refresh.MONITOR_REFRESH_LEAD_SECONDS
    during = rendered()
    assert pool_state(during) == "aged" and "refreshing cc" in during
    payload["_live_refresh"].update(peers=[], failed_ago=0, retry_in=monitor_refresh.QUOTA_REFRESH_COOLDOWN_SECONDS)
    failed = rendered()
    assert pool_state(failed) == "aged" and "refresh failed" in failed
    assert row["state"] == "MEASURED"


@pytest.mark.parametrize("expand", [False, True])
@pytest.mark.parametrize("style", ["plain", "rich"])
def test_live_title_status_and_truncation(expand, style):
    payload = full_payload()
    status = {"heartbeat": 0, "age": 82, "next_in": 80}
    payload["_live_refresh"] = status

    def title(width):
        return monitor_view.render_grouped_frame(payload, view=style, unicode=style == "rich",
                                                 width=width, expand=expand).splitlines()[1]

    assert "oldest quota age 1m22s" in title(100)
    assert "next refresh 1m20s" in title(100)
    status.update(peers=("cc", "cx"), elapsed=12)
    assert "refreshing cc cx 12s" in title(100)
    status.update(peers=(), failed_ago=120, retry_in=40)
    assert "refresh failed 2m ago" in title(100) and "retry 40s" in title(100)
    first = title(18)
    status["heartbeat"] = 1
    second = title(18)
    assert first == second == "DB env ok"
    assert _console.visible_len(first) < 18 and _console.visible_len(second) < 18


@pytest.mark.parametrize("expand", [False, True])
def test_live_title_lists_distinct_countdowns(expand):
    payload = _payload([], [])
    status = payload["_live_refresh"] = {"heartbeat": 0, "failed_ago": 120, "retry_in": 39.2, "next_in": 39.8}

    def title():
        return monitor_view.render_grouped_frame(payload, view="plain", width=100, expand=expand).splitlines()[1]

    assert "retry 40s" in title() and "next refresh" not in title()
    status["next_in"] = 40.2
    assert "next refresh 41s" in title()


def test_live_quota_status_defaults_heartbeat():
    assert monitor_layout.live_quota_status({}, "", False).startswith(monitor_layout.QUOTA_HEARTBEAT_ASCII[0])


def test_live_refresh_labels_and_age_survive_short_frame():
    row = pool("cc", "C-7D", .5)
    row["age_seconds"] = 82
    payload = _payload([], [row], _live_refresh={"failed_ago": 23, "retry_in": 40}, _refresh_outcomes={
        "ag": {"state": "failed", "reason": "probe_failed", "age_s": 23},
        "cx": {"state": "delayed_by_load", "reason": "quota_probe_delayed_by_load", "age_s": 25},
        "cc": {"state": "lock_deferred", "reason": "refresh_lock", "age_s": 2},
    })
    lines = monitor_view.render_grouped_frame(payload, view="plain", width=100, height=5).splitlines()
    assert "oldest quota age 1m22s" in lines[1]
    assert "refresh ag failed 23s ago" in lines[1]
    assert "refresh cx delayed by load 25s ago" in lines[1]
    assert not any(code in line for line in lines for code in ("probe_failed", "quota_probe_delayed_by_load",
                                                               "refresh_lock", "lock deferred", "refresh cc"))


def _stub_job_refresh(monkeypatch, poll, persist):
    monkeypatch.setattr(quota_capture, "quota_refresh_lock", lambda *a, **kw: nullcontext(True))
    monkeypatch.setattr(quota_capture, "ObservationStore", lambda *a, **kw: SimpleNamespace(persist=persist))
    monkeypatch.setattr(quota_capture, "_read_latest_facts_report", lambda store: None)
    monkeypatch.setattr(quota_capture, "probe_timeout_factor", lambda reader: 1.0)
    monkeypatch.setattr(monitor_refresh, "configured_pools", lambda *a: None)
    refresh = monitor_refresh.refresh_with_profile_pools
    monkeypatch.setattr(monitor_refresh, "refresh_with_profile_pools", lambda *a, **kw: refresh(
        *a, **kw, pollers={"cc": poll, "cx": poll}, version_checker=lambda _: None))


@pytest.mark.parametrize("allow", [False, True], ids=["stop", "allow"])
@pytest.mark.parametrize("at_shutdown", [False, True], ids=["frame", "shutdown"])
def test_scripted_watch_keeps_completed_token_violation(tmp_path, monkeypatch, capsys, allow, at_shutdown):
    from peerhub.core.store import CoreStore

    db = tmp_path / "quota.db"
    CoreStore(db)
    launch, published, blocked, release = Event(), Event(), Event(), Event()
    calls = []
    frames = []
    real_refresh = monitor_refresh.refresh_with_profile_pools
    monkeypatch.setattr(monitor_refresh, "configured_pools", lambda *a: None)
    monkeypatch.setattr(quota_capture, "probe_timeout_factor", lambda _: 1)
    monkeypatch.setattr("sys.stdout.isatty", lambda: True)
    monkeypatch.setattr(_console, "enable_vt", lambda: False)
    monkeypatch.setenv("PEERHUB_MONITOR_PROBE", "on")
    monkeypatch.setattr(monitor, "_cached_profiles", lambda *a: [])

    def poll(ids, instance_id, profile_id, **options):
        if instance_id == "cc":
            blocked.set()
            release.wait(5)
        else:
            calls.append(instance_id)
            launch.wait(5)
            cancellation = options["cancellation"]
            if instance_id == "ag" and cancellation.token_use is not None:
                cancellation.token_use.report("agy /usage")
        return [common.fail_closed(ids, instance_id, profile_id, EvidenceState.ERROR, NOW, 300,
                                  peer=instance_id,
                                  evidence_ref_override="agy_usage_consumed_tokens" if instance_id == "ag" else None)]

    def render(*args, **kwargs):
        frames.append(None)
        if at_shutdown and len(frames) == 3:
            launch.set()
            published.wait(1)
        return {"schema_version": "2.0", "status": "OK", "read_at": NOW, "groups": {}}

    def pause(seconds):
        assert blocked.wait(5)
        if not at_shutdown:
            launch.set()
            published.wait(1)

    persist = quota_capture.ObservationStore.persist

    def record(store, observation):
        row = persist(store, observation)
        if observation.payload.get("evidence_ref") == "agy_usage_consumed_tokens":
            published.set()
        return row

    monkeypatch.setattr(quota_capture.ObservationStore, "persist", record)
    monkeypatch.setattr(monitor_refresh, "refresh_with_profile_pools", lambda *a, **kw: real_refresh(
        *a, **kw, pollers={"ag": poll, "cc": poll}, version_checker=lambda _: None))
    monkeypatch.setattr(monitor_read_model, "render_monitor_frame", render)
    # Reach the next frame without sleeping for a real monitor interval.
    clock = [100.]
    monkeypatch.setattr(monitor, "monotonic", lambda: clock[0])

    def advance(seconds):
        pause(seconds)
        clock[0] += seconds

    monkeypatch.setattr(monitor, "sleep", advance)
    monkeypatch.setattr(monitor_refresh.RefreshJob, "wait_for_token", lambda self, seconds: advance(seconds))
    try:
        options = ["--allow-agy-token-use"] if allow else []
        assert main(["--db", str(db), "monitor", "--cycles", "2", "--peers", "ag", "cc",
                     "--group", "capacity", "--view", "plain", *options]) == int(not allow)
        assert calls == ["ag"]
        assert published.is_set()
        output = capsys.readouterr()
        assert ("agy /usage consumed model tokens" in output.err) == (not allow)
        assert any(r["payload"]["evidence_ref"] == "agy_usage_consumed_tokens"
                   for r in monitor_refresh.read_quota_readings(db))
    finally:
        launch.set()
        release.set()
        job = monitor_refresh.RefreshJob._active
        if job is not None:
            job.stop()


@pytest.mark.parametrize(("mode", "scenario"), [
    (mode, scenario) for mode in ("live", "scripted")
    for scenario in ("blocked-credits", "blocked-usage", "account-write-error", "slow-write")
] + [("scripted", "interrupted-join"), ("live", "killed-credits")])
def test_watch_latches_parsed_tokens_before_wait_or_write(tmp_path, monkeypatch, capsys, mode, scenario):
    from peerhub.core.store import CoreStore
    from peerhub.extensions.quota_probes import agy

    db = tmp_path / "quota.db"
    CoreStore(db)
    parse_now, parsed, blocked, release, written = Event(), Event(), Event(), Event(), Event()
    jobs, calls = [], []
    clock = [100.]
    command = "/credits" if scenario == "blocked-usage" else "/usage"
    evidence_kind = "account" if command == "/credits" else "quota"
    refresh = monitor_refresh.refresh_with_profile_pools
    start = monitor_refresh.RefreshJob.start
    persist = quota_capture.ObservationStore.persist
    check = agy._agy_usage_violation
    run_text_probe = common.run_text_probe
    slow_write = scenario in {"slow-write", "interrupted-join"}

    class CreditsProcess:
        stdin = stdout = stderr = None
        returncode: int | None = None

        def communicate(self, **kwargs):
            blocked.set()
            assert release.wait(5)
            return "", ""

        def poll(self):
            return self.returncode

    def terminate(proc, job, **kwargs):
        proc.returncode = 1
        release.set()

    def run(argv, **options):
        slash = argv[argv.index("-p") + 1]
        calls.append(slash)
        if slash == "/credits" and scenario == "killed-credits":
            return run_text_probe(argv, **options)
        if (slash, scenario) in {("/credits", "blocked-credits"), ("/usage", "blocked-usage")}:
            blocked.set()
            assert release.wait(5)
        if slash == "/credits" and scenario == "account-write-error":
            written.wait(.5)
        if slash == command and scenario != "account-write-error":
            assert parse_now.wait(5)
        body = {"status": "SUCCESS", "command": {"name": slash[1:]},
                "usage": {"total_tokens": int(slash == command)}, "num_turns": 0}
        return subprocess.CompletedProcess(argv, 0, json.dumps(body), "")

    def check_envelope(envelope, command_name="usage", **options):
        result = check(envelope, command_name, **options)
        if result is not None and result[0] == "agy_usage_consumed_tokens":
            parsed.set()
        return result

    def record(store, observation):
        if observation.kind == "account" and scenario == "account-write-error":
            assert written.is_set()
            raise sqlite3.OperationalError("injected account write failure")
        if observation.kind == evidence_kind and slow_write:
            blocked.set()
            assert release.wait(5)
        row = persist(store, observation)
        if observation.kind == evidence_kind and observation.payload.get("evidence_ref") == "agy_usage_consumed_tokens":
            written.set()
        return row

    def launch(*args, **kwargs):
        job = start(*args, **kwargs)
        assert job is not None
        jobs.append(job)
        return job

    def synchronize():
        parse_now.set()
        assert parsed.wait(5)
        if scenario == "account-write-error":
            jobs[0]._worker.join(5)
            assert jobs[0].done()
        else:
            assert blocked.wait(5)
        if scenario == "killed-credits":
            assert written.wait(5)

    frames = []

    def render(*args, **kwargs):
        frames.append(None)
        if mode == "scripted" and scenario != "account-write-error" and len(frames) == 3:
            synchronize()
        return {"schema_version": "2.0", "status": "OK", "read_at": NOW, "groups": {}}

    def advance(seconds):
        if mode == "live":
            if clock[0] > 100 or scenario != "account-write-error":
                synchronize()
                raise KeyboardInterrupt
            synchronize()
        elif scenario == "account-write-error":
            synchronize()
        clock[0] += seconds

    monkeypatch.setattr("sys.stdout.isatty", lambda: True)
    monkeypatch.setattr(_console, "enable_vt", lambda: False)
    monkeypatch.setattr(monitor, "_cached_profiles", lambda *a: [])
    monkeypatch.setattr(monitor, "_open_keys", lambda *a: None)
    monkeypatch.setenv("PEERHUB_MONITOR_PROBE", "on")
    monkeypatch.delenv("PEERHUB_AG_STATUSLINE_LOG", raising=False)
    monkeypatch.setattr(common, "launch_command", lambda *a: ["offline-agy"])
    monkeypatch.setattr(common, "run_text_probe", run)
    if scenario == "killed-credits":
        monkeypatch.setattr(common.subprocess, "Popen", lambda *a, **kw: CreditsProcess())
        monkeypatch.setattr(common.win_job, "resolve_resume_process", lambda: None)
        monkeypatch.setattr(common.ProbeCancellation, "_terminate", staticmethod(terminate))
    monkeypatch.setattr(agy, "_agy_usage_violation", check_envelope)
    monkeypatch.setattr(monitor_refresh, "configured_pools", lambda *a: None)
    monkeypatch.setattr(quota_capture, "probe_timeout_factor", lambda _: 1)
    monkeypatch.setattr(quota_capture.ObservationStore, "persist", record)
    monkeypatch.setattr(monitor_refresh, "refresh_with_profile_pools", lambda *a, **kw: refresh(
        *a, **kw, pollers={"ag": agy.poll_agy_usage}, version_checker=lambda _: None,
        account_pollers={"ag": lambda: agy.poll_agy_account(cancellation=kw["cancellation"])}))
    monkeypatch.setattr(monitor_refresh.RefreshJob, "start", staticmethod(launch))
    monkeypatch.setattr(monitor, "monotonic", lambda: clock[0])
    monkeypatch.setattr(monitor, "sleep", advance)
    monkeypatch.setattr(monitor_refresh.RefreshJob, "wait_for_token", lambda self, seconds: advance(seconds))
    monkeypatch.setattr(monitor_read_model, "render_monitor_frame", render)
    cycles = "0" if mode == "live" else "3" if scenario == "account-write-error" else "2"
    if scenario == "interrupted-join":
        from threading import Thread

        join = Thread.join

        def interrupt_join(thread, timeout=None):
            if jobs and thread is jobs[0]._worker and timeout == monitor_refresh.MONITOR_REFRESH_JOIN_SECONDS:
                monkeypatch.setattr(Thread, "join", join)
                raise KeyboardInterrupt
            return join(thread, timeout)

        monkeypatch.setattr(Thread, "join", interrupt_join)
    try:
        try:
            code = main(["--db", str(db), "monitor", "--cycles", cycles, "--peers", "ag",
                         "--group", "capacity", "--view", "plain"])
        except KeyboardInterrupt:
            pytest.fail("watch let KeyboardInterrupt escape")
        output = capsys.readouterr()
        assert code == 1
        assert output.err.count(f"agy {command} consumed model tokens") == 1
        assert len(jobs) == 1 and calls.count("/usage") == 1
        if scenario == "account-write-error":
            assert "OperationalError" in output.err
        if not slow_write:
            assert written.is_set()
    finally:
        parse_now.set()
        release.set()
        for job in jobs:
            job._worker.join(5)
            assert job.done()
    assert written.is_set()
    if scenario == "killed-credits":
        store = quota_capture.ObservationStore(db)
        assert len(monitor_refresh.read_quota_readings(db)) == 1
        assert store.latest("ag", "account") is None
        assert not quota_capture._account_is_fresh(store, "ag")


def test_live_retry_is_cleared_by_a_newer_complete_alias_capture(tmp_path, monkeypatch):
    from time import time

    from peerhub.core.store import CoreStore
    from peerhub.extensions.observation_model import Observation, ResourcePool, epoch_to_iso

    db = tmp_path / "quota.db"
    sys_dir = tmp_path / "portable" / "_sys"
    scope = "account-v1:" + "a" * 64
    monkeypatch.setattr("peerhub.extensions.diag_quota.probe_quota_scope",
                        lambda peer, *, workspace=None: scope if workspace == sys_dir.parent else "account-v1:" + "b" * 64)
    CoreStore(db)
    store = quota_capture.ObservationStore(db)
    pool_ref = "quota:cc:C-7D"
    store.register_resource_pool(ResourcePool(resource_pool_id=pool_ref, provider="cc", kind="QUOTA"))
    mono_now = monotonic()
    required = {"cc": {pool_ref}}
    failure = {"status": "FAILED"}
    schedule = monitor_refresh.RefreshSchedule(required)
    schedule.completed(("cc",), failure, mono_now - 10)
    retry = schedule.failures(("cc",))
    wall_now = time()
    store.persist(Observation(
        observation_id="external-alias-capture", subject_ref="claude", kind="quota", resource_pool_ref=pool_ref,
        source="claude_cli_usage", state=EvidenceState.MEASURED,
        observed_at=epoch_to_iso(wall_now - 2), captured_at=epoch_to_iso(wall_now - 2),
        payload={"remaining_fraction": .5, "capture_complete": True, "quota_capture_id": "alias", "account_scope": scope},
    ))
    # Simulate a capture completing after the frame selected a retry, but before the worker acquired its lock.
    monkeypatch.setattr(monitor_refresh, "refresh_with_profile_pools", lambda *a, **kw: pytest.fail("extra probe"))
    args = argparse.Namespace(db=db, sys_dir=sys_dir, timeout=30)
    job = monitor_refresh.RefreshJob(args, ("cc",), required, retry=retry)
    job._run(args, required, retry)
    assert job.peers == ()

    schedule.update(monitor_refresh.read_quota_readings(db, sys_dir), mono_now)
    assert not schedule.failed("cc")
    assert schedule.retry_in(mono_now) is None
    assert schedule.due(mono_now + 60) == ()


@pytest.mark.parametrize("second_state", [EvidenceState.ABSENT, EvidenceState.ERROR, None])
def test_job_overlaps_providers_and_commits_each_as_it_finishes(monkeypatch, second_state):
    from peerhub.cli.monitor_refresh import RefreshJob

    overlap = Barrier(2, timeout=5)
    fast_committed = Event()
    writer = get_ident()
    committed = []

    def poll(ids, instance_id, profile_id, **options):
        assert options["deadline_sec"] == monitor_refresh.MONITOR_REFRESH_LEAD_SECONDS
        assert get_ident() != writer
        overlap.wait()
        state = EvidenceState.ABSENT
        if instance_id == "cc":
            assert fast_committed.wait(5)
            state = second_state or state
        return [common.fail_closed(ids, instance_id, profile_id, state, NOW, 300, peer=instance_id)]

    def persist(obs):
        assert get_ident() == writer
        if obs.subject_ref == "cc" and second_state is None:
            raise OSError("commit failed")
        committed.append(obs.subject_ref)
        fast_committed.set()

    _stub_job_refresh(monkeypatch, poll, persist)
    args = argparse.Namespace(db=__file__, sys_dir=None, timeout=monitor_refresh.MONITOR_REFRESH_LEAD_SECONDS)
    peers = ("cc", "cx")
    backed_off = ()
    required = dict.fromkeys(peers, set())
    monkeypatch.setattr(monitor_refresh, "read_quota_readings", lambda *args: [])
    job = RefreshJob(args, peers, required)
    job._run(args, required, None)

    assert committed == (["cx"] if second_state is None else ["cx", "cc"])
    assert job.result is not None
    assert job.result["status"] == ("OK" if second_state == EvidenceState.ABSENT else "PARTIAL")
    assert [(item["subject_ref"], item["state"]) for item in job.result["observations"]] == (
        [("cc", second_state.value)] if second_state is not None else []) + [("cx", "ABSENT")]
    assert job.result["warnings"] == (["evidence write failed: OSError"] if second_state is None else [])


def test_job_reports_failed_if_every_peer_fails(monkeypatch):
    from peerhub.cli.monitor_refresh import RefreshJob

    def persist(obs):
        raise OSError("commit failed")

    _stub_job_refresh(monkeypatch, lambda **kw: [], persist)
    args = argparse.Namespace(db=__file__, sys_dir=None, timeout=15)
    peers = ("cc", "cx")
    backed_off = ()
    required = dict.fromkeys(peers, set())
    monkeypatch.setattr(monitor_refresh, "read_quota_readings", lambda *args: [])
    job = RefreshJob(args, peers, required)
    job._run(args, required, None)

    assert job.result == {"status": "FAILED", "observations": [],
                          "warnings": ["evidence write failed: OSError"] * 2}


def test_job_cancellation_discards_results_in_flight(monkeypatch):
    from peerhub.cli.monitor_refresh import RefreshJob

    overlap = Barrier(2, timeout=5)
    peers_stopped = Event()
    calls = []

    def collect(instance_id, cancellation, **options):
        calls.append(instance_id)
        overlap.wait()
        if instance_id == "cc":
            cancellation.stop()
            peers_stopped.set()
        else:
            assert peers_stopped.wait(5)
            assert cancellation.cancelled()
        return []

    _stub_job_refresh(monkeypatch, collect, lambda _: pytest.fail("committed after cancellation"))
    args = argparse.Namespace(db=__file__, sys_dir=None, timeout=15)
    peers = ("cc", "cx")
    backed_off = ()
    required = dict.fromkeys(peers, set())
    monkeypatch.setattr(monitor_refresh, "read_quota_readings", lambda *args: [])
    job = RefreshJob(args, peers, required)
    job._run(args, required, None)

    assert sorted(calls) == ["cc", "cx"] and peers_stopped.is_set()
    assert job.result is None


@pytest.mark.parametrize("phase", ["auth-construction", "auth-lookup", "usage-companion-exit"])
def test_interrupted_claude_probe_preserves_incremental_monitor_evidence(tmp_path, monkeypatch, phase):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Condition
    from unittest.mock import Mock

    from peerhub.core.store import CoreStore
    from peerhub.extensions.observation_model import Observation, ResourcePool, epoch_to_iso
    from peerhub.extensions.quota_probes import claude

    db = tmp_path / "quota.db"
    CoreStore(db)
    store = quota_capture.ObservationStore(db)
    pool_ref = "quota:cc:C-7D"
    store.register_resource_pool(ResourcePool(resource_pool_id=pool_ref, provider="cc", kind="QUOTA"))
    old = epoch_to_iso(NOW - 3600)
    prior_account = Observation(observation_id="prior-account", subject_ref="cc", kind="account",
                                source="claude_auth_status", state=EvidenceState.MEASURED,
                                observed_at=old, captured_at=old, payload={"plan": "pro"})
    prior_usage = Observation(observation_id="prior-usage", subject_ref="cc", kind="quota",
                              resource_pool_ref=pool_ref, source="claude_cli_usage", state=EvidenceState.MEASURED,
                              observed_at=old, captured_at=old, payload={"remaining_fraction": .5})
    for observation in (prior_account, prior_usage):
        store.persist(observation)
    persist = Mock(wraps=quota_capture.ObservationStore.persist)
    monkeypatch.setattr(quota_capture.ObservationStore, "persist", lambda self, row: persist(self, row))

    launcher = claude.ClaudeProbeLauncher(None)
    owner = common.ProbeCancellation()
    now = 0.0
    launches, lookups, waits = [], [], []
    account_stopped, companion_finishing, release = Event(), Event(), Event()
    usage_case = phase == "usage-companion-exit"

    def stop():
        nonlocal now
        now = 10.0
        owner.stop()
        account_stopped.set()

    def construct(_sys_dir):
        if phase == "auth-construction":
            stop()
        return launcher

    def lookup(*_):
        lookups.append(phase)
        if phase == "auth-lookup":
            stop()
        return ["fake-claude"]

    class CompanionGate(Condition):
        def wait(self, timeout=None):
            assert companion_finishing.is_set()
            waits.append(timeout)
            stop()
            return True

    def spawn(_cancellation, command, **_options):
        launches.append(command)
        return SimpleNamespace(communicate=lambda **_: ("1.0.0", ""), returncode=0)

    def finish(_process, _cancellation):
        companion_finishing.set()
        assert release.wait(5)
        return True

    def version(_kind):
        if not usage_case:
            assert account_stopped.wait(5)
        return None

    monkeypatch.setattr(claude, "time", SimpleNamespace(monotonic=lambda: now))
    monkeypatch.setattr(claude, "ClaudeProbeLauncher", construct)
    monkeypatch.setattr(launcher, "_lock", CompanionGate())
    monkeypatch.setattr(launcher, "_cwd", lambda *_: nullcontext("owned-fixture"))
    monkeypatch.setattr(common, "launch_command", lookup)
    monkeypatch.setattr(common, "spawn_probe", spawn)
    monkeypatch.setattr(common, "finish_probe", finish)
    monkeypatch.setattr(quota_capture, "probe_timeout_factor", lambda _: 1.0)
    refresh = monitor_refresh.refresh_with_profile_pools
    monkeypatch.setattr(monitor_refresh, "refresh_with_profile_pools", lambda *a, **kw: refresh(
        *a, **kw, pollers={"cc": lambda **options: claude.poll_claude_usage(launcher=launcher, **options)},
        account_pollers={} if usage_case else {"cc": lambda: claude.poll_claude_account(
            cancellation=owner, deadline_sec=10)}, version_checker=version))
    guard = quota_capture.QuotaRefreshGuard(tmp_path / "attempts.json")
    writes = []
    write_attempts = quota_capture.QuotaRefreshGuard.write_attempts

    def record_attempt(self, attempts):
        writes.append(dict(attempts))
        write_attempts(self, attempts)

    monkeypatch.setattr(quota_capture.QuotaRefreshGuard, "write_attempts", record_attempt)
    with ThreadPoolExecutor(max_workers=1) as executor:
        companion = executor.submit(launcher.run_version, 10, None) if usage_case else None
        try:
            if companion is not None:
                assert companion_finishing.wait(5)
            with pytest.raises(common.ProbeInterrupted):
                monitor_refresh._run_automatic_refresh(
                    db, {"cc": monitor_refresh._QuotaAttempt("cc", 1)}, guard, {},
                    incremental=True, cancellation=owner, deadline_sec=10)
        finally:
            release.set()
        if companion is not None:
            assert companion.result(timeout=5).returncode == 0

    assert launches == ([["fake-claude", "--setting-sources=", "--version"]] if usage_case else [])
    assert lookups == ([] if phase == "auth-construction" else [phase])
    assert waits == ([0.1] if usage_case else [])
    persist.assert_not_called()
    assert store.latest("cc", "account").observation == prior_account
    assert store.latest("cc", "quota", resource_pool_ref=pool_ref).observation == prior_usage
    assert len(writes) == 2 and writes[-1] == {}
    assert json.loads(guard.attempts_path.read_text(encoding="utf-8")) == {}


@pytest.mark.parametrize("expand", [False, True])
def test_watch_defers_a_lock_timeout_without_reporting_failure(monkeypatch, expand):

    now = 100.0
    launches, frames = [], []
    last = now + monitor_refresh.MONITOR_TICK_SECONDS + monitor_refresh.QUOTA_REFRESH_COOLDOWN_SECONDS
    monkeypatch.setattr("sys.stdout.isatty", lambda: True)
    monkeypatch.setattr(_console, "enable_vt", lambda: True)
    monkeypatch.setenv("TERM", "xterm")
    monkeypatch.setattr(_console.FrameOutput, "write", lambda self, frame: frames.append(frame))
    monkeypatch.setattr(_console.FrameOutput, "geometry", staticmethod(lambda: (100, 40)))
    monkeypatch.setattr("peerhub.cli.store_select.report_missing_store", lambda *a, **kw: False)
    monkeypatch.setattr(monitor_read_model, "render_monitor_frame", lambda *a, **kw: full_payload())
    monkeypatch.setattr(monitor_refresh, "read_quota_readings", lambda *args: [])
    monkeypatch.setattr(monitor_refresh, "configured_pools", lambda *a: ["C-7D"])
    monkeypatch.setattr(quota_capture, "quota_refresh_lock", lambda *a, **kw: nullcontext(False))
    monkeypatch.setattr(monitor, "monotonic", lambda: now)
    start_job = monitor_refresh.RefreshJob.start

    def launch(*args, **kwargs):
        launches.append(now)
        job = start_job(*args, **kwargs)
        assert job is not None
        job._worker.join(1)
        assert job.done() and job.result is None
        return job

    def tick(seconds):
        nonlocal now
        if now >= last:
            raise KeyboardInterrupt
        # Observe the first deferred frame and both sides of the retry deadline.
        if now == last - monitor_refresh.QUOTA_REFRESH_COOLDOWN_SECONDS:
            now = last - monitor_refresh.MONITOR_TICK_SECONDS
            return
        now += seconds

    monkeypatch.setattr(monitor_refresh.RefreshJob, "start", staticmethod(launch))
    monkeypatch.setattr(monitor, "sleep", tick)
    assert main(["--db", __file__, "monitor", "--group", "capacity", "--peers", "cc", "--view", "plain",
                 "--cycles", "0", *(["--expand"] if expand else [])]) == 0
    assert launches == [100, last]
    assert any("next refresh 1m" in frame for frame in frames)
    assert all("refresh failed" not in frame for frame in frames)


def test_watch_ticks_while_probe_runs_and_reads_once_at_completion(monkeypatch):

    started, release = Event(), Event()
    frames, reads, captures, geometries, jobs = [], [], [], [], []
    ui_thread = get_ident()
    now = 100.0
    monkeypatch.setattr("sys.stdout.isatty", lambda: True)
    monkeypatch.setattr(_console, "enable_vt", lambda: True)
    monkeypatch.setenv("TERM", "xterm")
    monkeypatch.delenv("PEERHUB_MONITOR_PROBE", raising=False)
    monkeypatch.setattr(_console.FrameOutput, "write", lambda self, frame: frames.append((get_ident(), frame)))
    monkeypatch.setattr(_console.FrameOutput, "geometry", staticmethod(lambda: geometries.append(now) or (100, 40)))
    monkeypatch.setattr("peerhub.cli.store_select.report_missing_store", lambda *a, **kw: False)
    monkeypatch.setattr(monitor_read_model, "render_monitor_frame", lambda *a, **kw: reads.append(now) or full_payload())
    monkeypatch.setattr(monitor_refresh, "read_quota_readings", lambda *args: (
        [_reading("cc", "C-7D", now - 103)] if release.is_set() else []))
    monkeypatch.setattr(monitor_refresh, "configured_pools", lambda *a: ["C-7D"])
    monkeypatch.setattr(quota_capture, "quota_refresh_lock", lambda *a, **kw: nullcontext(True))
    monkeypatch.setattr(monitor, "monotonic", lambda: now)

    def collect(db, peers, **options):
        captures.append((get_ident(), peers, options["deadline_sec"]))
        started.set()
        assert release.wait(2)
        return {"status": "OK", "observations": [_result("cc", "C-7D")]}

    monkeypatch.setattr(monitor_refresh, "refresh_with_profile_pools", collect)
    start_job = monitor_refresh.RefreshJob.start

    def launch(*args, **kwargs):
        job = start_job(*args, **kwargs)
        jobs.append(job)
        return job

    monkeypatch.setattr(monitor_refresh.RefreshJob, "start", staticmethod(launch))

    def tick(seconds):
        nonlocal now
        assert 0 < seconds <= 1
        assert started.wait(1)
        now += seconds
        if now == 102:
            assert len(frames) >= 2 and reads == [100]
        if now == 103:
            release.set()
            jobs[0]._worker.join(1)
            assert jobs[0].done()
        if now >= 104 and len(reads) > 1:
            raise KeyboardInterrupt
        if now > 110:
            pytest.fail("watch did not apply the worker result")

    monkeypatch.setattr(monitor, "sleep", tick)
    argv = ["--db", __file__, "monitor", "--group", "capacity", "--peers", "cc", "--view", "plain",
            "--timeout-seconds", "120"]
    try:
        assert main(argv) == 0
    finally:
        release.set()
    assert len(captures) == 1 and captures[0][0] != ui_thread
    assert list(captures[0][1]) == ["cc"] and captures[0][2] == 120
    assert len(reads) == 2
    assert len(geometries) == len(frames) >= 4 and all(thread == ui_thread for thread, _ in frames)
    titles = [frame.splitlines()[1] for _, frame in frames]
    assert all(left != right for left, right in zip(titles, titles[1:]))
    assert any("refreshing cc 1s" in title for title in titles)
    assert "next refresh" in titles[-1]


@pytest.fixture
def posix_probe_cleanup(monkeypatch):
    monkeypatch.setattr(common, "os", SimpleNamespace(name="posix", environ=common.os.environ))


def test_interrupt_kills_the_probe_and_single_flight_blocks_probe_and_auto(monkeypatch, posix_probe_cleanup):

    started, killed = Event(), Event()
    processes = []

    class Process:
        pid = 123
        returncode = None

        def __init__(self, command, **options):
            assert options["stdout"] == subprocess.PIPE and options["stderr"] == subprocess.PIPE
            processes.append(self)

        def communicate(self, timeout):
            started.set()
            assert killed.wait(2)
            return "", ""

        def poll(self):
            return self.returncode

        def wait(self, *, timeout):
            assert killed.wait(timeout)

    def kill(process, **kwargs):
        assert process in processes
        killed.set()
        return True

    monkeypatch.setattr(subprocess, "Popen", Process)
    monkeypatch.setattr(common, "kill_process_tree", kill)
    monkeypatch.setattr(common, "real_command", lambda *a: ["fake-claude"])
    monkeypatch.setattr(quota_capture, "quota_refresh_lock", lambda *a, **kw: nullcontext(True))
    monkeypatch.setattr(monitor_refresh, "configured_pools", lambda *a: [])
    monkeypatch.setattr(monitor_refresh, "read_quota_readings", lambda *args: [])
    monkeypatch.setattr("sys.stdout.isatty", lambda: True)
    monkeypatch.setattr(_console, "enable_vt", lambda: True)
    monkeypatch.setattr(_console.FrameOutput, "write", lambda *a: None)
    monkeypatch.setattr(monitor, "_render_human_frame", lambda *a, **kw: "")
    monkeypatch.setattr("peerhub.cli.store_select.report_missing_store", lambda *a, **kw: False)
    monkeypatch.setattr(monitor_read_model, "render_monitor_frame", lambda *a, **kw: full_payload())

    class Ids:
        def new_id(self, prefix):
            return prefix

    def collect(db, peers, **options):
        poll_claude_usage(Ids(), "cc", "default", deadline_sec=options["deadline_sec"],
                                       cancellation=options["cancellation"])
        return {"status": "OK"}

    monkeypatch.setattr(monitor_refresh, "refresh_with_profile_pools", collect)
    args = argparse.Namespace(db=__file__, db_source="explicit", json=False, view="plain", cycles=0,
                              interval=60, peers=["cc"], no_probe=False,
                              sys_dir=None, timeout=15, allow_agy_token_use=False)

    def interrupt(seconds):
        assert started.wait(1)
        assert monitor_refresh.RefreshJob.start(args, ("cc",)) is None
        raise KeyboardInterrupt

    monkeypatch.setattr(monitor, "sleep", interrupt)
    before = monotonic()
    assert monitor._run_monitor_grouped_watch(args, ["capacity"], {}) == 0
    assert monotonic() - before < 2
    assert killed.is_set() and len(processes) == 1


def test_job_cleans_up_a_lingering_probe_before_releasing_the_guard(monkeypatch, posix_probe_cleanup):
    from contextlib import contextmanager

    from peerhub.cli.monitor_refresh import RefreshJob

    events = []

    class Process:
        def poll(self):
            return None

        def wait(self, *, timeout):
            events.append("wait")

    process = Process()

    @contextmanager
    def guard(*args, **kwargs):
        try:
            yield True
        finally:
            events.append("release")

    def collect(db, peers, **options):
        options["cancellation"].spawn(["fake-provider"], stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        return {"status": "PARTIAL", "observations": [], "warnings": []}

    monkeypatch.setattr(subprocess, "Popen", lambda *a, **kw: process)
    monkeypatch.setattr(common, "kill_process_tree", lambda proc, **kw: events.append(proc) or True)
    monkeypatch.setattr(quota_capture, "quota_refresh_lock", guard)
    monkeypatch.setattr(monitor_refresh, "refresh_with_profile_pools", collect)
    args = argparse.Namespace(db=__file__, sys_dir=None, timeout=15)
    monkeypatch.setattr(monitor_refresh, "read_quota_readings", lambda *args: [])
    job = RefreshJob.start(args, ("cc",), required={"cc": set()})
    assert job is not None
    job._worker.join(1)
    assert job.done() and job.result == {"status": "PARTIAL", "observations": [], "warnings": []}
    assert events == [process, "wait", "release"]


@pytest.mark.parametrize("mode", ["snapshot", "redirected", "finite", "json"])
def test_scripted_monitor_bytes_match_main(monkeypatch, capsys, mode):
    from peerhub.cli import store_select

    db = "README.md"
    monkeypatch.setattr(store_select, "report_missing_store", lambda *a, **kw: False)
    monkeypatch.setattr(store_select, "select_store", lambda *a, **kw: (
        SimpleNamespace(source="discovered", path=Path(db).resolve())))
    monkeypatch.setattr(monitor_read_model, "render_monitor_frame", lambda *a, **kw: {
        "schema_version": "2.0", "status": "OK", "read_at": 1800000000, "groups": {},
    })
    monkeypatch.setattr(monitor, "_cached_profiles", lambda *a: [])
    monkeypatch.setattr(_console.FrameOutput, "width", staticmethod(lambda: 100))
    monkeypatch.setattr(_console.FrameOutput, "geometry", staticmethod(lambda: (100, 8)))
    monkeypatch.delenv("PEERHUB_DB", raising=False)
    monkeypatch.setattr("sys.stdout.isatty", lambda: mode == "finite")
    monkeypatch.setattr(_console, "enable_vt", lambda: False)
    monkeypatch.setenv("PEERHUB_GUIDE_URL", GOLDEN_GUIDE_URL)
    parser = argparse.ArgumentParser()
    monitor.register_monitor_parser(parser.add_subparsers())
    options = {"snapshot": ["--snapshot"], "redirected": [], "finite": ["--cycles", "1"], "json": ["--json"]}
    args = parser.parse_args(["monitor", "--group", "capacity", "--no-probe", "--view", "plain", *options[mode]])
    args.db, args.db_source = db, "explicit"
    assert monitor.run_monitor(args, parser) == 0

    frame = (
        b"PeerHub | 08:00Z | ? running | leads ?/? | 0 alerts?\n"
        b"DB explicit ok\n"
        b"POOLS 0 [?]\n"
        b"no quota evidence\n"
        b"next: peerhub observation refresh\n"
    )
    snapshot = (
        b'{"schema_version":"2.0","status":"OK","read_at":1800000000,"groups":{},"selected_groups":["capacity"],'
        b'"available_groups":["overview","activity","peers","execution","sessions","usage","context","capacity",'
        b'"runtime","coverage","store","system"],"preference":{"status":"OK","source":"command","reason":null},'
        b'"store_selection":{"path":"README.md","source":"explicit"}}'
    )
    terminal_frame = frame + f"{monitor_links.GUIDE_TEXT}: {GOLDEN_GUIDE_URL}\n".encode("utf-8")
    expected = {
        "snapshot": terminal_frame,
        "redirected": terminal_frame + b"\n",
        "finite": (frame + b"Coverage: complete\n\n") * 2,  # the freed row shows coverage at height 8
        "json": b'{"schema_version":"2.0","cycle":0,"phase":"initial","refresh":{"status":"NOT_STARTED"},"snapshot":'
                + snapshot + b'}\n{"schema_version":"2.0","cycle":0,"phase":"complete","refresh":{"skipped":true},"snapshot":'
                + snapshot + b"}\n",
    }
    captured = capsys.readouterr()
    output = captured.out
    if mode == "json":
        # Remove only the appended decision member so the legacy bytes still compare verbatim.
        legacy_lines = []
        for line in output.splitlines(keepends=True):
            prefix, key, rest = line.partition(',"decision":')
            assert key
            decision, end = json.JSONDecoder().raw_decode(rest)
            assert decision["coverage"]["capacity"] == "unknown" and decision["pools"] == []
            assert decision["leads"] is None and decision["runs"]["open"] is None
            legacy_lines.append(prefix + rest[end:])
        output = "".join(legacy_lines)
    assert output.encode("utf-8") == expected[mode]
    assert captured.err == ""


@pytest.mark.parametrize("source", ["env", "explicit", "discovered", "missing"])
def test_monitor_preserves_store_selection(monkeypatch, capsys, source):
    from peerhub.cli import store_select

    caller = Path.cwd()
    configured = caller / "env-store" / store_select.DEFAULT_DB_PATH
    explicit = caller / "explicit-store" / store_select.DEFAULT_DB_PATH
    main_checkout = caller / "main-checkout"
    discovered = main_checkout / store_select.DEFAULT_DB_PATH
    selected = {"env": configured, "explicit": explicit, "discovered": discovered, "missing": explicit}[source]
    if source in ("env", "explicit"):
        monkeypatch.setenv("PEERHUB_DB", str(configured))
    else:
        monkeypatch.delenv("PEERHUB_DB", raising=False)
    is_file = Path.is_file
    monkeypatch.setattr(Path, "is_file", lambda path: (
        source != "missing" and path == selected if path.name == "core.db" else is_file(path)
    ))
    git_lookups = []
    monkeypatch.setattr(store_select, "_main_worktree", lambda cwd: git_lookups.append(cwd) or main_checkout)
    monkeypatch.setattr(store_select, "main_worktree_from_files", lambda _: None)
    monkeypatch.setattr(monitor, "_profile_fingerprints", lambda _: ())
    monkeypatch.setattr(monitor, "_cached_profiles", lambda *a: [])
    monkeypatch.setattr(monitor, "_monitor_exclusions", lambda _: "")
    monkeypatch.setattr(monitor, "_usable_rows", lambda _: [])
    monkeypatch.setattr("sys.stdout.isatty", lambda: False)
    monkeypatch.setattr(_console.FrameOutput, "width", staticmethod(lambda: 240))
    reads = []

    def read(db, *args, **kwargs):
        reads.append(db)
        return {"schema_version": "2.0", "status": "OK", "read_at": NOW, "groups": {}}

    monkeypatch.setattr(monitor_read_model, "render_monitor_frame", read)
    db_args = ["--db", str(explicit)] if source in ("explicit", "missing") else []
    mode = ["--cycles", "0"] if source == "missing" else ["--snapshot"]
    code = main([*db_args, "monitor", *mode, "--group", "capacity", "--view", "plain", "--expand"])
    captured = capsys.readouterr()
    if source == "missing":
        assert code == 5 and not reads and captured.out == ""
        assert f"database not found: {explicit} (source: explicit)" in captured.err
        return

    assert code == 0 and reads == [str(selected)] and captured.err == ""
    assert f"DB {source} ok" in captured.out
    assert str(selected) in captured.out
    note = f"note: reading --db {explicit}; PEERHUB_DB points to {configured} (ignored)"
    if source == "explicit":
        assert note in " ".join(line.strip() for line in captured.out.splitlines())
    else:
        assert "PEERHUB_DB points to" not in captured.out
    if source == "discovered":
        assert git_lookups[0] == caller


@pytest.mark.parametrize("mode", ["snapshot", "watch-no-keys", "watch-keys"])
def test_human_monitor_render_skips_store_discovery(monkeypatch, mode):
    from peerhub.cli import store_select

    calls: list[object] = []
    db = str(Path(__file__).resolve())
    monkeypatch.setattr(store_select, "select_store", lambda *a, **kw: (
        calls.append((a, kw)) or store_select.StoreSelection(store_select.DEFAULT_DB_PATH, "default")))
    monkeypatch.setattr(monitor, "_profile_fingerprints", lambda _: ())
    monkeypatch.setattr(monitor, "_cached_profiles", lambda *a: [])
    monkeypatch.setattr(monitor, "_monitor_exclusions", lambda _: "")
    monkeypatch.setattr(monitor, "_usable_rows", lambda _: [])
    monkeypatch.delenv("PEERHUB_DB", raising=False)
    payload = {"schema_version": "2.0", "status": "OK", "read_at": NOW, "groups": {},
               "store_selection": {"path": db, "source": "explicit"}}
    if mode == "snapshot":
        first = monitor._render_human_frame(payload, view="plain", width=100, height=None, color=False)
        second = monitor._render_human_frame(payload, view="plain", width=100, height=None, color=False)
        assert first == second and "DB explicit ok" in first
    else:
        now = 0.0
        frames = []

        def tick(seconds):
            nonlocal now
            now += seconds
            if now == 3:
                raise KeyboardInterrupt
            return []

        keys = SimpleNamespace(wait=tick, close=lambda: None) if mode == "watch-keys" else None
        monkeypatch.delenv("PEERHUB_MONITOR_KEY_TRACE", raising=False)
        monkeypatch.setattr("sys.stdout.isatty", lambda: True)
        monkeypatch.setattr(_console, "enable_vt", lambda: False)
        monkeypatch.setattr(_console.FrameOutput, "geometry", staticmethod(lambda: (100, 30)))
        monkeypatch.setattr(_console.FrameOutput, "write", lambda self, frame: frames.append(frame) or True)
        monkeypatch.setattr(monitor, "_open_keys", lambda _: keys)
        monkeypatch.setattr(monitor, "sleep", tick)
        monkeypatch.setattr(monitor, "monotonic", lambda: now)
        monkeypatch.setattr(monitor_read_model, "render_monitor_frame", lambda *a, **kw: dict(payload))
        assert main(["--db", db, "monitor", "--cycles", "0", "--group", "capacity", "--view", "plain",
                     "--no-probe"]) == 0
        assert len(frames) == 3 and all("DB explicit ok" in frame for frame in frames)
    assert calls == []


def test_scripted_json_keeps_the_per_peer_refresh_outcome(monkeypatch, capsys):
    monkeypatch.setattr("sys.stdout.isatty", lambda: True)
    monkeypatch.setenv("PEERHUB_MONITOR_PROBE", "on")
    monkeypatch.setattr(monitor, "_cached_profiles", lambda *a: [])
    now = 100.0

    def sleep(seconds):
        nonlocal now
        now += seconds

    monkeypatch.setattr(monitor, "monotonic", lambda: now)
    monkeypatch.setattr(monitor, "sleep", sleep)
    monkeypatch.setattr(monitor_read_model, "render_monitor_frame", lambda *a, **kw: {
        "schema_version": "2.0", "status": "OK", "read_at": NOW, "groups": {},
    })
    monkeypatch.setattr(monitor_refresh, "configured_pools", lambda *a: ["G-7D"])
    monkeypatch.setattr(monitor_refresh, "read_quota_readings", lambda *a: [])
    result = {
        "status": "FAILED", "observations": [{"kind": "quota", "subject_ref": "ag", "state": "ERROR",
                                             "payload": {"reason": "quota_probe_delayed_by_load"}}],
    }
    monkeypatch.setattr(monitor_refresh.RefreshJob, "start", lambda *a, **kw:
                        SimpleNamespace(peers=("ag",), done=lambda: now > 100.0, result=result))
    assert main(["--db", __file__, "monitor", "--json", "--cycles", "2", "--peers", "ag",
                 "--group", "capacity"]) == 1
    initial, pending, complete = map(json.loads, capsys.readouterr().out.splitlines())
    assert initial["snapshot"]["decision"]["quota_refresh"]["live"] is None
    assert pending["refresh"]["status"] == "REFRESHING"
    assert pending["snapshot"]["decision"]["quota_refresh"]["live"]["ag"]["state"] == "refreshing"
    assert complete["refresh"] == {"status": "FAILED", "warnings": [], "observations": 1}
    snapshot = complete["snapshot"]
    assert "_refresh_outcomes" not in snapshot
    assert snapshot["decision"]["quota_refresh"]["live"] == {
        "ag": {"state": "delayed_by_load", "reason": "quota_probe_delayed_by_load",
               "age_s": 0, "retry_in_s": None},
    }


def test_a_deferred_peer_that_another_process_refreshed_is_not_due_again_at_the_cooldown():
    from peerhub.cli.monitor_refresh import RefreshSchedule

    schedule = RefreshSchedule({"cc": {"quota:cc:C-7D"}})
    stale = monitor_refresh.MONITOR_QUOTA_MAX_AGE_SECONDS + 5
    schedule.update([_reading("cc", "C-7D", stale)], 100.0)
    assert schedule.due(100.0) == ("cc",)
    schedule.deferred(("cc",), 100.0)  # the refresh lock was held elsewhere
    cooldown = 100.0 + monitor_refresh.QUOTA_REFRESH_COOLDOWN_SECONDS
    assert schedule.due(cooldown - 1) == ()
    schedule.update([_reading("cc", "C-7D", 3)], cooldown)  # the other process committed a fresh reading
    assert schedule.due(cooldown) == () and schedule.next_in(cooldown) > 0  # no tight loop of useless jobs
    schedule.update([_reading("cc", "C-7D", stale)], cooldown + monitor_refresh.MONITOR_QUOTA_MAX_AGE_SECONDS)
    assert schedule.due(cooldown + monitor_refresh.MONITOR_QUOTA_MAX_AGE_SECONDS) == ("cc",)


def _live(monkeypatch, tmp_path, kernel, geometry, *, expand=True):
    """The real live loop on a fake console: real key reader, real document, only the store read and the clock stubbed."""
    db = tmp_path / ".peerhub" / "core.db"
    db.parent.mkdir()
    db.write_bytes(b"")
    monkeypatch.setattr("sys.stdout.isatty", lambda: True)
    monkeypatch.setattr("sys.stdin.isatty", lambda: True)
    monkeypatch.setattr(_console, "enable_vt", lambda: True)
    monkeypatch.setenv("TERM", "xterm")
    monkeypatch.setattr("peerhub.cli.store_select.report_missing_store", lambda *a, **kw: False)
    monkeypatch.setattr(monitor_read_model, "render_monitor_frame", lambda *a, **kw: full_payload())
    monkeypatch.setattr(monitor, "_cached_profiles", lambda *a: [])
    monkeypatch.setattr(monitor, "_usable_rows", lambda store: [])
    clock = SimpleNamespace(now=0.0)
    open_reader = _console.KeyReader.open
    monkeypatch.setattr(_console.KeyReader, "open", lambda **kw: open_reader(kernel=kernel, **kw))
    monkeypatch.setattr(monitor, "monotonic", lambda: clock.now)
    monkeypatch.setattr(_console.FrameOutput, "geometry", staticmethod(lambda: geometry(clock.now)))
    writes: list[str] = []
    monkeypatch.setattr(_console.FrameOutput, "write", lambda self, frame: writes.append(frame) or True)
    args = argparse.Namespace(db=str(db), db_source="explicit", json=False, view="plain", cycles=0, interval=3600,
                              peers=["cc"], no_probe=True, sys_dir=None, timeout=15, allow_agy_token_use=False,
                              expand=expand, compact=False)
    return args, clock, writes


def test_live_loop_trace_records_focus_scroll_and_repaint(monkeypatch, tmp_path, capsys):
    from tests.communication.diag.fake_console import FakeKernel32, key

    kernel = FakeKernel32([key(0x28), key(0x22)], [key(0x28)], [key(0x51, "q")])
    args, clock, writes = _live(monkeypatch, tmp_path, kernel, lambda now: (100, 12 if now < 2 else 8))
    monkeypatch.setenv("PEERHUB_MONITOR_KEY_TRACE", "1")
    calls = 0
    wait = _console.KeyReader.wait

    def advance(reader, remaining):
        nonlocal calls
        calls += 1
        assert calls <= 5, "the q key must quit the watch"
        if calls in (2, 4):
            clock.now += remaining
            return []
        return wait(reader, remaining)

    monkeypatch.setattr(_console.KeyReader, "wait", advance)
    assert monitor._run_monitor_grouped_watch(args, ["capacity"], {}) == 0
    err = capsys.readouterr().err
    changes = [e for e in map(json.loads, err.splitlines()) if e["stage"] == "apply"]
    assert [e["cause"] for e in changes] == ["tick", "key:down", "key:pgdn", "tick", "key:down", "resize"]
    points = [point for e in changes for point in (e["before"], e["after"])]
    assert all(re.fullmatch(r"r\d+", point["row"]) for point in points if point["row"])
    pgdn = changes[2]
    assert pgdn["after"]["top"] > pgdn["before"]["top"] and pgdn["repainted"]
    assert changes[-1]["before"]["body_height"] > changes[-1]["after"]["body_height"]
    assert not re.search(r"pool:|actor:|ask:|head:|\bcx\b", err)
    assert len(writes) == 5 and all(len(w.splitlines()) <= 12 for w in writes[:3])


def test_live_loop_db_detail_shows_path_source_and_schema(monkeypatch, tmp_path):
    from tests.communication.diag.fake_console import FakeKernel32, key

    kernel = FakeKernel32([key(0x28), key(0x0D, "\r")], [key(0x1B)], [key(0x51, "q")])
    args, clock, writes = _live(monkeypatch, tmp_path, kernel, lambda now: (100, 30), expand=False)
    # #799: the pane shows the schema the shown read found; the key reads nothing (the store file is empty)
    monkeypatch.setattr(monitor_read_model, "render_monitor_frame",
                        lambda *a, **kw: {**full_payload(), "store": {"schema_version": 4, "database_size_bytes": 0}})
    assert monitor._run_monitor_grouped_watch(args, ["capacity"], {}) == 0
    pane = writes[1]
    lines = pane.splitlines()
    assert lines[:2] == ["DB detail", "source  explicit"]
    path_end = lines.index("schema  4")
    assert lines[2:path_end] == monitor_layout.wrap_text(f"path    {args.db}", 99)
    assert "size    0 B" in lines
    assert args.db not in writes[0]
    assert "\x1b[7m" in writes[-1] and "pane" not in writes[-1]


def test_document_rows_are_the_text_the_static_expand_prints():
    from peerhub.cli.monitor_document import document_lines

    payload = {**full_payload(), "selected_groups": ["capacity"]}
    text = monitor_view.render_grouped_frame(payload, view="plain", width=100, expand=True)
    rows = monitor_view.document_rows(payload, view="plain", width=100, expand=True, adaptive=False)
    assert text.splitlines()[:len(rows)] == document_lines(rows)


def test_retained_block_pages_through_every_stored_session(tmp_path):
    """A2 SESSIONS, design 08 test 46: the retained query's first 100 rows overlap the frame.

    The boundary key must reach row 101 using one scoped read, even when the sample and cursor have different orders.
    """
    from peerhub.cli.monitor_viewport import ViewState
    from tests.communication.bridge_helpers import bseed
    from tests.communication.harness.bridge import BridgeHarness

    harness = BridgeHarness(tmp_path / "workspace")
    bseed(harness)
    now = harness.clock.now()
    with harness.cs.transaction() as conn:
        conn.executemany(
            "INSERT INTO bridge_session_history(session_handle,stream_id,peer_id,runtime_kind,external_session_id,"
            "session_generation,adapter_fingerprint,binding,resumable,state,last_seen,created_at,workspace_generation) "
            "VALUES (?,'owned','b','cc',?,?,'fp','{}',1,?,?,?,?)",
            [(f"owned-{n:03}", f"external-{n}", n + 1, "ACTIVE" if n >= 3 else "LOST", now - 400, now - 401,
              harness.ws.generation()) for n in (*range(100, 108), *range(100))])
    payload = {**monitor_read_model.render_monitor_frame(harness.db_path, ["activity", "context"], read_at=now,
                                                         human=True),
               "selected_groups": ["activity", "context"]}
    assert payload["_retained_session_scope"]["source"] == payload["_retained_session_source"]
    pages: dict[str, object] = {}
    reads: list[str] = []

    def build(folds):
        return monitor_view.document_rows(monitor._with_retained_pages(payload, pages), view="plain", width=100,
                                          folds=folds)

    def load_more(group: str) -> None:
        reads.append(group)
        if monitor._read_retained_page(harness.db_path, payload, pages, group):
            view.update(build(view.folds))

    view = ViewState(build({"retained": True}), 10, load_more=load_more, build=build)
    view.folds["retained"] = True
    assert [row.text for row in view.rows if row.id == "head:retained"] == ["retained 100/? loaded (3 LOST)"]
    seen = {view.focus_id}
    loaded = [row for row in view.rows if row.group == "retained" and row.kind == "row"]
    for _ in range(len(view.rows)):
        if view.focus_id == loaded[-1].id:
            break
        view.handle("down")
        seen.add(view.focus_id)
    assert view.focus_id == loaded[-1].id and reads == []
    view.handle("down")
    assert reads == ["retained"] and view.focus_id not in seen
    seen.add(view.focus_id)
    for _ in range(200):
        view.handle("down")
        seen.add(view.focus_id)
    retained = [row for row in view.rows if row.group == "retained" and row.kind == "row"]
    assert [row.text for row in view.rows if row.id == "head:retained"] == ["108 retained (3 LOST)"]
    assert len(retained) == 108 and {row.id for row in retained} <= seen and reads == ["retained"]
    assert monitor._read_retained_page(harness.db_path, payload, pages, "retained") is False


def test_retained_paging_starts_when_the_sample_holds_no_retained_row(tmp_path):
    """#799: 120 idle sessions fill the 100-row sample, so it holds none of the 30 retained ones. The block still shows
    `+? retained`; opening it reads the first page from its fold line."""
    from peerhub.cli.monitor_viewport import ViewState
    from tests.communication.bridge_helpers import bseed
    from tests.communication.harness.bridge import BridgeHarness

    harness = BridgeHarness(tmp_path / "workspace")
    bseed(harness)
    now = harness.clock.now()
    sessions = [(f"old-{n:03}", f"external-old-{n}", 200 + n, now - 4000) for n in range(30)]
    sessions += [(f"live-{n:03}", f"external-{n}", n + 1, now - 10) for n in range(120)]  # newest: they fill the sample
    with harness.cs.transaction() as conn:
        conn.executemany(
            "INSERT INTO bridge_session_history(session_handle,stream_id,peer_id,runtime_kind,external_session_id,"
            "session_generation,adapter_fingerprint,binding,resumable,state,last_seen,created_at,workspace_generation) "
            "VALUES (?,'owned','b','cc',?,?,'fp','{}',1,'ACTIVE',?,?,?)",
            [(*row, row[-1] - 1, harness.ws.generation()) for row in sessions])
    payload = {**monitor_read_model.render_monitor_frame(harness.db_path, ["activity", "context"], read_at=now,
                                                         human=True),
               "selected_groups": ["activity", "context"]}
    assert {actor["liveness"] for actor in payload["groups"]["context"]["data"]["actors"]} == {"idle"}
    pages: dict[str, object] = {}
    reads: list[str] = []

    def build(folds):
        return monitor_view.document_rows(monitor._with_retained_pages(payload, pages), view="plain", width=100,
                                          folds=folds)

    def load_more(group: str) -> None:
        reads.append(group)
        if monitor._read_retained_page(harness.db_path, payload, pages, group):
            view.update(build(view.folds))

    view = ViewState(build({}), 10, load_more=load_more, build=build)
    assert [row.text for row in view.rows if row.id == "fold:retained"] == ["+? retained"]
    while view.focus_id != "fold:retained":
        view.handle("down")
    assert reads == []  # a closed block reads nothing
    view.handle("enter")
    retained = [row for row in view.rows if row.group == "retained" and row.kind == "row"]
    assert reads == ["retained"] and len(retained) == 30
    assert [row.text for row in view.rows if row.id == "head:retained"] == ["30 retained"]


def test_live_loop_wires_load_more_and_the_tokens_pane(monkeypatch, tmp_path):
    """#799: the live viewport gets the retained page read, and [Tokens] lists the usable rows of the shown read even
    when the usage group is not selected."""
    from peerhub.cli import monitor_viewport
    from tests.communication.diag.fake_console import FakeKernel32, key

    built: list[monitor_viewport.ViewState] = []

    class Recorded(monitor_viewport.ViewState):
        def __init__(self, *a, **kw):
            super().__init__(*a, **kw)
            built.append(self)

    monkeypatch.setattr(monitor_viewport, "ViewState", Recorded)
    args, clock, writes = _live(monkeypatch, tmp_path, FakeKernel32([key(0x51, "q")]), lambda now: (100, 30),
                                expand=False)
    usable = [{"profile": "cc.fable", "usable_pct": None, "usable": 0, "failed": 0,
               "tokens": {"model": "fable", "input_tokens": 1200, "output_tokens": 300, "asks": 2, "cache_hits": 1,
                          "uses": 2}}]
    monkeypatch.setattr(monitor, "_usable_rows", lambda store: usable)
    calls: list[tuple[str, str]] = []
    monkeypatch.setattr(monitor, "_read_retained_page", lambda db, payload, pages, group: calls.append((db, group)))
    assert monitor._run_monitor_grouped_watch(args, ["capacity"], {}) == 0
    view = built[0]
    assert view.load_more is not None
    view.load_more("retained")
    assert calls == [(args.db, "retained")]
    pane = view.details["tokens"]()
    assert pane[0] == "TOKENS detail" and any("cc.fable" in line for line in pane)


REAL_WATCH_EPOCH = 1_790_812_800.0
REAL_WATCH_SECONDS = 120


@pytest.mark.parametrize("keyboard", [False, True], ids=["no-keys", "keys"])
@pytest.mark.parametrize("case", ["missing", "cold", "equivalent", "warning", *acceptance.GEOMETRIES])
def test_live_schema_rejection(monkeypatch, keyboard, case):
    with monkeypatch.context() as shared:
        _pin_live_schema_rejection(shared, keyboard, case)
    if isinstance(case, tuple):
        with monkeypatch.context() as redirected:
            _pin_live_schema_rejection(redirected, keyboard, case, stderr_tty=False)


def _pin_live_schema_rejection(monkeypatch, keyboard, case, *, stderr_tty=True):
    from peerhub.cli import monitor_viewport
    from peerhub.core.schema_version import SchemaVersionError
    from peerhub.extensions import monitor_sessions

    competing = isinstance(case, tuple)
    cold = case in ("missing", "cold", "equivalent")
    rejected_at = 0 if cold else 2 if case == "warning" else 1
    db = (Path.cwd() / ("selected  " + "x" * 70) / ".peerhub/core.db").resolve()
    conflict = (Path.cwd() / ("ignored  " + "y" * 70) / ".peerhub/core.db").resolve()
    env_path = db.parent / ".." / ".peerhub/core.db" if case == "equivalent" else conflict
    monkeypatch.setenv("PEERHUB_DB", str(env_path))
    monkeypatch.setenv("PEERHUB_MONITOR_KEY_TRACE", "1")
    if case != "missing":
        monkeypatch.setattr("peerhub.cli.store_select.report_missing_store", lambda *a, **kw: False)
    monkeypatch.setattr(monitor, "_cached_profiles", lambda workspace, _: [{"profile": "cc.selected"}]
                        if Path(workspace) == db.parents[1] else [{"profile": "cc.foreign"}])
    monkeypatch.setattr(monitor, "_monitor_exclusions", lambda fingerprints: "excluded (workspace policy): ag"
                        if any(layer == "workspace" and Path(p) == Path.cwd() / ".peerhub/config/models.toml"
                               for layer, p, *_ in fingerprints) else "wrong-workspace-policy")
    clock = SimpleNamespace(now=0)
    frames = []
    prepared = []
    launches = []
    uses = []
    views = []
    pages_seen = []
    requests = []
    outputs = []
    token_signals = []

    rejected_geometry = case if competing else (100, 28) if case == "warning" else (32, 2)
    terminal = acceptance.TerminalCapture(rejected_geometry if cold else (100, 28), stderr_tty=stderr_tty)
    terminal.install(monkeypatch)
    out, err = terminal.stdout, terminal.stderr

    def read(path, *a, **kw):
        assert Path(path) == db
        if clock.now >= rejected_at:
            if competing:
                token_signals[0].report("agy /credits")
            raise SchemaVersionError("database schema version 99 is newer than supported 4")
        payload = full_payload()
        payload["groups"] = {**payload["groups"], "capacity": {"status": "OK", "data": {
            "observations": [pool("cx", "X-7D", .5)]}}}
        if competing and keyboard:
            payload["_retained_session_scope"] = {"source": "selected-generation", "read_at": NOW}
            payload["groups"]["context"] = {"status": "OK", "data": {"truncated": True, "actors": [
                {"id": f"idle-{n}", "role": "peer", "handle": f"idle-{n}", "liveness": "idle"}
                for n in range(100)
            ]}}
        return payload

    def advance(seconds):
        assert seconds == 1 and clock.now < rejected_at
        if competing and keyboard:
            view = views[0]
            if any(row.id == "head:retained" for row in view.rows):
                _focus_watch_row(view, "head:retained")
                view.handle("left")
            _focus_watch_row(view, "fold:retained")
            view.handle("enter")
            assert view.focus_id == "head:retained" and view._asked == {"head:retained"}
            assert pages_seen[-1]["total"] == 30 and len(pages_seen[-1]["actors"]) == 30
            _focus_watch_row(view, "head:sessions")
            view.handle("enter")
            view.handle("end")
            assert view.pane_top > 0 and "historical-token" in view.paint()
            outputs[-1].write(view.paint())
        clock.now += seconds
        if clock.now == rejected_at:
            if competing:
                live = acceptance.Terminal(*terminal.geometry)
                live.feed(out.getvalue())
                assert live.alternate is not None and sum(bool(line) for line in live.visible()) > 2
                if keyboard:
                    assert any("historical-token" in line for line in live.visible())
            terminal.geometry = rejected_geometry
        return []

    class View(monitor_viewport.ViewState):
        def __init__(self, *args, **kwargs):
            super().__init__(*args, **kwargs)
            views.append(self)

    merge = monitor._with_retained_pages

    def merge_pages(payload, pages):
        pages_seen.append(pages)
        return merge(payload, pages)

    def read_page(scope, cursor, **kwargs):
        requests.append((scope.source, cursor))
        return monitor_sessions.RetainedSessionPage([
            {"id": f"old-{n}", "handle": f"old-{n}", "role": "peer", "liveness": "retained"}
            for n in range(200, 230)
        ], 30, 0, None)

    original_write = _console.FrameOutput.write
    original_prepare = monitor._human_payload

    def write(self, frame):
        outputs.append(self)
        frames.append((clock.now, frame))
        return original_write(self, frame)

    def prepare(payload, **options):
        result = original_prepare(payload, **options)
        prepared.append(result)
        return result

    def launch(args, due, **kwargs):
        assert due == ("cx",) and clock.now == 0
        launches.append(due)
        result = {"status": "ERROR", "warnings": ["cx: probe_timeout"], "observations": []}
        if competing:
            token_signals.append(kwargs["token_use"])
        return SimpleNamespace(done=lambda: clock.now >= 1, peers=due, backed_off=(), result=result, stop=lambda: None)

    monkeypatch.setattr(_console.FrameOutput, "write", write)
    def open_keys(trace):
        return SimpleNamespace(wait=advance, close=lambda: trace.restored("fixture", ok=True)) if keyboard else None

    monkeypatch.setattr(monitor, "_open_keys", open_keys)
    monkeypatch.setattr(monitor, "monotonic", lambda: clock.now)
    monkeypatch.setattr(monitor, "sleep", advance)
    monkeypatch.setattr(monitor_read_model, "render_monitor_frame", read)
    monkeypatch.setattr(monitor, "_human_payload", prepare)
    monkeypatch.setattr(monitor, "_with_retained_pages", merge_pages)
    monkeypatch.setattr(monitor_sessions, "read_retained_page", read_page)
    monkeypatch.setattr(monitor_viewport, "ViewState", View)
    token_rows = [{"profile": profile, "usable": 0, "failed": 0, "usable_pct": None,
                   "tokens": {"model": "fixture", "input_tokens": 1}}
                  for profile in [*(f"cx.{n:02}" for n in range(30)), "historical-token"]]
    monkeypatch.setattr(monitor, "_usable_rows", lambda _: uses.append(clock.now) or token_rows)
    required = {"cx": {"quota:cx:X-7D"}, "cc": {"quota:cc:C-7D"}}
    monkeypatch.setattr(monitor_refresh, "required_quota_pools", lambda *a: required)
    stale = monitor_refresh.CLAUDE_QUOTA_MAX_AGE_SECONDS
    if competing:
        oracle = monitor_refresh.RefreshSchedule(required)
        oracle.update([_reading("cc", "C-7D", stale - 1)], 0)
        oracle.completed(("cx",), {"status": "ERROR"}, 1)
        assert oracle.failed("cx") and oracle.due(1) == ("cc",)
    monkeypatch.setattr(monitor_refresh, "read_quota_readings", lambda *args: [_reading("cc", "C-7D", stale - 1 + clock.now)]
                        if competing else [_reading("cc", "C-7D", 0)])
    monkeypatch.setattr(monitor_refresh.RefreshJob, "start", staticmethod(launch))
    args = argparse.Namespace(db=str(db), db_source="explicit", json=False, view="plain", cycles=0, interval=1,
                              peers=["cx", "cc"], no_probe=cold, sys_dir=None, allow_agy_token_use=False,
                              expand=case in ((32, 5), "warning"), compact=False)
    groups = ["context", "capacity"] if competing and keyboard else ["capacity"]
    if case == "missing":
        assert monitor._run_monitor_grouped_watch(args, groups, {}) == 5
        assert not out.getvalue() and not frames and not launches and not uses
        assert "[store_missing]" in err.getvalue() and str(db) in err.getvalue()
        return
    assert monitor._run_monitor_grouped_watch(args, groups, {}) == (1 if competing else 6)
    assert launches == ([] if cold else [("cx",)])
    decoded = acceptance.decode_watch(terminal)
    if keyboard:
        trace = next(i for i, line in enumerate(decoded.restored_stderr.splitlines()) if '"stage":"restore"' in line)
        report = next(i for i, line in enumerate(decoded.restored_stderr.splitlines()) if acceptance.SCHEMA in line)
        assert trace < report
    assert all(tick < rejected_at for tick in uses)
    if competing:
        assert frames[0][0] == 0 and len(frames[0][1].splitlines()) > 2
        detail = monitor.agy_token_stop_message("agy /credits")
        if case == (9, 2) and stderr_tty and not decoded.restored_stderr.endswith("AGY STOP\n"):
            # The report is long enough to scroll out the replay without the final summary.
            assert decoded.replay.strip() == "AGY STOP" and "AGY STOP" not in decoded.final
        acceptance.assert_stop(terminal, detail=detail, selected=db, ignored=conflict, schema=acceptance.SCHEMA)
        assert decoded.restored_stderr.index(detail) < decoded.restored_stderr.index(acceptance.SCHEMA)
        if keyboard:
            view = views[0]
            assert requests == [("selected-generation", None)]
            assert pages_seen[-1] == {} and not view._asked
            assert view.pane is None and view.pane_top == view.top == 0 and view.rows == []
    else:
        acceptance.assert_restored_rejection(terminal, selected=db, ignored=None if case == "equivalent" else conflict,
                                             schema=acceptance.SCHEMA)
        assert str(db) not in frames[-1][1] and str(conflict) not in frames[-1][1]
        if case == "warning":
            historical = next(payload for payload in prepared if payload.get("refresh_warnings"))
            assert historical["_refresh_outcomes"]["cx"]["state"] == "failed"
            assert any("Warning: cx probe_timeout" in frame for tick, frame in frames if tick < rejected_at)
            acceptance.require("refresh_warnings" not in prepared[-1] and "Warning: cx probe_timeout" not in frames[-1][1],
                               "suppress_warning", "historical failed-job warning survived the rejected read")
        assert prepared[-1]["store_selection"] == {"path": str(db), "source": "explicit"}
        assert prepared[-1]["configured_profiles"] == [{"profile": "cc.selected"}]
        assert prepared[-1]["_dispatch_policy"] == "excluded (workspace policy): ag"
        assert prepared[-1]["_usable_rows"] == []
        assert {"refresh_warnings", "_refresh_outcomes", "_live_refresh", "refresh_state"}.isdisjoint(prepared[-1])


@pytest.mark.parametrize("warm", [False, True], ids=["cold", "warm"])
@pytest.mark.parametrize("reject", [False, True], ids=["healthy", "rejected"])
def test_schema_rejection_blocks_an_eligible_refresh(monkeypatch, warm, reject):
    _pin_schema_rejection_blocks_an_eligible_refresh(monkeypatch, warm, reject)


def _pin_schema_rejection_blocks_an_eligible_refresh(monkeypatch, warm, reject):
    from peerhub.core.schema_version import SchemaVersionError

    clock = SimpleNamespace(now=0)
    deadline = int(warm)
    required = {"cx": {"quota:cx:X-7D"}}
    if warm:
        required["cc"] = {"quota:cc:C-7D"}
    age = monitor_refresh.CLAUDE_QUOTA_MAX_AGE_SECONDS
    readings = [_reading("cc", "C-7D", age - 1)] if warm else []
    failed = {"status": "ERROR", "warnings": ["cx: probe_timeout"]}
    oracle = monitor_refresh.RefreshSchedule(required)
    oracle.update(readings, 0)
    assert oracle.due(0) == ("cx",)
    if warm:
        oracle.completed(("cx",), failed, 1)
        assert oracle.failed("cx") and oracle.retry_in(1) > 0 and oracle.due(1) == ("cc",)

    launches = []
    cancelled = []

    def read(*args, **kwargs):
        if reject and clock.now == deadline:
            raise SchemaVersionError("future schema")
        return full_payload()

    def launch(args, due, **kwargs):
        launches.append((clock.now, due))
        first = warm and clock.now == 0
        return SimpleNamespace(done=lambda: first and clock.now == 1, peers=due, backed_off=(), result=failed,
                               stop=lambda: cancelled.append(due))

    def tick(seconds):
        assert seconds == 1
        if clock.now == deadline:
            raise KeyboardInterrupt
        clock.now += seconds

    monkeypatch.setattr("sys.stdout.isatty", lambda: True)
    monkeypatch.setattr(_console, "enable_vt", lambda: True)
    monkeypatch.setattr(_console.FrameOutput, "geometry", staticmethod(lambda: (100, 28)))
    monkeypatch.setattr(_console.FrameOutput, "write", lambda *a: True)
    monkeypatch.setattr(monitor, "_open_keys", lambda _: None)
    monkeypatch.setattr(monitor, "monotonic", lambda: clock.now)
    monkeypatch.setattr(monitor, "sleep", tick)
    monkeypatch.setattr(monitor, "_usable_rows", lambda _: [])
    monkeypatch.setattr(monitor_read_model, "render_monitor_frame", read)
    monkeypatch.setattr(monitor_refresh, "required_quota_pools", lambda *a: required)
    quota_reads = []
    monkeypatch.setattr(monitor_refresh, "read_quota_readings", lambda *args: (
        quota_reads.append(clock.now) or ([_reading("cc", "C-7D", age - 1 + clock.now)] if warm else [])))
    monkeypatch.setattr(monitor_refresh.RefreshJob, "start", staticmethod(launch))
    args = argparse.Namespace(db=__file__, db_source="explicit", json=False, view="plain", cycles=0, interval=1,
                              peers=list(required), no_probe=False, sys_dir=None, allow_agy_token_use=False)
    assert monitor._run_monitor_grouped_watch(args, ["capacity"], {}) == (6 if reject else 0)
    due = ("cc",) if warm else ("cx",)
    expected = ([(0, ("cx",))] if warm else []) + ([] if reject else [(deadline, due)])
    acceptance.require(launches == expected, "scheduler_guard", f"unexpected refresh launches {launches!r}")
    assert cancelled == ([] if reject else [due])
    assert quota_reads == ([0] if warm else []) + ([] if reject else [deadline])


def test_scripted_schema_rejection_discards_refresh_display(monkeypatch, capsys):
    from peerhub.core.schema_version import SchemaVersionError

    rejected = False
    frames = []
    prepared = []
    prepare = monitor._human_payload

    def read(*args, **kwargs):
        if rejected:
            raise SchemaVersionError("future schema")
        return full_payload()

    def sleep(seconds):
        nonlocal rejected
        rejected = True

    def capture(payload, **options):
        result = prepare(payload, **options)
        prepared.append(result)
        return result

    monkeypatch.setattr("sys.stdout.isatty", lambda: True)
    monkeypatch.setattr(_console, "enable_vt", lambda: True)
    monkeypatch.setenv("TERM", "xterm")
    monkeypatch.setattr(_console.FrameOutput, "geometry", staticmethod(lambda: (100, 28)))
    monkeypatch.setattr(_console.FrameOutput, "write", lambda self, frame: frames.append(frame))
    monkeypatch.setattr(monitor, "_human_payload", capture)
    monkeypatch.setattr(monitor, "_usable_rows", lambda _: [])
    monkeypatch.setattr(monitor, "sleep", sleep)
    monkeypatch.setattr(monitor, "monotonic", lambda: float(rejected))
    monkeypatch.setattr(monitor_refresh.RefreshJob, "start", lambda *a, **kw: SimpleNamespace(
        peers=("cx",), done=lambda: rejected, result={"status": "ERROR", "warnings": ["cx: probe_timeout"]}))
    monkeypatch.setattr(monitor_read_model, "render_monitor_frame", read)
    monkeypatch.setattr(monitor_refresh, "required_quota_pools", lambda *a: {"cx": {"quota:cx:X-7D"}})
    monkeypatch.setattr(monitor_refresh, "read_quota_readings", lambda *args: [])
    args = argparse.Namespace(db=__file__, db_source="explicit", json=False, view="plain", cycles=2, interval=1,
                              peers=["cx"], no_probe=False, sys_dir=None, allow_agy_token_use=False)
    assert monitor._run_monitor_grouped_watch(args, ["capacity"], {}) == 6
    assert len(frames) == 3 and "REFRESHING" in frames[1]
    assert prepared[-1]["_usable_rows"] == []
    assert {"refresh_state", "refresh_warnings", "_refresh_outcomes"}.isdisjoint(prepared[-1])
    assert "REFRESH" not in frames[-1] and "probe_timeout" not in frames[-1]
    assert "[schema_version_error]" in capsys.readouterr().err


def _focus_watch_row(view, row_id):
    view.handle("home")
    for _ in view.rows:
        if view.focus_id == row_id:
            return
        view.handle("down")
    pytest.fail(f"Missing monitor row {row_id}")


@pytest.mark.parametrize("case", ["rejected", "generation", "unavailable", "read-failure"])
def test_watch_invalidates_populated_retained_pages(tmp_path, monkeypatch, case):
    _pin_watch_invalidates_populated_retained_pages(tmp_path, monkeypatch, case)


def _pin_watch_invalidates_populated_retained_pages(tmp_path, monkeypatch, case):
    from peerhub.cli import monitor_viewport
    from peerhub.core.schema_version import SUPPORTED_SCHEMA_VERSION
    from peerhub.extensions import monitor_sessions
    from tests.communication.bridge_helpers import bseed
    from tests.communication.harness.bridge import BridgeHarness

    root = tmp_path / "selected  store" / ".peerhub"
    harness = BridgeHarness(root)
    bseed(harness)
    db = Path(harness.db_path)
    ignored = (tmp_path / "ignored  store" / ".peerhub/core.db").resolve()
    stat = db.stat()
    now = harness.clock.now()
    tick = 0
    scope_sources = []
    requests = []
    views = []
    pages_seen = []
    checked = set()
    frames = []
    outputs = []
    read_frame = monitor_read_model.render_monitor_frame
    read_page = monitor_sessions.read_retained_page
    merge = monitor._with_retained_pages
    prepare = monitor._human_payload
    terminal = acceptance.TerminalCapture((100, 12))
    terminal.install(monkeypatch)

    generation_batch = 0

    def append_history(generation, prefix):
        nonlocal generation_batch
        (root / "workspace.generation").write_text(generation, encoding="utf-8", newline="\n")
        # The sample is newest first: insert the idle rows last so it holds none of the retained ones. Offsets keep
        # every row's session_generation unique.
        offset = (3 - generation_batch) * 1000
        generation_batch += 1
        sessions = [(f"{prefix}-{n}", f"external-{prefix}-{n}", offset + n, now - (10 if n < 200 else 4000))
                    for n in (*range(200, 230), *range(1, 121))]
        with harness.cs.transaction() as conn:
            conn.executemany(
                "INSERT INTO bridge_session_history(session_handle,stream_id,peer_id,runtime_kind,external_session_id,"
                "session_generation,adapter_fingerprint,binding,resumable,state,last_seen,created_at,workspace_generation) "
                "VALUES (?,'owned','b','cc',?,?,'fp','{}',1,'ACTIVE',?,?,?)",
                [(*row, row[-1] - 1, generation) for row in sessions])
            triggers = {row[0] for row in conn.execute("SELECT name FROM sqlite_master WHERE type='trigger'")}
            assert {"bridge_history_identity_immutable", "bridge_history_no_delete",
                    "bridge_history_no_replace"} <= triggers
            assert conn.execute("SELECT COUNT(*) FROM bridge_session_history").fetchone()[0] == generation_batch * 150
        assert (db.stat().st_dev, db.stat().st_ino) == (stat.st_dev, stat.st_ino)

    append_history("g1", "initial")

    def read(path, groups, **options):
        assert Path(path) == db
        payload = read_frame(path, groups, read_at=now, **options)
        sample = payload["groups"]["context"]["data"]["actors"]
        assert len(sample) == 100 and {actor["liveness"] for actor in sample} == {"idle"}
        if tick == 1 and case in {"unavailable", "read-failure"}:
            payload.pop("_retained_session_scope")
        scope_sources.append(payload.get("_retained_session_scope", {}).get("source"))
        return payload

    def fetch(scope, cursor, **options):
        requests.append((tick, Path(scope.db_path), scope.source, cursor))
        if tick == 2 and case == "read-failure":
            raise sqlite3.OperationalError("injected page failure")
        return read_page(scope, cursor, **options)

    class View(monitor_viewport.ViewState):
        def __init__(self, *args, **kwargs):
            super().__init__(*args, **kwargs)
            views.append(self)

    def assert_cleared():
        acceptance.require(pages_seen[-1] == {}, "clear_retained", "loaded retained page survived invalidation")
        acceptance.require(not views[0]._asked, "reset_boundaries", "requested head:retained boundary survived invalidation")

    def merge_pages(payload, pages):
        pages_seen.append(pages)
        if tick > 0 and tick not in checked:
            assert_cleared()
            checked.add(tick)
        return merge(payload, pages)

    def capture(payload, **kwargs):
        if "schema" in payload.get("errors", {}):
            assert_cleared()
            view = views[0]
            acceptance.require(view.pane is None and view.pane_top == 0, "dismiss_pane", "scrolled Tokens pane survived rejection")
            assert view.top == 0 and view.rows == []
            checked.add(tick)
        return prepare(payload, **kwargs)

    def pause(seconds):
        nonlocal tick
        assert seconds == 1
        view = views[0]
        if tick == 1 and case in {"unavailable", "read-failure"}:
            assert_cleared()
            view.load_more("retained")
            assert [request[0] for request in requests] == [0]
        else:
            _focus_watch_row(view, "fold:retained")
            view.handle("enter")
            # Loading can remove the focused fold row. Verify the actual boundary request and the opened heading.
            assert view._asked == {"head:retained"}
            assert any(row.id == "head:retained" and row.fold == "open" for row in view.rows)
            pages = pages_seen[-1]
            if tick == 2 and case == "read-failure":
                assert pages["actors"] == [] and "total" not in pages
            else:
                prefixes = (("initial",), ("second",), ("initial", "third"))[tick] if case == "generation" else ("initial",)
                expected_handles = {f"{prefix}-{n}" for prefix in prefixes for n in range(200, 230)}
                assert pages["source"] == scope_sources[tick] and pages["total"] == len(expected_handles)
                assert {actor["handle"] for actor in pages["actors"]} == expected_handles
            if case != "rejected":
                _focus_watch_row(view, "head:retained")
                view.handle("left")

        if case == "rejected":
            _focus_watch_row(view, "head:sessions")
            view.handle("enter")
            view.handle("end")
            assert view.pane_top > 0 and "token-marker" in view.paint() and pages_seen[-1]["total"] == 30
            outputs[-1].write(view.paint())
            live = acceptance.Terminal(*terminal.geometry)
            live.feed(terminal.stdout.getvalue())
            assert any("token-marker" in line for line in live.visible())
            with closing(sqlite3.connect(db)) as conn:
                conn.execute(f"PRAGMA user_version = {SUPPORTED_SCHEMA_VERSION + 1}")
            terminal.geometry = (32, 2)
        elif tick == 2:
            raise KeyboardInterrupt
        elif case == "generation":
            generation, prefix = (("g2", "second"), ("g1", "third"))[tick]
            append_history(generation, prefix)
        tick += 1
        return []

    write_frame = _console.FrameOutput.write

    def write(self, frame):
        outputs.append(self)
        frames.append(frame)
        return write_frame(self, frame)

    monkeypatch.setenv("PEERHUB_DB", str(ignored))
    monkeypatch.setattr(_console.FrameOutput, "write", write)
    monkeypatch.setattr(monitor, "_open_keys", lambda _: SimpleNamespace(wait=pause, close=lambda: None))
    monkeypatch.setattr(monitor, "monotonic", lambda: tick)
    monkeypatch.setattr(monitor, "_cached_profiles", lambda *a: [])
    monkeypatch.setattr(monitor, "_lead_reader", lambda **_: ([], {}))
    monkeypatch.setattr(monitor, "_usable_rows", lambda _: [
        {"profile": profile, "usable": 0, "failed": 0, "usable_pct": None,
         "tokens": {"model": "synthetic", "input_tokens": 1}}
        for profile in [*(f"cc.{n:02}" for n in range(15)), "token-marker"]])
    monkeypatch.setattr(monitor, "_with_retained_pages", merge_pages)
    monkeypatch.setattr(monitor, "_human_payload", capture)
    monkeypatch.setattr(monitor_viewport, "ViewState", View)
    monkeypatch.setattr(monitor_read_model, "render_monitor_frame", read)
    monkeypatch.setattr(monitor_sessions, "read_retained_page", fetch)
    args = argparse.Namespace(db=str(db), db_source="explicit", json=False, view="plain", cycles=0, interval=1,
                              peers=["cc"], no_probe=True, sys_dir=None, allow_agy_token_use=False)
    assert monitor._run_monitor_grouped_watch(args, ["activity", "context"], {}) == (6 if case == "rejected" else 0)
    request_ticks = {"rejected": [0], "generation": [0, 1, 2], "unavailable": [0, 2], "read-failure": [0, 2]}[case]
    assert requests == [(at, db, scope_sources[at], None) for at in request_ticks]
    assert checked == ({1} if case == "rejected" else {1, 2})
    if case == "generation":
        assert scope_sources[0] == scope_sources[2] != scope_sources[1]
    elif case == "rejected":
        assert "token-marker" not in frames[-1]
        decoded = acceptance.decode_watch(terminal)
        assert decoded.live is not None and len(decoded.live) == 2 and any(decoded.live)
        assert str(db) not in decoded.replay and str(ignored) not in decoded.replay
        acceptance.assert_restored_rejection(terminal, selected=db.resolve(), ignored=ignored, schema=acceptance.SCHEMA)
    else:
        assert scope_sources[0] == scope_sources[2] and scope_sources[1] is None


def test_g10_a1_source_omissions(tmp_path, monkeypatch):
    """Qualify each named omission against the production function and its own positive pin."""
    fixture_runs = 0

    def retained_pin():
        nonlocal fixture_runs
        fixture_runs += 1
        with monkeypatch.context() as patch:
            _pin_watch_invalidates_populated_retained_pages(tmp_path / f"fixture-{fixture_runs}", patch, "rejected")

    def live_pin(case):
        with monkeypatch.context() as patch:
            _pin_live_schema_rejection(patch, keyboard=True, case=case)

    def scheduler_pin():
        with monkeypatch.context() as patch:
            _pin_schema_rejection_blocks_an_eligible_refresh(patch, warm=True, reject=False)
        with monkeypatch.context() as patch:
            _pin_schema_rejection_blocks_an_eligible_refresh(patch, warm=True, reject=True)

    watch = "_run_monitor_grouped_watch"

    def omit(before, after, pin, *, function=watch):
        return acceptance.OmissionCase(acceptance.SourceOmission(function, before, after), pin)

    def skip(line, pin):
        return omit(line, " " * (len(line) - len(line.lstrip())) + "pass", pin)

    cases = {
        "dismiss_pane": skip("            focus.pane = None", retained_pin),
        "clear_retained": skip("            retained.clear()", retained_pin),
        "reset_boundaries": skip("            focus.reset_pages()", retained_pin),
        "suppress_warning": omit(
            'for key in ("refresh_state", "refresh_warnings", "_live_refresh"',
            'for key in ("refresh_state", "_live_refresh"',
            lambda: live_pin("warning"), function="_human_payload"),
        "durable_reporting": skip("            print(rejection_report, file=sys.stderr, flush=True)", retained_pin),
        "priority_paint": omit("        elif rejected_stop:",
                              "        elif rejected_stop and False:", lambda: live_pin((32, 2))),
        "agy_detail": skip("            print(agy_token_stop_message(command), file=sys.stderr, flush=True)",
                           lambda: live_pin((9, 2))),
        "final_summary": skip("                print(AGY_STOP_ROW, file=sys.stderr, flush=True)", lambda: live_pin((9, 2))),
        "reserve_column": omit("width <= len(AGY_STOP_ROW)", "width < len(AGY_STOP_ROW)", lambda: live_pin((8, 2))),
        "scheduler_guard": omit(" and not schema_error and (due := schedule.due(now))",
                                " and (due := schedule.due(now))", scheduler_pin),
    }
    acceptance.qualify_omissions(monitor, cases, monkeypatch)

    # The same two operations must be effective when a valid frame changes generation.
    for name in ("clear_retained", "reset_boundaries"):
        function, code = cases[name].edit.code(monitor)
        with monkeypatch.context() as patch:
            patch.setattr(function, "__code__", code)
            with pytest.raises(acceptance.OmissionDetected) as failure:
                _pin_watch_invalidates_populated_retained_pages(tmp_path / f"generation-{name}", patch, "generation")
            assert failure.value.invariant == name


def seed_real_watch(root: Path) -> Path:
    """Seed a disposable external root once, before timing either revision."""
    from peerhub.core.models import iso_timestamp
    from peerhub.extensions.observation import ObservationStore
    from peerhub.extensions.usage_normalization import normalize_provider_usage
    from tests.communication.fakes.runtime import NativeRuntimeTarget
    from tests.communication.harness.bridge import BridgeHarness
    from tests.communication.harness.clock import ManualClock
    from tests.communication.helpers import req

    root = root.resolve()
    assert not root.is_relative_to(Path(__file__).resolve().parents[3])
    assert not any(root.iterdir()), "use a fresh, empty scratch directory"
    selected = root / "selected"
    caller = root / "caller"
    for config, content in (
        (selected / ".peerhub/config/models.toml", '[profiles."cc.standard"]\nmodel = "watch-haiku"\n'),
        (caller / ".peerhub/config/models.toml", '[dispatch]\nexclude_peers = ["ag"]\n'
         '[profiles."cc.standard"]\nmodel = "caller-haiku"\n'),
        (root / "config/models.toml", '[profiles."cc.effort"]\nmodel = "watch-sonnet"\n'),
    ):
        config.parent.mkdir(parents=True, exist_ok=True)
        config.write_text(content, encoding="utf-8", newline="\n")
    (root / "claude/sessions").mkdir(parents=True)
    clock = ManualClock(REAL_WATCH_EPOCH - 45)
    harness = BridgeHarness(selected / ".peerhub", clock)
    ObservationStore(harness.db_path)
    harness.create_peer({"peer_id": "user"})
    harness.create_peer({"peer_id": "cc"})
    for index in range(16):
        stream = f"watch-{index:02}"
        profile, model = ("cc.standard", "watch-haiku") if index % 2 == 0 else ("cc.effort", "watch-sonnet")
        binding = f"{profile}/{model}/default"
        harness.create_stream({"stream_id": stream, "members": ["user", "cc"]})
        harness.append_record(req(
            body="Summarize the synthetic watch fixture", author="user", stream=stream,
            key=f"ask:watch-{index:02}", kind="prompt",
            created_at=iso_timestamp(clock.now()), targets=["cc"],
            metadata={"runtime_kind": "cc", "binding": binding, "session_selector": "fresh"},
        ))
        runtime = NativeRuntimeTarget(binding=binding, native=True)
        runtime.runtime_kind = "cc"
        reported = {"input_tokens": 1000 + index, "output_tokens": 250,
                    "cache_read_input_tokens": 500, "cache_creation_input_tokens": 100}
        telemetry = {"schema_version": 1, "scope": "delivery", "source": "cc.result.usage",
                     "reported": reported, "normalized": normalize_provider_usage("cc", reported),
                     "coverage": {"state": "MEASURED", "reason": None}}
        runtime.script_deliver(("started", stream), ("terminal", {
            "response": "fixture reply", "vendor_session": {"id": f"native-{stream}"}, "provider_telemetry": telemetry,
        }))
        delivery = harness.delivery_cycle("cc", stream, runtime)
        assert delivery.status == "delivered", delivery.detail
        clock.advance(1)

    observed = REAL_WATCH_EPOCH - 10
    stamp = iso_timestamp(observed)
    with closing(sqlite3.connect(harness.db_path)) as conn, conn:
        for pool_id, remaining, resets_in in (("C-5H", .65, 90), ("C-7D", .42, 3600)):
            ref = f"quota:cc:{pool_id}"
            conn.execute("INSERT INTO resource_pools (resource_pool_id, provider, kind, metadata_json) "
                         "VALUES (?, 'cc', 'QUOTA', '{}')", (ref,))
            conn.execute(
                "INSERT INTO observations (observation_id, subject_ref, resource_pool_ref, kind, source, state, "
                "payload_json, observed_at, captured_at, effective_at_us) VALUES (?, 'cc', ?, 'quota', 'probe:cc', "
                "'MEASURED', ?, ?, ?, ?)",
                (f"obs-{pool_id}", ref, json.dumps({"remaining_fraction": remaining, "resets_at": REAL_WATCH_EPOCH + resets_in}),
                 stamp, stamp, int(observed * 1_000_000)),
            )
    return harness.db_path


@dataclass
class RealWatchReplay:
    exit_code: int = -1
    frames: list[str] = field(default_factory=list)
    redraws: list[tuple[int, str, int]] = field(default_factory=list)  # second, kind, ns
    operations: list[tuple[int, str, int]] = field(default_factory=list)  # second, operation, ns
    query_families: list[tuple[int, int]] = field(default_factory=list)  # second, read-model SELECT/WITH count


def replay_real_watch(monkeypatch: pytest.MonkeyPatch, root: Path, *, keyboard: bool,
                      token_failure: bool = False, missing: bool = False) -> RealWatchReplay:
    """Run one watch with a virtual second schedule and real reads, caches, and rendering.

    The first sample starts at CLI entry. Later samples start at the wakeup and end after the
    frame write to a memory terminal. Run in fresh processes for comparisons. The optional
    token fault and missing DB runs are separate from the steady-state comparison.
    """
    import sys

    from peerhub._model_config import BATCH_CHAIN_ENV, BATCH_TIMEOUT_ENV
    from peerhub.cli import store_select
    from peerhub.extensions import lead_sessions, monitor_system, profile_stats

    root = root.resolve()
    caller = root / "caller"
    selected = root / "selected"
    db = selected / ".peerhub" / ("absent.db" if missing else "core.db")
    # Keep actual ancestor checks, with a fixed Git miss and no shared initial store in the search path.
    assert all(not (ancestor / store_select.DEFAULT_DB_PATH).exists() for ancestor in (caller, *caller.parents))
    replay = RealWatchReplay()
    second = 0
    kind = "ordinary"
    started = 0
    read_frame = monitor_read_model.render_monitor_frame
    fingerprint = monitor._profile_fingerprints
    aggregate = profile_stats.usable_by_profile
    discover = store_select.select_store
    missing_store = store_select.report_missing_store
    write = _console.FrameOutput.write

    def record(name, operation, *args, **kwargs):
        start = perf_counter_ns()
        try:
            return operation(*args, **kwargs)
        finally:
            replay.operations.append((second, name, perf_counter_ns() - start))

    def read(path: str, groups: list[str], **options: Any) -> dict[str, Any]:
        nonlocal kind
        assert Path(path) == db
        kind = "activity" if groups == ["activity"] else "full"
        payload = record(kind, read_frame, path, groups, read_at=REAL_WATCH_EPOCH + second, **options)
        replay.query_families.append((second, payload["query_families"]))
        return payload

    def fingerprints(workspace: Path) -> tuple[tuple[str, str, int, int], ...]:
        assert workspace in (selected, caller)
        return record("store_fingerprint" if workspace == selected else "caller_fingerprint", fingerprint, workspace)

    def tokens(path: str, **options: Any) -> list[dict[str, Any]]:
        assert Path(path) == db

        def collect():
            if token_failure and second == 32:
                raise sqlite3.OperationalError("injected token read failure")
            return aggregate(path, now=datetime.fromtimestamp(REAL_WATCH_EPOCH + second, timezone.utc), **options)

        return record("token_failure" if token_failure and second == 32 else "token_aggregation", collect)

    def advance(seconds: float) -> list[str]:
        nonlocal second, kind, started
        assert seconds == 1
        second += 1
        if second == REAL_WATCH_SECONDS:
            raise KeyboardInterrupt
        kind = "ordinary"
        started = perf_counter_ns()
        return []

    def emit(output: _console.FrameOutput, frame: str) -> bool:
        painted = write(output, frame)
        elapsed = perf_counter_ns() - started
        replay.redraws.append((second, kind, elapsed))
        replay.frames.append(frame)
        return painted

    class Terminal(StringIO):
        def isatty(self) -> bool:
            return True

    with monkeypatch.context() as patch:
        patch.chdir(caller)
        for name in ("PEERHUB_DB", "PEERHUB_MONITOR_KEY_TRACE", "PEERHUB_MONITOR_TEXT", "PEERHUB_NO_LINKS",
                     BATCH_CHAIN_ENV, BATCH_TIMEOUT_ENV):
            patch.delenv(name, raising=False)
        patch.setenv("PEERHUB_CONFIG_HOME", str(root / "config"))
        patch.setenv("PEERHUB_GUIDE_URL", GOLDEN_GUIDE_URL)
        patch.setenv("TERM", "xterm")
        patch.setattr(sys, "stdout", Terminal())
        patch.setattr(_console, "_console_mode", lambda: None)
        patch.setattr(_console, "enable_vt", lambda: True)
        patch.setattr(_console.shutil, "get_terminal_size", lambda *a: os.terminal_size((160, 45)))
        patch.setattr(_console.FrameOutput, "geometry", staticmethod(lambda: (160, 45)))
        patch.setattr(_console.FrameOutput, "write", emit)
        patch.setattr(monitor, "_open_keys", lambda _: SimpleNamespace(wait=advance, close=lambda: None) if keyboard else None)
        patch.setattr(monitor, "monotonic", lambda: 28.0 + second)  # token rolls over at 32 and 92, on ordinary ticks
        patch.setattr(monitor, "sleep", advance)
        patch.setattr(monitor_read_model, "render_monitor_frame", read)
        patch.setattr(monitor, "_profile_fingerprints", fingerprints)
        patch.setattr(profile_stats, "usable_by_profile", tokens)
        patch.setattr(lead_sessions, "lead_dirs", lambda *a: [str(root / "claude")])
        patch.setattr(monitor_system.psutil, "virtual_memory", lambda: SimpleNamespace(available=8 * 2**30, total=16 * 2**30))
        patch.setattr(monitor_system.psutil, "cpu_percent", lambda **kw: 10.0)
        patch.setattr(monitor_system.shutil, "disk_usage", lambda *a: SimpleNamespace(free=100 * 2**30, total=200 * 2**30))
        patch.setattr(monitor_system.GpuWatchSampler, "sample", lambda self: {"gpu_status": "unavailable", "gpus": []})
        patch.setattr(store_select, "_main_worktree", lambda base: None)
        patch.setattr(store_select, "main_worktree_from_files", lambda base: None)
        patch.setattr(store_select, "select_store", lambda *a, **kw: record("discovery", discover, *a, **kw))
        patch.setattr(store_select, "report_missing_store", lambda *a, **kw: record("store_check", missing_store, *a, **kw))
        patch.setattr(monitor_refresh.RefreshJob, "start", lambda *a, **kw: pytest.fail("watch started a quota probe"))
        started = perf_counter_ns()
        replay.exit_code = main(["--db", str(db), "monitor", "--view", "plain", "--cycles", "0", "--no-probe"])
    return replay


@pytest.mark.parametrize("keyboard", [False, True], ids=["no-keys", "keys"])
@pytest.mark.parametrize("token_failure", [False, True], ids=["steady", "token-retry"])
def test_real_watch_replay(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, keyboard: bool, token_failure: bool):
    from peerhub.extensions.profile_stats import usable_by_profile
    from tests.communication.harness.core import compute_state_digest

    db = seed_real_watch(tmp_path)
    before = compute_state_digest(db)
    replay = replay_real_watch(monkeypatch, tmp_path, keyboard=keyboard, token_failure=token_failure)
    assert replay.exit_code == 0
    assert [second for second, _, _ in replay.redraws] == list(range(120))
    assert [second for second, kind, _ in replay.redraws if kind == "full"] == [0, 60]
    assert [second for second, kind, _ in replay.redraws if kind == "activity"] == [
        second for second in range(5, 120, 5) if second != 60
    ]
    assert all(name != "discovery" for _, name, _ in replay.operations)
    assert [second for second, name, _ in replay.operations if name == "token_aggregation"] == [
        0, 33 if token_failure else 32, 92,
    ]
    assert [second for second, name, _ in replay.operations if name == "token_failure"] == ([32] if token_failure else [])
    for name in ("store_fingerprint", "caller_fingerprint"):
        assert [second for second, op, _ in replay.operations if op == name] == list(range(120))
    assert [second for second, name, _ in replay.operations if name == "store_check"] == [0, 0, 60]
    assert [second for second, _ in replay.query_families] == list(range(0, 120, 5))
    assert all(count > 0 for _, count in replay.query_families)
    first = replay.frames[0]
    assert "C-5H" in first and "C-7D" in first and "cc.standard" in first and "cc.effort" in first
    assert "usable 24h" in first and "usable 24h" in replay.frames[33]
    assert ("usable 24h" in replay.frames[32]) is not token_failure
    rows = usable_by_profile(str(db), now=datetime.fromtimestamp(REAL_WATCH_EPOCH, timezone.utc))
    assert {row["profile"]: (row["usable"], row["tokens"]["output_tokens"]) for row in rows} == {
        "cc.standard": (8, 2000), "cc.effort": (8, 2000),
    }
    assert compute_state_digest(db) == before


@pytest.mark.parametrize("keyboard", [False, True], ids=["no-keys", "keys"])
def test_real_watch_refuses_missing_selected_store(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys, keyboard: bool):
    (tmp_path / "caller").mkdir()
    replay = replay_real_watch(monkeypatch, tmp_path, keyboard=keyboard, missing=True)
    assert replay.exit_code == 5
    assert replay.frames == [] and replay.redraws == []
    assert [(second, name) for second, name, _ in replay.operations] == [(0, "store_check")]
    assert "[store_missing]" in capsys.readouterr().err
    assert not (tmp_path / "selected" / ".peerhub" / "absent.db").exists()


def test_g11_a2_actual_continuation_and_frozen_scope_control(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """A2.3: frozen-scope continuation across read_at/active/lost changes, fresh overlap precedence, and current-scope control."""
    from copy import deepcopy
    from peerhub.cli import monitor_viewport
    from peerhub.extensions import monitor_queries, monitor_sessions
    from tests.communication.bridge_helpers import bseed
    from tests.communication.harness.bridge import BridgeHarness

    root = tmp_path / "a2-continuation" / ".peerhub"
    root.mkdir(parents=True, exist_ok=True)
    (root / "workspace.generation").write_text("g1", encoding="utf-8", newline="\n")
    harness = BridgeHarness(root)
    bseed(harness)
    now = harness.clock.now()
    # Insert 200-329 first, then 101-120, then 1-100 so the 100-row sample (rowid DESC) holds idle 1-100 only.
    older = [(f"old-{n:03}", f"ext-old-{n}", n, "LOST" if n == 200 else "ACTIVE", now - 4000) for n in range(200, 330)]
    unsampled_idle = [(f"idle-{n:03}", f"ext-idle-{n}", n, "ACTIVE", now - 10) for n in range(101, 121)]
    sampled_idle = [(f"idle-{n:03}", f"ext-idle-{n}", n, "ACTIVE", now - 10) for n in range(1, 101)]
    with harness.cs.transaction() as conn:
        conn.executemany(
            "INSERT INTO bridge_session_history(session_handle,stream_id,peer_id,runtime_kind,external_session_id,"
            "session_generation,adapter_fingerprint,binding,resumable,state,last_seen,created_at,workspace_generation) "
            "VALUES (?,'owned','b','cc',?,?,'fp','{}',1,?,?,?,?)",
            [(h, ext, gen, state, seen, seen - 1, "g1") for h, ext, gen, state, seen in (*older, *unsampled_idle, *sampled_idle)])

    def eligible_handles(read_at: float, active_handles: tuple[str, ...], lost_handles: tuple[str, ...]) -> tuple[set[str], int, int]:
        sel = monitor_queries.RetainedSelection("g1", None, None, read_at,
                                                read_at - monitor_sessions.SESSION_IDLE_SECONDS,
                                                active_handles, lost_handles)
        with closing(sqlite3.connect(harness.db_path)) as conn:
            conn.row_factory = sqlite3.Row
            collected: list[sqlite3.Row] = []
            after = None
            while True:
                batch = monitor_queries.session_rows(conn, after=after, retained=sel)
                page = batch[:monitor_queries.SESSION_PAGE_SIZE]
                collected.extend(page)
                if len(batch) <= monitor_queries.SESSION_PAGE_SIZE:
                    break
                last = page[-1]
                after = (last["stream_id"], last["peer_id"], last["session_handle"], last["session_generation"])
        return {row["session_handle"] for row in collected}, int(collected[0]["total_sessions"]), int(collected[0]["total_lost"])

    frozen_handles, frozen_total, frozen_lost = eligible_handles(now, (), ())
    assert frozen_handles == {f"old-{n:03}" for n in range(200, 330)}
    assert (frozen_total, frozen_lost) == (130, 1)

    current_handles, current_total, current_lost = eligible_handles(now + 1.0, ("idle-005",), ("idle-006",))
    assert current_handles == frozen_handles | {"idle-006"}
    assert (current_total, current_lost) == (131, 2)

    tick = 0
    views: list[monitor_viewport.ViewState] = []
    pages_seen: list[dict[str, Any]] = []
    merged_seen: list[dict[str, Any]] = []
    page_calls: list[tuple[monitor_sessions.RetainedSessionScope, str | None, frozenset[str], monitor_sessions.RetainedSessionPage]] = []
    read_frame = monitor_read_model.render_monitor_frame
    read_page = monitor_sessions.read_retained_page
    merge = monitor._with_retained_pages
    first_page_200: dict[str, Any] = {}
    saved_cursor: str | None = None
    original_source: str = ""

    def read(path, groups, **options):
        payload = read_frame(path, groups, read_at=now, **options)
        if tick == 0:
            sample = payload["groups"]["context"]["data"]["actors"]
            assert len(sample) == 100 and {a["liveness"] for a in sample} == {"idle"}
            assert {a["handle"] for a in sample} == {f"idle-{n:03}" for n in range(1, 101)}
        else:
            # Keep history unchanged; advance read_at by 1s, add distinct idle handles to active/lost,
            # and replace two sampled idle actors with fresh old-200 and previously unsampled idle-101.
            payload["_retained_session_scope"] = {
                **payload["_retained_session_scope"],
                "read_at": now + 1.0,
                "active_handles": ["idle-005"],
                "lost_handles": ["idle-006"],
            }
            actors = payload["groups"]["context"]["data"]["actors"]
            fresh_200 = {**deepcopy(first_page_200), "liveness": "idle", "state": "ACTIVE", "fresh_projection": True}
            fresh_101 = {**deepcopy(actors[0]), "id": f"{original_source}:owned:b:idle-101", "handle": "idle-101"}
            actors[0] = fresh_200
            actors[1] = fresh_101
        return payload

    def fetch(scope, cursor=None, *, shown_handles=frozenset()):
        result = read_page(scope, cursor, shown_handles=shown_handles)
        page_calls.append((scope, cursor, shown_handles, result))
        return result

    def record_merge(payload, pages):
        pages_seen.append(pages)
        out = merge(payload, pages)
        merged_seen.append(out)
        return out

    class View(monitor_viewport.ViewState):
        def __init__(self, *args, **kwargs):
            super().__init__(*args, **kwargs)
            views.append(self)

    def pause(seconds):
        nonlocal tick, saved_cursor, original_source
        view = views[0]
        if tick == 0:
            _focus_watch_row(view, "fold:retained")
            view.handle("enter")
            assert len(page_calls) == 1
            scope0, cursor0, _, page1 = page_calls[0]
            assert cursor0 is None
            assert [a["handle"] for a in page1.actors] == [f"old-{n:03}" for n in range(200, 300)]
            assert (page1.total, page1.lost) == (130, 1) and page1.next_cursor is not None
            first_page_200.update(page1.actors[0])
            saved_cursor = page1.next_cursor
            original_source = scope0.source
            tick += 1
            return []
        # Tick 1: verify fresh overlap precedence, one copy per identity, and remaining loaded actors preserved.
        merged_actors = merged_seen[-1]["groups"]["context"]["data"]["actors"]
        ids = [a["id"] for a in merged_actors]
        assert len(ids) == len(set(ids))
        actor_200 = [a for a in merged_actors if a["id"] == first_page_200["id"]]
        assert len(actor_200) == 1 and actor_200[0].get("fresh_projection") is True
        merged_handles = {a["handle"] for a in merged_actors}
        assert {f"old-{n:03}" for n in range(201, 300)} <= merged_handles and "idle-101" in merged_handles
        # Cross the next boundary via keyboard input.
        retained_rows = [row for row in view.rows if row.group == "retained" and row.kind == "row"]
        _focus_watch_row(view, retained_rows[-1].id)
        view.handle("down")
        assert len(page_calls) == 2
        scope2, cursor2, shown2, page2 = page_calls[1]
        assert scope2 == monitor_sessions.RetainedSessionScope(
            harness.db_path, read_at=now, source=original_source, active_handles=(), lost_handles=())
        assert cursor2 == saved_cursor
        assert "old-200" in shown2 and "idle-101" in shown2
        assert [a["handle"] for a in page2.actors] == [f"old-{n:03}" for n in range(300, 330)]
        assert (page2.total, page2.lost) == (130, 1) and page2.next_cursor is None
        raise KeyboardInterrupt

    terminal = acceptance.TerminalCapture((100, 20))
    terminal.install(monkeypatch)
    monkeypatch.setattr(monitor, "_open_keys", lambda _: SimpleNamespace(wait=pause, close=lambda: None))
    monkeypatch.setattr(monitor, "monotonic", lambda: tick)
    monkeypatch.setattr(monitor, "_cached_profiles", lambda *a: [])
    monkeypatch.setattr(monitor, "_lead_reader", lambda **_: ([], {}))
    monkeypatch.setattr(monitor, "_usable_rows", lambda _: [])
    monkeypatch.setattr(monitor, "_with_retained_pages", record_merge)
    monkeypatch.setattr(monitor_viewport, "ViewState", View)
    monkeypatch.setattr(monitor_read_model, "render_monitor_frame", read)
    monkeypatch.setattr(monitor_sessions, "read_retained_page", fetch)
    args = argparse.Namespace(db=harness.db_path, db_source="explicit", json=False, view="plain", cycles=0, interval=1,
                              peers=["cc"], no_probe=True, sys_dir=None, allow_agy_token_use=False)
    assert monitor._run_monitor_grouped_watch(args, ["activity", "context"], {}) == 0

    # Disposable substitution of current scope must fail cursor validation.
    current_scope = monitor_sessions.RetainedSessionScope(
        harness.db_path, read_at=now + 1.0, source=original_source,
        active_handles=("idle-005",), lost_handles=("idle-006",))
    with pytest.raises(monitor_sessions.SessionPageError):
        read_page(current_scope, saved_cursor, shown_handles=page_calls[1][2])


def test_g11_a2_reader_mismatch_raises_session_page_error(tmp_path: Path):
    """A2.4: supplying a wrong source to read_retained_page raises SessionPageError and returns no actors."""
    from peerhub.extensions import monitor_sessions
    from tests.communication.bridge_helpers import bseed
    from tests.communication.harness.bridge import BridgeHarness

    root = tmp_path / "a2-mismatch" / ".peerhub"
    root.mkdir(parents=True, exist_ok=True)
    (root / "workspace.generation").write_text("g1", encoding="utf-8", newline="\n")
    harness = BridgeHarness(root)
    bseed(harness)
    wrong = monitor_sessions.RetainedSessionScope(harness.db_path, read_at=harness.clock.now(), source="wrong-source")
    returned: list[object] = []
    with pytest.raises(monitor_sessions.SessionPageError):
        returned.extend(monitor_sessions.read_retained_page(wrong, None).actors)
    assert returned == []


@pytest.mark.parametrize(
    ("interval", "collecting", "keyboard", "expected_full", "expected_activity", "expected_preps", "expected_jobs"),
    [
        (1.0, True, True, 121, 0, 121, 1),
        (5.0, False, False, 25, 0, 121, 0),
        (60.0, True, False, 3, 22, 121, 1),
    ],
    ids=["1s-collect-kb", "5s-disabled-nokb", "60s-collect-nokb"],
)
def test_g11_a4_lightweight_counters(
    monkeypatch: pytest.MonkeyPatch,
    interval: float,
    collecting: bool,
    keyboard: bool,
    expected_full: int,
    expected_activity: int,
    expected_preps: int,
    expected_jobs: int,
):
    """A4 lightweight counters: 0..120s inclusive with zero rendering discovery and exact read/prep/sample/job counts."""
    from peerhub.cli import app, store_select
    from peerhub.extensions import monitor_system

    db = Path(__file__).resolve()
    now = 0.0
    in_render = False
    app_selections = 0
    render_selections = 0
    render_git_attempts = 0
    full_reads = 0
    activity_reads = 0
    preparations = 0
    jobs_started = 0
    job_stopped = False
    keys_closed = False
    samplers_created = 0
    watch_primed: list[bool] = []
    orig_select = store_select.select_store
    orig_prepare = monitor._human_payload
    orig_run_monitor = monitor.run_monitor

    def tracked_select(*a, **kw):
        nonlocal app_selections, render_selections
        if in_render:
            render_selections += 1
        else:
            app_selections += 1
        return orig_select(*a, **kw)

    def tracked_git(base):
        nonlocal render_git_attempts
        if in_render:
            render_git_attempts += 1
        return None

    def tracked_run_monitor(args, parser):
        nonlocal in_render
        in_render = True
        try:
            return orig_run_monitor(args, parser)
        finally:
            in_render = False

    def fake_read(path, groups, **kw):
        nonlocal full_reads, activity_reads
        assert Path(path) == db
        if groups == ["activity"]:
            activity_reads += 1
            return {"schema_version": "2.0", "status": "OK", "read_at": NOW + now, "errors": {}, "alerts": [],
                    "alert_sources": {"activity": "complete"},
                    "groups": {"activity": {"status": "OK", "data": {}}}}
        full_reads += 1
        return {"schema_version": "2.0", "status": "OK", "read_at": NOW + now, "errors": {}, "alerts": [],
                "alert_sources": {"activity": "complete"},
                "groups": {g: {"status": "OK", "data": {}} for g in groups}}

    def tracked_prepare(payload, **kw):
        nonlocal preparations
        preparations += 1
        out = orig_prepare(payload, **kw)
        assert "_nearest_store_path" not in out
        return out

    class FakeSampler:
        def __init__(self):
            nonlocal samplers_created
            samplers_created += 1

        def sample(self):
            return {"gpu_status": "unavailable", "gpus": []}

    def fake_system_group(path, *, cpu_interval=None, cpu_primed=False, gpu_sampler=None):
        assert Path(path) == db and cpu_interval is None and gpu_sampler is not None
        watch_primed.append(bool(cpu_primed))
        return {"status": "OK", "data": {}}

    class FakeJob:
        peers = ("cc",)
        backed_off = ()

        def done(self):
            return False

        def cancelled(self):
            return False

        def stop(self):
            nonlocal job_stopped
            job_stopped = True

    def start_job(args, due, **kw):
        nonlocal jobs_started
        jobs_started += 1
        return FakeJob()

    def advance(seconds: float):
        nonlocal now
        if now >= 120.0:
            raise KeyboardInterrupt
        now += seconds
        return []

    def close_keys():
        nonlocal keys_closed
        keys_closed = True

    monkeypatch.delenv("PEERHUB_DB", raising=False)
    monkeypatch.delenv("PEERHUB_MONITOR_KEY_TRACE", raising=False)
    monkeypatch.delenv("PEERHUB_MONITOR_PROBE", raising=False)
    monkeypatch.setenv("PEERHUB_GUIDE_URL", GOLDEN_GUIDE_URL)
    monkeypatch.setattr("sys.stdout.isatty", lambda: True)
    monkeypatch.setattr(_console, "_console_mode", lambda: None)
    monkeypatch.setattr(_console, "enable_vt", lambda: True)
    monkeypatch.setattr(_console.FrameOutput, "geometry", staticmethod(lambda: (120, 30)))
    monkeypatch.setattr(_console.FrameOutput, "write", lambda self, frame: True)
    monkeypatch.setattr(app, "select_store", tracked_select)
    monkeypatch.setattr(store_select, "select_store", tracked_select)
    monkeypatch.setattr(store_select, "_main_worktree", tracked_git)
    monkeypatch.setattr(store_select, "main_worktree_from_files", lambda _: None)
    monkeypatch.setattr(monitor, "run_monitor", tracked_run_monitor)
    monkeypatch.setattr(monitor, "monotonic", lambda: now)
    monkeypatch.setattr(monitor, "sleep", advance)
    monkeypatch.setattr(monitor, "_open_keys", lambda _: SimpleNamespace(wait=advance, close=close_keys) if keyboard else None)
    monkeypatch.setattr(monitor, "_profile_fingerprints", lambda _: ())
    monkeypatch.setattr(monitor, "_cached_profiles", lambda *a: [])
    monkeypatch.setattr(monitor, "_monitor_exclusions", lambda _: "")
    monkeypatch.setattr(monitor, "_usable_rows", lambda _: [])
    monkeypatch.setattr(monitor, "_lead_reader", lambda **_: ([], {}))
    monkeypatch.setattr(monitor, "_human_payload", tracked_prepare)
    monkeypatch.setattr(monitor_read_model, "render_monitor_frame", fake_read)
    monkeypatch.setattr(monitor_system, "GpuWatchSampler", FakeSampler)
    monkeypatch.setattr(monitor_system, "system_group", fake_system_group)
    monkeypatch.setattr(monitor_refresh, "required_quota_pools", lambda *a: {"cc": {"C-5H"}})
    monkeypatch.setattr(monitor_refresh, "read_quota_readings", lambda *a: [])
    monkeypatch.setattr(monitor_refresh.RefreshJob, "start", staticmethod(start_job))

    argv = ["--db", str(db), "monitor", "--cycles", "0", "--interval-seconds", str(interval), "--view", "plain"]
    if not collecting:
        argv.append("--no-probe")
    assert main(argv) == 0
    assert app_selections == 1 and render_selections == 0 and render_git_attempts == 0
    assert (full_reads, activity_reads, preparations, jobs_started) == (
        expected_full, expected_activity, expected_preps, expected_jobs)
    assert samplers_created == 1 and len(watch_primed) == 121
    assert watch_primed[0] is False and all(watch_primed[1:])
    assert job_stopped is (expected_jobs == 1)
    assert keys_closed is keyboard


@pytest.mark.parametrize(
    "case",
    [
        "kb-collect-explicit-hit",
        "kb-disabled-env-miss",
        "nokb-collect-discovered-hit",
        "nokb-disabled-explicit-miss",
        "scripted-1cycle-stored-miss",
        "redirected-1cycle-disabled-miss",
        "expanded-rich-snapshot-explicit-hit",
        "plain-snapshot-env-miss",
        "expanded-snapshot-git-fallback",
        "scripted-2cycle-disabled-miss",
    ],
)
def test_g11_a4_representative_real_renders(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys, case: str):
    """A4 representative real renders: all 10 cases prove 1 app selection, 0 rendering discovery, exact counts and notes."""
    from peerhub.cli import app, store_select
    from peerhub.extensions import monitor_system

    caller = tmp_path / "caller"
    caller.mkdir()
    store_a_dir = tmp_path / "store  a" / ".peerhub"
    store_a_dir.mkdir(parents=True)
    store_a = (store_a_dir / "core.db").resolve()
    store_a.write_bytes(b"")
    store_b_dir = tmp_path / "store  b" / ".peerhub"
    store_b_dir.mkdir(parents=True)
    store_b = (store_b_dir / "core.db").resolve()
    store_b.write_bytes(b"")

    git_main = tmp_path / "git-main"
    git_common = git_main / ".git"
    git_common.mkdir(parents=True)
    (git_main / ".peerhub").mkdir()
    git_store = (git_main / ".peerhub" / "core.db").resolve()
    git_store.write_bytes(b"")

    if case == "nokb-collect-discovered-hit":
        (caller / ".peerhub").mkdir()
        selected_db = (caller / ".peerhub" / "core.db").resolve()
        selected_db.write_bytes(b"")
    elif case == "expanded-snapshot-git-fallback":
        selected_db = git_store
    else:
        selected_db = store_a

    now = 0.0
    in_render = False
    app_selections = 0
    render_selections = 0
    app_git_calls = 0
    render_git_calls = 0
    full_reads = 0
    activity_reads = 0
    read_model_system_samples = 0
    prep_times: list[float] = []
    writes: list[str] = []
    samplers_created = 0
    watch_samples = 0
    orig_select = store_select.select_store
    orig_prepare = monitor._human_payload
    orig_run_monitor = monitor.run_monitor
    orig_subprocess_run = store_select.subprocess.run

    def tracked_select(*a, **kw):
        nonlocal app_selections, render_selections
        if in_render:
            render_selections += 1
        else:
            app_selections += 1
        return orig_select(*a, **kw)

    def tracked_subprocess_run(cmd, *a, **kw):
        nonlocal app_git_calls, render_git_calls
        if cmd and os.path.basename(cmd[0]).lower() in {"git", "git.exe"}:
            if in_render:
                render_git_calls += 1
            else:
                app_git_calls += 1
            if case == "expanded-snapshot-git-fallback":
                if "--git-common-dir" in cmd:
                    return SimpleNamespace(returncode=0, stdout=(str(git_common) + "\n").encode("utf-8"))
                if "worktree" in cmd:
                    payload = f"worktree {git_main}\0HEAD 0000\0branch refs/heads/main\0\0"
                    return SimpleNamespace(returncode=0, stdout=payload.encode("utf-8"))
            raise OSError("forced git miss")
        return orig_subprocess_run(cmd, *a, **kw)

    def tracked_run_monitor(args, parser):
        nonlocal in_render
        in_render = True
        try:
            return orig_run_monitor(args, parser)
        finally:
            in_render = False

    def fake_read(path, groups, **kw):
        nonlocal full_reads, activity_reads, read_model_system_samples
        assert Path(path).resolve() == selected_db
        if groups == ["activity"]:
            activity_reads += 1
            return {"schema_version": "2.0", "status": "OK", "read_at": NOW + now, "errors": {}, "alerts": [],
                    "alert_sources": {"activity": "complete"},
                    "groups": {"activity": {"status": "OK", "data": {}}}}
        full_reads += 1
        if kw.get("sample_system", True) and "system" in groups:
            read_model_system_samples += 1
        group_map = {g: {"status": "OK", "data": {}} for g in groups}
        if case == "expanded-rich-snapshot-explicit-hit" and "peers" in group_map:
            group_map["peers"] = {"status": "OK", "data": {"peers": [
                {"peer_id": "cc", "profile": {"name": "cc.standard", "source": "packaged"}},
            ]}}
        return {"schema_version": "2.0", "status": "OK", "read_at": NOW + now, "errors": {}, "alerts": [],
                "alert_sources": {"activity": "complete"},
                "groups": group_map}

    prepared_notes: list[str] = []

    def tracked_prepare(payload, **kw):
        prep_times.append(now)
        out = orig_prepare(payload, **kw)
        assert "_nearest_store_path" not in out
        prepared_notes.append(out["_store_note"])
        return out

    class FakeSampler:
        def __init__(self):
            nonlocal samplers_created
            samplers_created += 1

        def sample(self):
            return {"gpu_status": "unavailable", "gpus": []}

    def fake_system_group(path, *, cpu_interval=None, cpu_primed=False, gpu_sampler=None):
        nonlocal watch_samples
        assert Path(path).resolve() == selected_db and gpu_sampler is not None
        watch_samples += 1
        return {"status": "OK", "data": {}}

    class PendingJob:
        peers = ("cc",)
        backed_off = ()
        done = lambda self: False
        cancelled = lambda self: False
        stop = lambda self: None

    def advance(seconds: float):
        nonlocal now
        if case in {"kb-collect-explicit-hit", "kb-disabled-env-miss",
                    "nokb-collect-discovered-hit", "nokb-disabled-explicit-miss"} and now >= 5.0:
            raise KeyboardInterrupt
        now += seconds
        return []

    monkeypatch.chdir(caller)
    monkeypatch.delenv("PEERHUB_MONITOR_KEY_TRACE", raising=False)
    monkeypatch.delenv("PEERHUB_MONITOR_PROBE", raising=False)
    monkeypatch.delenv("PEERHUB_NO_LINKS", raising=False)
    monkeypatch.delenv("NO_COLOR", raising=False)
    monkeypatch.setenv("TERM", "xterm-256color")
    monkeypatch.setenv("WT_SESSION", "1")
    monkeypatch.setenv("PEERHUB_GUIDE_URL", GOLDEN_GUIDE_URL)
    if case in {"kb-collect-explicit-hit", "nokb-disabled-explicit-miss", "expanded-rich-snapshot-explicit-hit",
                "scripted-1cycle-stored-miss", "redirected-1cycle-disabled-miss", "scripted-2cycle-disabled-miss"}:
        monkeypatch.setenv("PEERHUB_DB", str(store_b))
    elif case in {"kb-disabled-env-miss", "plain-snapshot-env-miss"}:
        monkeypatch.setenv("PEERHUB_DB", str(store_a))
    else:
        monkeypatch.delenv("PEERHUB_DB", raising=False)

    is_tty = case not in {"redirected-1cycle-disabled-miss", "plain-snapshot-env-miss"}
    is_vt = case != "plain-snapshot-env-miss" and is_tty
    keyboard = case in {"kb-collect-explicit-hit", "kb-disabled-env-miss"}
    monkeypatch.setattr("sys.stdout.isatty", lambda: is_tty)
    monkeypatch.setattr(_console, "_console_mode", lambda: None)
    monkeypatch.setattr(_console, "enable_vt", lambda: is_vt)
    monkeypatch.setattr(_console, "use_color", lambda live, env: case == "expanded-rich-snapshot-explicit-hit")
    monkeypatch.setattr(_console.FrameOutput, "width", staticmethod(lambda: 180))
    monkeypatch.setattr(_console.FrameOutput, "geometry", staticmethod(lambda: (180, 30)))
    orig_write = _console.FrameOutput.write

    def capture_write(self, frame):
        writes.append(frame)
        return orig_write(self, frame)

    monkeypatch.setattr(_console.FrameOutput, "write", capture_write)
    monkeypatch.setattr(app, "select_store", tracked_select)
    monkeypatch.setattr(store_select, "select_store", tracked_select)
    monkeypatch.setattr(store_select.subprocess, "run", tracked_subprocess_run)
    monkeypatch.setattr(store_select, "main_worktree_from_files", lambda _: None)
    monkeypatch.setattr(monitor, "run_monitor", tracked_run_monitor)
    monkeypatch.setattr(monitor, "monotonic", lambda: now)
    monkeypatch.setattr(monitor, "sleep", advance)
    monkeypatch.setattr(monitor, "_open_keys", lambda _: SimpleNamespace(wait=advance, close=lambda: None) if keyboard else None)
    if case != "expanded-rich-snapshot-explicit-hit":
        monkeypatch.setattr(monitor, "_profile_fingerprints", lambda _: ())
        monkeypatch.setattr(monitor, "_cached_profiles", lambda *a: [])
    monkeypatch.setattr(monitor, "_monitor_exclusions", lambda _: "")
    monkeypatch.setattr(monitor, "_usable_rows", lambda _: [])
    monkeypatch.setattr(monitor, "_lead_reader", lambda **_: ([], {}))
    monkeypatch.setattr(monitor, "_human_payload", tracked_prepare)
    monkeypatch.setattr(monitor_read_model, "render_monitor_frame", fake_read)
    monkeypatch.setattr(monitor_system, "GpuWatchSampler", FakeSampler)
    monkeypatch.setattr(monitor_system, "system_group", fake_system_group)
    monkeypatch.setattr(monitor_refresh, "required_quota_pools", lambda *a: {"cc": {"C-5H"}})
    monkeypatch.setattr(monitor_refresh, "read_quota_readings", lambda *a: [])
    monkeypatch.setattr(monitor_refresh.RefreshJob, "start", staticmethod(lambda *a, **kw: PendingJob()))

    argv_by_case = {
        "kb-collect-explicit-hit": ["--db", str(store_a), "monitor", "--cycles", "0", "--interval-seconds", "60", "--view", "plain", "--expand"],
        "kb-disabled-env-miss": ["monitor", "--cycles", "0", "--interval-seconds", "60", "--no-probe", "--view", "plain"],
        "nokb-collect-discovered-hit": ["monitor", "--cycles", "0", "--interval-seconds", "60", "--view", "plain"],
        "nokb-disabled-explicit-miss": ["--db", str(store_a), "monitor", "--cycles", "0", "--interval-seconds", "60", "--no-probe", "--view", "plain", "--expand"],
        "scripted-1cycle-stored-miss": ["--db", str(store_a), "monitor", "--cycles", "1", "--view", "plain"],
        "redirected-1cycle-disabled-miss": ["--db", str(store_a), "monitor", "--cycles", "1", "--no-probe", "--view", "plain"],
        "expanded-rich-snapshot-explicit-hit": ["--db", str(store_a), "monitor", "--snapshot", "--view", "rich", "--expand"],
        "plain-snapshot-env-miss": ["monitor", "--snapshot", "--view", "plain"],
        "expanded-snapshot-git-fallback": ["monitor", "--snapshot", "--view", "plain", "--expand"],
        "scripted-2cycle-disabled-miss": ["--db", str(store_a), "monitor", "--cycles", "2", "--interval-seconds", "3", "--no-probe", "--group", "system", "--view", "plain"],
    }
    assert main(argv_by_case[case]) == 0
    captured = capsys.readouterr()
    assert app_selections == 1 and render_selections == 0 and render_git_calls == 0

    if case in {"kb-collect-explicit-hit", "kb-disabled-env-miss",
                "nokb-collect-discovered-hit", "nokb-disabled-explicit-miss"}:
        assert len(prep_times) == 6 and full_reads == 1 and activity_reads == 1
        assert samplers_created == 1 and watch_samples == 6
    elif case == "scripted-1cycle-stored-miss":
        assert len(prep_times) == 2 and full_reads == 2 and read_model_system_samples == 2 and samplers_created == 0
    elif case == "redirected-1cycle-disabled-miss":
        assert len(prep_times) == 1 and full_reads == 1 and read_model_system_samples == 1 and samplers_created == 0
    elif case == "expanded-rich-snapshot-explicit-hit":
        assert len(prep_times) == 1 and full_reads == 1
        assert "\x1b]8;id=" in captured.out and "model-defaults.toml" in captured.out
        assert prepared_notes[-1] == f"note: reading --db {store_a}; PEERHUB_DB points to {store_b} (ignored)"
        assert "PEERHUB_DB points to" in captured.out
    elif case == "plain-snapshot-env-miss":
        assert len(prep_times) == 1 and full_reads == 1 and "PEERHUB_DB points to" not in captured.out
    elif case == "expanded-snapshot-git-fallback":
        assert len(prep_times) == 1 and full_reads == 1 and app_git_calls == 2
        assert str(git_store) in captured.out
    elif case == "scripted-2cycle-disabled-miss":
        assert prep_times == [0.0, 0.0, 1.0, 2.0, 3.0]
        assert full_reads == 3 and samplers_created == 1 and watch_samples == 5


def test_g11_a4_equivalent_paths_and_geometry_controls(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys):
    """A4 controls: equivalent paths emit no override warning; host vs injected geometry isolation holds."""
    from peerhub.cli import store_select

    store_dir = tmp_path / "eq  store" / ".peerhub"
    store_dir.mkdir(parents=True)
    db = (store_dir / "core.db").resolve()
    db.write_bytes(b"")
    alt_spelling = str(store_dir / ".." / ".peerhub" / "core.db")

    monkeypatch.setenv("PEERHUB_DB", alt_spelling)
    monkeypatch.delenv("PEERHUB_MONITOR_KEY_TRACE", raising=False)
    monkeypatch.setenv("PEERHUB_GUIDE_URL", GOLDEN_GUIDE_URL)
    monkeypatch.setattr(monitor, "_profile_fingerprints", lambda _: ())
    monkeypatch.setattr(monitor, "_cached_profiles", lambda *a: [])
    monkeypatch.setattr(monitor, "_monitor_exclusions", lambda _: "")
    monkeypatch.setattr(monitor, "_usable_rows", lambda _: [])
    monkeypatch.setattr(monitor, "_lead_reader", lambda **_: ([], {}))
    monkeypatch.setattr(monitor_read_model, "render_monitor_frame", lambda *a, **kw: {
        "schema_version": "2.0", "status": "OK", "read_at": NOW, "groups": {},
    })

    # Equivalent-path control 1: snapshot
    monkeypatch.setattr("sys.stdout.isatty", lambda: False)
    monkeypatch.setattr(_console.FrameOutput, "width", staticmethod(lambda: 240))
    assert main(["--db", str(db), "monitor", "--snapshot", "--group", "capacity", "--view", "plain", "--expand"]) == 0
    snap_out = capsys.readouterr().out
    assert "PEERHUB_DB points to" not in snap_out and " ".join(str(db).split()) in " ".join(snap_out.split())

    # Equivalent-path control 2: watch
    now = 0.0
    watch_frames: list[str] = []
    orig_write = _console.FrameOutput.write

    def stop_first(seconds):
        raise KeyboardInterrupt

    monkeypatch.setattr("sys.stdout.isatty", lambda: True)
    monkeypatch.setattr(_console, "_console_mode", lambda: None)
    monkeypatch.setattr(_console, "enable_vt", lambda: False)
    monkeypatch.setattr(_console.FrameOutput, "geometry", staticmethod(lambda: (120, 24)))
    monkeypatch.setattr(_console.FrameOutput, "write", lambda self, frame: watch_frames.append(frame) or True)
    monkeypatch.setattr(monitor, "_open_keys", lambda _: None)
    monkeypatch.setattr(monitor, "monotonic", lambda: now)
    monkeypatch.setattr(monitor, "sleep", stop_first)
    assert main(["--db", str(db), "monitor", "--cycles", "0", "--no-probe", "--group", "capacity", "--view", "plain", "--expand"]) == 0
    assert watch_frames and all("PEERHUB_DB points to" not in f for f in watch_frames)

    # Geometry control 1: changing host geometry with fixed injected geometry preserves bytes.
    monkeypatch.setattr(_console.FrameOutput, "write", orig_write)
    renders = []
    for cols, lines in (("80", "12"), ("160", "40")):
        terminal = acceptance.TerminalCapture((80, 12))
        terminal.install(monkeypatch)
        monkeypatch.setenv("COLUMNS", cols)
        monkeypatch.setenv("LINES", lines)
        assert main(["--db", str(db), "monitor", "--snapshot", "--group", "capacity", "--view", "plain"]) == 0
        renders.append(terminal.stdout.getvalue())
    assert renders[0] == renders[1]

    # Geometry control 2: changing injected geometry between watch ticks triggers a clearing repaint.
    terminal = acceptance.TerminalCapture((80, 12))
    terminal.install(monkeypatch)
    ticks = 0

    def two_ticks(seconds):
        nonlocal ticks
        ticks += 1
        if ticks == 1:
            terminal.geometry = (100, 18)
            return []
        raise KeyboardInterrupt

    monkeypatch.setattr(monitor, "monotonic", lambda: float(ticks))
    monkeypatch.setattr(monitor, "sleep", two_ticks)
    assert main(["--db", str(db), "monitor", "--cycles", "0", "--no-probe", "--group", "capacity", "--view", "plain"]) == 0
    assert terminal.stdout.getvalue().count("\x1b[2J") >= 2


def test_repeated_partial_refresh_backs_off_until_a_complete_refresh():
    """#1201: a provider that keeps omitting a required window is not reprobed every 60 seconds."""
    from peerhub.cli.monitor_refresh import RefreshSchedule

    schedule = RefreshSchedule({"ag": {"quota:ag:G-5H", "quota:ag:3P-5H"}})
    partial = {"status": "OK", "observations": [_result("ag", "G-5H")]}
    now = 100.0
    waits = []
    for _ in range(5):
        schedule.update([_reading("ag", "G-5H", 0)], now)
        schedule.completed(("ag",), partial, now)
        wait = schedule.retry_in(now)
        assert schedule.due(now + wait - 1) == () and schedule.due(now + wait) == ("ag",)
        assert schedule.outcomes(now)["ag"]["reason"] == "missing_windows"
        waits.append(wait)
        now += wait
    assert waits == [60, 120, 210, 210, 210]
    # The windows a partial refresh did report are refreshed before they expire.
    assert max(waits) == monitor_refresh.PARTIAL_REFRESH_MAX_COOLDOWN_SECONDS == monitor_refresh.MONITOR_QUOTA_MAX_AGE_SECONDS
    assert all(monitor_refresh.partial_refresh_cooldown(n) <= monitor_refresh.MONITOR_QUOTA_MAX_AGE_SECONDS for n in range(40))

    # A probe failure keeps the fixed cooldown and ends the run of partial refreshes.
    schedule.completed(("ag",), {"status": "PARTIAL", "observations": [{"subject_ref": "ag", "kind": "quota", "state": "ERROR"}]}, now)
    assert schedule.retry_in(now) == monitor_refresh.QUOTA_REFRESH_COOLDOWN_SECONDS
    now += 60
    schedule.completed(("ag",), partial, now)
    assert schedule.retry_in(now) == 60

    # A complete refresh clears the backoff: the next partial one waits 60 seconds again.
    now += 60
    schedule.update([_reading("ag", "G-5H", 0), _reading("ag", "3P-5H", 0)], now)
    schedule.completed(("ag",), {"status": "OK", "observations": [_result("ag", "G-5H"), _result("ag", "3P-5H")]}, now)
    assert schedule.retry_in(now) is None and schedule.outcomes(now)["ag"]["state"] == "measured"
    schedule.completed(("ag",), partial, now)
    assert schedule.retry_in(now) == 60

    # Only a missing window backs off: a commit that is already due again keeps the 60-second retry.
    schedule = RefreshSchedule({"ag": {"quota:ag:G-5H"}})
    for _ in range(2):
        schedule.update([_reading("ag", "G-5H", monitor_refresh.MONITOR_QUOTA_MAX_AGE_SECONDS)], now)
        schedule.completed(("ag",), {"status": "OK", "observations": [_result("ag", "G-5H")]}, now)
        assert schedule.outcomes(now)["ag"]["reason"] == "stale_commit" and schedule.retry_in(now) == 60
        now += 60
