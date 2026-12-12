"""#1043: read-only ag pins toolPermission=request-review per ask and verifies it from agy's own init event."""
from __future__ import annotations

import json
from pathlib import Path

import pytest

from peerhub.extensions.adapters import ag
from peerhub.extensions.adapters.ag import AgSpec
from peerhub.extensions.adapters.process import ProcessResult
from peerhub.extensions.adapters.sanitize import Sanitizer
from peerhub.extensions.runtime_contract import PrespawnError, RuntimeTargetError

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
            assert settings.get("toolPermission") == (None if writable else "request-review")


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


def test_writable_turns_do_not_require_the_pin():
    assert json.loads(_deliver(ALWAYS, writable=True))["response"].startswith("Ran `python -c")


def test_read_only_argv_transport_is_refused_before_launch():
    ag.require_read_only_stream(True)
    with pytest.raises(PrespawnError, match="stream-json transport to verify toolPermission=request-review"):
        ag.require_read_only_stream(False)
