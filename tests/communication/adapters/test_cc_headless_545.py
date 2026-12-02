"""#545: a headless cc run is told to stay in the foreground, and an uncertain end after a background task names that cause."""
from __future__ import annotations

import json

import pytest

from peerhub.extensions.adapters import cc
from peerhub.extensions.adapters.event_parser import IncrementalEventParser
from peerhub.extensions.adapters.registry import SPECS
from peerhub.extensions.runtime_contract import RuntimeTargetError
from tests.communication.adapters.conftest import calls
from tests.communication.adapters.test_t1_adapters import drain, rec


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
    assert cc.starts_background_task(event) is expected
    parser = IncrementalEventParser("cc")
    parser.feed((json.dumps(event) + "\n").encode())
    parser.close()
    assert parser.background_task is expected


def test_only_cc_streams_set_the_background_flag():
    parser = IncrementalEventParser("cx")
    parser.feed((json.dumps(_assistant(_tool("Bash", run_in_background=True))) + "\n").encode())
    assert parser.background_task is False


def test_an_uncertain_end_after_a_background_task_names_the_cause(mk):
    with pytest.raises(RuntimeTargetError, match="unparseable cc output") as raised:
        drain(mk("cc", "background").deliver("s", rec(), []))
    assert cc.BACKGROUND_CAUSE in str(raised.value)
    with pytest.raises(RuntimeTargetError, match="unparseable cc output") as plain:
        drain(mk("cc", "incomplete").deliver("s", rec(), []))
    assert cc.BACKGROUND_CAUSE not in str(plain.value)  # no background tool call, no claim about one


def test_the_launch_passes_the_note_to_the_cli(mk):
    adapter = mk("cc")
    drain(adapter.deliver("s", rec(), []))
    (call,) = calls(mk.log)
    assert call["argv"][-2:] == ["--append-system-prompt", cc.HEADLESS_NOTE]
