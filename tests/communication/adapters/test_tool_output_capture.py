"""Replay offline cx capture through the provider adapter and ask CLI."""
from __future__ import annotations

import json
import sys
from collections.abc import Iterable
from dataclasses import dataclass
from types import SimpleNamespace

import pytest

from peerhub.cli.app import main
from peerhub.cli.ask_capture_hint import incomplete_hint
from peerhub.extensions import ask as ask_module
from peerhub.extensions.adapters import cli_runtime
from tests.communication.helpers import drain_stdin
from tests.communication.test_reply_past_cap import _item

pytestmark = pytest.mark.platform_sensitive


def _line(event: dict) -> bytes:
    return json.dumps(event, separators=(",", ":")).encode("utf-8") + b"\n"


def cx_records(tool_count: int, commentary_count: int, *, final: bytes = b"OK") -> Iterable[bytes]:
    yield _line({"type": "thread.started", "thread_id": "t"})
    yield _line({"type": "turn.started"})
    for index in range(tool_count):
        yield _line(_item(f"c{index}", "command_execution", aggregated_output="o" * (16 * 1024)))
    for index in range(commentary_count):
        yield _line(_item(f"p{index}", "agent_message", text=f"step {index}", phase="commentary"))
    yield _line(_item("final", "agent_message", text=final.decode("utf-8"), phase="final"))
    yield _line({"type": "turn.completed", "usage": {"input_tokens": 1, "output_tokens": 1}})


@dataclass(frozen=True, slots=True)
class CliCapture:
    rc: int
    stdout: bytes
    stderr: bytes


class CaptureHarness:
    def __init__(self, workspace, records, monkeypatch, capsysbinary, *, max_bytes=1_048_576):
        self.workspace = workspace
        self.capture = capsysbinary
        self.provider_starts = 0
        self.terminal: dict = {}
        (workspace / "events.jsonl").write_bytes(b"".join(records))
        script = drain_stdin(
            "from pathlib import Path\n"
            "with Path('events.jsonl').open('rb') as events:\n"
            "    for line in events:\n"
            "        sys.stdout.buffer.write(line)\n"
        )
        self.target = cli_runtime.CliRuntimeTarget(
            "cx", workspace, command=[sys.executable, "-c", script], timeout_s=30,
            max_bytes=max_bytes, writable=True,
        )
        deliver = self.target.deliver

        class CountedTurn(cli_runtime.BoundedProcess):
            def start(turn, *, suspended=False):
                super().start(suspended=suspended)
                self.provider_starts += 1

        def capture_terminal(*args, **kwargs):
            for event in deliver(*args, **kwargs):
                if event[0] == "terminal":
                    self.terminal = event[1]
                yield event

        monkeypatch.setattr(cli_runtime, "BoundedProcess", CountedTurn)
        monkeypatch.setattr(self.target, "deliver", capture_terminal)
        monkeypatch.setattr(ask_module, "CliRuntimeTarget", lambda *a, **kw: self.target)

    def deliver(self) -> dict:
        record = SimpleNamespace(body="work", stream_id="s")
        for _ in self.target.deliver("capture-control", record, []):
            pass
        return self.terminal

    def ask(self, request_id: str, *, mode: str = "--json") -> CliCapture:
        rc = main([
            "--db", str(self.workspace / "core.db"), "ask", "cx", "work", "--writable",
            "--workspace", str(self.workspace), "--stream", "s", "--request-id", request_id, mode,
        ])
        output = self.capture.readouterr()
        return CliCapture(rc, output.out, output.err)


def test_incomplete_hint_report_only(tmp_path, monkeypatch, capsysbinary):
    *events, completed = cx_records(0, 0)
    events.append(_line(_item("open", "agent_message", "item.started", text="unfinished", phase="final")))
    harness = CaptureHarness(tmp_path, [*events, completed], monkeypatch, capsysbinary)
    terminal = harness.deliver()
    assert terminal["reply_complete"] is False
    assert "output_truncated" not in terminal and "oversized_event_count" not in terminal

    starts_before_ask = harness.provider_starts
    compact = harness.ask("r", mode="--quiet")
    assert compact.rc == 1
    assert b"cause=reply_incomplete" in compact.stdout
    assert harness.provider_starts - starts_before_ask == 1

    # I00 connects this helper and the structured resume_report_only action to ask.
    hint = incomplete_hint("cx", "s")
    assert "'cx'" in hint and "same stream 's'" in hint
    assert "new request ID" in hint and "report-only" in hint


def test_replay_after_capture(tmp_path, monkeypatch, capsysbinary):
    harness = CaptureHarness(tmp_path, cx_records(80, 64), monkeypatch, capsysbinary)
    first = harness.ask("r")
    assert first.rc == 0
    assert harness.terminal["response"] == "OK"
    assert harness.terminal["reply_complete"] is True
    assert harness.terminal["output_truncated"] is True
    assert "oversized_event_count" not in harness.terminal

    replay = harness.ask("r")
    assert replay.rc == 0
    original, repeated = json.loads(first.stdout), json.loads(replay.stdout)
    assert original["response_record_id"]
    for result in (original, repeated):
        assert result["response"] == "OK" and result["reply_complete"] is True
        assert result["response_record_id"] == original["response_record_id"]
    assert harness.provider_starts == 1
