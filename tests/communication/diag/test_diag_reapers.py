"""`diag running` REAPERS (#1140 proposal 4, display only): reapers are shown, never excluded from a job check."""
import json
import subprocess
import sys
import time
import uuid
from contextlib import closing
from pathlib import Path
from types import SimpleNamespace

import pytest

from peerhub.core.helper_python import helper_python
from peerhub.extensions import diag_reapers
from peerhub.extensions.diag_running import format_running, running_report
from tests.communication.diag.test_diag_running import NOW, add, db  # noqa: F401  (db is a fixture)

pytestmark = [pytest.mark.integration, pytest.mark.diag]

REAPER_CODE = "from peerhub.extensions.bridge_ledger import run_ask_reaper; run_ask_reaper()"


def reaper_args(db_path, *, delivery="d1", stream="s1", peer="cx", invocation=1, job=None, deadline_in=100.0):
    generation = Path(db_path).parent.joinpath("workspace.generation").read_text(encoding="utf-8")
    launch = {"provider_pid": 4242, "deadline_monotonic": time.monotonic() + deadline_in, "limit_seconds": 100}
    if job is not None:
        launch["provider_job"] = job
    return [str(Path(db_path).resolve()), generation, stream, peer, delivery, str(invocation), json.dumps(launch),
            json.dumps({"v": 1})]


def test_reaper_binding_parses_the_armed_argv_and_ignores_other_processes(tmp_path):
    args = ["C:/ws/core.db", "gen", "s1", "cx", "d1", "2", "{}", "{}"]
    argv = helper_python(REAPER_CODE, *args)  # the argv arm_ask_reaper spawns
    assert diag_reapers.reaper_binding(argv) == ("C:/ws/core.db", "gen", "s1", "cx", "d1", 2, "{}")
    assert diag_reapers.reaper_binding(helper_python("print(1)", *args)) is None
    assert diag_reapers.reaper_binding(argv[:-1]) is None  # a different arity is not a reaper argv
    assert diag_reapers.reaper_binding([sys.executable, "-m", "peerhub", "diag", "running"]) is None


def fake_proc(pid, ppid, argv, *, name="python.exe", created=NOW - 30.0):
    return SimpleNamespace(pid=pid, info={"name": name}, cmdline=lambda: argv, ppid=lambda: ppid, create_time=lambda: created)


def test_redirector_child_is_collapsed_and_other_stores_and_peers_are_skipped(db, monkeypatch):
    import psutil

    argv = [sys.executable, "-c", REAPER_CODE, "dirs", *reaper_args(db)]
    other_store = [sys.executable, "-c", REAPER_CODE, "dirs", *reaper_args(db)]
    other_store[4] = str(Path(db).parent / "other.db")
    procs = [fake_proc(10, 1, argv), fake_proc(11, 10, argv), fake_proc(12, 1, other_store),
             fake_proc(13, 1, [sys.executable, "-c", REAPER_CODE, "dirs", *reaper_args(db, peer="ag", stream="s9")]),
             fake_proc(14, 1, argv, name="codex.exe")]
    monkeypatch.setattr(psutil, "process_iter", lambda attrs=None: iter(procs))
    monkeypatch.setattr(diag_reapers, "process_in_any_job", lambda pid: None)
    rep = running_report(db, read_at=NOW, include_reapers=True)
    assert [(r["pid"], r["peer_id"]) for r in rep["reapers"]] == [(10, "cx"), (13, "ag")]
    assert rep["reapers_error"] is None
    assert [r["pid"] for r in running_report(db, read_at=NOW, peer="ag", include_reapers=True)["reapers"]] == [13]


def test_failed_scan_is_reapers_error_and_leaves_status_rows_and_claims(db, monkeypatch):
    import psutil

    add(db, 1)

    def broken(attrs=None):
        raise psutil.AccessDenied(0)

    monkeypatch.setattr(psutil, "process_iter", broken)
    rep = running_report(db, read_at=NOW, include_reapers=True)
    base = running_report(db, read_at=NOW)
    assert rep["reapers"] == [] and rep["reapers_error"].startswith("AccessDenied")
    assert (rep["status"], rep["rows"], rep["claims"], rep["error"]) == (base["status"], base["rows"], base["claims"], base["error"])
    assert "REAPERS unreadable" in format_running(rep) and "reapers unknown, not none" in format_running(rep)


def test_default_report_does_not_scan_processes(db, monkeypatch):
    monkeypatch.setattr(diag_reapers, "scan_reapers", lambda *a, **k: pytest.fail("sample_load must not scan"))
    rep = running_report(db, read_at=NOW)
    assert "reapers" not in rep and "reapers_error" not in rep


def spawn_reaper(db_path, **kw):
    # A process whose argv is a reaper's; it only sleeps (base interpreter: no venv redirector child).
    python = getattr(sys, "_base_executable", None) or sys.executable
    code = "import time; time.sleep(120); " + REAPER_CODE
    return subprocess.Popen([python, "-I", "-S", "-B", "-c", code, "[]", *reaper_args(db_path, **kw)],
                            stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


def wait_reapers(db_path, **kw):
    end = time.monotonic() + 15
    while True:
        rep = running_report(db_path, read_at=NOW, include_reapers=True, **kw)
        if rep["reapers"] or time.monotonic() > end:
            return rep
        time.sleep(0.2)


def test_live_reaper_of_a_settled_delivery_is_shown_as_not_a_provider(db):
    proc = spawn_reaper(db, delivery="d7", stream="s7")
    try:
        rep = wait_reapers(db)
    finally:
        proc.kill()
        proc.wait(timeout=10)
    [reaper] = rep["reapers"]
    assert (reaper["pid"], reaper["delivery_id"], reaper["invocation_no"]) == (proc.pid, "d7", 1)
    assert reaper["delivery_running"] is False and reaper["in_ask_job"] is None
    assert 100 < reaper["latest_exit_in_s"] <= 160 and reaper["age_s"] >= 0
    assert reaper["in_job"] is None if sys.platform != "win32" else reaper["in_job"] in (True, False)
    text = format_running(rep)
    assert "REAPERS: orphan-deadline observers, not providers" in text
    assert f"pid={proc.pid} cx s7 delivery=d7 invocation=1" in text and "delivery settled or lease ended" in text
    assert text.splitlines()[-1] == "(no running rows)"
    json.dumps(rep)


def test_reaper_inside_an_ask_job_is_named_and_the_job_still_reads_active(db):
    from peerhub.extensions.win_job import Job, open_ask_job, process_in_any_job

    name = f"Local\\PeerHubAsk-{uuid.uuid4().hex}"
    add(db, 1, evidence_rows=[("session_call", "STARTED", json.dumps({"started_at": NOW - 30.0})),
                              ("started", "STARTED", json.dumps({"provider_job": name}))])
    proc = spawn_reaper(db, delivery="d9", stream="s9", job=name)
    if sys.platform != "win32":  # no Job Objects: membership is unknown, never guessed
        try:
            [reaper] = wait_reapers(db)["reapers"]
            assert reaper["in_job"] is None and reaper["in_ask_job"] is None and process_in_any_job(proc.pid) is None
        finally:
            proc.kill()
            proc.wait(timeout=10)
        return
    job = Job(int(proc._handle), name=name)  # pyright: ignore[reportAttributeAccessIssue]
    try:
        rep = wait_reapers(db)
        [reaper] = rep["reapers"]
        assert reaper["in_ask_job"] == "d1" and reaper["in_job"] is True and reaper["delivery_running"] is False
        assert process_in_any_job(proc.pid) is True
        with closing(open_ask_job(name)) as observed:
            assert observed.contains(proc.pid) is True
            assert observed.active() is True  # display only: the job-empty verdict still counts the reaper
        text = format_running(rep)
        assert "in the job of d1: keeps that ask's job non-empty until it exits" in text
    finally:
        job.terminate_and_close()
        proc.wait(timeout=10)
