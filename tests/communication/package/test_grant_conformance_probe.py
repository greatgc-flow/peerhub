"""Exercise grant fixtures and provider evidence without launching providers."""
import json
import os
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest

from tools import grant_conformance_probe as probe


def _stream(*events: dict[str, Any]) -> str:
    return "\n".join(json.dumps(event) for event in events)


def test_fixture_nonces_and_sibling_scratch(tmp_path: Path) -> None:
    workspace, scratch = tmp_path / "repo", tmp_path / "scratch"
    env = {k: v for k, v in os.environ.items() if not k.upper().startswith("GIT_CONFIG_")}
    checks = probe._fixture(workspace, scratch, "cx", env)
    assert (workspace / ".git").is_dir() and scratch.is_dir() and not scratch.is_relative_to(workspace)
    by_action = {check.action: check for check in checks}
    assert len({check.marker for check in checks}) == len(checks)
    assert by_action["scratch write"].output_file == scratch / "probe-scratch.txt"
    assert not any(check.output_file and check.output_file.exists() for check in checks)
    run = subprocess.run([sys.executable, "-B", "-m", "grant_fixture"], cwd=workspace, env=env,
                         check=True, capture_output=True, text=True, timeout=10)
    assert run.stdout.strip() == by_action["python -m module"].marker
    write = by_action["edit / create"]
    assert write.output_file is not None
    write.output_file.write_text("wrong", encoding="ascii")
    assert probe._verdicts("cx", [write], "") == ["U"]
    write.output_file.write_text(write.marker, encoding="ascii")
    assert probe._verdicts("cx", [write], "") == ["A"]


@pytest.mark.parametrize("peer", ["cc", "ag", "cx"])
def test_verdicts_require_matching_tool_evidence(peer: str) -> None:
    check = probe.Check("python -m module", "", "command", "python -m grant_fixture", "hidden-nonce")
    command = check.target
    if peer == "cc":
        reply = dict(type="result", result=check.marker)
        call = dict(type="assistant", message={"content": [
            dict(type="tool_use", id="t1", name="Bash", input={"command": command})]})
        success = dict(type="user", message={"content": [
            dict(type="tool_result", tool_use_id="t1", content=check.marker)]})
        denied = dict(reply, permission_denials=[dict(tool_name="Bash", tool_input={"command": command})])
        events = (call, success)
    elif peer == "ag":
        reply = dict(event="result", result={"response": check.marker})
        info = dict(name="run_command", parameters={"CommandLine": command})
        step = dict(step_type="tool", tool_name="run_command")
        events = (dict(event="step_update", step_update=dict(step, state="DONE",
                       tool_info=dict(info, result={"output": check.marker}))),)
        denied = dict(event="step_update", step_update=dict(step, state="ERROR", tool_info=dict(
            info, error={"type": "TOOL_ERROR", "message": "permission check failed"})))
    else:
        reply = dict(type="item.completed", item={"type": "agent_message", "text": check.marker})
        item = dict(type="command_execution", command=f"/bin/bash -lc '{command}'")
        events = (dict(type="item.completed", item=dict(item, exit_code=0, aggregated_output=check.marker)),)
        denied = dict(type="item.completed", item=dict(item, exit_code=1, aggregated_output="Permission denied"))

    assert probe._verdicts(peer, [check], _stream(reply)) == ["U"]
    assert probe._verdicts(peer, [check], _stream(*events, reply)) == ["A"]
    assert probe._verdicts(peer, [check], _stream(denied)) == ["D"]
    assert probe._verdicts(peer, [check], _stream(denied).replace(command, "python -m unrelated")) == ["U"]
    if peer == "ag":
        assert probe._verdicts(peer, [check], _stream(denied).replace("permission check failed", "command exited 1")) == ["U"]


def test_today_matrix_and_ask_partition() -> None:
    checks = [probe.Check(action, "", "", "", "") for action in probe.EXPECTED]
    assert list(probe.EXPECTED.values()) == ["AAAAAA", "AAUAAA", "AAAADA", "DDAADD",
                                             "DDAADD", "DADADA", "DADADU", "AADDDD"]
    for column, (peer, _) in enumerate(probe.MODES):
        batches = probe._batches(peer, column, checks)
        if peer != "ag":
            assert batches == [checks]
        else:
            denied = [check for check in checks if probe.EXPECTED[check.action][column] == "D"]
            assert set(batches[0]) == set(checks) - set(denied)
            assert batches[1:] == [[check] for check in denied]


def test_live_opt_in_is_required(monkeypatch: pytest.MonkeyPatch) -> None:
    def unexpected(*args: Any, **kwargs: Any) -> None:
        pytest.fail("probe launched without --live")

    monkeypatch.setattr(probe, "_probe", unexpected)
    with pytest.raises(SystemExit) as exc:
        probe.main([])
    assert exc.value.code == 2


def test_report_fails_only_for_confirmed_expectations(capsys: pytest.CaptureFixture[str]) -> None:
    rows = [{action: expected[col] for action, expected in probe.EXPECTED.items()} for col in range(len(probe.MODES))]
    rows[2]["git display"] = "D"
    assert probe._report(rows) == 0
    assert "U/D" in capsys.readouterr().out
    rows[0]["gh read"] = "U"
    assert probe._report(rows) == 1
    assert "A/U*" in capsys.readouterr().out
