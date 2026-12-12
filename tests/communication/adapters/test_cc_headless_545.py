"""#545: a headless cc run is told to stay in the foreground, and an uncertain end after a background task names that cause."""
from __future__ import annotations

import json

import pytest

from peerhub.extensions.adapters import cc
from peerhub.extensions.adapters.event_parser import IncrementalEventParser
from peerhub.extensions.adapters.registry import SPECS
from peerhub.extensions.runtime_contract import RuntimeTargetError
from tests.communication.adapters.conftest import calls
from tests.communication.adapters.test_t1_adapters import bridge_cycle, drain, rec


def _assistant(*blocks: dict) -> dict:
    return {"type": "assistant", "message": {"content": list(blocks)}}


def _tool(name: str, **tool_input) -> dict:
    return {"type": "tool_use", "id": "t1", "name": name, "input": tool_input}


@pytest.mark.parametrize("writable", [False, True])
def test_every_headless_launch_carries_the_foreground_rule(writable):
    for session in (None, "opaque.A_1:-"):
        argv = SPECS["cc"].argv("m", "high", "question", writable, session)
        assert argv[-2:] == ["--append-system-prompt", cc.HEADLESS_NOTE]
        assert argv.count("--append-system-prompt") == 1
    assert "foreground" in cc.HEADLESS_NOTE and "run_in_background" in cc.HEADLESS_NOTE
    # 2026-12-02: ~100 recorded denials were commands that began with `cd "<workspace>"` (a compound command is denied).
    assert "already the workspace" in cc.HEADLESS_NOTE and "`cd`" in cc.HEADLESS_NOTE
    assert "No approval is possible" in cc.HEADLESS_NOTE and "report what was denied" in cc.HEADLESS_NOTE  # #676
    assert not set('&|<>^%"\r\n\0!') & set(cc.HEADLESS_NOTE)  # a .cmd wrapper rejects these (process.check_argv)


@pytest.mark.parametrize("event,expected", [
    (_assistant(_tool("Bash", command="pytest", run_in_background=True)), True),
    (_assistant({"type": "text", "text": "hi"}, _tool("Monitor", target="x")), True),
    (_assistant(_tool("Bash", command="pytest", run_in_background=False)), False),
    (_assistant(_tool("Bash", command="pytest")), False),
    (_assistant({"type": "text", "text": "run_in_background"}), False),
    ({"type": "user", "message": {"content": [_tool("Bash", run_in_background=True)]}}, False),
    ({"type": "assistant", "message": "text"}, False),
    ({"type": "result"}, False),
])
def test_the_cc_decoder_sees_a_background_tool_use(event, expected):
    assert cc.requests_background_task(event) is expected
    assert SPECS["cc"].requests_background_task(event) is expected
    parser = IncrementalEventParser("cc", spec=SPECS["cc"])
    parser.feed((json.dumps(event) + "\n").encode())
    parser.close()
    assert parser.background_task is expected


def test_only_a_provider_that_decodes_the_request_sets_the_background_flag():
    line = (json.dumps(_assistant(_tool("Bash", run_in_background=True))) + "\n").encode()
    for kind in ("cx", "ag"):  # their specs know no background request
        parser = IncrementalEventParser(kind, spec=SPECS[kind])
        parser.feed(line)
        assert parser.background_task is False
    bare = IncrementalEventParser("cc")  # shared parser code decodes nothing without a provider spec
    bare.feed(line)
    assert bare.background_task is False


def test_the_cause_says_the_run_requested_a_background_task_never_that_it_started_one():
    assert "requested" in cc.BACKGROUND_CAUSE and "denied" in cc.BACKGROUND_CAUSE and "started" not in cc.BACKGROUND_CAUSE
    assert SPECS["cc"].background_cause == cc.BACKGROUND_CAUSE and SPECS["cx"].background_cause is None


def test_an_uncertain_end_after_a_background_task_names_the_cause(mk):
    with pytest.raises(RuntimeTargetError, match="unparseable cc output") as raised:
        drain(mk("cc", "background").deliver("s", rec(), []))
    assert cc.BACKGROUND_CAUSE in str(raised.value)
    with pytest.raises(RuntimeTargetError, match="unparseable cc output") as plain:
        drain(mk("cc", "incomplete").deliver("s", rec(), []))
    assert cc.BACKGROUND_CAUSE not in str(plain.value)  # no background tool call, no claim about one


def test_a_nonzero_exit_after_a_background_request_keeps_the_cause(mk):
    with pytest.raises(RuntimeTargetError, match="cc exited 1: command interrupted") as raised:
        drain(mk("cc", "background_exit").deliver("s", rec(), []))
    assert cc.BACKGROUND_CAUSE in str(raised.value)
    with pytest.raises(RuntimeTargetError) as plain:
        drain(mk("cc", "nonzero").deliver("s", rec(), []))
    assert cc.BACKGROUND_CAUSE not in str(plain.value)


def test_a_silence_timeout_after_a_background_request_keeps_the_cause(mk):
    event = drain(mk("cc", "background_silent", silence_timeout_s=1).deliver("s", rec(), []))[-1]
    assert event[:2] == ("timeout", 1)
    assert event[3]["kind"] == "silence" and event[3]["background_cause"] == cc.BACKGROUND_CAUSE


def test_a_wall_clock_timeout_after_a_background_request_reaches_the_bridge_cause(tmp_path, mk):
    events = drain(mk("cc", "background_hang", timeout_s=1).deliver("s", rec(), []))
    timeout = events[-1]
    assert timeout[0] == "timeout" and timeout[3]["background_cause"] == cc.BACKGROUND_CAUSE
    _, _, res = bridge_cycle(tmp_path, mk("cc", "background_hang", timeout_s=1))
    assert res.status == "uncertain" and res.certainty == "STARTED" and cc.BACKGROUND_CAUSE in res.detail["error"]
    _, _, plain = bridge_cycle(tmp_path / "plain", mk("cc", "hang", timeout_s=1))
    assert plain.status == "uncertain" and "timed out" in plain.detail["error"]
    assert cc.BACKGROUND_CAUSE not in plain.detail["error"]


def test_plain_cli_total_timeout_keeps_its_cause(mk):
    timeout = drain(mk("cc", "hang", timeout_s=1).deliver("s", rec(), []))[-1]
    assert timeout[0] == "timeout" and timeout[3]["kind"] == "total"
    assert "timed out" in timeout[3]["error"]


def test_a_terminated_delivery_after_a_background_request_keeps_the_cause(tmp_path, mk):
    import time
    from concurrent.futures import ThreadPoolExecutor

    ready = tmp_path / "ready"
    adapter = mk("cc", "background_hang", env_extra={"FAKE_READY": str(ready)}, timeout_s=60)
    delivery = adapter.deliver("session", rec(), [])
    assert next(delivery)[0] == "started"
    with ThreadPoolExecutor(max_workers=1) as worker:
        outcome = worker.submit(lambda: list(delivery))
        deadline = time.monotonic() + 15
        while not ready.exists():
            assert time.monotonic() < deadline, "the fake never wrote its request"
            time.sleep(0.02)
        time.sleep(1.0)  # the parser has read the request line
        adapter.terminate("session")
        with pytest.raises(RuntimeTargetError, match="aborted by termination request") as raised:
            outcome.result(timeout=20)
    assert cc.BACKGROUND_CAUSE in str(raised.value)


def test_a_bridge_failure_after_a_background_request_stores_the_cause(tmp_path, mk):
    _, _, res = bridge_cycle(tmp_path, mk("cc", "background_exit"))
    assert res.status == "uncertain" and cc.BACKGROUND_CAUSE in res.detail["error"]


def test_the_launch_passes_the_note_to_the_cli(mk):
    adapter = mk("cc")
    drain(adapter.deliver("s", rec(), []))
    (call,) = calls(mk.log)
    assert call["argv"][-2:] == ["--append-system-prompt", cc.HEADLESS_NOTE]
