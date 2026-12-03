"""Orphan deadlines with local processes and no provider calls."""
import json
import os
import sqlite3
import subprocess
import sys
import time
from collections.abc import Generator
from contextlib import closing, nullcontext
from threading import Event
from types import SimpleNamespace
from typing import cast
from unittest.mock import Mock

import pytest
import psutil

from peerhub.extensions import bridge_claims, bridge_ledger, bridge_registry, bridge_schema, caller, process_tree
from peerhub.extensions.adapters import cli_runtime
from peerhub.extensions.adapters.api import CaRuntimeTarget
from peerhub.extensions.adapters.process import BoundedProcess
from peerhub.extensions.ask import ask, _read_delivery_timeouts  # pyright: ignore[reportPrivateUsage]
from peerhub.extensions.runtime_contract import RuntimeEvent


def test_windows_cli_publishes_before_launch(monkeypatch):
    calls = Mock()
    runner = calls.runner
    runner.pid = 42
    runner.job_name = "job"
    runner.deadline = 125.0
    monkeypatch.setattr(cli_runtime, "sys", SimpleNamespace(platform="win32"))
    monkeypatch.setattr(cli_runtime, "BoundedProcess", lambda *args, **kwargs: runner)
    monkeypatch.setattr(cli_runtime, "process_created", lambda pid: 123.0)
    monkeypatch.setattr(cli_runtime, "capture_process_identity", lambda pid: None)
    target = cli_runtime.CliRuntimeTarget("cc", ".", command=["fake-cc"])
    events = cast("Generator[RuntimeEvent, None, None]",
                  target.deliver_supervised(target.create_session(), SimpleNamespace(body="hi"), [], calls.publish))
    try:
        assert next(events)[0] == "started"
        assert runner.start.call_args.kwargs == {"suspended": True}
        assert calls.publish.call_args.args[0]["provider_pid"] == 42
        assert [entry[0] for entry in calls.mock_calls[:3]] == ["runner.start", "publish", "runner.release_launch"]
    finally:
        events.close()


def test_ca_publishes_before_launch(monkeypatch):
    from peerhub.extensions.adapters import api

    calls = Mock()
    runner = calls.runner
    runner.pid, runner.job_name, runner.deadline = 42, None, 125.0
    runner.wait.return_value = SimpleNamespace(timed_out=True, termination_confirmed=True)
    monkeypatch.setattr(api, "BoundedProcess", lambda *args, **kwargs: runner)
    monkeypatch.setattr(process_tree, "process_created", lambda pid: 123.0)
    monkeypatch.setattr(process_tree, "capture_process_identity", lambda pid: None)
    target = CaRuntimeTarget(".", model="claude-example", command=["fake-ant"])
    assert list(target.deliver_supervised("session", SimpleNamespace(body="hi"), [], calls.publish))[-1][0] == "timeout"
    assert runner.start.call_args.kwargs == {"suspended": True}
    assert calls.publish.call_args.args[0]["provider_pid"] == 42
    assert [entry[0] for entry in calls.mock_calls[:4]] == ["runner.start", "publish", "runner.release_launch", "runner.wait"]


def test_launch_gate_blocks_provider_until_approval():
    output = Event()
    runner = BoundedProcess([sys.executable, "-c", "import sys; print(sys.stdin.read().strip())"],
                            stdin=b"provider executed\n", cwd=".", env=os.environ, timeout_s=15,
                            on_stdout=lambda _: output.set()).start(suspended=True)
    try:
        assert not output.wait(0.25)
        process = dict(provider_pid=runner.pid, provider_created=process_tree.process_created(runner.pid),
                       provider_identity=process_tree.capture_process_identity(runner.pid),
                       provider_job=runner.job_name, deadline_monotonic=runner.deadline, limit_seconds=15)
        token = bridge_claims.ClaimToken("workspace", 1, "owner", "cx", "lane")
        bridge_ledger.arm_ask_reaper("unused.db", token, "delivery", 1, process, caller.detect_caller())
        assert not output.is_set()
        runner.release_launch()
        assert runner.wait().stdout.strip() == b"provider executed"
    finally:
        runner.cancel_launch()
        runner.abort()


def test_supervised_ask_delivers_provider_reply(tmp_path):
    provider = ("import json, sys; "
                "text = sys.stdin.read(); "
                "print(json.dumps({'type': 'item.completed', 'item': {'type': 'agent_message', 'text': text}})); "
                "print(json.dumps({'type': 'turn.completed'}))")
    runtime = cli_runtime.CliRuntimeTarget("cx", tmp_path, command=[sys.executable, "-c", provider], timeout_s=4)
    receipt = ask(tmp_path / "core.db", "cx", "question", stream_id="lane", request_id="one", runtime=runtime)
    assert receipt["status"] == "delivered", (receipt.get("error"), list(runtime.evidence))
    assert "question" in receipt["response"]


@pytest.fixture
def ledger():
    with closing(sqlite3.connect(":memory:")) as conn:
        conn.row_factory = sqlite3.Row
        for statement in (*bridge_schema._DDL, bridge_claims._DDL, *bridge_registry.DDL):  # pyright: ignore[reportPrivateUsage]
            conn.execute(statement)
        conn.execute("INSERT INTO bridge_claims VALUES ('s','cx','owner',1,200,60,'workspace')")
        conn.execute("INSERT INTO bridge_deliveries (delivery_id,seq,stream_id,peer_id,record_id,record_position,"
                     "attempt,certainty,claim_generation,acked) VALUES ('d',1,'s','cx','r',1,1,'NOT_STARTED',1,0)")
        conn.execute("UPDATE bridge_deliveries SET certainty='STARTED'")
        conn.execute("INSERT INTO bridge_invocations (delivery_id,invocation_no,stream_id,peer_id,claim_generation) "
                     "VALUES ('d',1,'s','cx',1)")
        evidence = {"about_to_invoke": {"invocation_no": 1, "caller": {}},
                    "launch_reserved": {"invocation_no": 1, "provider_pid": 42, "provider_created": 123.0,
                                        "deadline_monotonic": 50.0, "limit_seconds": 5}}
        conn.executemany("INSERT INTO bridge_evidence (delivery_id,stream_id,peer_id,kind,certainty,detail) "
                         "VALUES ('d','s','cx',?,'NOT_STARTED',?)",
                         [(kind, json.dumps(detail)) for kind, detail in evidence.items()])
        conn.commit()
        yield conn


@pytest.mark.parametrize("mode", ["timeout", "natural", "natural_after_intent", "crash_after_signal", "unverified", "renewed"])
def test_orphan_sweep_fences_and_records_observed_outcome(ledger, monkeypatch, mode):
    tree = Mock()
    tree.active.return_value = mode != "natural"
    if mode == "unverified":
        tree.active.side_effect = OSError("identity inaccessible")
    monkeypatch.setattr(bridge_ledger, "claim_wrapper_alive", lambda *_args, **_kwargs: False)
    monkeypatch.setattr(bridge_ledger.DeadlineLaunch, "tree", lambda _: nullcontext(tree))
    clock = Mock(return_value=49)
    monkeypatch.setattr(bridge_ledger.time, "monotonic", clock)
    bridge = bridge_ledger.BridgeLedger

    def candidates():
        return bridge.orphan_deadlines(bridge.claim_activity(ledger, "workspace", 100, include_expired=True).fetchall())

    if mode == "renewed":
        stale = candidates()
        ledger.execute("UPDATE bridge_claims SET expires_at=300")
        assert bridge.sweep_deadlines(ledger, "workspace", 100, stale) == (0, False)
    elif mode == "unverified":
        assert bridge.sweep_deadlines(ledger, "workspace", 100, candidates()) == (0, False)
    elif mode in ("natural", "natural_after_intent", "crash_after_signal"):
        if mode != "natural":
            clock.return_value = 50
            assert bridge.sweep_deadlines(ledger, "workspace", 100, candidates()) == (0, True)
            ledger.commit()
            if mode == "crash_after_signal":
                def crash():
                    tree.active.return_value = False
                    raise RuntimeError("crashed before recording the signal")

                tree.terminate.side_effect = crash
                with pytest.raises(RuntimeError):
                    bridge.sweep_deadlines(ledger, "workspace", 100, candidates())
                ledger.rollback()
            else:
                tree.active.return_value = False
        assert bridge.sweep_deadlines(ledger, "workspace", 100, candidates()) == (1, False)
        assert tree.terminate.call_count == int(mode == "crash_after_signal")
        evidence = ledger.execute("SELECT kind FROM bridge_evidence ORDER BY seq DESC").fetchone()[0]
        if mode == "natural":
            assert evidence == "processes_dead"
        else:
            assert evidence == "runtime_timeout"
            assert _read_delivery_timeouts(ledger, "d")["timeout_event"]["signal_attribution"] == "unknown"
    else:
        assert bridge.sweep_deadlines(ledger, "workspace", 100, candidates()) == (0, False)
        clock.return_value = 50
        assert bridge.sweep_deadlines(ledger, "workspace", 100, candidates()) == (0, True)
        tree.terminate.assert_not_called()
        ledger.commit()
        assert bridge.sweep_deadlines(ledger, "workspace", 100, candidates()) == (0, True)
        tree.terminate.assert_called_once()
        assert ledger.execute("SELECT expires_at FROM bridge_claims").fetchone()[0] == 200
        tree.active.return_value = False
        assert bridge.sweep_deadlines(ledger, "workspace", 100, candidates()) == (1, False)
        assert _read_delivery_timeouts(ledger, "d")["timeout_event"] == {
            "kind": "total", "limit_seconds": 5, "termination_confirmed": True, "signal_attribution": "confirmed"}
        assert ledger.execute("SELECT expires_at FROM bridge_claims").fetchone()[0] == 100
        assert not candidates()
    assert tuple(ledger.execute("SELECT certainty,acked,result_json FROM bridge_deliveries").fetchone()) == ("STARTED", 0, None)


@pytest.mark.parametrize("sweep", [False, True])
def test_killed_ask_deadline_survives_caller_or_reaper(tmp_path, sweep):
    db = tmp_path / "core.db"
    ready = tmp_path / "provider.ready"
    descendant = "from pathlib import Path; import sys, time; Path(sys.argv[1]).touch(); time.sleep(30)"
    provider = f"import subprocess, sys; subprocess.Popen([sys.executable, '-c', {descendant!r}, sys.argv[1]])"
    program = (
        "import sys\n"
        "from peerhub.extensions.adapters import CliRuntimeTarget\n"
        "from peerhub.extensions.ask import ask\n"
        f"runtime = CliRuntimeTarget('cx', '.', command=[sys.executable, '-c', {provider!r}, sys.argv[2]], timeout_s=5)\n"
        "ask(sys.argv[1], 'cx', 'question', stream_id='lane', request_id='one', runtime=runtime)\n"
    )
    child = subprocess.Popen([sys.executable, "-c", program, str(db), str(ready)])
    launch = None
    wrapper = None
    try:
        until = time.monotonic() + 10
        while time.monotonic() < until:
            if child.poll() is not None:
                pytest.fail(f"ask stopped before starting its provider (exit {child.returncode})")
            if ready.is_file() and db.is_file():
                try:
                    with closing(sqlite3.connect(db)) as conn:
                        row = conn.execute("SELECT launch.detail, json_extract(marker.detail, '$.caller.ask_pid') "
                                           "FROM bridge_evidence launch JOIN bridge_evidence marker USING (delivery_id) "
                                           "WHERE launch.kind='launch_reserved' AND marker.kind='about_to_invoke' AND EXISTS "
                                           "(SELECT 1 FROM bridge_evidence WHERE kind='started')").fetchone()
                    if row is not None:
                        launch = bridge_ledger.DeadlineLaunch.read(row[0])
                        wrapper = psutil.Process(row[1])
                        break
                except sqlite3.OperationalError:
                    pass
            time.sleep(0.05)
        assert launch is not None and wrapper is not None
        if sweep:
            reapers = [process for process in wrapper.children(recursive=True)
                       if any("import run_ask_reaper;" in arg for arg in process.cmdline())]
            assert reapers
            for reaper in reversed(reapers):
                try:
                    reaper.kill()
                    reaper.wait(timeout=5)
                except psutil.NoSuchProcess:
                    pass
        wrapper.kill()
        wrapper.wait(timeout=5)
        child.wait(timeout=5)
        with launch.tree() as tree:
            assert tree is not None and tree.active()
        until = launch.deadline + 10
        while time.monotonic() < until:
            if sweep:
                bridge_ledger.reap_dead_asks(db)
            with closing(sqlite3.connect(db)) as conn:
                row = conn.execute("SELECT detail FROM bridge_evidence WHERE kind='runtime_timeout'").fetchone()
                if row is not None:
                    result = json.loads(row[0])
                    assert result["orphan_deadline"] is True
                    assert result["timeout_kind"] == "total" and result["termination_confirmed"] is True
                    assert conn.execute("SELECT expires_at FROM bridge_claims").fetchone()[0] <= time.time()
                    break
            time.sleep(0.05)
        else:
            pytest.fail("the orphan deadline did not settle")
    finally:
        if wrapper is not None and wrapper.is_running():
            wrapper.kill()
            wrapper.wait(timeout=5)
        if child.poll() is None:
            child.kill()
            child.wait(timeout=5)
        if launch is not None:
            with launch.tree() as tree:
                if tree is not None and tree.active():
                    tree.terminate()
