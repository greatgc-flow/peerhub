import ctypes
import os
import subprocess
import sys
from queue import Queue
from threading import Thread
from types import SimpleNamespace
from unittest.mock import Mock

import psutil
import pytest

from peerhub.extensions import quota_capture
from peerhub.extensions.observation_model import EvidenceState
from peerhub.extensions.quota_probes import ProbeCancellation, claude, common

COMMAND = ["fake-provider"]
PROCESS_HANDLE = 101
JOB_HANDLE = 102
WINERROR = 5
RESUME_FAILURE = -1
NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000)
CALLER_FLAGS = getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0x00000200)
WAIT_SECONDS = 10
CHILD_SLEEP_SECONDS = 6 * WAIT_SECONDS


@pytest.fixture
def windows(monkeypatch):
    events = []
    options = {}

    def api(name, result):
        def call(*args, **kwargs):
            events.append(name)
            return result
        return Mock(side_effect=call)

    kernel = SimpleNamespace(
        CreateJobObjectW=api("create", JOB_HANDLE),
        SetInformationJobObject=api("set", True),
        AssignProcessToJobObject=api("assign", True),
        TerminateJobObject=api("terminate", True),
        CloseHandle=api("close", True),
    )
    resume = api("resume", 0)

    class Ntdll:
        @property
        def NtResumeProcess(self):
            events.append("resolve resume")
            return resume

    def win_dll(name, **kwargs):
        return {"kernel32": kernel, "ntdll": Ntdll()}[name]

    proc = Mock(
        spec=subprocess.Popen,
        _handle=PROCESS_HANDLE,
        returncode=None,
        poll=lambda: proc.returncode,
        kill=api("kill", None),
        wait=api("wait", 0),
        communicate=api("communicate", ("", "")),
        stdin=None,
        stdout=None,
        stderr=None,
    )

    def popen(command, **kwargs):
        events.append("spawn")
        options.update(kwargs)
        return proc

    def forbidden(*args, **kwargs):
        pytest.fail("Windows probe cleanup tried to look up a process by PID")

    monkeypatch.setattr(common, "os", SimpleNamespace(name="nt", environ=os.environ))
    monkeypatch.setattr(claude, "sys", SimpleNamespace(platform="win32"))
    monkeypatch.setattr(subprocess, "CREATE_NO_WINDOW", NO_WINDOW, raising=False)
    monkeypatch.setattr(subprocess, "Popen", popen)
    monkeypatch.setattr(subprocess, "run", forbidden)
    monkeypatch.setattr(psutil, "process_iter", forbidden)
    monkeypatch.setattr(common, "kill_process_tree", forbidden)
    monkeypatch.setattr(ctypes, "WinDLL", win_dll, raising=False)
    monkeypatch.setattr(ctypes, "get_last_error", lambda: WINERROR, raising=False)
    return SimpleNamespace(events=events, proc=proc, options=options, kernel=kernel, resume=resume)


def test_windows_probe_assigns_before_resume_and_preserves_flags(windows):
    cancellation = ProbeCancellation()
    proc = cancellation.spawn(COMMAND, creationflags=CALLER_FLAGS)
    cancellation.finish(proc)

    assert windows.events == ["resolve resume", "spawn", "create", "set", "assign", "resume", "terminate", "close", "wait"]
    from peerhub.extensions import win_job

    assert windows.options["creationflags"] == CALLER_FLAGS | NO_WINDOW | win_job.CREATE_SUSPENDED
    assert not windows.options["start_new_session"]
    windows.kernel.CreateJobObjectW.assert_called_once_with(None, None)
    job, info_class, limits, length = windows.kernel.SetInformationJobObject.call_args.args
    assert job == JOB_HANDLE
    assert info_class == win_job.JOB_OBJECT_EXTENDED_LIMIT_INFORMATION
    assert limits._obj.BasicLimitInformation.LimitFlags == win_job.JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
    assert length == ctypes.sizeof(limits._obj)
    windows.kernel.AssignProcessToJobObject.assert_called_once_with(JOB_HANDLE, PROCESS_HANDLE)
    windows.resume.assert_called_once_with(PROCESS_HANDLE)


@pytest.mark.parametrize("finish_twice", [False, True])
def test_synchronous_windows_probe_owns_job_until_finish(windows, finish_twice):
    proc = common.spawn_probe(None, COMMAND)
    assert proc is windows.proc
    windows.kernel.AssignProcessToJobObject.assert_called_once_with(JOB_HANDLE, PROCESS_HANDLE)
    windows.resume.assert_called_once_with(PROCESS_HANDLE)
    windows.kernel.CloseHandle.assert_not_called()

    proc.returncode = 0
    common.finish_probe(proc, None)
    if finish_twice:
        common.finish_probe(proc, None)

    windows.kernel.TerminateJobObject.assert_called_once()
    windows.kernel.CloseHandle.assert_called_once_with(JOB_HANDLE)
    windows.proc.kill.assert_not_called()


def test_windows_probe_registers_a_process_double_without_a_handle(windows, monkeypatch):
    proc = Mock(spec=["poll", "kill", "wait"], poll=Mock(return_value=None))
    monkeypatch.setattr(subprocess, "Popen", lambda *a, **kw: proc)
    cancellation = ProbeCancellation()

    assert cancellation.spawn(COMMAND) is proc
    cancellation.finish(proc)

    windows.kernel.CreateJobObjectW.assert_not_called()
    windows.resume.assert_not_called()
    proc.kill.assert_called_once_with()
    assert cancellation.take_warnings() == []


def test_windows_strict_probe_confirms_tree_after_wrapper_exit(windows):
    counts = iter([1, 1, 0])

    def query(_job, _kind, data, _size, _returned):
        count = next(counts)
        data._obj.ActiveProcesses = count
        windows.events.append(f"active {count}")
        return True

    windows.kernel.QueryInformationJobObject = Mock(side_effect=query)
    owner = ProbeCancellation()
    proc = owner.spawn(COMMAND, require_tree=True)
    proc.returncode = 0
    assert owner.finish(proc) is True
    assert windows.events[-6:] == ["active 1", "terminate", "active 1", "active 0", "wait", "close"]


@pytest.mark.parametrize("failure", ["assignment", "resume", "stop"])
def test_windows_strict_probe_retains_scratch_when_cleanup_cannot_confirm_exit(windows, monkeypatch, failure):
    from contextlib import contextmanager

    owner = ProbeCancellation()
    launcher = claude.ClaudeProbeLauncher(None)
    monkeypatch.setattr(common, "launch_command", lambda *_: COMMAND)
    windows.kernel.QueryInformationJobObject = Mock(return_value=True)
    if failure == "assignment":
        windows.kernel.AssignProcessToJobObject.side_effect = None
        windows.kernel.AssignProcessToJobObject.return_value = False
    elif failure == "resume":
        windows.resume.side_effect = None
        windows.resume.return_value = RESUME_FAILURE
    else:
        windows.kernel.QueryInformationJobObject.side_effect = RuntimeError("job query failed")

        def communicate(**_):
            with pytest.raises(RuntimeError, match="job query failed"):
                owner.stop()
            return "", ""

        windows.proc.communicate.side_effect = communicate
    if failure != "stop":
        windows.proc.wait.side_effect = subprocess.TimeoutExpired(COMMAND, WAIT_SECONDS)
    released = []
    directory = SimpleNamespace(name="owned-fixture", cleanup=lambda: released.append(True))

    @contextmanager
    def cwd(_attempt):
        yield directory.name

    monkeypatch.setattr(launcher, "_cwd", cwd)
    monkeypatch.setattr(launcher, "_directory", directory)
    with pytest.raises(OSError, match="tree exit"):
        launcher.run(["/usage"], 1, owner)
    # Exercise the real admission check for the next call.
    monkeypatch.delattr(launcher, "_cwd")
    with pytest.raises(OSError, match="tree exit"):
        launcher.run(["/usage"], 1, None)
    launcher.close()
    assert not released and windows.events.count("spawn") == 1


@pytest.mark.parametrize("api_name,attempted", [
    ("CreateJobObjectW", ["create"]),
    ("SetInformationJobObject", ["create", "set", "close"]),
    ("AssignProcessToJobObject", ["create", "set", "assign", "close"]),
])
def test_windows_probe_job_failure_resumes_with_handle_only_cleanup(windows, api_name, attempted):
    failed = getattr(windows.kernel, api_name)
    original = failed.side_effect
    def fail(*args):
        original(*args)
        return 0

    failed.side_effect = fail
    cancellation = ProbeCancellation()
    proc = cancellation.spawn(COMMAND)
    cancellation.stop()
    cancellation.finish(proc)

    assert windows.events == ["resolve resume", "spawn", *attempted, "resume", "kill", "wait"]
    warning, = cancellation.take_warnings()
    assert api_name in warning and str(WINERROR) in warning
    assert cancellation.take_warnings() == []


def test_windows_probe_containment_warning_reaches_the_refresh_result(windows, monkeypatch):
    windows.kernel.AssignProcessToJobObject.side_effect = None
    windows.kernel.AssignProcessToJobObject.return_value = False
    monkeypatch.setattr(quota_capture, "ObservationStore", lambda *a, **kw: Mock())
    monkeypatch.setattr(quota_capture, "_read_latest_facts_report", lambda store: None)
    cancellation = ProbeCancellation()

    def version_checker(kind):
        common.run_text_probe(COMMAND, timeout=WAIT_SECONDS, cancellation=cancellation)
        return None

    result = quota_capture.refresh_quota(__file__, ["cc"], pollers={}, version_checker=version_checker,
                                         cancellation=cancellation)
    warning, = result["warnings"]
    assert "AssignProcessToJobObject" in warning and str(WINERROR) in warning


@pytest.mark.parametrize("missing_handle", [False, True])
def test_windows_probe_resume_failure_kills_the_suspended_process(windows, monkeypatch, missing_handle):
    if missing_handle:
        del windows.proc._handle
    else:
        windows.resume.side_effect = None
        windows.resume.return_value = RESUME_FAILURE
        windows.kernel.QueryInformationJobObject = Mock(return_value=True)
    monkeypatch.setattr(common, "real_command", lambda *a: COMMAND)
    cancellation = ProbeCancellation()
    result = claude.poll_claude_account(cancellation=cancellation)
    cancellation.close()

    assert result.state == EvidenceState.ERROR
    assert "communicate" not in windows.events
    assert windows.proc.kill.call_count == int(missing_handle)
    windows.proc.wait.assert_called_once()
    assert windows.kernel.CloseHandle.call_count == (0 if missing_handle else 1)
    warning, = cancellation.take_warnings()
    assert "NtResumeProcess" in warning


@pytest.mark.parametrize("termination_raises", [False, True])
def test_windows_probe_finishes_exited_wrapper_and_closes_the_job_once(windows, termination_raises):
    cancellation = ProbeCancellation()
    proc = cancellation.spawn(COMMAND)
    proc.returncode = 0
    if termination_raises:
        windows.kernel.TerminateJobObject.side_effect = OSError("termination failed")
    cancellation.finish(proc)
    cancellation.finish(proc)
    cancellation.stop()

    assert windows.kernel.TerminateJobObject.call_count == 1
    windows.kernel.CloseHandle.assert_called_once_with(JOB_HANDLE)
    windows.proc.kill.assert_not_called()


def test_windows_text_probe_timeout_terminates_and_closes_job(windows):
    windows.proc.communicate.side_effect = subprocess.TimeoutExpired(COMMAND, WAIT_SECONDS)
    cancellation = ProbeCancellation()
    with pytest.raises(subprocess.TimeoutExpired):
        common.run_text_probe(COMMAND, timeout=WAIT_SECONDS, cancellation=cancellation)
    cancellation.close()

    assert windows.events[-3:] == ["terminate", "close", "wait"]
    windows.kernel.CloseHandle.assert_called_once_with(JOB_HANDLE)


def test_windows_probe_close_is_idempotent(windows):
    cancellation = ProbeCancellation()
    cancellation.spawn(COMMAND)
    cancellation.close()
    cancellation.close()

    windows.kernel.TerminateJobObject.assert_called_once()
    windows.kernel.CloseHandle.assert_called_once_with(JOB_HANDLE)
    with pytest.raises(OSError, match="quota collection cancelled"):
        cancellation.spawn(COMMAND)


@pytest.mark.platform_sensitive
@pytest.mark.skipif(os.name != "nt", reason="requires real Windows Job Objects")
def test_windows_probe_cancel_kills_child_after_wrapper_exit_and_reaches_eof():
    child_code = f"import os, time; print(os.getpid(), flush=True); time.sleep({CHILD_SLEEP_SECONDS})"
    wrapper_code = (
        "import subprocess, sys; sys.stdin.readline(); "
        f"subprocess.Popen([sys.executable, '-c', {child_code!r}], stdin=subprocess.DEVNULL, stdout=sys.stdout)"
    )
    cancellation = ProbeCancellation()
    child = None
    proc = cancellation.spawn([sys.executable, "-c", wrapper_code], stdin=subprocess.PIPE,
                              stdout=subprocess.PIPE, text=True)
    assert proc.stdin is not None and proc.stdout is not None
    lines = Queue()

    def read_pipe():
        for line in proc.stdout:
            lines.put(line)
        lines.put("")

    reader = Thread(target=read_pipe, daemon=True)
    try:
        warnings = cancellation.take_warnings()
        if any("AssignProcessToJobObject" in warning for warning in warnings):
            pytest.skip("; ".join(warnings))
        assert not warnings
        reader.start()
        proc.stdin.write("\n")
        proc.stdin.close()
        child = psutil.Process(int(lines.get(timeout=WAIT_SECONDS)))
        assert proc.wait(timeout=WAIT_SECONDS) == 0
        assert child.is_running() and lines.empty()

        cancellation.stop()

        child.wait(timeout=WAIT_SECONDS)
        assert not child.is_running()
        assert lines.get(timeout=WAIT_SECONDS) == ""
    finally:
        cancellation.stop()
        if child is not None and child.is_running():
            child.kill()
            child.wait(timeout=WAIT_SECONDS)
        if reader.ident is not None:
            reader.join(WAIT_SECONDS)
        proc.stdin.close()
        if not reader.is_alive():
            proc.stdout.close()


def test_a_cancel_during_job_setup_never_resumes_the_probe(windows):
    cancellation = ProbeCancellation()

    def stop_while_setting_up(*args, **kwargs):
        windows.events.append("set")
        cancellation._stopped.set()  # stop() sets the event before it waits for the lock this spawn holds
        return True

    windows.kernel.SetInformationJobObject.side_effect = stop_while_setting_up
    with pytest.raises(OSError, match="cancelled"):
        cancellation.spawn(COMMAND)

    assert "resume" not in windows.events
    assert "terminate" in windows.events and windows.events.count("close") == 1
    windows.proc.kill.assert_called()



def test_synchronous_windows_text_probe_owns_a_private_job(windows):
    """#1201: without a caller's cancellation, the Windows text probe still runs inside its own kill-on-close job."""
    windows.proc.returncode = 0
    result = common.run_text_probe(COMMAND, timeout=WAIT_SECONDS, cancellation=None)

    assert result.returncode == 0
    assert windows.events == ["resolve resume", "spawn", "create", "set", "assign", "resume", "communicate",
                              "terminate", "close", "wait"]
    windows.kernel.CloseHandle.assert_called_once_with(JOB_HANDLE)
    assert windows.options["stdin"] is subprocess.DEVNULL


def test_synchronous_windows_text_probe_timeout_closes_its_job(windows):
    windows.proc.communicate.side_effect = subprocess.TimeoutExpired(COMMAND, WAIT_SECONDS)
    with pytest.raises(subprocess.TimeoutExpired):
        common.run_text_probe(COMMAND, timeout=WAIT_SECONDS, cancellation=None)

    assert windows.events[-3:] == ["terminate", "close", "wait"]
    windows.kernel.CloseHandle.assert_called_once_with(JOB_HANDLE)


def test_synchronous_text_probe_keeps_subprocess_run_off_windows(monkeypatch):
    calls = []

    def run(command, **options):
        calls.append(options)
        return subprocess.CompletedProcess(command, 0, "out", "")

    monkeypatch.setattr(common, "os", SimpleNamespace(name="posix", environ=os.environ))
    monkeypatch.setattr(subprocess, "run", run)
    monkeypatch.setattr(subprocess, "Popen", Mock(side_effect=AssertionError("no job path off Windows")))

    assert common.run_text_probe(COMMAND, timeout=WAIT_SECONDS, cancellation=None).stdout == "out"
    options, = calls
    assert options["timeout"] == WAIT_SECONDS and options["capture_output"] and options["text"]
