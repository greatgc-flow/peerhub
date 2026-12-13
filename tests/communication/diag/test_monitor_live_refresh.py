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
    monkeypatch.setattr(monitor_refresh, "read_quota_readings", lambda db: [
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

    lead = monitor_refresh.MONITOR_REFRESH_LEAD_SECONDS
    due = QUOTA_TTL_SECONDS - lead
    assert FreshnessPolicy().ttl_for("quota") == QUOTA_TTL_SECONDS
    assert 0 < monitor_refresh.MONITOR_PROBE_MAX_TIMEOUT_SECONDS < lead < QUOTA_TTL_SECONDS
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
    schedule.update([_reading("cc", "C-7D", 5), _reading("cx", "X-7D", due)], finish)
    assert schedule.due(finish) == ("cc", "cx")
    schedule.update([_reading("cc", "C-7D", 0), _reading("cx", "X-7D", 0)], finish)
    schedule.completed(("cc", "cx"), {"status": "PARTIAL", "observations": [
        _result("cc", "C-7D"), _result("cx", "X-7D"),
    ]}, finish)
    cooldown = monitor_refresh.QUOTA_REFRESH_COOLDOWN_SECONDS
    assert schedule.next_in(finish) == cooldown
    assert schedule.due(finish + cooldown - 1) == ()
    assert schedule.due(finish + cooldown) == ("cc",)
    assert schedule.due(finish + due) == ("cc", "cx")

    finish += due + 1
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


@pytest.mark.parametrize("second_state", [EvidenceState.ABSENT, EvidenceState.ERROR, None])
def test_job_overlaps_providers_and_commits_each_as_it_finishes(monkeypatch, second_state):
    from peerhub.cli.monitor_refresh import RefreshJob

    overlap = Barrier(2, timeout=5)
    fast_committed = Event()
    writer = get_ident()
    committed = []

    def poll(ids, instance_id, profile_id, **options):
        assert options["deadline_sec"] == monitor_refresh.MONITOR_PROBE_MAX_TIMEOUT_SECONDS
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
    required = dict.fromkeys(peers, set())
    monkeypatch.setattr(monitor_refresh, "read_quota_readings", lambda db: [])
    job = RefreshJob(args, peers, required, retry=())
    job._run(args, required, ())

    assert committed == (["cx"] if second_state is None else ["cx", "cc"])
    assert job.result is not None
    assert job.result["status"] == ("OK" if second_state == EvidenceState.ABSENT else "PARTIAL")
    assert [(item["subject_ref"], item["state"]) for item in job.result["observations"]] == (
        [("cc", second_state.value)] if second_state is not None else []) + [("cx", "ABSENT")]
    assert job.result["warnings"] == (["OSError"] if second_state is None else [])


def test_job_reports_failed_if_every_peer_fails(monkeypatch):
    from peerhub.cli.monitor_refresh import RefreshJob

    def persist(obs):
        raise OSError("commit failed")

    _stub_job_refresh(monkeypatch, lambda **kw: [], persist)
    args = argparse.Namespace(db=__file__, sys_dir=None, timeout=15)
    peers = ("cc", "cx")
    required = dict.fromkeys(peers, set())
    monkeypatch.setattr(monitor_refresh, "read_quota_readings", lambda db: [])
    job = RefreshJob(args, peers, required, retry=())
    job._run(args, required, ())

    assert job.result == {"status": "FAILED", "observations": [], "warnings": ["OSError", "OSError"]}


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
    required = dict.fromkeys(peers, set())
    monkeypatch.setattr(monitor_refresh, "read_quota_readings", lambda db: [])
    job = RefreshJob(args, peers, required, retry=())
    job._run(args, required, ())

    assert sorted(calls) == ["cc", "cx"] and peers_stopped.is_set()
    assert job.result is None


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
    monkeypatch.setattr(monitor_refresh, "read_quota_readings", lambda db: [])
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
    monkeypatch.setattr(monitor_refresh, "read_quota_readings", lambda db: (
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
    assert list(captures[0][1]) == ["cc"] and captures[0][2] == monitor_refresh.MONITOR_PROBE_MAX_TIMEOUT_SECONDS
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
    monkeypatch.setattr(monitor_refresh, "read_quota_readings", lambda db: [])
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
    monkeypatch.setattr(monitor_refresh, "read_quota_readings", lambda db: [])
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
    monkeypatch.setattr(monitor, "monotonic", lambda: 100.0)
    monkeypatch.setattr(monitor_read_model, "render_monitor_frame", lambda *a, **kw: {
        "schema_version": "2.0", "status": "OK", "read_at": NOW, "groups": {},
    })
    monkeypatch.setattr(monitor_refresh, "configured_pools", lambda *a: ["G-7D"])
    monkeypatch.setattr(monitor_refresh, "read_quota_readings", lambda *a: [])
    monkeypatch.setattr(monitor, "refresh_monitor_quota", lambda *a: {
        "status": "FAILED", "observations": [{"kind": "quota", "subject_ref": "ag", "state": "ERROR",
                                             "payload": {"reason": "quota_probe_delayed_by_load"}}],
    })
    assert main(["--db", __file__, "monitor", "--json", "--cycles", "1", "--peers", "ag",
                 "--group", "capacity"]) == 1
    initial, complete = map(json.loads, capsys.readouterr().out.splitlines())
    assert initial["snapshot"]["decision"]["quota_refresh"]["live"] is None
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
    sessions = [(f"live-{n:03}", f"external-{n}", n + 1, now - 10) for n in range(120)]
    sessions += [(f"old-{n:03}", f"external-old-{n}", 200 + n, now - 4000) for n in range(30)]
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
        telemetry = {"schema_version": 1, "scope": "session_cumulative", "source": "cc.result.usage",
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
