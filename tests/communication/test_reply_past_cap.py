"""#667: a reply that arrives after the output cap is spent on tool output stays complete."""
from __future__ import annotations

import json
import sys

import pytest

from peerhub._reply_completeness import reply_evidence
from peerhub.extensions.adapters import CliRuntimeTarget
from peerhub.extensions.adapters.event_parser import MAX_EVENT_BYTES, MAX_OPEN_REPLY_ITEMS, IncrementalEventParser, parse_provider_events
from peerhub.extensions.adapters.registry import CX_SPEC
from tests.communication.helpers import drain_stdin

pytestmark = pytest.mark.platform_sensitive
PY = sys.executable


def _item(item_id: str, kind: str, event: str = "item.completed", **fields) -> dict:
    return {"type": event, "item": {"id": item_id, "type": kind, **fields}}


def _stream(reply: str, tool_events: int, tool_bytes: int, commentary: int = 0) -> bytes:
    lines = [{"type": "thread.started", "thread_id": "t"}, {"type": "turn.started"}]
    for i in range(commentary):
        lines.append(_item(f"p{i}", "agent_message", text=f"step {i}", phase="commentary"))
    for i in range(tool_events):
        lines.append(_item(f"c{i}", "command_execution", aggregated_output="o" * tool_bytes))
    lines += [_item("m", "agent_message", text=reply, phase="final"),
              {"type": "turn.completed", "usage": {"input_tokens": 1, "output_tokens": 1}}]
    return b"\n".join(json.dumps(e).encode() for e in lines) + b"\n"


def _ask(tmp_path, monkeypatch, capsys, data: bytes, cap: int) -> dict:
    from peerhub.cli.app import main
    from peerhub.extensions import ask as ask_module

    (tmp_path / "events.jsonl").write_bytes(data)
    script = "import sys; from pathlib import Path; sys.stdout.buffer.write(Path('events.jsonl').read_bytes())"
    runtime = CliRuntimeTarget("cx", tmp_path, command=[PY, "-c", drain_stdin(script)], timeout_s=30.0,
                               max_bytes=cap, writable=True)
    monkeypatch.setattr(ask_module, "CliRuntimeTarget", lambda *a, **kw: runtime)
    main(["--db", str(tmp_path / "core.db"), "ask", "cx", "work", "--stream", "s", "--request-id", "r", "--json"])
    return json.loads(capsys.readouterr().out)


@pytest.mark.parametrize("tool_bytes", [20_000, MAX_EVENT_BYTES + 1000])
def test_reply_after_tool_output_past_cap_is_complete(tmp_path, monkeypatch, capsys, tool_bytes):
    payload = _ask(tmp_path, monkeypatch, capsys, _stream("DONE: landed", 6, tool_bytes), cap=100_000)
    assert payload["response"] == "DONE: landed"
    assert payload["reply_complete"] is True and payload["output_truncated"] is True


def test_reply_after_many_progress_messages_is_complete(tmp_path, monkeypatch, capsys):
    data = _stream("DONE: landed", 3, 20_000, commentary=MAX_OPEN_REPLY_ITEMS * 3)
    payload = _ask(tmp_path, monkeypatch, capsys, data, cap=4_000_000)
    assert payload["response"] == "DONE: landed"
    assert payload["reply_complete"] is True and "output_truncated" not in payload


def test_reply_larger_than_cap_fails_closed(tmp_path, monkeypatch, capsys):
    lines = [{"type": "thread.started", "thread_id": "t"}, {"type": "turn.started"}]
    lines += [_item(f"f{i}", "agent_message", text="R" * 200, phase="final") for i in range(30)]
    lines.append({"type": "turn.completed"})
    data = b"\n".join(json.dumps(e).encode() for e in lines) + b"\n"
    payload = _ask(tmp_path, monkeypatch, capsys, data, cap=1_000)
    assert payload["reply_complete"] is False and payload["response"] is None
    assert payload["class"] == "response_output_failed"


@pytest.mark.parametrize("phase", [{}, {"phase": "final"}], ids=["no_phase", "final"])
@pytest.mark.parametrize("texts", [("a", "B" * 5_000, "c"), ("B" * 5_000,), ("a", *("BCD"[i] * 230_000 for i in range(3)), "e")],
                         ids=["long_middle", "one_long", "most_of_the_cap"])
def test_reply_below_cap_keeps_every_message(tmp_path, monkeypatch, capsys, phase, texts):
    """Messages past half of the limit were evicted by later ones, although the limit itself was not reached."""
    lines = [{"type": "thread.started", "thread_id": "t"}, {"type": "turn.started"}]
    lines += [_item(f"m{i}", "agent_message", text=text, **phase) for i, text in enumerate(texts)]
    lines.append({"type": "turn.completed", "usage": {"input_tokens": 1, "output_tokens": 1}})
    data = b"\n".join(json.dumps(e).encode() for e in lines) + b"\n"
    replay = parse_provider_events(CX_SPEC, data.decode())
    assert replay.parse() == "\n".join(texts) and not replay.truncated and not replay.answer_loss
    payload = _ask(tmp_path, monkeypatch, capsys, data, cap=1_000_000)
    assert payload["response"] == "\n".join(texts) and payload["reply_complete"] is True
    assert "output_truncated" not in payload


def test_settled_item_id_reuse_after_retirement_stays_a_gap():
    parser = IncrementalEventParser("cx", spec=CX_SPEC)
    events = [{"type": "thread.started", "thread_id": "t"}, {"type": "turn.started"}]
    events += [_item(f"p{i}", "agent_message", text="s", phase="commentary") for i in range(MAX_OPEN_REPLY_ITEMS + 5)]
    events += [_item("p0", "agent_message", text="other", phase="commentary"),
               _item("m", "agent_message", text="DONE", phase="final"), {"type": "turn.completed"}]
    for event in events:
        parser.feed(json.dumps(event).encode() + b"\n")
    parser.close()
    assert parser.parse() == "DONE" and parser.answer_loss is True


def _retired_set_reply(*, overflow: bool = False) -> IncrementalEventParser:
    parser = IncrementalEventParser("cx", spec=CX_SPEC)
    *activity, completion = _stream("OK", 0, 0, commentary=65_599).splitlines(keepends=True)
    for line in activity:
        parser.feed(line)
    if overflow:
        extra = _item("extra", "agent_message", text="step", phase="commentary")
        parser.feed(json.dumps(extra).encode() + b"\n")
    parser.feed(completion)
    parser.close()
    return parser


def test_retired_set_full():
    parser = _retired_set_reply()
    assert parser.parse() == "OK"
    assert reply_evidence(terminal=parser.has_success, answer_loss=parser.answer_loss)["reply_complete"] is True


def test_retired_set_overflow():
    parser = _retired_set_reply(overflow=True)
    assert parser.parse() == "OK"
    assert parser.answer_loss is True
    assert reply_evidence(terminal=parser.has_success, answer_loss=parser.answer_loss)["reply_complete"] is False
