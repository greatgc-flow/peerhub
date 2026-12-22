"""T1: real CLI adapters (cc/cx/ag) behind RuntimeTarget, exercised against python fake CLIs (no real provider, deterministic)."""
from concurrent.futures import ThreadPoolExecutor
import json
import os
import subprocess
import sys
import threading
import time
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace

import pytest

from peerhub.extensions.adapters import CliRuntimeTarget, Sanitizer, cli_runtime, process, run_bounded
from peerhub.extensions.adapters.registry import SPECS
from peerhub.extensions.runtime_contract import PrespawnError, RuntimeTargetError
from peerhub.extensions.ask import ask
from tests.communication.adapters.conftest import FAKE, calls
from tests.communication.bridge_helpers import bseed, delivery_rows, kinds, offset_row, responses, sql
from tests.communication.control_helpers import ctl, running
from tests.communication.harness.bridge import BridgeHarness
from tests.communication.helpers import drain_stdin

pytestmark = [pytest.mark.integration, pytest.mark.bridge, pytest.mark.security, pytest.mark.platform_sensitive]
KINDS = ["cc", "cx", "ag"]
SECRET = "Zq9-hunter2-s3cr3t-value"


def rec(body="Reply with OK", rid="r1"):
    return SimpleNamespace(record_id=rid, body=body, author_peer_id="a")


def pid_alive(pid: int) -> bool:
    if sys.platform == "win32":
        out = subprocess.run(["tasklist", "/FI", f"PID eq {pid}", "/NH"], capture_output=True).stdout
        return f" {pid} ".encode() in out
    try:
        os.kill(pid, 0)
        return True
    except OSError:
        return False


def drain(gen):
    return list(gen)


def bridge_cycle(tmp_path, adapter):
    h = BridgeHarness(tmp_path / "ws")
    (r,) = bseed(h)
    return h, r, h.delivery_cycle("b", "s", adapter)


def exited(a):
    return next(e for e in a.evidence if e["event"] == "exited")


def _writable_ag_prompt(call, task, workspace):
    prompt = call["prompt"]
    prefix = "TOOLS: Writable scratch directory: "
    delivery, _, brief = prompt.partition("\n\n")
    path, separator, rest = brief.removeprefix(prefix).partition(". Shell commands granted")
    scratch = Path(path)
    tools = SPECS["ag"].brief_tools_for(writable=True)
    assert delivery.startswith("Files the brief asks for ") and path in delivery
    assert brief.startswith(prefix) and separator
    assert scratch.is_absolute() and not scratch.is_relative_to(workspace)
    assert f"Shell commands granted{rest}" == f"{tools}\n\n{task}"
    return prompt


# ---------------------------------------------------------------- success
@pytest.mark.parametrize("kind", KINDS)
def test_t1_success_events_and_invocation_shape(mk, kind):
    a = mk(kind, model="m-test", effort="low" if kind != "ag" else None)
    ev = drain(a.deliver(a.create_session(), rec(), []))
    assert [e[0] for e in ev] == ["started", "terminal"] and ev[1][1]["response"] == "OK"
    assert ev[1][1]["reply_complete"] is True
    assert set(ev[1][1]) <= {"response", "usage", "vendor_session", "provider_telemetry",
                             "reply_complete", "reply_completeness_version", "worker_exit"}
    assert ev[1][1]["worker_exit"] == {"exit_code": 0, "stdout_truncated": False,
                                      "output_truncated": False, "display_truncated": False}
    (c,) = calls(mk.log)
    assert os.path.samefile(c["cwd"], mk.ws)
    assert "Reply with OK" in c["prompt"]
    if kind == "ag":
        assert c["argv"][:2] == ["-p", _writable_ag_prompt(c, "Reply with OK", mk.ws)]
        assert "--model" in c["argv"]
    else:
        assert "Reply with OK" not in " ".join(c["argv"])  # prompt travels on stdin, never in argv
    assert a.binding().split("#")[0] == ("m-test/low" if kind != "ag" else "m-test/default")


@pytest.mark.parametrize("kind", KINDS)
def test_t1_bridge_roundtrip_is_terminal_with_durable_response(tmp_path, mk, kind):
    h, r, res = bridge_cycle(tmp_path, mk(kind))
    assert res.status == "delivered" and res.certainty == "TERMINAL"
    (resp,) = responses(h)
    assert json.loads(resp[4]) == {"response": "OK"} or json.loads(resp[4]) == "OK"
    receipts = kinds(h, delivery_rows(h, r.record_id)[-1][0])
    assert receipts[-4:] == ["terminal", "session_telemetry", "response_appended", "offset_acked"]
    assert receipts.count("session_call") == receipts.count("session_telemetry") == 1
    telemetry_rows = sql(h, "SELECT detail FROM bridge_evidence WHERE kind='session_telemetry'")
    telemetry = json.loads(telemetry_rows[0][0])
    assert telemetry["schema_version"] == 3
    assert telemetry["provider_kind"] == kind and telemetry["adapter_version"] == "2"
    assert telemetry["configured_binding"] == {"profile": None, "model": None, "effort": None}
    assert offset_row(h)[0] == r.position


def test_t1_ask_keeps_internal_provider_telemetry_out_of_public_result(tmp_path, mk):
    # writable: this pins the public result shape, not read-only behaviour
    result = ask(tmp_path / "core.db", "b", "Reply with OK", runtime=mk("cc", writable=True), workspace=mk.ws, writable=True)
    assert result["status"] == "delivered"
    assert "provider_telemetry" not in result


def test_t1_delivery_line_is_sent_but_not_stored_or_replayed(tmp_path, mk):
    db = tmp_path / "core.db"
    first, again = (ask(db, "b", "Reply with OK", runtime=mk("cc", writable=True), workspace=mk.ws, writable=True,
                        request_id="same") for _ in range(2))
    (call,) = calls(mk.log)  # the replay launches nothing
    assert "Files the brief asks for " in call["prompt"]
    assert (first["status"], again["status"]) == ("delivered", "recovered_terminal")
    assert again["response"] == first["response"]
    stored = sql(SimpleNamespace(db_path=db), "SELECT body_json, metadata_json FROM records")
    assert any("Reply with OK" in body for body, _ in stored)
    assert all("Files the brief asks for" not in body + metadata for body, metadata in stored)


def test_t1_prompt_is_passed_literally_without_shell(mk):
    nasty = "a & b; $(whoami) `x` | > out.txt \"q\" %PATH%"
    drain(mk("ag").deliver("s", rec(nasty), []))
    (call,) = calls(mk.log)
    assert call["argv"][:2] == ["-p", _writable_ag_prompt(call, nasty, mk.ws)]
    assert not (mk.ws / "out.txt").exists()


# ---------------------------------------------------------------- failure semantics through the real Bridge
def test_t1_nonzero_exit_is_uncertain_not_prespawn(tmp_path, mk):
    h, r, res = bridge_cycle(tmp_path, mk("cc", "nonzero"))
    assert res.status == "uncertain" and res.certainty == "STARTED"  # a process existed
    assert responses(h) == [] and offset_row(h)[0] == 0
    assert "started" in kinds(h, delivery_rows(h, r.record_id)[-1][0])
    assert calls(mk.log)  # positive control: the CLI really ran


def test_t1_nonzero_error_text_has_no_prompt(mk):
    a = mk("cc", "nonzero")
    with pytest.raises(RuntimeTargetError) as ei:
        drain(a.deliver("s", rec("very secret prompt text"), []))
    assert not isinstance(ei.value, PrespawnError)
    assert "exited 3" in str(ei.value) and "very secret prompt text" not in str(ei.value)
    r = run_bounded([sys.executable, FAKE], stdin=b"very secret prompt text", cwd=str(mk.ws),
                    env={**os.environ, "FAKE_MODE": "nonzero", "FAKE_KIND": "cc"})
    assert b"very secret prompt text" in r.stderr  # positive control: the fake really echoes the prompt


def test_t1_missing_binary_is_prespawn_and_leaves_state_unchanged(tmp_path, mk):
    h = BridgeHarness(tmp_path / "ws")
    bseed(h)
    res = h.delivery_cycle("b", "s", mk("cx", command=[str(tmp_path / "no" / "such-binary")]))
    assert res.status == "failed_not_started" and res.certainty == "NOT_STARTED"
    assert responses(h) == [] and offset_row(h)[0] == 0 and not calls(mk.log)
    # positive control: the same record delivers once a real command is configured
    ok = h.delivery_cycle("b", "s", mk("cx"))
    assert ok.status == "delivered" and ok.certainty == "TERMINAL" and len(responses(h)) == 1


def test_t1_executable_not_on_path_is_prespawn(monkeypatch, mk):
    monkeypatch.setattr("peerhub.extensions.adapters.registry.shutil.which", lambda n: None)
    with pytest.raises(PrespawnError, match="not found"):
        drain(CliRuntimeTarget("cc", mk.ws).deliver("s", rec(), []))


@pytest.mark.parametrize("kind,prefix", [("cc", ""), ("cx", ""), ("ag", "cannot determine agy stdin support: ")])
def test_t1_a_missing_tool_names_the_next_step(monkeypatch, mk, kind, prefix):
    """#385: the message says what to do and keeps `executable not found`, the text a launch failure is classified by."""
    from peerhub.cli.lessons import lesson_by_id
    from peerhub.extensions.recovery_classification import select_guidance_code

    monkeypatch.setattr("peerhub.extensions.adapters.registry.shutil.which", lambda n: None)
    monkeypatch.delenv("PEERHUB_AG_TRANSPORT", raising=False)
    with pytest.raises(PrespawnError) as failure:
        drain(CliRuntimeTarget(kind, mk.ws, writable=kind == "ag").deliver("s", rec(), []))
    tool = SPECS[kind].binary
    assert str(failure.value) == f"{prefix}{tool} executable not found: install it and sign in (peerhub explain setup)"
    assert select_guidance_code(exception=failure.value) == "ask_launch_failed"  # the classification did not change
    assert [lesson["id"] for lesson in lesson_by_id("setup")] == ["setup"]  # the pointer resolves


def test_t1_hang_times_out_kills_process_and_is_uncertain(tmp_path, mk):
    a = mk("cc", "hang", timeout_s=1.0)
    t0 = time.monotonic()
    h, r, res = bridge_cycle(tmp_path, a)
    assert time.monotonic() - t0 < 30
    assert res.status == "uncertain" and res.certainty == "STARTED"
    assert responses(h) == [] and offset_row(h)[0] == 0
    assert exited(a)["timed_out"] is True and not pid_alive(exited(a)["pid"])


def test_t1_huge_output_is_bounded_and_drained(mk):
    a = mk("ag", "huge", max_bytes=100_000)
    with pytest.raises(RuntimeTargetError, match="unparseable ag output"):
        drain(a.deliver("s", rec(), []))
    assert exited(a)["output_exceeded"] is True and not pid_alive(exited(a)["pid"])
    env = {**os.environ, "FAKE_KIND": "ag"}
    big = run_bounded([sys.executable, FAKE, "-p", "x"], stdin=None, cwd=str(mk.ws), max_bytes=100_000, env={**env, "FAKE_MODE": "huge"})
    assert len(big.stdout) == 100_000 and big.output_exceeded  # captured bytes never exceed the bound
    ok = run_bounded([sys.executable, FAKE, "-p", "x"], stdin=None, cwd=str(mk.ws), max_bytes=100_000, env={**env, "FAKE_MODE": "ok"})
    assert not ok.output_exceeded and ok.returncode == 0  # positive control


@pytest.mark.parametrize("kind", KINDS)
def test_t1_garbage_output_is_uncertain_never_success(tmp_path, mk, kind):
    h, r, res = bridge_cycle(tmp_path, mk(kind, "garbage"))
    assert res.status == "uncertain" and responses(h) == [] and offset_row(h)[0] == 0
    with pytest.raises(RuntimeTargetError, match="unparseable"):
        drain(mk(kind, "garbage").deliver("s", rec(), []))


def test_t1_vendor_error_result_is_not_a_response(tmp_path, mk):
    h, r, res = bridge_cycle(tmp_path, mk("cc", "vendor_error"))
    assert res.status == "uncertain" and responses(h) == []
    assert drain(mk("cc").deliver("s", rec(), []))[-1][0] == "terminal"  # positive control (same parser, ok result)


def test_t1_consumer_stop_does_not_orphan_process(mk):
    a = mk("cc", "hang", timeout_s=60)
    g = a.deliver("s", rec(), [])
    ev = next(g)
    pid = int(ev[1].split(":")[1])
    assert ev[0] == "started" and pid_alive(pid)  # positive control: it is running before the consumer stops
    g.close()
    assert not pid_alive(pid) and any(e["event"] == "aborted" and e["pid"] == pid for e in a.evidence)


# ---------------------------------------------------------------- secrets / prompts sanitized
@pytest.mark.parametrize("kind", KINDS)
def test_t1_secret_echo_is_redacted_in_response_and_evidence(mk, kind):
    a = mk(kind, "secret_echo", env_extra={"PH_TEST_API_KEY": SECRET, "FAKE_SECRET": SECRET})
    ev = drain(a.deliver("s", rec(), []))
    assert SECRET not in json.dumps(ev) and ev[-1][1]["response"] == "here is [REDACTED]"
    assert SECRET not in json.dumps(list(a.evidence))
    raw = run_bounded([sys.executable, FAKE, "-p", "x"], stdin=b"x", cwd=str(mk.ws),
                      env={**os.environ, "FAKE_MODE": "secret_echo", "FAKE_KIND": kind, "FAKE_SECRET": SECRET})
    assert SECRET.encode() in raw.stdout  # positive control: the fake does echo it


def test_t1_secret_in_failure_text_is_redacted_via_env_and_patterns(mk):
    a = mk("cc", "secret_fail", env_extra={"PH_TEST_API_KEY": SECRET, "FAKE_SECRET": SECRET})
    with pytest.raises(RuntimeTargetError) as ei:
        drain(a.deliver("s", rec(), []))
    assert SECRET not in str(ei.value) and "abcdefghijkl1234" not in str(ei.value)
    # pattern redaction works without registering the value (not in a *KEY*-named variable)
    b = mk("cc", "secret_fail", env_extra={"FAKE_SECRET": "plainvalue99"})
    with pytest.raises(RuntimeTargetError) as ei2:
        drain(b.deliver("s", rec(), []))
    assert "plainvalue99" not in str(ei2.value) and "abcdefghijkl1234" not in str(ei2.value)


@pytest.mark.parametrize("mode", ["terminal_error_split", "terminal_error_split_exit0"], ids=["nonzero_exit", "unparseable"])
def test_a_decoded_terminal_error_is_redacted_stripped_and_redacted_again(mk, mode):
    """The provider's decoded error text carries the registered secret split by a control sequence."""
    a = mk("cc", mode, env_extra={"PH_TEST_API_KEY": SECRET, "FAKE_SECRET": SECRET})
    with pytest.raises(RuntimeTargetError) as raised:
        drain(a.deliver("s", rec(), []))
    message = str(raised.value)
    assert "auth failed: [REDACTED] end" in message  # the summary joined the message redacted, whole and control-free
    assert SECRET not in message and "\x1b" not in message
    assert SECRET not in json.dumps(list(a.evidence))


def test_t1_sanitizer_redacts_before_truncating_and_keeps_innocent_text():
    s = Sanitizer(secrets=[SECRET])
    out = s.clean("y" * 90 + SECRET + "tail", limit=100)
    assert SECRET[:6] not in out and out.startswith("y" * 90 + "[REDACTED]")  # no secret prefix survives the cut
    assert s.clean("plain OK text") == "plain OK text"
    assert Sanitizer().with_prompt("tell me").clean("please tell me now") == "please [REDACTED] now"


# ---------------------------------------------------------------- discovery / capabilities (LIVE-004/005 offline twins)
def test_t1_discovery_reports_observed_version_with_timestamp_not_hardcoded(mk):
    before = datetime.now(timezone.utc).replace(microsecond=0)
    other_cli = mk.ws / "other-cli.py"
    other_cli.write_bytes(Path(FAKE).read_bytes())
    d1 = mk("cc", env_extra={"FAKE_VERSION": "3.4.5"}).discover()
    d2 = mk("cc", command=[sys.executable, str(other_cli)], env_extra={"FAKE_VERSION": "7.8.9-beta.1"}).discover()
    assert (d1["version"], d2["version"]) == ("3.4.5", "7.8.9-beta.1") and d1["available"] and d2["available"]
    assert before <= datetime.fromisoformat(d1["observed_at"]) <= datetime.now(timezone.utc)
    src = Path(cli_runtime.__file__).read_text(encoding="utf-8")
    assert "3.4.5" not in src


def test_t1_discovery_unavailable_is_reported_not_synthesized(mk, tmp_path):
    d = mk("cx", command=[str(tmp_path / "missing-cli")]).discover()
    assert d["available"] is False and d["version"] is None and d["reason"]
    assert {v["status"] for v in d["capabilities"].values()} == {"unavailable"}


@pytest.mark.parametrize("help_resume,cli", [("1", "supported"), ("0", "unsupported")])
def test_t1_capabilities_adapter_never_claims_more_than_it_implements(mk, help_resume, cli):
    caps = mk("cx", env_extra={"FAKE_HELP_RESUME": help_resume}).discover()["capabilities"]
    assert caps["resume"]["cli_status"] == cli and caps["resume"]["status"] == "supported" and caps["resume"]["fallback"]
    assert caps["terminate"]["status"] == "supported"
    assert all(caps[c]["status"] == "unsupported" for c in ("interrupt", "steer"))


def test_t1_resume_requires_vendor_binding_and_spawns_nothing(mk):
    a = mk("cc")
    assert a.resumable is True and a.resume_session("anything") == "missing"
    assert calls(mk.log) == []
    assert drain(a.deliver(a.create_session(), rec(), []))[-1][0] == "terminal"  # positive control: the adapter works


def test_t1_bridge_control_effects_report_unsupported_not_done(tmp_path, mk):
    h = BridgeHarness(tmp_path / "ws")
    bseed(h)
    running(h)  # a STARTED, non-terminal delivery exists, so an interrupt would be applicable
    c = ctl(h, "control.pause", "p1")
    res = h.handle_control(c.record_id, mk("cc"), "b")
    assert res.runtime_outcome == "unsupported" and not calls(mk.log)
    # positive control: a runtime that supports interrupt gets it applied
    from tests.communication.fakes import FakeRuntimeTarget
    c2 = ctl(h, "control.pause", "p2")
    assert h.handle_control(c2.record_id, FakeRuntimeTarget(), "b").runtime_outcome == "done"


@pytest.mark.parametrize("kind", ["cc", "cx", "ag"])
def test_t1_cancel_without_local_process_reports_failed(tmp_path, mk, kind):
    h = BridgeHarness(tmp_path / "ws")
    bseed(h)
    running(h)
    c = ctl(h, "control.cancel", "c1")
    res = h.handle_control(c.record_id, mk(kind), "b")
    assert res.runtime_outcome == "failed" and res.detail["error"] == "nothing running"
    assert not calls(mk.log)  # persisted STARTED evidence is not proof of a live local process
    ev = [r for r in sql(h, "SELECT kind, detail FROM bridge_evidence WHERE kind='control_applied'") if '"control_kind": "control.cancel"' in r[1]]
    assert len(ev) == 1 and '"runtime_outcome": "failed"' in ev[0][1] and '"error": "nothing running"' in ev[0][1]
    from tests.communication.fakes import FakeRuntimeTarget  # positive control: only a runtime that implements terminate reports done
    c2 = ctl(h, "control.cancel", "c2")
    assert h.handle_control(c2.record_id, FakeRuntimeTarget(), "b").runtime_outcome == "done"


@pytest.mark.parametrize("kind", KINDS)
def test_t1_bridge_cancel_running_cli_is_done_and_delivery_uncertain(tmp_path, mk, kind):
    started = threading.Event()
    h = BridgeHarness(tmp_path / "ws", fault_hook=lambda point: started.set()
                      if point == "bridge.after_runtime_start" else None)
    (r,) = bseed(h)
    a = mk(kind, "hang", timeout_s=30)
    with ThreadPoolExecutor(max_workers=1) as worker:
        delivery = worker.submit(h.delivery_cycle, "b", "s", a)
        try:
            assert started.wait(10), "delivery did not start"
            c = ctl(h, "control.cancel", "cancel-live")
            result = h.handle_control(c.record_id, a, "b")
            assert result.runtime_outcome == "done"
            assert h.handle_control(c.record_id, a, "b").runtime_outcome == "done"  # durable replay
            res = delivery.result(timeout=20)
        finally:
            with a._active_lock:
                active_ids = list(a._active)
            for ext in active_ids:
                try:
                    a.terminate(ext)
                except RuntimeTargetError:
                    pass
    assert res.status == "uncertain" and res.certainty == "STARTED"
    assert responses(h) == [] and offset_row(h)[0] == 0
    assert not pid_alive(exited(a)["pid"])
    delivery_kinds = kinds(h, delivery_rows(h, r.record_id)[-1][0])
    assert "runtime_error" in delivery_kinds and "terminal" not in delivery_kinds
    assert h.delivery_cycle("b", "s", a).status == "blocked_uncertain"
    assert len(calls(mk.log)) <= 1  # cancellation may beat fake CLI startup; never replay
    ev = sql(h, "SELECT detail FROM bridge_evidence WHERE kind='control_applied'")
    assert any('"runtime_outcome": "done"' in row[0] for row in ev)
    assert all('"runtime_outcome": "unsupported"' not in row[0] for row in ev)


# ---------------------------------------------------------------- pre-spawn argument validation
def test_t1_invalid_model_rejected_before_anything(mk):
    for bad in ("m&calc", "m x", 'm"q', "", "-x;y"):
        with pytest.raises(ValueError):
            CliRuntimeTarget("cc", mk.ws, model=bad)
    CliRuntimeTarget("cc", mk.ws, model="claude-haiku-5-5")  # positive control
    with pytest.raises(ValueError):
        CliRuntimeTarget("zz", mk.ws)


def test_t1_oversize_prompt_and_missing_workspace_are_prespawn(mk, tmp_path):
    a = mk("ag")
    with pytest.raises(PrespawnError, match="inline limit"):
        drain(a.deliver("s", rec("x" * 1_000_001), []))
    gone = CliRuntimeTarget("ag", tmp_path / "gone", command=[sys.executable, FAKE], writable=True)
    with pytest.raises(PrespawnError, match="workspace"):
        drain(gone.deliver("s", rec(), []))
    assert calls(mk.log) == []
    assert drain(a.deliver("s", rec("x" * 1000), []))[-1][0] == "terminal"  # positive control


def test_t1_cmd_wrapper_rejects_shell_metacharacters(monkeypatch):
    monkeypatch.setattr(process.sys, "platform", "win32")
    for bad in ("a&b", "a|b", "a>b", "a^b", "a%b", 'a"b', "a\nb"):
        with pytest.raises(ValueError):
            process.check_argv(["C:\\x\\tool.cmd", bad])
    process.check_argv(["C:\\x\\tool.cmd", "plain-arg_1.2"])  # positive control
    process.check_argv(["C:\\x\\tool.exe", "a&b"])  # real executables take args verbatim


def test_t1_workspace_is_not_mutated_and_is_child_cwd(mk):
    before = sorted(p.name for p in mk.ws.iterdir())
    drain(mk("cx").deliver("s", rec(), []))
    assert sorted(p.name for p in mk.ws.iterdir()) == before
    assert os.path.samefile(calls(mk.log)[0]["cwd"], mk.ws)


def test_t1_catch_up_is_in_prompt_and_bounded(mk):
    drain(mk("ag").deliver("s", rec("now"), [SimpleNamespace(record_id="r0", body="earlier fact", author_peer_id="a")]))
    p = calls(mk.log)[0]["prompt"]
    assert "earlier fact" in p and p.endswith("now")
    # W9: never truncated silently. stdin providers get the full history (within the inline limit); argv providers fail PRE-spawn
    drain(mk("cc").deliver("s", rec("now"), [SimpleNamespace(record_id="r0", body="z" * 50_000, author_peer_id="a")]))
    assert calls(mk.log)[1]["prompt_len"] > 50_000
    over = SPECS["ag"].max_prompt_bytes + 1  # the argv limit is platform specific (Windows 30_000, POSIX 120_000)
    with pytest.raises(PrespawnError, match="exceeding the ag inline limit"):
        drain(mk("ag").deliver("s", rec("now"), [SimpleNamespace(record_id="r0", body="z" * over, author_peer_id="a")]))
    assert len(calls(mk.log)) == 2


def test_leading_dash_prompt_is_data_for_every_provider():
    from peerhub.extensions.adapters.ag import AgSpec
    from peerhub.extensions.adapters.cc import CcSpec
    from peerhub.extensions.adapters.cx import CxSpec
    for prompt in ("-h", "--help", "-", "ordinary", "\n-h"):
        args = AgSpec().argv(None, None, prompt)
        assert args[args.index("-p") + 1] == ("\n" + prompt if prompt.startswith("-") else prompt)
        for spec in (CcSpec(), CxSpec()):
            assert spec.stdin_prompt
            if prompt != "-":
                assert prompt not in spec.argv(None, None, prompt)


def test_decode_stderr_utf8_then_fallback_cp949():
    """#120: decode_stderr preserves UTF-8 and falls back to locale encoding without U+FFFD loss."""
    from peerhub.extensions.adapters.process import decode_stderr

    utf8_bytes = "정상 UTF-8 메시지".encode("utf-8")
    assert decode_stderr(utf8_bytes, fallback_encoding="cp949") == "정상 UTF-8 메시지"

    cp949_bytes = "지정된 파일을 찾을 수 없습니다.".encode("cp949")
    decoded = decode_stderr(cp949_bytes, fallback_encoding="cp949")
    assert decoded == "지정된 파일을 찾을 수 없습니다."
    assert "\ufffd" not in decoded


def test_decode_stderr_windows_oem_cp949_claude_not_recognized_fixture(monkeypatch):
    """#120: decode peer-CLI stderr using evidenced Windows OEM code page (cp949 fixture from claude.exe 'not recognized').

    Mocks console/OEM code-page APIs explicitly and verifies non-Windows and UTF-8 behaviors.
    """
    from peerhub.extensions.adapters.process import decode_stderr
    import ctypes
    import locale
    import sys

    # Exact bytes produced by Windows cmd.exe when claude.exe is not recognized in Korean locale (CP949)
    claude_not_found_cp949 = (
        b"'claude.exe'\xc0\xba(\xb4\xc2) \xb3\xbb\xba\xce \xb6\xc7\xb4\xc2 \xbf\xdc\xba\xce "
        b"\xb8\xed\xb7\xc9, \xbd\xc7\xc7\xe0\xc7\xd2 \xbc\xf6 \xc0\xd6\xb4\xc2 \xc7\xc1\xb7\xce\xb1\xd7\xb7\xa5, "
        b"\xb6\xc7\xb4\xc2\r\n\xb9\xe8\xc4\xa1 \xc6\xc4\xc0\xcf\xc0\xcc \xbe\xc6\xb4\xd5\xb4\xcf\xb4\xd9.\r\n"
    )
    utf8_msg_bytes = "명령이 정상적으로 실행되었습니다. (claude.exe UTF-8)".encode("utf-8")

    class MockKernel32:
        def GetConsoleOutputCP(self) -> int:
            return 949

        def GetOEMCP(self) -> int:
            return 949

    class MockWindll:
        kernel32 = MockKernel32()

    # Case 1: Windows environment with explicitly mocked console/OEM CP (CP949)
    monkeypatch.setattr(sys, "platform", "win32")
    monkeypatch.setattr(ctypes, "windll", MockWindll(), raising=False)
    monkeypatch.setattr(locale, "getpreferredencoding", lambda *a: "utf-8")

    decoded_win = decode_stderr(claude_not_found_cp949)
    assert "'claude.exe'은(는) 내부 또는 외부 명령" in decoded_win
    assert "실행할 수 있는 프로그램" in decoded_win
    assert "\ufffd" not in decoded_win

    # Case 2: Windows UTF-8 stderr decodes cleanly without needing OEM code page
    decoded_win_utf8 = decode_stderr(utf8_msg_bytes)
    assert decoded_win_utf8 == "명령이 정상적으로 실행되었습니다. (claude.exe UTF-8)"
    assert "\ufffd" not in decoded_win_utf8

    # Case 3: Non-Windows platform (Linux) with UTF-8
    monkeypatch.setattr(sys, "platform", "linux")
    decoded_linux_utf8 = decode_stderr(utf8_msg_bytes)
    assert decoded_linux_utf8 == "명령이 정상적으로 실행되었습니다. (claude.exe UTF-8)"

    # Case 4: Non-Windows platform with non-UTF-8 bytes and fallback_encoding
    decoded_linux_fallback = decode_stderr(claude_not_found_cp949, fallback_encoding="cp949")
    assert "'claude.exe'은(는) 내부 또는 외부 명령" in decoded_linux_fallback
    assert "\ufffd" not in decoded_linux_fallback

    # Case 5: Non-Windows platform without fallback gracefully uses replacement
    decoded_linux_no_fallback = decode_stderr(claude_not_found_cp949)
    assert "\ufffd" in decoded_linux_no_fallback




def test_delivery_details_tolerate_execution_metadata_without_env_scrubbed(mk, bridge_h):
    """#366 B1 test 21: an ag row carries the transport fields but no env_scrubbed (no account)."""
    bseed(bridge_h)
    result = bridge_h.delivery_cycle("b", "s", mk("ag"))
    assert result.status == "delivered"
    details = bridge_h.bridge.delivery_details(result.delivery_id)
    assert "env_scrubbed" not in details
    assert (details["ag_transport"], details["ag_transport_source"], details["ag_cli_version"]) == ("argv", "help", None)


def test_ag_without_writable_spawns_in_plan_mode(mk, monkeypatch):
    """#512: ag without writable=True runs in agy's plan mode instead of failing before spawn (#140)."""
    from peerhub.extensions.adapters import ag
    monkeypatch.setattr(ag, "require_read_only_probe", lambda *_: None)  # the fake CLI is not a probed agy
    monkeypatch.setattr(ag, "require_read_only_stream", lambda *_: None)  # argv fakes cannot show toolPermission
    a = mk("ag", writable=False)
    drain(a.deliver("s", rec("hello"), []))
    (call,) = calls(mk.log)
    assert call["argv"][call["argv"].index("--mode") + 1] == "plan"


def test_ag_read_only_argv_transport_refuses_before_spawn(mk, monkeypatch):
    """#1043: argv output cannot show the resolved toolPermission, so a read-only ask never spawns on it."""
    from peerhub.extensions.adapters import ag
    from peerhub.extensions.runtime_contract import PrespawnError
    monkeypatch.setattr(ag, "require_read_only_probe", lambda *_: None)  # the fake CLI is not a probed agy
    a = mk("ag", writable=False)
    with pytest.raises(PrespawnError, match="stream-json transport to verify toolPermission"):
        drain(a.deliver("s", rec("hello"), []))
    assert not mk.log.exists() or not calls(mk.log)


def test_cx_tool_only_turn_and_narration_segregation():
    """#126 and #127: cx tool-only turn returns empty response without error, and pre-tool narration is segregated."""
    from peerhub.extensions.adapters.event_parser import IncrementalEventParser

    # Tool-only turn (#126)
    p_tool = IncrementalEventParser("cx")
    p_tool.feed(b'{"type":"thread.started","thread_id":"th-tool-only"}\n')
    p_tool.feed(b'{"type":"item.completed","item":{"type":"command_execution","command":"git add -A"}}\n')
    p_tool.feed(b'{"type":"turn.completed","usage":{"input_tokens":50,"output_tokens":5}}\n')
    p_tool.close()
    assert p_tool.parse() == ""

    # Pre-tool narration followed by tool call: keep aggregate text unless phase metadata separates final/commentary (#127)
    p_seg = IncrementalEventParser("cx")
    p_seg.feed(b'{"type":"item.completed","item":{"type":"agent_message","text":"Let me inspect the files first."}}\n')
    p_seg.feed(b'{"type":"item.completed","item":{"type":"command_execution","command":"git status"}}\n')
    p_seg.feed(b'{"type":"item.completed","item":{"type":"agent_message","text":"Final answeronly"}}\n')
    p_seg.feed(b'{"type":"turn.completed","usage":{"input_tokens":80,"output_tokens":10}}\n')
    p_seg.close()
    assert p_seg.parse() == "Let me inspect the files first.\nFinal answeronly"

    # Explicit provider phase metadata separates final response from commentary
    p_phase = IncrementalEventParser("cx")
    p_phase.feed(b'{"type":"item.completed","item":{"type":"agent_message","phase":"commentary","text":"Let me inspect the files first."}}\n')
    p_phase.feed(b'{"type":"item.completed","item":{"type":"command_execution","command":"git status"}}\n')
    p_phase.feed(b'{"type":"item.completed","item":{"type":"agent_message","phase":"final","text":"Final answeronly"}}\n')
    p_phase.feed(b'{"type":"turn.completed","usage":{"input_tokens":80,"output_tokens":10}}\n')
    p_phase.close()
    assert p_phase.parse() == "Final answeronly"


_CX_TOOL_CALL_TABLE = "| file | line count |\n|---|---:|\n| a.txt | 3 |\n| b.txt | 2 |"


def _cx_tool_call_stream(wrapper_type: str) -> str:
    """Sanitized codex-cli 0.178.0 capture: `tool_call` wrappers around command_execution items."""
    def ev(event: dict) -> str:
        return json.dumps(event) + "\n"

    def cmd(item_id: str, done: bool) -> dict:
        return {"id": item_id, "type": "command_execution", "command": "cmd", "aggregated_output": "3\n" if done else "",
                "exit_code": 0 if done else None, "status": "completed" if done else "in_progress"}
    out = ev({"type": "thread.started", "thread_id": "th-178"}) + ev({"type": "turn.started"})
    out += ev({"type": "item.completed", "item": {"id": "item_0", "type": "agent_message", "text": "Reading files.", "phase": "commentary"}})
    for wrap, first, second in (("item_1", "item_2", "item_3"), ("item_4", "item_5", "item_6")):
        out += ev({"type": "item.started", "item": {"id": wrap, "type": wrapper_type, "tool": "exec"}})
        out += ev({"type": "item.started", "item": cmd(first, False)}) + ev({"type": "item.started", "item": cmd(second, False)})
        out += ev({"type": "item.completed", "item": cmd(second, True)}) + ev({"type": "item.completed", "item": cmd(first, True)})
        out += ev({"type": "item.completed", "item": {"id": wrap, "type": wrapper_type, "tool": "exec"}})
    out += ev({"type": "item.completed", "item": {"id": "item_7", "type": "agent_message", "text": _CX_TOOL_CALL_TABLE, "phase": "final_answer"}})
    return out + ev({"type": "turn.completed", "usage": {"input_tokens": 44652, "cached_input_tokens": 41186,
                                                         "cache_write_input_tokens": 0, "output_tokens": 182,
                                                         "reasoning_output_tokens": 0}})


def test_cx_tool_call_wrapper_item_keeps_reply_complete():
    """codex-cli 0.178.0 wraps command_execution items in `tool_call`; that is a tool item, not an answer gap."""
    from peerhub.extensions.adapters.event_parser import IncrementalEventParser
    from peerhub.extensions.adapters.telemetry import parse_provider_usage

    stream = _cx_tool_call_stream("tool_call")
    p = IncrementalEventParser("cx")
    p.feed(stream.encode("utf-8"))
    p.close()
    assert not p.answer_loss
    assert p.has_tool_calls
    assert p.parse() == _CX_TOOL_CALL_TABLE
    assert parse_provider_usage("cx", stream)["coverage"]["state"] != "UNKNOWN"

    # Truly unknown item types still fail closed.
    q = IncrementalEventParser("cx")
    q.feed(_cx_tool_call_stream("future_item").encode("utf-8"))
    q.close()
    assert q.answer_loss


def _cx_parser(*events: object):
    from peerhub.extensions.adapters.event_parser import IncrementalEventParser

    p = IncrementalEventParser("cx")
    for event in events:
        p.feed((json.dumps(event) + "\n").encode("utf-8"))
    p.close()
    return p


def test_unknown_event_types_record_each_answer_gap_name():
    """#1154: unknown cx event and item type names that set the answer gap are recorded, sorted and unique."""
    p = _cx_parser({"type": "thread.started", "thread_id": "th-1"}, {"type": "future.event"},
                   {"type": "item.completed", "item": {"id": "i1", "type": "future_item"}},
                   {"type": "item.started", "item": {"id": "i2", "type": "future_item"}}, {"type": "future.event"})
    assert p.answer_loss
    assert p.unknown_event_types == ["future.event", "item:future_item"]


def test_unknown_event_types_ignore_known_and_non_string_types():
    """A known tool_call item records nothing; a non-string or missing type keeps the gap but is not a name."""
    ok = _cx_parser({"type": "item.completed", "item": {"id": "i1", "type": "tool_call", "tool": "exec"}})
    assert ok.unknown_event_types == []
    odd = _cx_parser({"type": 7}, {"type": "item.completed", "item": {"id": "i2", "type": 5}},
                     {"type": "item.completed", "item": {"id": "i3"}}, {"item": {}})
    assert odd.answer_loss
    assert odd.unknown_event_types == []


def test_unknown_event_types_are_capped_and_truncated():
    from peerhub.extensions.adapters.event_parser import MAX_UNKNOWN_EVENT_TYPE_CHARS, MAX_UNKNOWN_EVENT_TYPES

    assert (MAX_UNKNOWN_EVENT_TYPES, MAX_UNKNOWN_EVENT_TYPE_CHARS) == (8, 64)
    p = _cx_parser(*({"type": f"future.{i:02d}"} for i in range(20, 0, -1)), {"type": "z" * 200})
    assert p.unknown_event_types == [f"future.{i:02d}" for i in range(1, 9)]
    q = _cx_parser({"type": "z" * 200})
    assert q.unknown_event_types == ["z" * 64]


def test_unknown_event_types_replace_non_printable_characters():
    p = _cx_parser({"type": "a\x1b[2Jb\r"}, {"type": "café"})
    assert p.unknown_event_types == ["a?[2Jb?", "caf?"]


def test_unknown_event_types_persist_in_terminal_evidence_only_when_non_empty(tmp_path):
    """The delivery result carries unknown_event_types next to reply_complete only when a name was recorded."""
    def run(items):
        lines = [{"type": "thread.started", "thread_id": "th-1"}, {"type": "turn.started"}, *items,
                 {"type": "item.completed", "item": {"id": "m", "type": "agent_message", "text": "done"}},
                 {"type": "turn.completed"}]
        script = "import sys, json; [sys.stdout.write(json.dumps(e) + '\\n') for e in " + repr(lines) + "]; sys.exit(0)"
        target = CliRuntimeTarget("cx", tmp_path, command=[sys.executable, "-c", drain_stdin(script)])
        return list(target.deliver("sess-1", rec("hello"), []))[-1][1]

    withheld = run([{"type": "item.completed", "item": {"id": "x", "type": "future_item"}}])
    assert withheld["reply_complete"] is False
    assert withheld["unknown_event_types"] == ["item:future_item"]
    known = run([{"type": "item.completed", "item": {"id": "x", "type": "tool_call", "tool": "exec"}}])
    assert known["reply_complete"] is True
    assert "unknown_event_types" not in known


def test_native_delivery_cc_oversized_tool_event_before_result_delivers(tmp_path):
    """#325: an oversized event before an intact cc result no longer voids the answer."""
    script = (
        "import sys, json; "
        "sys.stdout.write(json.dumps({'type': 'init', 'data': 'OVERSIZED_PRIVATE' * 20000}) + '\\n'); "
        "sys.stdout.write(json.dumps({'type': 'result', 'is_error': False, 'result': 'ok'}) + '\\n'); "
        "sys.exit(0)"
    )
    target = CliRuntimeTarget("cc", tmp_path, command=[sys.executable, "-c", drain_stdin(script)], max_bytes=1_000_000)
    events = list(target.deliver("sess-1", rec("hello"), []))
    assert events[-1][0] == "terminal"
    assert events[-1][1]["response"] == "ok"
    assert events[-1][1]["oversized_event_count"] == 1
    counts = next(e for e in target.evidence if e["event"] == "event_counts")
    assert counts["oversized_event_count"] == 1
    assert "OVERSIZED_PRIVATE" not in json.dumps(list(target.evidence))


def test_cx_requires_completion_after_latest_activity_in_both_parsers():
    """Completion must occur after latest activity in both CxSpec and IncrementalEventParser."""
    from peerhub.extensions.adapters.event_parser import IncrementalEventParser
    from peerhub.extensions.adapters.cx import CxSpec

    # Turn 1 completes, but newer turn starts without completion
    events_new_turn = (
        '{"type":"thread.started","thread_id":"th-1"}\n'
        '{"type":"turn.started"}\n'
        '{"type":"item.completed","item":{"type":"agent_message","text":"turn 1 msg"}}\n'
        '{"type":"turn.completed"}\n'
        '{"type":"turn.started"}\n'
    )
    # Batch parser
    with pytest.raises(ValueError, match="no turn.completed after the latest activity"):
        CxSpec().parse(events_new_turn)

    # Streaming parser
    p1 = IncrementalEventParser("cx")
    p1.feed(events_new_turn.encode("utf-8"))
    p1.close()
    with pytest.raises(ValueError, match="no turn.completed after the latest activity"):
        p1.parse()

    # Turn 1 completes, but newer item starts without completion
    events_new_item = (
        '{"type":"thread.started","thread_id":"th-1"}\n'
        '{"type":"item.completed","item":{"type":"agent_message","text":"turn 1 msg"}}\n'
        '{"type":"turn.completed"}\n'
        '{"type":"item.started","item":{"type":"command_execution"}}\n'
    )
    with pytest.raises(ValueError, match="no turn.completed after the latest activity"):
        CxSpec().parse(events_new_item)

    p2 = IncrementalEventParser("cx")
    p2.feed(events_new_item.encode("utf-8"))
    p2.close()
    with pytest.raises(ValueError, match="no turn.completed after the latest activity"):
        p2.parse()

    # Legitimate multi-turn stream where latest activity is completed
    events_valid = (
        '{"type":"thread.started","thread_id":"th-1"}\n'
        '{"type":"turn.started"}\n'
        '{"type":"item.completed","item":{"type":"agent_message","text":"turn 1 msg"}}\n'
        '{"type":"turn.completed"}\n'
        '{"type":"turn.started"}\n'
        '{"type":"item.completed","item":{"type":"agent_message","text":"turn 2 msg"}}\n'
        '{"type":"turn.completed"}\n'
    )
    assert CxSpec().parse(events_valid) == "turn 1 msg\nturn 2 msg"
    p3 = IncrementalEventParser("cx")
    p3.feed(events_valid.encode("utf-8"))
    p3.close()
    assert p3.parse() == "turn 1 msg\nturn 2 msg"


def test_native_delivery_cx_newer_activity_after_completion_rejected(tmp_path):
    """Native delivery rejects output where earlier completion is followed by unfinished activity."""
    script = (
        "import sys, json; "
        "sys.stdout.write(json.dumps({'type': 'thread.started', 'thread_id': 'th-1'}) + '\\n'); "
        "sys.stdout.write(json.dumps({'type': 'turn.started'}) + '\\n'); "
        "sys.stdout.write(json.dumps({'type': 'item.completed', 'item': {'type': 'agent_message', 'text': 'done1'}}) + '\\n'); "
        "sys.stdout.write(json.dumps({'type': 'turn.completed'}) + '\\n'); "
        "sys.stdout.write(json.dumps({'type': 'turn.started'}) + '\\n'); "
        "sys.exit(0)"
    )
    target = CliRuntimeTarget("cx", tmp_path, command=[sys.executable, "-c", drain_stdin(script)])
    with pytest.raises(RuntimeTargetError, match="no turn.completed after the latest activity"):
        list(target.deliver("sess-1", rec("hello"), []))


def test_cx_final_messages_bounded_and_discloses_truncation():
    """Final-phase messages are retained within budget, drop intermediate text, and disclose truncation."""
    from peerhub.extensions.adapters.event_parser import IncrementalEventParser

    # Set small max_bytes = 100
    p = IncrementalEventParser("cx", max_bytes=100)
    p.feed(b'{"type":"thread.started","thread_id":"th-1"}\n')
    # Feed 10 final-phase messages each of 30 bytes (total 300 bytes > 100 bytes budget)
    for i in range(10):
        msg = f"Final msg {i}: " + ("x" * 20)
        payload = json.dumps({"type": "item.completed", "item": {"type": "agent_message", "phase": "final", "text": msg}}) + "\n"
        p.feed(payload.encode("utf-8"))
    p.feed(b'{"type":"turn.completed"}\n')
    p.close()

    assert p.truncated is True
    res = p.parse()
    # Output must be bounded within the budget (head + tail)
    assert len(res.encode("utf-8")) <= 120
    # Head message must be preserved
    assert "Final msg 0:" in res
    # Latest tail message must be preserved
    assert "Final msg 9:" in res




@pytest.mark.parametrize("max_bytes", [1000, 1_000_000])
@pytest.mark.parametrize("oversized_kind", ["tool", "result", "after_result"])
def test_cc_oversized_events_preserve_terminal_certainty(tmp_path, max_bytes, oversized_kind):
    """#325: only an oversized result or a gap after the result keeps a cc ask uncertain."""
    h = BridgeHarness(tmp_path / "db")
    script = """
import json, sys
kind = sys.argv[1]
def emit(event):
    print(json.dumps(event))
big = "OVERSIZED_PRIVATE" * 20000
emit({"type": "system", "subtype": "init", "session_id": "s1"})
if kind == "tool":
    emit({"type": "user", "message": {"content": [{"type": "tool_result", "content": big}]}})
emit({"type": "result", "is_error": False, "subtype": "success",
      "result": big if kind == "result" else "FINAL ANSWER", "session_id": "s1"})
if kind == "after_result":
    emit({"type": "user", "message": {"content": [{"type": "tool_result", "content": big}]}})
"""
    target = CliRuntimeTarget("cc", tmp_path, command=[sys.executable, "-c", drain_stdin(script), oversized_kind], max_bytes=max_bytes)
    bseed(h)
    result = h.delivery_cycle("b", "s", target)
    if oversized_kind == "tool":
        assert result.status == "delivered"
        assert result.certainty == "TERMINAL"
        assert json.loads(responses(h)[0][4]) == "FINAL ANSWER"
    else:
        assert result.status == "uncertain"
        assert responses(h) == []
    assert "OVERSIZED_PRIVATE" not in json.dumps(list(target.evidence))
    counts = next(e for e in target.evidence if e["event"] == "event_counts")
    assert counts["oversized_event_count"] == 1


@pytest.mark.parametrize("max_bytes", [1000, 1_000_000])
@pytest.mark.parametrize("oversized_kind", ["tool", "answer", "completion", "after_completion"])
def test_cx_oversized_events_preserve_terminal_certainty(tmp_path, max_bytes, oversized_kind):
    """#164: only an intact answer and completion after the gap permit delivery."""
    h = BridgeHarness(tmp_path / "db")
    script = """
import json, sys
kind = sys.argv[1]
def emit(event):
    print(json.dumps(event))
emit({"type": "item.completed", "item": {"type": "agent_message", "text": "PRIVATE_NARRATION"}})
if kind == "tool":
    emit({"type": "item.completed", "item": {"type": "command_execution", "output": "OVERSIZED_PRIVATE" * 20000}})
emit({"type": "item.completed", "item": {"type": "agent_message", "text": "OVERSIZED_PRIVATE" * 20000 if kind == "answer" else "FINAL ANSWER"}})
emit({"type": "turn.completed", "padding": "OVERSIZED_PRIVATE" * 20000 if kind == "completion" else ""})
if kind == "after_completion":
    emit({"type": "error", "message": "OVERSIZED_PRIVATE" * 20000})
"""
    target = CliRuntimeTarget("cx", tmp_path, command=[sys.executable, "-c", drain_stdin(script), oversized_kind], max_bytes=max_bytes)
    bseed(h)
    result = h.delivery_cycle("b", "s", target)
    if oversized_kind == "tool":
        assert result.status == "delivered"
        assert result.certainty == "TERMINAL"
        assert json.loads(responses(h)[0][4]) == "PRIVATE_NARRATION\nFINAL ANSWER"
    else:
        assert result.status == "uncertain"
        assert responses(h) == []
    assert "OVERSIZED_PRIVATE" not in json.dumps(list(target.evidence))
    counts = next(e for e in target.evidence if e["event"] == "event_counts")
    assert counts["oversized_event_count"] == 1


def test_cx_final_answer_phase_is_the_reply():
    """Codex 0.177.0 labels the final agent_message phase `final_answer`; the reply must not be dropped."""
    from peerhub.extensions.adapters.event_parser import IncrementalEventParser

    p = IncrementalEventParser("cx")
    p.feed(b'{"type":"item.completed","item":{"type":"agent_message","phase":"commentary","text":"Looking."}}\n')
    p.feed(b'{"type":"item.completed","item":{"id":"item_0","type":"agent_message","text":"OK","phase":"final_answer"}}\n')
    p.feed(b'{"type":"turn.completed","usage":{"input_tokens":8,"output_tokens":1}}\n')
    p.close()
    assert p.parse() == "OK"
    assert not p.answer_loss
