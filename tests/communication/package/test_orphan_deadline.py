"""Orphan deadlines with local processes and no provider calls."""
import json
import os
import sqlite3
import subprocess
import sys
import time
from collections.abc import Generator
from contextlib import closing, nullcontext
from pathlib import Path
from threading import Event
from types import SimpleNamespace
from typing import cast
from unittest.mock import Mock

import pytest
import psutil

from peerhub.extensions import bridge_claims, bridge_ledger, bridge_registry, bridge_schema, caller, liveness, process_tree, win_job
from peerhub.extensions.adapters import cli_runtime
from peerhub.extensions.adapters.api import CaRuntimeTarget
from peerhub.extensions.adapters.process import BoundedProcess
from peerhub.extensions.ask import ask, _read_delivery_timeouts  # pyright: ignore[reportPrivateUsage]
from peerhub.extensions.runtime_contract import RuntimeEvent
from tests.communication.helpers import git_worktree

JOB_NAME = r"Local\PeerHubAsk-0123456789abcdef0123456789abcdef"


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


_PRODUCTION_READY_SECONDS = bridge_ledger._REAPER_READY_SECONDS  # pyright: ignore[reportPrivateUsage]  # read at import, before any fixture


@pytest.mark.parametrize("staged", [False, True] if sys.platform == "win32" else [False])
def test_launch_gate_blocks_provider_until_approval(staged):
    output = Event()
    runner = BoundedProcess([sys.executable, "-c", "import sys; print(sys.stdin.read().strip())"],
                            stdin=b"provider executed\n", cwd=".", env=os.environ, timeout_s=15,
                            on_stdout=lambda _: output.set()).start(suspended=True, contain_tree=staged)
    try:
        assert not output.wait(0.25)
        process = dict(provider_pid=runner.pid, provider_created=process_tree.process_created(runner.pid),
                       provider_identity=process_tree.capture_process_identity(runner.pid),
                       provider_job=runner.job_name, deadline_monotonic=runner.deadline, limit_seconds=15)
        token = bridge_claims.ClaimToken("workspace", 1, "owner", "cx", "lane")
        bridge_ledger.arm_ask_reaper("unused.db", token, "delivery", 1, process, caller.detect_caller())
        assert not output.is_set()
        if staged:
            runner.prepare_launch()
            assert not output.wait(0.25)
        runner.release_launch()
        assert runner.wait().stdout.strip() == b"provider executed"
    finally:
        runner.cancel_launch()
        runner.abort()


def test_ask_fails_closed_when_the_reaper_is_not_ready_in_time(monkeypatch):
    # #1241: a helper that cannot say "ready" within the bound refuses the launch; the bound is long, not removed.
    assert 5.0 <= _PRODUCTION_READY_SECONDS < 120.0  # the conftest fixture hides the real bound inside the test
    monkeypatch.setattr(bridge_ledger, "_REAPER_READY_SECONDS", 0.001)  # no interpreter starts this fast
    token = bridge_claims.ClaimToken("workspace", 1, "owner", "cx", "lane")
    with pytest.raises(OSError, match="did not become ready"):
        bridge_ledger.arm_ask_reaper("unused.db", token, "delivery", 1, {}, caller.detect_caller())


def test_ask_reaper_ignores_peerhub_package_in_caller_cwd(tmp_path, monkeypatch):
    # #1131: an ask started inside a PeerHub checkout must not import that checkout or write bytecode into it.
    marker = tmp_path / "decoy-imported"
    decoy = tmp_path / "workspace" / "peerhub"
    (decoy / "extensions").mkdir(parents=True)
    (decoy / "__init__.py").write_text(f"open({str(marker)!r}, 'w').close()\n", encoding="utf-8")
    (decoy / "extensions" / "__init__.py").write_text("", encoding="utf-8")
    (decoy / "extensions" / "bridge_ledger.py").write_text("def run_ask_reaper():\n    print('ready')\n",
                                                           encoding="utf-8")
    monkeypatch.chdir(decoy.parent)
    # The decoy also comes first on PYTHONPATH, ahead of the real root; -E ignores both.
    monkeypatch.setenv("PYTHONPATH", os.pathsep.join([str(decoy.parent),
                                                      str(Path(bridge_ledger.__file__).resolve().parents[2])]))
    token = bridge_claims.ClaimToken("workspace", 1, "owner", "cx", "lane")
    with pytest.raises(OSError, match="could not verify"):  # the real reaper refuses an unreadable launch
        bridge_ledger.arm_ask_reaper("unused.db", token, "delivery", 1, {}, caller.detect_caller())
    assert not marker.exists()
    assert sorted(path.name for path in decoy.rglob("*")) == ["__init__.py", "__init__.py", "bridge_ledger.py",
                                                             "extensions"]


def test_supervised_ask_delivers_provider_reply(tmp_path):
    provider = ("import json, sys; "
                "text = sys.stdin.read(); "
                "print(json.dumps({'type': 'item.completed', 'item': {'type': 'agent_message', 'text': text}})); "
                "print(json.dumps({'type': 'turn.completed'}))")
    workspace = git_worktree(tmp_path / "workspace")
    runtime = cli_runtime.CliRuntimeTarget("cx", workspace, command=[sys.executable, "-c", provider], timeout_s=4)
    receipt = ask(tmp_path / "core.db", "cx", "question", stream_id="lane", request_id="one", runtime=runtime)
    assert receipt["status"] == "delivered", (receipt.get("error"), list(runtime.evidence))
    assert "question" in receipt["response"]


@pytest.fixture
def ledger(request):
    with closing(sqlite3.connect(":memory:")) as conn:
        conn.row_factory = sqlite3.Row
        for statement in (*bridge_schema._DDL, bridge_claims._DDL, *bridge_registry.DDL):  # pyright: ignore[reportPrivateUsage]
            conn.execute(statement)
        conn.execute("INSERT INTO bridge_claims VALUES ('s','cx','owner',1,200,60,'workspace')")
        conn.execute("INSERT INTO bridge_deliveries (delivery_id,seq,stream_id,peer_id,record_id,record_position,"
                     "attempt,certainty,claim_generation,acked) VALUES ('d',1,'s','cx','r',1,1,'NOT_STARTED',1,0)")
        if getattr(request, "param", "STARTED") == "STARTED":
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

    def sweep(rows):
        with bridge_ledger.DeadlineWitnesses() as witnesses:
            released, pending = bridge.sweep_deadlines(ledger, "workspace", 100, rows, witnesses)
            return released, bool(pending)

    if mode == "renewed":
        stale = candidates()
        ledger.execute("UPDATE bridge_claims SET expires_at=300")
        assert sweep(stale) == (0, False)
    elif mode == "unverified":
        assert sweep(candidates()) == (0, False)
    elif mode in ("natural", "natural_after_intent", "crash_after_signal"):
        if mode != "natural":
            clock.return_value = 50
            assert sweep(candidates()) == (0, True)
            ledger.commit()
            if mode == "crash_after_signal":
                def crash():
                    tree.active.return_value = False
                    raise RuntimeError("crashed before recording the signal")

                tree.terminate.side_effect = crash
                with pytest.raises(RuntimeError):
                    sweep(candidates())
                ledger.rollback()
            else:
                tree.active.return_value = False
        assert sweep(candidates()) == (1, False)
        assert tree.terminate.call_count == int(mode == "crash_after_signal")
        evidence = ledger.execute("SELECT kind FROM bridge_evidence ORDER BY seq DESC").fetchone()[0]
        if mode == "natural":
            assert evidence == "processes_dead"
        else:
            assert evidence == "runtime_timeout"
            assert _read_delivery_timeouts(ledger, "d")["timeout_event"]["signal_attribution"] == "unknown"
    else:
        assert sweep(candidates()) == (0, False)
        clock.return_value = 50
        assert sweep(candidates()) == (0, True)
        tree.terminate.assert_not_called()
        ledger.commit()
        assert sweep(candidates()) == (0, True)
        tree.terminate.assert_called_once()
        assert ledger.execute("SELECT expires_at FROM bridge_claims").fetchone()[0] == 200
        tree.active.return_value = False
        assert sweep(candidates()) == (1, False)
        assert _read_delivery_timeouts(ledger, "d")["timeout_event"] == {
            "kind": "total", "limit_seconds": 5, "termination_confirmed": True, "signal_attribution": "confirmed"}
        assert ledger.execute("SELECT expires_at FROM bridge_claims").fetchone()[0] == 100
        assert not candidates()
    assert tuple(ledger.execute("SELECT certainty,acked,result_json FROM bridge_deliveries").fetchone()) == ("STARTED", 0, None)


def test_liveness_missing_job_is_unknown(monkeypatch):
    wrapper = {"v": 1, "host": "local", "ns": "session", "ask_pid": 42, "ask_created": 123.0}
    opens = Mock(return_value=None)
    monkeypatch.setattr(liveness, "open_ask_job", opens)
    assert liveness.ask_process_state(json.dumps(wrapper), json.dumps({"provider_job": JOB_NAME}),
                                      this_host="local", this_ns="session", process_info=lambda _: None) is None
    opens.assert_called_once_with(JOB_NAME)


@pytest.mark.parametrize("reader", ["inactive_claims", "dead_ask_candidates"])
def test_malformed_named_reservation_cannot_fall_back_to_pid(ledger, monkeypatch, reader):
    with ledger:
        ledger.executemany("INSERT INTO bridge_evidence (delivery_id,stream_id,peer_id,kind,certainty,detail) "
                           "VALUES ('d','s','cx',?,'STARTED',?)", [
                               ("launch_reserved", json.dumps({"invocation_no": 1, "provider_job": JOB_NAME})),
                               ("started", json.dumps({"invocation_no": 1, "provider_pid": 42, "provider_created": 123.0})),
                           ])
    bridge = bridge_ledger.BridgeLedger
    rows = bridge.claim_activity(ledger, "workspace", 100).fetchall()
    assert len(rows) == 1
    assert json.loads(rows[0]["launch_detail"])["provider_job"] == JOB_NAME
    assert json.loads(rows[0]["provider_detail"])["provider_pid"] == 42
    assert "provider_job" not in json.loads(rows[0]["provider_detail"])
    death_probe = Mock(return_value=liveness.PROCESSES_DEAD)
    monkeypatch.setattr(bridge_ledger, "ask_process_state", death_probe)
    if reader == "inactive_claims":
        assert not bridge.inactive_claims(rows)
    else:
        assert not bridge.dead_ask_candidates(rows, 100)
    death_probe.assert_not_called()


@pytest.mark.parametrize("wrapper_created", [None, 123.0], ids=["missing_creation", "alive"])
def test_zero_members_without_verified_wrapper_death_holds(ledger, monkeypatch, wrapper_created):
    wrapper = {"v": 1, "host": caller.host_id(), "ns": caller.pid_namespace(), "ask_pid": 42, "ask_created": wrapper_created}
    with ledger:
        ledger.execute("INSERT INTO bridge_evidence (delivery_id,stream_id,peer_id,kind,certainty,detail) "
                       "VALUES ('d','s','cx','about_to_invoke','STARTED',?)", (json.dumps({"invocation_no": 1, "caller": wrapper}),))
        ledger.execute("INSERT INTO bridge_evidence (delivery_id,stream_id,peer_id,kind,certainty,detail) "
                       "VALUES ('d','s','cx','launch_reserved','STARTED',?)", (json.dumps({"invocation_no": 1, "provider_pid": 43,
                       "provider_job": JOB_NAME, "deadline_monotonic": 50, "limit_seconds": 5}),))
    monkeypatch.setattr(process_tree, "process_created", lambda _: 123.0)
    tree = Mock()
    tree.active.return_value = False
    monkeypatch.setattr(bridge_ledger.DeadlineLaunch, "tree", lambda _: nullcontext(tree))
    bridge = bridge_ledger.BridgeLedger
    rows = bridge.claim_activity(ledger, "workspace", 100, include_expired=True).fetchall()
    assert not bridge.orphan_deadlines(rows)
    assert not bridge.dead_ask_candidates(rows, 100)
    tree.active.assert_not_called()
    tree.terminate.assert_not_called()


@pytest.fixture
def native_gate():
    output, ready = bytearray(), Event()

    def capture(chunk: bytes) -> None:
        output.extend(chunk)
        if b"\n" in output:
            ready.set()

    provider = ("import os, subprocess, sys, time; "
                "p = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(60)'], "
                "stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL); "
                "print(os.getpid(), p.pid, flush=True); time.sleep(60)")
    runner = BoundedProcess([sys.executable, "-c", provider], stdin=None, cwd=".", env=os.environ,
                            timeout_s=30, on_stdout=capture).start(suspended=True)
    descendants: list[psutil.Process] = []
    try:
        runner.release_launch()
        assert ready.wait(5)
        worker, child = map(int, output.splitlines()[0].split())
        descendants = [psutil.Process(worker), psutil.Process(child)]
        assert runner.job_name is not None and runner.pid is not None
        runner._close_job()  # pyright: ignore[reportPrivateUsage]  # Model the launcher dropping its creator handle.
        yield runner.job_name, psutil.Process(runner.pid), *descendants
    finally:
        for process in reversed(descendants):
            try:
                process.kill()
                process.wait(timeout=5)
            except psutil.NoSuchProcess:
                pass
        runner.abort()


@pytest.mark.skipif(sys.platform != "win32", reason="native Windows Job Objects")
def test_gate_alive_keeps_name_openable(native_gate):
    name, gate, _, child = native_gate
    witness = win_job.open_ask_job(name)
    assert witness is not None
    with closing(witness):
        assert bridge_ledger.DeadlineLaunch(42, None, None, name, 50, 5).verdict(witness) == "active"
        assert gate.is_running() and child.is_running()


@pytest.mark.skipif(sys.platform != "win32", reason="native Windows Job Objects")
def test_missing_job_live_grandchild_holds_claim(native_gate, ledger, monkeypatch):
    import _winapi

    name, gate, provider, child = native_gate
    handle = _winapi.OpenProcess(0x00100000, False, child.pid)  # SYNCHRONIZE keeps this process identity observable.
    try:
        gate.kill()
        gate.wait(timeout=5)
        provider.kill()
        provider.wait(timeout=5)
        with pytest.raises(OSError) as missing:
            with closing(win_job.Job(name=name)):
                pass
        assert missing.value.winerror == 2
        assert _winapi.WaitForSingleObject(handle, 0) == _winapi.WAIT_TIMEOUT
        with ledger:
            ledger.execute("INSERT INTO bridge_evidence (delivery_id,stream_id,peer_id,kind,certainty,detail) "
                           "VALUES ('d','s','cx','launch_reserved','STARTED',?)", (json.dumps({"invocation_no": 1, "provider_pid": provider.pid,
                           "provider_job": name, "deadline_monotonic": 50, "limit_seconds": 5}),))
        monkeypatch.setattr(bridge_ledger, "claim_wrapper_alive", Mock(return_value=False))
        bridge = bridge_ledger.BridgeLedger
        rows = bridge.claim_activity(ledger, "workspace", 100, include_expired=True).fetchall()
        with bridge_ledger.DeadlineWitnesses() as witnesses:
            assert bridge.sweep_deadlines(ledger, "workspace", 100, bridge.orphan_deadlines(rows), witnesses) == (0, set())
        assert ledger.execute("SELECT expires_at FROM bridge_claims").fetchone()[0] == 200
        assert ledger.execute("SELECT count(*) FROM bridge_evidence WHERE kind='processes_dead'").fetchone()[0] == 0
    finally:
        _winapi.CloseHandle(handle)


@pytest.mark.skipif(sys.platform != "win32", reason="native Windows Job Objects")
def test_zero_member_query_handle_cannot_assign():
    import ctypes
    from ctypes import wintypes
    from uuid import uuid4

    name = f"Local\\PeerHubAsk-{uuid4().hex}"
    command = [sys.executable, "-c", "import time; time.sleep(60)"]
    children: list[subprocess.Popen[bytes]] = []
    try:
        for _ in range(2):
            children.append(subprocess.Popen(command, creationflags=subprocess.CREATE_NO_WINDOW))
        first, second = children
        with closing(win_job.Job(int(getattr(first, "_handle")), name=name)):
            witness = win_job.open_ask_job(name)
            assert witness is not None
        with closing(witness):
            first.kill()
            first.wait(timeout=5)
            deadline = time.monotonic() + 5  # job accounting can lag process exit
            while witness.active() and time.monotonic() < deadline:
                time.sleep(0.05)
            assert not witness.active()
            assign = ctypes.WinDLL("kernel32", use_last_error=True).AssignProcessToJobObject
            assign.argtypes = [wintypes.HANDLE, wintypes.HANDLE]
            assign.restype = wintypes.BOOL
            second_handle = int(getattr(second, "_handle"))
            assert not assign(witness._handle, second_handle)  # pyright: ignore[reportPrivateUsage]
            assert ctypes.get_last_error() == 5
            with closing(win_job.Job(second_handle)) as control:
                assert control.active()
                for _ in range(3):
                    assert not witness.active()
    finally:
        for process in children:
            if process.poll() is None:
                process.kill()
            process.wait(timeout=5)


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
        "from peerhub.extensions.adapters import cx\n"
        # R-cx-workspace-cwd: the conftest stub does not reach this child; the fake provider cannot answer the probe.
        "cx._sandbox_cwd = lambda base, workspace, *args: workspace\n"
        # Writable: a contained read-only job dies with its caller. A non-Git workspace keeps the pre-launch snapshot cheap.
        f"runtime = CliRuntimeTarget('cx', sys.argv[3], command=[sys.executable, '-c', {provider!r}, sys.argv[2]], timeout_s=5,\n"
        "                           writable=True)\n"
        "ask(sys.argv[1], 'cx', 'question', stream_id='lane', request_id='one', writable=True, runtime=runtime)\n"
    )
    # No add-dir grant, so no Windows writable scratch: its access check would run this provider before the ask does.
    config = tmp_path / ".peerhub" / "config"
    config.mkdir(parents=True)
    (config / "models.toml").write_text('[launch_options.cx]\nadd_dir = "off"\n', encoding="utf-8")
    child = subprocess.Popen([sys.executable, "-c", program, str(db), str(ready), str(tmp_path)])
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
