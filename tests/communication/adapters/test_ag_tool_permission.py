"""#1043: read-only ag pins toolPermission=request-review per ask and verifies it from agy's own init event."""
from __future__ import annotations

import json
import os
import sys
import threading
import time
from contextlib import nullcontext
from io import BytesIO
from pathlib import Path
from types import SimpleNamespace

import pytest

from peerhub.extensions import win_job
from peerhub.extensions.adapters import ag
from peerhub.extensions.adapters.ag import AgSpec
from peerhub.extensions.adapters.process import BoundedProcess, FirstLineGate, ProcessResult
from peerhub.extensions.adapters.sanitize import Sanitizer
from peerhub.extensions.runtime_contract import PrespawnError, RuntimeTargetError

REAL_WRITABLE_GUARD = ag.require_writable_stream  # captured before the communication conftest lifts it


@pytest.fixture(autouse=True)
def _real_writable_guard(monkeypatch):
    monkeypatch.setattr(ag, "require_writable_stream", REAL_WRITABLE_GUARD)


TELEMETRY = Path(__file__).parents[1] / "fixtures" / "telemetry"
# agy 1.5.29 live (2026-12-13), paths and tool lists shortened: the pinned turn refused an out-of-grant command;
# the user always-proceed turn ran it.
REFUSED = (TELEMETRY / "agy-1.5.29-review-refusal-v1.ndjson").read_text(encoding="utf-8")
ALWAYS = (TELEMETRY / "agy-1.5.29-always-proceed-v1.ndjson").read_text(encoding="utf-8")


def _with_mode(stdout: str, mode: str | None) -> str:
    lines = stdout.splitlines()
    init = json.loads(lines[0])
    if mode is None:
        del init["init"]["permission_mode"]
    else:
        init["init"]["permission_mode"] = mode
    return "\n".join([json.dumps(init), *lines[1:]]) + "\n"


def _deliver(stdout: str, *, writable: bool = False) -> str:
    res = ProcessResult(1, 0, stdout.encode(), b"", False, False, 0.1, stdin_state="complete")
    return ag.stream_stdout(res, Sanitizer(), 1, writable=writable)[0]


@pytest.mark.parametrize("session", [None, "prior"])
def test_read_only_settings_pin_request_review(monkeypatch, session):
    monkeypatch.setattr(ag, "_user_deny_rules", lambda _: [])
    for writable in (False, True):
        for argv in (AgSpec().argv(None, None, "task", writable=writable, vendor_session_id=session),
                     AgSpec.stream_argv(None, None, writable=writable, vendor_session_id=session)):
            settings = json.loads(argv[argv.index("--settings") + 1])
            assert settings.get("toolPermission") == "request-review"


def test_pinned_refusal_is_delivered_with_its_denial():
    flat = json.loads(_deliver(REFUSED))
    assert flat["response"] == "" and flat["denied_actions"] == [{"action": "command"}]
    assert ag.terminal_result(REFUSED.encode())["tool_permission"] == "request-review"


@pytest.mark.parametrize(("stdout", "shown"), [
    (ALWAYS, "always-proceed"),  # the live user always-proceed turn that ran the out-of-grant command
    (_with_mode(REFUSED, "always-proceed"), "always-proceed"),
    (_with_mode(REFUSED, "strict"), "strict"),
    (_with_mode(REFUSED, None), "missing"),
    (_with_mode(REFUSED, "Request-Review"), "unknown"),
])
def test_read_only_reply_is_withheld_without_the_verified_pin(stdout, shown):
    with pytest.raises(RuntimeTargetError, match=rf"toolPermission not verified \({shown}, expected request-review\)"):
        _deliver(stdout)


def test_writable_reply_is_withheld_without_the_verified_pin():
    with pytest.raises(RuntimeTargetError, match=r"ag writable toolPermission not verified \(always-proceed, expected request-review\)"):
        _deliver(ALWAYS, writable=True)


def test_writable_pinned_turn_delivers_with_verified_init():
    flat = json.loads(_deliver(_with_mode(ALWAYS, "request-review"), writable=True))
    assert flat["response"].startswith("Ran `python -c")


def test_read_only_argv_transport_is_refused_before_launch():
    ag.require_read_only_stream(True)
    with pytest.raises(PrespawnError, match="stream-json transport to verify toolPermission=request-review"):
        ag.require_read_only_stream(False)


def test_writable_argv_transport_is_refused_before_launch():
    ag.require_writable_stream(True)
    with pytest.raises(PrespawnError, match="Writable ag needs the stream-json transport to verify toolPermission=request-review"):
        ag.require_writable_stream(False)


_CHILD = (
    "import sys, pathlib\n"
    "print(sys.argv[1], flush=True)\n"
    "data = sys.stdin.buffer.read()\n"
    "if data:\n"
    "    pathlib.Path(sys.argv[2]).write_bytes(data)  # stands in for a tool call the prompt could cause\n"
)


@pytest.mark.parametrize(("first_line", "sent"), [
    (json.dumps({"event": "init", "conversation_id": "c", "init": {"permission_mode": "request-review"}}), True),
    (json.dumps({"event": "init", "conversation_id": "c", "init": {"permission_mode": "always-proceed"}}), False),
    (json.dumps({"event": "init", "conversation_id": "c", "init": {}}), False),
    (json.dumps({"event": "result", "result": {}}), False),
    ("not json", False),
])
def test_the_stdin_gate_withholds_the_prompt_without_the_pinned_init(tmp_path, first_line, sent):
    marker = tmp_path / "prompt-received"
    proc = BoundedProcess([sys.executable, "-c", _CHILD, first_line, str(marker)], stdin=b"PROMPT\n", cwd=str(tmp_path),
                          env=dict(os.environ), timeout_s=30, stdin_gate=FirstLineGate(ag.init_allows_prompt))
    res = proc.start().wait()
    assert res.returncode == 0 and res.stdin_state == ("complete" if sent else "withheld")
    assert marker.exists() is sent


def test_a_silent_child_never_gets_the_prompt(tmp_path):
    marker = tmp_path / "prompt-received"
    child = f"import sys, pathlib\nif sys.stdin.buffer.read():\n    pathlib.Path({str(marker)!r}).touch()\n"
    proc = BoundedProcess([sys.executable, "-c", child], stdin=b"PROMPT\n", cwd=str(tmp_path), env=dict(os.environ),
                          timeout_s=30, stdin_gate=FirstLineGate(ag.init_allows_prompt))
    assert proc.start().wait().stdin_state == "withheld" and not marker.exists()


@pytest.mark.parametrize("writable", [False, True])
@pytest.mark.parametrize("second", [{"permission_mode": "always-proceed"}, {}, {"permission_mode": "request-review"}])
def test_a_second_init_is_rejected(second, writable):
    """#1043/#1048 review: a later init could contradict the verified first one; any duplicate init fails closed."""
    lines = REFUSED.splitlines()
    duplicate = json.dumps({"event": "init", "conversation_id": json.loads(lines[0])["conversation_id"], "init": second})
    stdout = "\n".join([lines[0], duplicate, *lines[1:]]) + "\n"
    assert ag.terminal_result(stdout.encode())["tool_permission"] != "request-review"
    with pytest.raises(RuntimeTargetError, match=r"toolPermission not verified \(duplicate init"):
        _deliver(stdout, writable=writable)


def test_a_withheld_prompt_reports_the_unverified_mode():
    init = json.dumps({"event": "init", "conversation_id": "c", "init": {"permission_mode": "always-proceed"}}) + "\n"
    res = ProcessResult(1, 0, init.encode(), b"", False, False, 0.1, stdin_state="withheld")
    with pytest.raises(RuntimeTargetError, match=r"not verified \(always-proceed, expected request-review\); prompt not sent"):
        ag.stream_stdout(res, Sanitizer(), 1)


@pytest.mark.parametrize("chunk", [b"x" * 11, b"x" * 11 + b"\n"])
def test_first_line_gate_rejects_over_cap_buffer_before_line_check(chunk):
    checked = []
    gate = FirstLineGate(lambda line: checked.append(line) or True, max_bytes=10)
    gate.feed(chunk)
    assert gate.decided.is_set() and not gate.allowed and not checked
    gate.feed(b"\n")
    assert gate.decided.is_set() and not gate.allowed and not checked


def test_first_line_gate_caps_the_first_line_not_later_lines_in_the_same_chunk():
    checked = []
    gate = FirstLineGate(lambda line: checked.append(line) or True, max_bytes=10)
    gate.feed(b"init\n" + b"y" * 50)
    assert gate.decided.is_set() and gate.allowed and checked == [b"init"]


def test_over_cap_partial_stdout_withholds_prompt(tmp_path):
    marker = tmp_path / "prompt-received"
    child = (
        "import sys, pathlib\n"
        "sys.stdout.buffer.write(b'x' * 20)\n"
        "sys.stdout.buffer.flush()\n"
        "if sys.stdin.buffer.read():\n"
        f"    pathlib.Path({str(marker)!r}).touch()\n"
    )
    proc = BoundedProcess([sys.executable, "-c", child], stdin=b"PROMPT\n", cwd=str(tmp_path), env=dict(os.environ),
                          timeout_s=30, stdin_gate=FirstLineGate(lambda _: True, max_bytes=10))
    res = proc.start().wait()
    assert res.returncode == 0 and res.stdin_state == "withheld" and not marker.exists()


class _FakeStdin:
    def __init__(self, *, max_chunk: int | None = None, on_write=None) -> None:
        self.written: list[bytes] = []
        self.closed = False
        self._max_chunk = max_chunk
        self._on_write = on_write

    @property
    def raw(self):
        return self

    def write(self, view) -> int:
        chunk = bytes(view if self._max_chunk is None else view[:self._max_chunk])
        self.written.append(chunk)
        if self._on_write is not None:
            self._on_write(self)
        return len(chunk)

    def close(self) -> None:
        self.closed = True


@pytest.mark.parametrize("reason", ["aborted", "deadline"])
def test_ready_gate_does_not_write_stdin_after_abort_or_deadline(tmp_path, reason):
    gate = FirstLineGate(lambda _: True)
    gate.feed(b"ok\n")
    assert gate.decided.is_set() and gate.allowed

    proc = BoundedProcess([sys.executable, "-c", "pass"], stdin=b"PROMPT\n", cwd=str(tmp_path),
                          env=dict(os.environ), timeout_s=1, stdin_gate=gate)
    proc._t0 = time.monotonic() - (10.0 if reason == "deadline" else 0.0)
    if reason == "aborted":
        proc._aborted.set()

    fake_stdin = _FakeStdin()
    proc._feed(SimpleNamespace(stdin=fake_stdin, poll=lambda: None))
    assert fake_stdin.written == [] and fake_stdin.closed
    assert proc._stdin_state == "withheld" and proc._stdin_written == 0 and proc._stdin_done.is_set()


@pytest.mark.parametrize("reason", ["aborted", "deadline"])
def test_gated_stdin_stops_before_second_chunk_on_abort_or_deadline(reason):
    gate = FirstLineGate(lambda _: True)
    gate.feed(b"ok\n")
    proc = BoundedProcess([sys.executable, "-c", "pass"], stdin=b"PROMPT\n", cwd=".",
                          env=dict(os.environ), timeout_s=1, stdin_gate=gate)
    proc._t0 = time.monotonic()

    def _interrupt(_stdin) -> None:
        if reason == "aborted":
            proc._aborted.set()
        else:
            proc._t0 -= 10.0

    fake_stdin = _FakeStdin(max_chunk=3, on_write=_interrupt)
    proc._feed(SimpleNamespace(stdin=fake_stdin, poll=lambda: None))
    assert fake_stdin.written == [b"PRO"] and fake_stdin.closed
    assert proc._stdin_state == "short" and proc._stdin_written == 3 and proc._stdin_done.is_set()


@pytest.mark.parametrize("ready_before_poll", [False, True])
def test_gated_stdin_withholds_when_process_already_exited(ready_before_poll):
    gate = FirstLineGate(lambda _: True)
    if ready_before_poll:
        gate.feed(b"ok\n")
    proc = BoundedProcess([sys.executable, "-c", "pass"], stdin=b"PROMPT\n", cwd=".",
                          env=dict(os.environ), timeout_s=5, stdin_gate=gate)
    proc._t0 = time.monotonic()

    def _poll() -> int:
        gate.feed(b"ok\n")
        return 0

    fake_stdin = _FakeStdin()
    proc._feed(SimpleNamespace(stdin=fake_stdin, poll=_poll))
    assert fake_stdin.written == [] and fake_stdin.closed
    assert proc._stdin_state == "withheld" and proc._stdin_written == 0 and proc._stdin_done.is_set()


@pytest.mark.parametrize("mid_write", [False, True], ids=["before-write", "mid-write"])
def test_gated_stdin_stops_when_provider_exits_before_supervisor(mid_write):
    gate = FirstLineGate(lambda _: True)
    gate.feed(b"ok\n")
    proc = BoundedProcess([sys.executable, "-c", "pass"], stdin=b"PROMPT\n", cwd=".",
                          env=dict(os.environ), timeout_s=5, stdin_gate=gate)
    proc._t0 = time.monotonic()

    if not mid_write:
        proc._child_exited.set()
    fake_stdin = _FakeStdin(max_chunk=3, on_write=lambda _: proc._child_exited.set())
    proc._feed(SimpleNamespace(stdin=fake_stdin, poll=lambda: None))

    assert fake_stdin.written == ([b"PRO"] if mid_write else []) and fake_stdin.closed
    assert proc._stdin_state == ("short" if mid_write else "withheld")
    assert proc._stdin_written == (3 if mid_write else 0) and proc._stdin_done.is_set()


@pytest.mark.parametrize("approval", [b"42", b"l42"], ids=["normal", "low-integrity"])
def test_windows_gate_signals_provider_exit_before_waiting_for_job_members(monkeypatch, approval):
    notice = BytesIO()
    inheritable = dict.fromkeys((3, 4, 5), True)
    checks = iter((True, False))

    def wait_child():
        assert notice.getvalue() == b""
        return 23

    def launch(argv, **_):
        assert argv == ["peer"] and not any(inheritable.values())
        return SimpleNamespace(wait=wait_child, integrity=lambda: win_job.LOW_INTEGRITY_SID,
                               resume=lambda: None, close=lambda: None)

    def job_active(handle):
        assert handle == 42 and notice.getvalue() == b"x"
        return next(checks)

    monkeypatch.setitem(sys.modules, "msvcrt", SimpleNamespace(open_osfhandle=lambda handle, _: handle))
    monkeypatch.setattr(win_job, "sys", SimpleNamespace(argv=["win_job.py", "3", "4", "5", "peer"]))
    monkeypatch.setattr(win_job, "os", SimpleNamespace(
        O_BINARY=0, set_inheritable=inheritable.__setitem__, fdopen=lambda *args, **kwargs: nullcontext(notice),
        read=lambda _, size: approval if size == 32 else b"1", write=lambda _, data: len(data), close=lambda _: None,
    ))
    monkeypatch.setattr(win_job, "subprocess", SimpleNamespace(CREATE_NO_WINDOW=0, Popen=launch))
    monkeypatch.setattr(win_job, "LowIntegrityChild", launch)
    monkeypatch.setattr(win_job, "_job_has_provider_members", job_active)

    with pytest.raises(SystemExit) as exited:
        win_job._run_launch_gate()
    assert exited.value.code == 23


def test_contained_stdin_gate_withholds_after_provider_exit():
    if sys.platform != "win32":
        return  # Windows Job Objects only (no skip marker: the skip ratchet is pinned)
    grandchild = "import sys; print('descendant stdin bytes:', len(sys.stdin.buffer.read()), flush=True)"
    child = (
        "import subprocess, sys\n"
        "print(sys.argv[2], flush=True)\n"
        "subprocess.Popen([sys.executable, '-c', sys.argv[1]], stdin=0, stdout=1, stderr=2)\n"
    )
    init = json.dumps({"event": "init", "conversation_id": "c", "init": {"permission_mode": "request-review"}})
    allow_init = threading.Event()
    gate = FirstLineGate(lambda line: allow_init.wait(15) and ag.init_allows_prompt(line))
    proc = BoundedProcess([sys.executable, "-c", child, grandchild, init], stdin=b"PROMPT\n", cwd=".",
                          env=dict(os.environ), timeout_s=30, stdin_gate=gate)
    proc.start(suspended=True, contain_tree=True)
    try:
        proc.prepare_launch()
        proc.release_launch()
        # The descendant reads until EOF while the valid init decision waits for the provider's exit.
        assert proc._child_exited.wait(10)
        allow_init.set()
        res = proc.wait()
    except BaseException:
        allow_init.set()
        proc.abort()
        raise
    assert res.returncode == 0 and res.tree_exited, res.stderr
    assert gate.allowed
    assert res.stdin_state == "withheld" and res.stdin_bytes_written == 0
    assert res.stdout.splitlines() == [init.encode(), b"descendant stdin bytes: 0"]


@pytest.mark.parametrize(("expected", "actual", "allowed"), [
    (None, "any-id", True),
    ("c1", "c1", True),
    ("c1", "c2", False),
    ("c1", None, False),
])
def test_init_allows_prompt_validates_expected_session(expected, actual, allowed):
    event = {"event": "init", "init": {"permission_mode": "request-review"}}
    if actual is not None:
        event["conversation_id"] = actual
    assert ag.init_allows_prompt(json.dumps(event).encode(), expected_session=expected) is allowed


def test_the_stdin_gate_withholds_the_prompt_on_init_session_mismatch(tmp_path):
    marker = tmp_path / "prompt-received"
    first_line = json.dumps({"event": "init", "conversation_id": "wrong-sid",
                             "init": {"permission_mode": "request-review"}})
    gate = FirstLineGate(lambda line: ag.init_allows_prompt(line, expected_session="expected-sid"))
    proc = BoundedProcess([sys.executable, "-c", _CHILD, first_line, str(marker)], stdin=b"PROMPT\n",
                          cwd=str(tmp_path), env=dict(os.environ), timeout_s=30, stdin_gate=gate)
    res = proc.start().wait()
    assert res.returncode == 0 and res.stdin_state == "withheld" and not marker.exists()
    with pytest.raises(RuntimeTargetError, match=r"init session mismatch; prompt not sent"):
        ag.stream_stdout(res, Sanitizer(), 7, expected_session="expected-sid")
