"""Claude Code fallback model evidence survives delivery and replay."""
import json
import sys
from collections.abc import Mapping
from pathlib import Path

import pytest

from peerhub.cli.app import build_parser
from peerhub.cli.ask_cmd import _print_ask_result
from peerhub.cli.ask_receipts import emit_receipt
from peerhub.extensions.adapters import CliRuntimeTarget
from peerhub.extensions.adapters.event_parser import parse_provider_events
from peerhub.extensions.adapters.registry import SPECS
from peerhub.extensions.ask import _read_delivery_result
from peerhub.extensions.bridge_claims import read_snapshot
from tests.communication.adapters.conftest import FAKE
from tests.communication.bridge_helpers import FAKE_CLI_DELIVERY_TIMEOUT_S
from tests.communication.harness.bridge import BridgeHarness
from tests.communication.helpers import req


REQUESTED = "claude-fable-5-2"
ANSWERING = "claude-fable-5-1"
INIT = {"type": "system", "subtype": "init", "session_id": "s1", "model": REQUESTED}
ASSISTANT = {"type": "assistant", "message": {"model": ANSWERING, "content": [{"type": "text", "text": "OK"}]}}
SUBAGENT = {"type": "assistant", "parent_tool_use_id": "tool1",
            "message": {"model": "claude-haiku-5-5", "content": [{"type": "text", "text": "Subtask completed"}]}}
RESULT = {"type": "result", "subtype": "success", "is_error": False, "result": "OK", "session_id": "s1"}


def stream_json(*events: Mapping[str, object]) -> str:
    return "".join(json.dumps(event) + "\n" for event in events)


@pytest.mark.parametrize(("events", "expected"), [
    ([INIT, ASSISTANT, SUBAGENT, {**RESULT, "modelUsage": {REQUESTED: {}, ANSWERING: {}}}], ANSWERING),
    ([INIT, {**RESULT, "model": ANSWERING}], ANSWERING),
    ([INIT, {**RESULT, "modelUsage": {ANSWERING: {}}}], ANSWERING),
    ([INIT, {**RESULT, "model_usage_since_last_result": {ANSWERING: {}}, "modelUsage": {REQUESTED: {}}}], ANSWERING),
    ([INIT, {**RESULT, "modelUsage": {REQUESTED: {}, ANSWERING: {}}}], None),
    ([INIT, SUBAGENT, RESULT], REQUESTED),
    ([{**INIT, "model": "invalid\x1b[31m"}, RESULT], None),
    ([RESULT], None),
    ([INIT, ASSISTANT, RESULT, INIT], None),
])
def test_cc_answering_model_stream(events: list[Mapping[str, object]], expected: str | None) -> None:
    parser = parse_provider_events(SPECS["cc"], stream_json(*events))
    assert parser.cc_answering_model() == expected


def test_cc_fallback_model_in_receipts_and_replay(
    bridge_h: BridgeHarness, tmp_path: Path, capsys: pytest.CaptureFixture[str],
) -> None:
    replay_file = tmp_path / "cc-fallback.ndjson"
    replay_file.write_bytes(stream_json(INIT, ASSISTANT, SUBAGENT, RESULT).encode())
    target = CliRuntimeTarget("cc", tmp_path, model=REQUESTED, command=[sys.executable, FAKE],
                              timeout_s=FAKE_CLI_DELIVERY_TIMEOUT_S,
                              env_extra={"FAKE_MODE": "replay", "FAKE_REPLAY": str(replay_file),
                                         "FAKE_VERSION": "2.1.345 (Claude Code)"})
    bridge_h.create_peer({"peer_id": "lead"})
    bridge_h.create_peer({"peer_id": "cc"})
    bridge_h.create_stream({"stream_id": "s", "members": ["lead", "cc"]})
    prompt = bridge_h.append_record(req(body="Answer the question", key="fallback", author="lead"))
    cycle = bridge_h.bridge.delivery_cycle("cc", "s", target)
    assert cycle.status == "delivered", cycle.detail
    with read_snapshot(bridge_h.db_path) as conn:
        delivery = conn.execute("SELECT * FROM bridge_deliveries WHERE delivery_id=?", (cycle.delivery_id,)).fetchone()
        result = _read_delivery_result(conn, delivery, "cc", "cc")
    result.update(requested_record_id=prompt.record_id, stream_id="s")
    assert result["status"] == "recovered_terminal"
    assert result["answering_model"] == ANSWERING

    args = build_parser().parse_args(["ask", "cc", "Answer the question", "--model", REQUESTED, "--quiet"])
    assert emit_receipt(args, result, 0) == 0
    row, = json.loads(capsys.readouterr().out)["rows"]
    assert row["status"] == "recovered_terminal"
    assert row["answering_model"] == ANSWERING

    _print_ask_result(args, result, {"class": "ok"}, 0)
    text = capsys.readouterr().out
    assert f" model={REQUESTED} " in text
    assert f" answering_model={ANSWERING}" in text
