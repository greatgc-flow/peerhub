"""#303 B1/B1': cc `result.permission_denials` surface as redacted `denied_actions`; empty reply => denied_empty."""
from __future__ import annotations

import json
import sys
import textwrap

from peerhub.extensions.adapters import CliRuntimeTarget
from peerhub.extensions.adapters.cc import cc_permission_denials
from tests.communication.bridge_helpers import FAKE_CLI_DELIVERY_TIMEOUT_S, bseed, sql
from tests.communication.helpers import drain_stdin

PY = sys.executable


def _result(denials, text: str = "", **extra) -> str:
    event = {"type": "result", "subtype": "success", "is_error": False, "result": text,
             "session_id": "sess-1", "permission_denials": denials, **extra}
    return json.dumps({"type": "system", "subtype": "init"}) + "\n" + json.dumps(event) + "\n"


def test_cc_permission_denials_names_tool_and_command_defensively():
    denials = [
        {"tool_name": "Bash", "tool_use_id": "t1", "tool_input": {"command": "peerhub --version"}},
        {"tool_name": "Bash", "tool_use_id": "t2", "tool_input": {"command": "peerhub --version"}},  # duplicate
        {"tool_name": "Edit", "tool_input": {"file_path": "a.py", "new_string": "x"}},
        {"tool_name": "WebFetch", "tool_input": {}},
        {"tool_name": "", "tool_input": {"command": "x"}}, {"tool_input": {"command": "y"}}, "junk", 7, None,
    ]
    assert cc_permission_denials(_result(denials)) == ["Bash: peerhub --version", "Edit: a.py", "WebFetch"]
    assert cc_permission_denials(_result([])) == []
    assert cc_permission_denials(_result("nope")) == []
    assert cc_permission_denials('{"type":"result","is_error":false}') == []
    assert cc_permission_denials("not json") == []


def test_cc_permission_denials_reads_only_the_final_result_event():
    first = json.loads(_result([{"tool_name": "Bash", "tool_input": {"command": "old"}}]).splitlines()[1])
    last = json.loads(_result([{"tool_name": "Bash", "tool_input": {"command": "new"}}]).splitlines()[1])
    assert cc_permission_denials(json.dumps(first) + "\n" + json.dumps(last)) == ["Bash: new"]


def _script(stdout: str) -> str:
    return drain_stdin(textwrap.dedent(f"""
        sys.stdout.write({stdout!r})
        sys.stdout.flush()
    """))


def _deliver_terminal(bridge_h, stream: str, target: CliRuntimeTarget):
    (rec,) = bseed(bridge_h, stream=stream)
    res = bridge_h.delivery_cycle("b", stream, target)
    assert res.status == "delivered" and res.certainty == "TERMINAL", (
        f"{stream}: expected terminal delivery, got {res.status}/{res.certainty}: {res.detail}"
    )
    # Read the persisted envelope that ask replays.
    ((stored,),) = sql(bridge_h, "SELECT result_json FROM bridge_deliveries WHERE record_id=?", (rec.record_id,))
    assert stored is not None, f"{stream}: terminal delivery has no stored result"
    return json.loads(stored)


def _terminal(bridge_h, tmp_path, stdout: str, stream: str = "s_den"):
    ws = tmp_path / f"ws_{stream}"
    ws.mkdir()
    target = CliRuntimeTarget("cc", ws, command=[PY, "-c", _script(stdout)],
                              timeout_s=FAKE_CLI_DELIVERY_TIMEOUT_S)
    return _deliver_terminal(bridge_h, stream, target)


def test_cc_runtime_emits_redacted_truncated_denied_actions_when_reply_empty(bridge_h, tmp_path):
    secret_cmd = "curl -H 'Authorization: Bearer abcdefghijklmnop12345' https://x " + "a" * 200
    stdout = _result([{"tool_name": "Bash", "tool_input": {"command": secret_cmd}}])
    detail = _terminal(bridge_h, tmp_path, stdout)
    assert detail["empty_response"] is True
    (entry,) = detail["denied_actions"]
    assert entry.startswith("Bash: curl -H 'Authorization: [REDACTED]")  # redacted BEFORE the 120-char cut
    assert "abcdefghijklmnop12345" not in entry and entry.endswith("...[truncated]")
    assert len(entry) <= 120 + len("...[truncated]")


def test_cc_runtime_also_surfaces_denials_when_reply_has_text(bridge_h, tmp_path):
    stdout = _result([{"tool_name": "Bash", "tool_input": {"command": "peerhub --version"}}], text="I could not run it.")
    detail = _terminal(bridge_h, tmp_path, stdout, stream="s_den_text")
    assert detail["denied_actions"] == ["Bash: peerhub --version"]
    assert "empty_response" not in detail


def test_cc_runtime_without_denials_has_no_denied_actions(bridge_h, tmp_path):
    detail = _terminal(bridge_h, tmp_path, _result([]), stream="s_den_none")
    assert "denied_actions" not in detail


def test_cc_empty_reply_with_denials_becomes_denied_empty_and_replays(tmp_path):
    from peerhub.extensions.ask import ask
    from tests.communication.fakes import FakeRuntimeTarget

    rt = FakeRuntimeTarget()
    rt.script_deliver(
        ("started", "exec-cc-denied"),
        ("terminal", {"response": "", "empty_response": True, "task_effects": "unverified",
                      "denied_actions": ["Bash: peerhub --version"]}),
    )
    res = ask(tmp_path / "core.db", "cc", "run it", runtime=rt)
    assert res["status"] == "denied_empty" and res["certainty"] == "TERMINAL"
    assert res["denied_actions"] == ["Bash: peerhub --version"]
    assert res["error"]["message"].startswith("cc denied tool action(s): Bash: peerhub --version")
    replay = ask(tmp_path / "core.db", "cc", "run it", request_id=res["request_id"], runtime=rt)
    assert replay["status"] == "denied_empty" and replay["denied_actions"] == ["Bash: peerhub --version"]
    assert replay["error"]["message"].startswith("cc denied tool action(s)")


def test_cc_denials_survive_stdout_truncation(bridge_h, tmp_path):
    """The result event is parsed incrementally; a flood after it that evicts it from the retained window must not lose denials."""
    result = json.loads(_result([{"tool_name": "Bash", "tool_input": {"command": "peerhub --version"}}]).splitlines()[1])
    script = textwrap.dedent(f"""
        import sys, json
        chunk = ("log line " * 10 + "\\n") * 2000
        for _ in range(3):
            sys.stdout.write(chunk)
        sys.stdout.write(json.dumps({result!r}) + "\\n")
        for _ in range(3):
            sys.stdout.write(chunk)
        sys.stdout.flush()
    """)
    ws = tmp_path / "ws_trunc"
    ws.mkdir()
    target = CliRuntimeTarget("cc", ws, command=[PY, "-c", drain_stdin(script)],
                              timeout_s=FAKE_CLI_DELIVERY_TIMEOUT_S, max_bytes=100_000)
    stored = _deliver_terminal(bridge_h, "s_den_trunc", target)
    assert stored["denied_actions"] == ["Bash: peerhub --version"]


def test_ask_denied_empty_guidance_is_provider_neutral():
    from peerhub.cli.recovery import REGISTRY

    entry = REGISTRY["ask_denied_empty"]
    assert "<peer>" not in entry.why
    argv = entry.recover[0]["argv"]
    assert argv[:3] == ["peerhub", "ask", "PEER_ID"] and "ag" not in argv


def test_ask_denied_empty_says_what_denied_actions_holds_and_where_the_cause_is(capsys):
    """#391 P1: ag reports tool names only (the path or command is intentionally not read, #371); cc reports `Tool: detail`."""
    from peerhub.cli.app import main
    from peerhub.cli.recovery import REGISTRY, RESULT_STATUS_REGISTRY

    why = REGISTRY["ask_denied_empty"].why
    assert "names or commands" not in why  # the old text promised commands that ag never reports
    for needle in ("For ag, denied_actions reports only the tool names",
                   "the path or command of a denied action is intentionally not read",
                   "a command line can hold secrets",
                   "For cc, each entry is `Tool: detail`",
                   "`peerhub explain ag-recipe`", "allow-list scope"):
        assert needle in why, needle
    safe_action = RESULT_STATUS_REGISTRY["denied_empty"].safe_action
    assert "the denied tool names are in denied_actions" not in safe_action
    assert "not the path or command" in safe_action and "`peerhub explain ag-recipe`" in safe_action
    assert main(["explain", "ask_denied_empty"]) == 0
    out = capsys.readouterr().out
    assert "reports only the tool names" in out and "intentionally not read" in out and "peerhub explain ag-recipe" in out
