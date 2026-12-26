"""Offline regressions for compact ask and plan output."""
from __future__ import annotations

import json
import os
import re
import shutil
import sqlite3
import subprocess
from contextlib import closing, nullcontext
from io import BytesIO
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from peerhub.cli import ask_cmd
from peerhub.cli.app import build_parser, main
from peerhub.extensions import ask as ask_module
from peerhub.extensions.adapters import ag_transport, common
from peerhub.extensions.adapters import cx as cx_module
from peerhub.extensions.adapters.cx import CxSpec
from peerhub.extensions.runtime_contract import PrespawnError, reply_evidence
from peerhub.extensions.workspace_changes import scope_breach

REAL_DETECT = ag_transport._detect_ag_transport  # captured before the communication conftest forces argv
COMPLETE = reply_evidence(terminal=True, answer_loss=False)


def test_workspace_receipt_preserves_scope_and_cap(monkeypatch, capsys):
    record_id = "rec-123456789abc"
    result = dict(status="delivered", certainty="TERMINAL", record_id=record_id, requested_record_id=record_id,
                  response="done", stream_id="work", response_record_id="rec-aaaaaaaaaaaa", response_position=2, **COMPLETE,
                  workspace_changes={"status": "observed", "count": 0, "files": [], "head_changed": False,
                                     "partial": False, "comparison_complete": False})
    result["scope_breach"] = scope_breach(result["workspace_changes"], ["partial.txt"])
    monkeypatch.setattr(ask_module, "ask", lambda *args, **kwargs: result.copy())
    argv = ["--db", "unused.db", "ask", "cx", "brief", "--writable", "--expect-paths", "partial.txt"]
    assert main([*argv, "--receipt-only"]) == 0
    output = capsys.readouterr()
    delivered, = json.loads(output.out)["rows"]
    assert delivered["scope"] == "observed_clean" and delivered["inspect"] is False
    assert "workspace" not in delivered  # delivered unborn-HEAD control

    result.update(status="uncertain", certainty="STARTED", reason="reply_incomplete", response=None,
                  response_record_id=None, response_position=None, reply_issue="non_json_output",
                  answering_model="m" * 800, ag_sandbox_bypass=["한" * 200])
    result["workspace_changes"]["head_changed"] = True
    for mode in (["--quiet"], ["--response-out", "unused-workspace-reply.txt"]):
        assert main([*argv, *mode]) == 1
        compact = capsys.readouterr()
        assert len(compact.out.splitlines()) == 1 and "changed=0" in compact.out and compact.err == ""
    assert main([*argv, "--receipt-only"]) == 1
    output = capsys.readouterr()
    row, = json.loads(output.out)["rows"]
    assert len(output.out.encode("utf-8")) <= 1000
    assert (row["workspace"], row["evidence_ref"], row["inspect"]) == ("changed", record_id, True)
    assert row["ag_sandbox_bypass"] and row["reply_issue"] == "non_json_output"


def test_default_ask_prints_only_result_locator(monkeypatch, capsys):
    clock = 10.0
    monkeypatch.setattr(ask_cmd, "time", SimpleNamespace(monotonic=lambda: clock))

    def measurements(db, ask_id):
        assert Path(db).name == "unused.db" and ask_id == "ask-id"
        return dict(profile="cx.standard", model="model-x", input_tokens=None, output_tokens=None)

    monkeypatch.setattr("peerhub.extensions.profile_stats.read_receipt_measurements", measurements)
    result = dict(status="delivered", certainty="TERMINAL", record_id="ask-id", requested_record_id="ask-id",
                  stream_id="review", response_position=4, response="first line\nsecond line", **COMPLETE)

    def deliver(*args, **options):
        nonlocal clock
        clock += 1.25
        options["on_timeout_checkpoint"](900)
        if options["on_output"]:
            options["on_output"](result["response"])
        return result.copy()

    monkeypatch.setattr(ask_module, "ask", deliver)
    cmd = ["--db", "unused.db", "ask", "cx", "brief", "--stream", "review"]
    assert main(cmd) == 0
    captured = capsys.readouterr()
    assert captured.out.splitlines() == ["ASK-RESULT id=ask-id status=delivered reply=review@4 "
                                         "profile=cx.standard model=model-x ms=1250"]
    assert captured.err == ""
    assert main([*cmd, "--verbose"]) == 0
    captured = capsys.readouterr()
    assert captured.out.splitlines() == result["response"].splitlines()
    assert "Ask checkpoint" in captured.err
    assert main([*cmd, "--json"]) == 0
    assert json.loads(capsys.readouterr().out)["response"] == result["response"]


@pytest.mark.parametrize("files", [[], ["src/one.py", "src/two.py"]], ids=["in_scope", "breach"])
def test_default_ask_marks_observed_path_breaches(files, monkeypatch, capsys):
    def deliver(*args, expect_paths, **options):
        breach = dict(status="observed", expected=expect_paths, count=len(files), files=files)
        return dict(status="delivered", certainty="TERMINAL", record_id="ask-id", requested_record_id="ask-id",
                    stream_id="review", response_position=4, response="done", scope_breach=breach, **COMPLETE)

    monkeypatch.setattr(ask_module, "ask", deliver)
    cmd = ["--db", "unused.db", "ask", "cx", "brief", "--writable", "--expect-paths", "docs/*"]
    assert main(cmd) == 0
    captured = capsys.readouterr()
    marker = f" breach={len(files)}" if files else ""
    assert re.fullmatch(rf"ASK-RESULT id=ask-id status=delivered reply=review@4{marker} profile=\? model=\? ms=\d+\n",
                        captured.out)
    assert captured.err == ""
    assert main([*cmd, "--verbose"]) == 0
    assert ("scope breach: 2 files outside --expect-paths" in capsys.readouterr().err) == bool(files)
    assert main([*cmd, "--json"]) == 0
    assert json.loads(capsys.readouterr().out)["scope_breach"]["count"] == len(files)


def test_compact_ask_only_displays_settled_reply(monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    def deliver(*_: object, **options: Any) -> dict[str, Any]:
        if options["on_output"]:
            options["on_output"]("progress narrative\n")
        return {"status": "delivered", "certainty": "TERMINAL", "record_id": "ask-id",
                "requested_record_id": "ask-id", "response": r"C:\work\reply",
                **COMPLETE,
                "workspace_changes": {"status": "observed", "count": 2, "summary": "changed: 2 files"}}

    monkeypatch.setattr(ask_module, "ask", deliver)
    assert main(["--db", "unused.db", "ask", "ag", "brief", "--quiet", "--profile", "standard", "--model", "m1"]) == 0
    captured = capsys.readouterr()
    receipt, reply = captured.out.splitlines()
    assert receipt.startswith("ASK-RESULT rc=0 ")
    assert "ask=ask-id" in receipt and "changed=2" in receipt and "chars=13" in receipt
    assert " profile=ag.standard " in receipt and " ms=" in receipt and receipt.endswith(" model=m1")
    assert reply == r"C:\work\reply"
    assert captured.err == ""


@pytest.mark.parametrize(("status", "facts", "expected"), [
    ("not_executed", {"reason": "quota_exhausted", "reset_time": "42m37s"}, "class=quota reset_in=42m37s"),
    ("denied_empty", {"denied_actions": ["read_file"]}, "class=tool_denied"),
    ("uncertain", {"timeout_event": {"cause": "total"}}, "class=timeout"),
    ("failed_not_started", {"detail": {"error": "cannot determine agy stdin support"}}, "class=transport"),
    ("delivered", {"response": "", "certainty": "TERMINAL", "record_id": "ask", **COMPLETE,
                   "requested_record_id": "ask"}, "class=empty_response"),
])
def test_compact_ask_classifies_outcomes(status: str, facts: dict[str, Any], expected: str,
                                        monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    monkeypatch.setattr(ask_module, "ask", lambda *a, **kw: {"status": status, **facts})
    rc = main(["--db", "unused.db", "ask", "ag", "brief", "--quiet"])
    captured = capsys.readouterr()
    assert len(captured.out.splitlines()) == 1
    assert captured.out.startswith(f"ASK-RESULT rc={rc} ") and expected in captured.out
    assert captured.err == ""


def test_prespawn_failure_includes_reason_in_ask_result(monkeypatch: pytest.MonkeyPatch,
                                                        capsys: pytest.CaptureFixture[str], tmp_path: Path) -> None:
    cause = "The read-only workspace baseline exceeds its limits or could not be verified."
    monkeypatch.setattr(ask_module, "ask", lambda *a, **kw: {
        "status": "failed_not_started", "certainty": "NOT_STARTED",
        "detail": {"error": cause},
        "error": {"code": "delivery_failed", "message": cause},
    })
    assert main(["--db", "unused.db", "ask", "cx", "brief", "--quiet"]) == 1
    out = capsys.readouterr().out
    assert out.startswith("ASK-RESULT rc=1 class=failed ") and "state=FAILED " in out
    assert f"reason={json.dumps(cause)} next=" in out
    assert main(["--db", "unused.db", "ask", "cx", "brief"]) == 1
    assert f"reason={json.dumps(cause)} " in capsys.readouterr().out

    long_cause = "line one\nline two " + "x" * 250
    monkeypatch.setattr(ask_module, "ask", lambda *a, **kw: {
        "status": "failed_not_started", "certainty": "NOT_STARTED",
        "error": {"code": "delivery_failed", "message": long_cause},
    })
    assert main(["--db", "unused.db", "ask", "cx", "brief", "--quiet"]) == 1
    long_out = capsys.readouterr().out
    expected_truncated = ("line one line two " + "x" * 250)[:197] + "..."
    assert f"reason={json.dumps(expected_truncated)} " in long_out

    for non_prespawn in (
        {"status": "failed_not_started", "error": {"code": "delivery_failed", "message": "Execution ended as failed_not_started."}},
        {"status": "uncertain", "detail": {"error": "timed out"}},
    ):
        monkeypatch.setattr(ask_module, "ask", lambda *a, payload=non_prespawn, **kw: dict(payload))
        assert main(["--db", "unused.db", "ask", "cx", "brief", "--quiet"]) == 1
        assert "reason=" not in capsys.readouterr().out

    # R-cx-workspace-cwd: both cx cwd refusals keep their whole action in the 200-character compact reason,
    # even for a long workspace path with spaces.
    workspace = tmp_path / ("a long workspace path with spaces " * 4).strip()
    workspace.mkdir()
    (tmp_path / "pwsh").mkdir()
    monkeypatch.setattr(cx_module, "sys", SimpleNamespace(platform="win32"))
    for observed, action in ((str(tmp_path / "pwsh"), "peerhub sandbox grant-read WORKSPACE."),
                             (None, "approved for this material.")):
        monkeypatch.setattr(cx_module, "_sandbox_cwd", lambda *a, observed=observed: observed)
        with pytest.raises(PrespawnError) as caught:
            CxSpec().workspace_preflight(base=["codex"], workspace=str(workspace), env={}, writable=False,  # pyright: ignore[reportAttributeAccessIssue]
                                         note=lambda *a, **kw: None)
        cause = str(caught.value)
        monkeypatch.setattr(ask_module, "ask", lambda *a, cause=cause, **kw: {
            "status": "failed_not_started", "certainty": "NOT_STARTED", "detail": {"error": cause},
            "error": {"code": "delivery_failed", "message": cause}})
        assert main(["--db", "unused.db", "ask", "cx", "brief", "--quiet"]) == 1
        reason = json.loads(re.search(r' reason=("(?:[^"\\]|\\.)*")', capsys.readouterr().out)[1])  # pyright: ignore[reportOptionalSubscript]
        assert reason.startswith(cause[:cause.index(action) + len(action)]), reason
        assert "use a workspace folder the Codex sandbox can read whose access is approved" in reason


def test_output_file_and_json_keep_the_exact_reply(monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    calls: list[tuple[Path, bytes]] = []
    reply = "First line\n" + r"C:\work\a.txt"
    monkeypatch.setattr(ask_cmd, "_write_response", lambda path, value: calls.append((path, value)))

    def deliver(*_: object, **options: Any) -> dict[str, Any]:
        monkeypatch.setattr("peerhub.core.load_limits.load_warnings", lambda _: ["CPU busy"])
        options["launch_gate"](lambda _: object())
        return {"status": "delivered", "certainty": "TERMINAL", "record_id": "ask-id",
                "requested_record_id": "ask-id", "response": reply, **COMPLETE}

    monkeypatch.setattr(ask_module, "ask", deliver)
    args = ["--db", "unused.db", "ask", "ag", "brief", "--response-out", "reply.txt"]
    assert main(args) == 0
    captured = capsys.readouterr()
    assert len(captured.out.splitlines()) == 1 and "out=reply.txt" in captured.out
    assert main([*args, "--json"]) == 0
    captured = capsys.readouterr()
    assert captured.err == ""
    payload = json.loads(captured.out)
    assert payload["response"] == reply and "CPU busy" in payload["stderr"]
    assert calls == [(Path("reply.txt"), reply.encode())] * 2


@pytest.mark.parametrize("status", ["pending_earlier_record", "denied_empty", "truncated"])
def test_compact_output_rejects_unsettled_reply(status, monkeypatch, capsys):
    response = "" if status == "denied_empty" else "previous reply"
    stored = dict(status=status, certainty="TERMINAL", record_id="earlier",
                  requested_record_id="later", response=response)
    monkeypatch.setattr(ask_module, "ask", lambda *args, **kwargs: stored.copy())
    writes = []
    monkeypatch.setattr(ask_cmd, "_write_response", lambda *args: writes.append(args))
    argv = ["--db", "unused.db", "ask", "cx", "brief"]
    for mode in (["--quiet"], ["--response-out", "existing.txt"]):
        assert main([*argv, *mode]) == 1
        out = capsys.readouterr().out
        assert len(out.splitlines()) == 1 and "chars=0" in out and "out=" not in out
    assert main([*argv, "--response-out", "existing.txt", "--json"]) == 1
    payload = json.loads(capsys.readouterr().out)
    assert payload["response"] == response and payload["record_id"] == "earlier"
    assert "response_out" not in payload and writes == []
    if status == "pending_earlier_record":
        stored.update(status="recovered_terminal", requested_record_id="earlier", **COMPLETE)
        assert main([*argv, "--quiet", "--request-id", "earlier"]) == 0
        assert capsys.readouterr().out.splitlines()[1] == response


@pytest.mark.parametrize("flags", [["--quiet"], ["--response-out"], ["--response-out", "--json"]])
def test_compact_ask_preserves_queued_reply_ownership(tmp_path, monkeypatch, capsys, flags):
    from peerhub.core.models import Peer, Stream
    from peerhub.core.store import CoreStore, utc_now_iso
    from peerhub.core.workspace import Workspace
    from peerhub.extensions.bridge import Bridge
    from peerhub.extensions.bridge_claims import ClaimStore
    from tests.communication.fakes import CrashInjected, CrashInjector, FakeRuntimeTarget

    db, reply_file = tmp_path / "core.db", tmp_path / "reply.txt"
    reply_file.write_bytes(b"keep this file")
    store = CoreStore(db)
    for peer in ("cx", "user"):
        store.register_peer(Peer(peer_id=peer))
    store.create_stream(Stream(stream_id="queued", members=["user", "cx"]))
    runtime = FakeRuntimeTarget()
    store.append_record(stream_id="queued", author_peer_id="user", kind="prompt", body="earlier prompt",
                        targets=["cx"], idempotency_key="ask:earlier", created_at=utc_now_iso(),
                        metadata={"runtime_kind": runtime.runtime_kind, "binding": runtime.binding(),
                                  "session_selector": "latest", "adapter_fingerprint": runtime.fingerprint(),
                                  "workspace_generation": Workspace(tmp_path).generation()})
    runtime.script_deliver(("started", "exec-earlier"), ("terminal", {"response": "earlier answer"}))
    # The earlier turn finished but its ask died before the acknowledgement. (A never-started prompt is closed, #1308.)
    claims = ClaimStore(db, generation=Workspace(tmp_path).generation)
    crash = CrashInjector("bridge.after_terminal_evidence_before_offset_ack")
    with pytest.raises(CrashInjected):
        Bridge(store, claims, owner_id="older", fault_hook=crash).delivery_cycle("cx", "queued", runtime)
    with closing(sqlite3.connect(db)) as conn, conn:
        conn.execute("UPDATE bridge_claims SET expires_at = 0")
    monkeypatch.setattr(ask_module, "CliRuntimeTarget", lambda *args, **kwargs: runtime)
    argv = ["--db", str(db), "ask", "cx"]
    output_flags = [*flags[:1], str(reply_file), *flags[1:]] if flags[0] == "--response-out" else flags
    assert main([*argv, "later prompt", "--stream", "queued", "--request-id", "later", *output_flags]) == 1
    out = capsys.readouterr().out
    assert reply_file.read_bytes() == b"keep this file"
    if "--json" in flags:
        payload = json.loads(out)
        assert payload["response"] == "earlier answer" and "response_out" not in payload
        assert payload["record_id"] != payload["requested_record_id"]
    else:
        assert "earlier answer" not in out and "out=" not in out and "chars=0" in out
    assert main([*argv, "earlier prompt", "--stream", "queued", "--request-id", "earlier", "--quiet"]) == 0
    assert capsys.readouterr().out.splitlines()[-1] == "earlier answer"


@pytest.mark.parametrize(("heading", "inspect"), [
    ("**SAFETY:** missing evidence", True),
    ("> - ### **SAFETY**: missing evidence", True),
    ("- __BLOCKER:__ missing evidence", True),
    ("- [ ] **SAFETY:** missing evidence", True),
    ("1. [x] **SAFETY:** missing evidence", True),
    ("> - [X] **SAFETY:** none", False),
    ("**SAFETY:** none", False),
])
def test_receipts_check_markdown_safety_findings(heading, inspect, monkeypatch, capsys):
    from peerhub.extensions.batch import format_receipt

    stored = dict(status="delivered", certainty="TERMINAL", stream_id="s", record_id="ask",
                  **COMPLETE,
                  requested_record_id="ask", response_record_id="reply", response_position=2,
                  response=f"VERDICT: AGREE\nSCORE: 90/100\nREPORT\n{heading}\nEND REPORT")
    monkeypatch.setattr(ask_module, "ask", lambda *args, **kwargs: stored.copy())
    assert main(["--db", "unused.db", "ask", "cx", "brief", "--class", "review", "--receipt-only"]) == 0
    for output in (capsys.readouterr().out, format_receipt([{**stored, "class": "review"}], batch_id="batch")):
        row, = json.loads(output)["rows"]
        assert row["inspect"] is inspect
        assert (row["verdict"], row["score"], row["report"]) == (
            (None, None, None) if inspect else ("AGREE", 90, heading))


@pytest.mark.parametrize("flags", [
    ["--response-out", "existing.txt"], ["--response-out", "existing.txt", "--json"],
    [], ["--quiet"], ["--final-only"],
])
def test_success_without_requested_reply_is_output_failure(flags, monkeypatch, capsys):
    stored = dict(status="delivered", certainty="TERMINAL", record_id="earlier",
                  requested_record_id="later", response="unattributed body")
    monkeypatch.setattr(ask_module, "ask", lambda *a, **kw: stored.copy())
    assert main(["--db", "unused.db", "ask", "cx", "brief", *flags]) == 1
    out = capsys.readouterr().out
    if "--json" in flags:
        payload = json.loads(out)
        assert payload["class"] == "response_output_failed" and "response_out" not in payload
        assert payload["cause"] == payload["response_output_cause"] == "reply_unattributed"
    elif "--final-only" in flags:
        payload = json.loads(out)
        assert payload["status"] == "response_output_failed" and payload["response"] is None
        assert payload["response_output_cause"] == "reply_unattributed"
    elif not flags:
        assert re.fullmatch(r"ASK-RESULT id=later status=response_output_failed class=response_output_failed "
                            r"cause=reply_unattributed profile=\? model=\? ms=\d+\n", out)
    else:
        assert "class=response_output_failed cause=reply_unattributed" in out
        assert "unattributed body" not in out and "out=" not in out


_CAUSE_RESULTS = {
    "reply_unattributed": {"record_id": "earlier"},
    "reply_incomplete": {"reply_complete": False},
    "reply_unverified": {"reply_completeness_version": 3},
    "reply_missing": {"response": None},
    "write_error": {},
}


@pytest.mark.parametrize("mode", ["default", "verbose", "compact", "json", "final-only"])
@pytest.mark.parametrize("cause", list(_CAUSE_RESULTS))
def test_response_output_failure_names_its_cause(cause, mode, tmp_path, monkeypatch, capsys):
    """#642: every output mode distinguishes a missing or unproven reply from a write error."""
    out = tmp_path / "reply.txt"
    stored = dict(status="delivered", certainty="TERMINAL", record_id="ask", requested_record_id="ask",
                  response="peer reply", **COMPLETE)
    stored.update(_CAUSE_RESULTS[cause])
    monkeypatch.setattr(ask_module, "ask", lambda *a, **kw: stored.copy())
    file_out = mode in ("compact", "json") or cause == "write_error"
    if file_out and mode in ("default", "verbose"):
        mode = "compact"  # --response-out selects compact text output
    flags = {"default": [], "verbose": ["--verbose"], "compact": [], "json": ["--json"], "final-only": ["--final-only"]}[mode]
    flags += ["--response-out", str(out)] if file_out else []

    def refused_replace(*args):
        raise PermissionError("destination is locked")

    monkeypatch.setattr(Path, "replace", refused_replace)
    assert main(["--db", "unused.db", "ask", "cx", "brief", *flags]) == 1
    captured = capsys.readouterr()
    if mode == "json":
        payload = json.loads(captured.out)
        assert payload["class"] == "response_output_failed" and payload["cause"] == cause
    elif mode == "final-only":
        assert json.loads(captured.out)["response_output_cause"] == cause
    else:
        stream = captured.err if mode == "verbose" else captured.out
        assert f"class=response_output_failed cause={cause}" in stream
    assert not out.exists()


@pytest.mark.parametrize("cause", ["reply_incomplete", "reply_unverified", "reply_missing"])
def test_bare_json_flags_proven_reply_without_body(cause, monkeypatch, capsys):
    """#642: --json without a reply file fails the same way when no usable reply exists."""
    stored = dict(status="delivered", certainty="TERMINAL", record_id="ask", requested_record_id="ask",
                  response="peer reply", **COMPLETE)
    stored.update(_CAUSE_RESULTS[cause])
    monkeypatch.setattr(ask_module, "ask", lambda *a, **kw: stored.copy())
    assert main(["--db", "unused.db", "ask", "cx", "brief", "--json"]) == 1
    payload = json.loads(capsys.readouterr().out)
    assert payload["class"] == "response_output_failed" and payload["cause"] == cause
    if cause == "reply_missing":
        assert payload["response_output_error"] == "The requested reply record is missing. Whether reply text was found is unavailable."


def test_reply_file_replace_failure_preserves_previous_file(tmp_path, monkeypatch, capsys):
    out = tmp_path / "reply.txt"
    out.write_bytes(b"previous reply")
    result = dict(status="delivered", certainty="TERMINAL", response="verified reply",
                  record_id="ask", requested_record_id="ask", **COMPLETE)
    monkeypatch.setattr(ask_module, "ask", lambda *a, **kw: result.copy())

    def refused_replace(*args):
        raise PermissionError("destination is locked")

    monkeypatch.setattr(Path, "replace", refused_replace)
    assert main(["--db", "unused.db", "ask", "cx", "brief", "--json", "--response-out", str(out)]) == 1
    payload = json.loads(capsys.readouterr().out)
    assert payload["class"] == "response_output_failed" and "response_out" not in payload
    assert payload["cause"] == payload["response_output_cause"] == "write_error"
    assert out.read_bytes() == b"previous reply" and list(tmp_path.iterdir()) == [out]


def test_receipt_only_preserves_evidence_and_exit(monkeypatch: pytest.MonkeyPatch,
                                             capsys: pytest.CaptureFixture[str]) -> None:
    from peerhub.extensions.batch import format_receipt
    from peerhub.extensions.runtime_contract import REPLY_COMPLETENESS_VERSION

    reply = "VERDICT: AGREE\r\nSCORE: 90/100\r\nREPORT\r\nRésumé.\r\nEND REPORT\r\n"
    prompt_id = "rec-000000000001"
    stored = dict(status="delivered", certainty="TERMINAL", stream_id="s", record_id=prompt_id,
                  **COMPLETE,
                  requested_record_id=prompt_id, response_record_id="exact", response_position=51, response=reply)

    def deliver(*_: object, **options: Any) -> dict[str, Any]:
        assert options["on_output"] is None
        return stored.copy()

    monkeypatch.setattr(ask_module, "ask", deliver)
    argv = ["--db", "unused.db", "ask", "cx", "brief", "--class", "review", "--receipt-only"]
    assert main(argv) == 0
    captured = capsys.readouterr()
    row, = json.loads(captured.out)["rows"]
    assert captured.out.isascii() and len(captured.out) <= 1024
    assert row["evidence_ref"] == prompt_id
    assert (row["verdict"], row["score"], row["report"], row["inspect"]) == ("AGREE", 90, "Résumé.", False)
    assert (row["stream"], row["response_record_id"], row["response_position"]) == ("s", "exact", 51)
    assert captured.err == ""

    def formatted(**overrides: Any) -> dict[str, Any]:
        return json.loads(format_receipt([{**stored, "class": "vote", **overrides}]))["rows"][0]

    large = "VERDICT: OBJECT\nSCORE: 90/100\nREPORT\n" + "界" * 17000 + "\n- BLOCKER: broken\nEND REPORT"
    for unsafe in (formatted(response=large), formatted(response=reply.replace("Résumé.", "  - SAFETY: unsafe")),
                   formatted(denied_actions=["read_file"]), formatted(response_position=None),
                   formatted(scope="unknown"), formatted(response=reply.replace("Résumé.", "界" * 129))):
        assert unsafe["inspect"] and unsafe["report"] is None and unsafe["score"] is None
    assert formatted(response=large)["verdict"] == "OBJECT"
    mismatched = formatted(requested_record_id="different", response=large)
    assert mismatched["inspect"] and all(mismatched[key] is None for key in
                                         ("verdict", "stream", "response_record_id", "response_position"))
    assert formatted(response=reply + "OBJECT")["verdict"] is None
    assert formatted(output_truncated=True, reply_complete=True,
                     reply_completeness_version=REPLY_COMPLETENESS_VERSION)["inspect"] is False
    assert formatted(reply_complete=False)["inspect"] is True
    assert formatted(**{"class": "write"})["inspect"] is False
    stored.update(status="uncertain", response=None)
    assert main(argv) == 1
    captured = capsys.readouterr()
    assert json.loads(captured.out)["rows"][0]["inspect"]
    assert captured.err


@pytest.mark.parametrize("defect", [None, "missing", "proofless", "incomplete", "parent", "body"])
def test_batch_receipt_uses_the_exact_recovered_record(tmp_path, monkeypatch: pytest.MonkeyPatch, defect) -> None:
    from peerhub.extensions.batch import format_receipt

    db = tmp_path / "core.db"
    (tmp_path / "workspace.generation").write_text("lineage", encoding="utf-8")
    response = "VERDICT: AGREE\nSCORE: 100/100\nREPORT\nAll checked.\nEND REPORT"
    with closing(sqlite3.connect(":memory:")) as conn:
        conn.executescript("""
            CREATE TABLE records (record_id TEXT, stream_id TEXT, position INTEGER, author_peer_id TEXT,
                                  idempotency_key TEXT, kind TEXT, targets_json TEXT, body_json TEXT, metadata_json TEXT, reply_to TEXT);
            CREATE TABLE bridge_deliveries (delivery_id TEXT, stream_id TEXT, peer_id TEXT, record_id TEXT, acked INTEGER,
                                            attempt INTEGER, result_json TEXT, certainty TEXT, response_record_id TEXT,
                                            session_generation INTEGER, execution_id TEXT);
            CREATE TABLE bridge_evidence (delivery_id TEXT, seq INTEGER, kind TEXT, detail TEXT);
            CREATE TABLE peers (peer_id TEXT, adapter_ref TEXT);
            INSERT INTO peers VALUES ('cx', 'cx');
            INSERT INTO records VALUES ('later-id', 's', 52, 'user', 'later', 'message', '[]', '"later"', '{}', NULL);
            INSERT INTO records VALUES ('other-id', 'other', 51, 'cx', 'reply', 'response', '[]', '"other"', '{}', NULL);
        """)
        conn.execute("INSERT INTO bridge_deliveries VALUES ('d', 's', 'cx', 'prompt-id', 1, 1, ?, 'TERMINAL', 'reply-id', 1, 'e')",
                     (json.dumps({**COMPLETE, "response": response}),))
        conn.execute("INSERT INTO records VALUES ('prompt-id', 's', 50, 'user', 'ask:req', 'prompt', '[\"cx\"]', ?, ?, NULL)",
                     (json.dumps("review"), json.dumps(dict(task_class="review", binding="profile", adapter_fingerprint="v2",
                                                           workspace_generation="lineage"))))
        metadata = {"delivery_id": "d", "execution_id": "e", **({} if defect == "proofless" else COMPLETE)}
        if defect == "incomplete":
            metadata["reply_complete"] = False
        if defect != "missing":
            conn.execute("INSERT INTO records VALUES ('reply-id', 's', 51, 'cx', 'reply', 'response', '[]', ?, ?, ?)",
                         (json.dumps("mismatch" if defect == "body" else response), json.dumps(metadata),
                          "later-id" if defect == "parent" else "prompt-id"))
        conn.commit()
        expected = conn.execute("SELECT record_id, body_json FROM records WHERE stream_id='s' AND position>50 "
                                "ORDER BY position LIMIT 1").fetchone()
        monkeypatch.setattr(ask_module, "open_ask_snapshot", lambda _: conn)
        result = ask_module.read_batch_terminal(db, "cx", "s", "req", "review", "review", "profile", "v2")
    assert result is not None
    results = [{**result, "class": "review", "task_id": "Review"},
               {"task_id": "Other", "status": "UNCERTAIN"}]
    first, second = json.loads(format_receipt(results, batch_id="batch"))["rows"]
    if defect is not None:
        assert first["inspect"] and first["verdict"] is None and result["response"] is None
        return
    assert first["status"] == "recovered_terminal" and first["task_id"] == "Review" and not first["inspect"]
    assert first["response_position"] == 51 and first["response_record_id"] == expected[0]
    assert json.loads(expected[1]) == response and result["response"] == response
    assert second["task_id"] == "Other" and second["inspect"] and second["response_record_id"] is None
    eight = [{**results[0], "task_id": f"{i}" * 64, "stream_id": "s" * 250, "response_record_id": "r" * 250,
              "response": response.replace("All checked.", "a" * 766)} for i in range(8)]
    assert len(format_receipt(eight, batch_id="b" * 64).encode("ascii")) + 1 <= 16_512


@pytest.mark.parametrize("state", ["spawn", "pending", "worker-error", "incomplete"])
def test_batch_receipt_keeps_failure_recovery(tmp_path, monkeypatch, capsys, state):
    from peerhub.core.load_limits import ResourceSample
    from peerhub.extensions import batch

    stream, request = batch.derive_ids("batch", "task")
    worker = dict(status="delivered", certainty="TERMINAL", record_id="later",
                  stream_id=stream, request_id=request, peer_id="cx",
                  requested_record_id="later", response_record_id="reply", response_position=3,
                  response="VERDICT: AGREE\nSCORE: 100/100\nREPORT\nOK\nEND REPORT")
    if state == "pending":
        worker.update(status="pending_earlier_record", record_id="earlier")
    if state == "worker-error":
        worker["error"] = {"code": "error"}
    if state == "incomplete":
        worker.update(output_truncated=True, reply_complete=False)

    def popen(*args, **kwargs):
        if state == "spawn":
            raise FileNotFoundError
        return SimpleNamespace(stdout=BytesIO(json.dumps(worker).encode()), stderr=BytesIO(),
                               poll=lambda: 0, returncode=0)

    monkeypatch.setattr(batch.subprocess, "Popen", popen)
    monkeypatch.setattr(batch.load_limits, "read_resources", ResourceSample)
    workers = tmp_path / "workers"
    workers.mkdir()
    monkeypatch.setattr(batch, "tempfile", SimpleNamespace(TemporaryDirectory=lambda **_: nullcontext(workers)))
    manifest = tmp_path / "tasks.json"
    manifest.write_text(json.dumps({"tasks": [{"task_id": "task", "peer": "cx", "prompt": "review", "class": "review"}]}),
                        encoding="utf-8")
    original = batch.format_receipt

    def render(rows, **kwargs):
        if state == "worker-error":
            assert rows[0].get("error") == worker["error"]
        return original(rows, **kwargs)

    monkeypatch.setattr(batch, "format_receipt", render)
    argv = ["--db", str(tmp_path / "store.db"), "batch", "run", str(manifest), "--batch-id", "batch",
            "--max-parallel", "1"]
    assert main([*argv, "--receipt-only"]) == 1
    captured = capsys.readouterr()
    assert captured.out, captured.err
    row, = json.loads(captured.out)["rows"]
    assert row["inspect"] and row["verdict"] is None
    assert (row["task_stream"], row["request_id"]) == (stream, request)
    if state == "spawn":
        assert row["reason"] == "spawn_failed:FileNotFoundError"
        assert row["response_record_id"] is None
    elif state == "pending":
        assert row["reason"] == "pending_earlier_record" and row["blocking_record_id"] == "earlier"
        assert row["response_record_id"] is None
    elif state == "incomplete":
        assert row["status"] == "UNVERIFIED" and row["reason"] == "reply_incomplete"
        assert main([*argv, "--json", "--responses"]) == 1
        task, = json.loads(capsys.readouterr().out)["tasks"]
        assert task["status"] == "UNVERIFIED" and "response" not in task


@pytest.mark.parametrize("mode", ["ask-missing", "batch-missing", "batch-invalid"])
def test_receipt_output_on_preflight_error(tmp_path, monkeypatch, capsys, mode):
    monkeypatch.delenv("PEERHUB_DB", raising=False)
    if mode == "ask-missing":
        args = ["ask", "cx", "review"]
    else:
        manifest = tmp_path / "tasks.json"
        manifest.write_text('{"tasks":[{"task_id":"task","peer":"cx","prompt":"review"}]}'
                            if mode == "batch-missing" else "{", encoding="utf-8")
        args = ["batch", "run", str(manifest), "--batch-id", "batch", "--max-parallel", "1"]
    with monkeypatch.context() as patch:
        patch.chdir(tmp_path)
        assert main([*args, "--receipt-only"]) == (1 if mode == "batch-invalid" else 5)
    captured = capsys.readouterr()
    payload = json.loads(captured.out)
    assert captured.err and captured.out.isascii() and len(captured.out) <= 1024
    if mode.startswith("batch"):
        assert payload == {"batch_id": "batch", "rows": []}
    else:
        assert payload["rows"][0]["inspect"]


def test_repeatable_brief_and_scope_options(capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch) -> None:
    parser = build_parser()
    prefix = ["ask", "cx", "--writable", "--expect-paths", "src/core.py,src/db.py", "--expect-glob", "tests/unit/*"]
    args = parser.parse_args([*prefix, "--brief-file", "brief.md", "--delta-file", "delta.md"])
    ask_cmd.validate_ask_args(args, parser)
    assert args.query_file == ["brief.md", "delta.md"]
    assert args.expect_paths == ["src/core.py", "src/db.py", "tests/unit/*"]
    files = {"brief.md": b"\xef\xbb\xbfbrief\r\n\r\n", "delta.md": b"\r\ndelta\r\n"}
    monkeypatch.setattr(Path, "read_bytes", lambda path: files[path.name])
    assert ask_cmd.read_ask_prompt(args) == "brief\n\ndelta\n"
    args = parser.parse_args([*prefix, "tests/unit", "--brief-file", "brief.md"])
    with pytest.raises(SystemExit):
        ask_cmd.validate_ask_args(args, parser)
    assert "repeat --expect-paths" in capsys.readouterr().err


def test_role_brief_matches_resolved_seat(monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    from peerhub.extensions.adapters.common import assemble_brief
    from peerhub.extensions.batch import parse_manifest

    calls: list[str] = []
    files = {"role file.md": b"\xef\xbb\xbfReviewer\r\nGrant: named checks only\r\n",
             "brief.md": "Résumé\r\n".encode(), "delta.md": b"\r\nDelta"}
    monkeypatch.setattr(Path, "read_bytes", lambda path: files[path.name])

    def deliver(db: str, peer: str, prompt: str, **options: Any) -> dict[str, Any]:
        calls.append(prompt)
        return {"status": "delivered", "response": "OK", "certainty": "TERMINAL",
                "record_id": "ask", "requested_record_id": "ask", **COMPLETE}

    monkeypatch.setattr(ask_module, "ask", deliver)
    argv = ["--db", "unused.db", "ask", "codex", "--verbose", "--role-file", "role file.md",
            "--query-file", "brief.md", "--query-file", "delta.md"]
    assert main(argv) == 0
    assert calls == [f"Reviewer\nGrant: named checks only\n\nTOOLS: {CxSpec.brief_tools}\n\nRésumé\n\nDelta"]
    capsys.readouterr()
    files["delta.md"] = b" \ttoOls: unsigned"
    assert main(argv) == 2
    assert len(calls) == 1 and "TOOLS" in capsys.readouterr().err
    files["delta.md"] = b" \r\n"
    assert main(argv) == 2
    assert len(calls) == 1 and "nonempty text" in capsys.readouterr().err
    files["delta.md"] = b"Delta"
    api_args = ["oa" if value == "codex" else value for value in argv]
    assert main(api_args) == 2
    assert len(calls) == 1 and "does not support role-file briefs" in capsys.readouterr().err
    with pytest.raises(ValueError, match="1000000"):
        assemble_brief("role", "a" * 1_000_000, "advice")
    with pytest.raises(ValueError, match="prompt_file"):
        parse_manifest({"tasks": [{"task_id": "t", "peer": "cx", "prompt": "inline",
                                  "role_file": "role file.md"}]}, base=Path.cwd(), batch_id="b")


def test_manifest_assembles_briefs_before_launch(monkeypatch: pytest.MonkeyPatch,
                                                 capsys: pytest.CaptureFixture[str]) -> None:
    from peerhub.extensions import batch

    manifest = Path("package-fixture") / "tasks.json"
    task = dict(peer="codex", role_file="role notes.md", prompt_file="task.md", **{"class": "review"})
    files = {manifest: json.dumps({"tasks": [{**task, "task_id": "first"},
                                           {**task, "task_id": "second", "prompt_file": "second.md"}]}),
             manifest.parent / "role notes.md": "Reviewer\r\nGrant: reads only",
             manifest.parent / "task.md": "Résumé\r\n",
             manifest.parent / "second.md": "Read the sibling"}
    original_read, original_stat = Path.read_text, Path.stat
    size = original_stat(Path(__file__))
    monkeypatch.setattr(Path, "read_text", lambda path, **kw: files[path] if path in files else original_read(path, **kw))
    monkeypatch.setattr(Path, "stat", lambda path, **kw: size if path in files else original_stat(path, **kw))
    monkeypatch.setattr("peerhub.core.workspace.Workspace", lambda _: None)
    monkeypatch.setattr("peerhub.extensions.bridge_ledger.reap_dead_asks", lambda _: None)
    launches: list[list[str]] = []

    def run(tasks: list[batch.Task], **_: Any) -> dict[str, Any]:
        launches.append([task.prompt for task in tasks])
        return {"batch_id": "briefs", "max_parallel": 2, "tasks": [
            {"task_id": tasks[0].task_id, "peer": tasks[0].peer, "status": "COMPLETED",
             "stream": "batch:briefs:first", "response_position": 4},
            {"task_id": tasks[1].task_id, "peer": tasks[1].peer, "status": "FAILED",
             "stream": "batch:briefs:second", "reason": "worker_failure", "request_id": "second"}]}

    monkeypatch.setattr(batch, "run_batch", run)
    argv = ["--db", "unused.db", "batch", "run", str(manifest), "--batch-id", "briefs", "--max-parallel", "2"]
    assert main(argv) == 1
    base = f"Reviewer\nGrant: reads only\n\nTOOLS: {CxSpec.brief_tools}\n\n"
    assert launches == [[base + "Résumé", base + "Read the sibling"]]
    captured = capsys.readouterr()
    assert captured.out.splitlines() == ["first COMPLETED reply=batch:briefs:first@4", "second FAILED class=worker_failure"]
    assert captured.err == ""
    assert main([*argv, "--verbose"]) == 1
    assert capsys.readouterr().out.startswith("batch briefs max-parallel 2\n")
    files[manifest.parent / "second.md"] = "  TOOLS: injected"
    assert main(argv) == 1
    assert len(launches) == 2 and "task second" in capsys.readouterr().err


def test_claim_held_receipt_names_its_owner(monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    from peerhub.extensions.bridge_claims import ClaimHeldError

    def held(*a: object, **kw: object) -> Any:
        raise ClaimHeldError("claim held", owner_id="ask-owner")

    monkeypatch.setattr(ask_module, "ask", held)
    assert main(["--db", "unused.db", "ask", "cx", "brief", "--quiet"]) == 1
    captured = capsys.readouterr()
    assert captured.out.startswith("ASK-RESULT rc=1 class=claim_held held_by=ask-owner ")
    assert len(captured.out.splitlines()) == 1 and captured.err == ""


def test_expected_directory_covers_only_its_descendants() -> None:
    from peerhub.extensions.workspace_changes import scope_breach

    changes = {"status": "observed", "files": [
        {"path": "tests/unit/check.py"}, {"path": "tests/units/unrelated.py"},
        {"path": "docs/component.md"}, {"from": "other/old.md", "path": "docs/new.md"},
    ]}
    assert scope_breach(changes, [r"tests\unit", "docs/*.md"])["files"] == ["tests/units/unrelated.py", "other/old.md"]


def test_writable_effort_timeout_fits_fifteen_minutes(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    monkeypatch.setattr("peerhub.extensions.dispatch_policy.stale_pool_warning", lambda *a: None)
    monkeypatch.setattr("peerhub._model_config.profile_config_paths", lambda _: [])
    monkeypatch.setattr("peerhub.extensions.adapters.profiles.profile_config_paths", lambda *_: [])
    prefix = ["--db", str(tmp_path / "unused.db"), "ask", "cx", "brief", "-p", "effort", "--dry-run", "--json"]
    for options, expected in [([], 600), (["--writable"], 1800), (["--writable", "--timeout-seconds", "901"], 901)]:
        assert main([*prefix, *options]) == 0
        payload = json.loads(capsys.readouterr().out)
        assert payload["timeout_seconds"] == expected
        if expected == 1800:
            assert payload["timeout_policy"]["sources"]["total_seconds"]["key"] == "WRITABLE_EFFORT_TOTAL_SECONDS"


def test_plan_pick_skips_profiles_with_blocked_or_unmeasured_pools() -> None:
    from peerhub.cli import diag_cmd

    data = {
        "profiles": {"ag.effort": {"pools": ["G-5H", "G-7D"], "mapping": "verified"},
                     "cx.effort": {"pools": ["X-7D"], "mapping": "verified"},
                     "cc.effort": {"pools": ["CH-7D"], "mapping": "verified"}},
        "pools": [{"peer": "ag", "resource_pool_ref": "quota:ag:G-5H", "group": "eligible", "left_pct": 80},
                  {"peer": "ag", "resource_pool_ref": "quota:ag:G-7D", "group": "blocked", "left_pct": 0},
                  {"peer": "cx", "resource_pool_ref": "quota:cx:X-7D", "group": "eligible", "left_pct": 60}],
    }
    assert diag_cmd.render_plan_pick(data) == "PICK profile=cx.effort pool=quota:cx:X-7D reason=eligible left=60%"


def test_plan_pick_keeps_aged_ample_pools_eligible_after_fresh_ones() -> None:
    """#808: aged quota degrades confidence, not eligibility; a stale zero still disqualifies."""
    from peerhub.cli import diag_cmd

    def pool(ref: str, group: str, action: str, left: float) -> dict[str, object]:
        return {"peer": ref.split(":")[1], "resource_pool_ref": ref, "group": group, "action": action, "left_pct": left}

    data: dict[str, Any] = {
        "profiles": {"cc.effort": {"pools": ["C-7D"], "mapping": "verified"},
                     "cx.effort": {"pools": ["X-7D"], "mapping": "verified"},
                     "ag.effort": {"pools": ["G-7D"], "mapping": "verified"}},
        "pools": [pool("quota:cc:C-7D", "stale", "hold", 100.0), pool("quota:cx:X-7D", "eligible", "hold", 25.0),
                  pool("quota:ag:G-7D", "stale", "blocked", 0.0)],
    }
    assert diag_cmd.render_plan_pick(data) == "PICK profile=cx.effort pool=quota:cx:X-7D reason=eligible left=25%"
    data["pools"][1] = pool("quota:cx:X-7D", "rest", "rest", 25.0)
    assert diag_cmd.render_plan_pick(data) == ("PICK profile=cc.effort pool=quota:cc:C-7D reason=eligible left=100% "
                                               "evidence=aged")
    data["pools"][0] = pool("quota:cc:C-7D", "stale", "blocked", 0.0)
    assert diag_cmd.render_plan_pick(data) == "PICK profile=- pool=- reason=aged quota 2, quota pace calls for rest 1"


def test_plan_pick_names_unverified_mappings_when_none_qualify() -> None:
    from peerhub.cli import diag_cmd

    data = {"profiles": {"cx.effort": {"pools": ["X-7D"], "mapping": "unverified"},
                         "cc.fable": {"pools": ["C-7D"], "mapping": "verified", "tier": "top"}},
            "pools": [{"peer": "cx", "resource_pool_ref": "quota:cx:X-7D", "group": "eligible", "left_pct": 25.0},
                      {"peer": "cc", "resource_pool_ref": "quota:cc:C-7D", "group": "eligible", "left_pct": 90.0}]}
    assert diag_cmd.render_plan_pick(data) == "PICK profile=- pool=- reason=top tier 1, unverified mapping 1"
    assert diag_cmd.render_plan_pick({**data, "profiles": {"cx.effort": data["profiles"]["cx.effort"]}}) == (
        "PICK profile=- pool=- reason=unverified mapping 1")
    assert diag_cmd.render_plan_pick(data, include_top=True).startswith("PICK profile=cc.fable ")


@pytest.mark.parametrize(("timeout_at", "expected"), [
    ("--version", ("stream", "help", None)),  # R-ag-transport-version-timeout: --help still decides
    ("--help", ("argv", "timeout_fallback", "1.5.22")),
])
def test_ag_probe_timeout_falls_back_to_argv(timeout_at: str, expected: tuple[str, str, str | None],
                                             monkeypatch: pytest.MonkeyPatch) -> None:
    from peerhub.extensions.adapters.process import ProcessResult

    monkeypatch.setattr(ag_transport, "_detect_ag_transport", REAL_DETECT)
    monkeypatch.setattr(common, "command_identity", lambda *a, **kw: None)
    monkeypatch.setattr(ag_transport, "probe_timeout_factor", lambda: 1)
    def probe(_: object, flags: list[str], **_options: object) -> ProcessResult:
        timed_out = flags == [timeout_at]
        out = b"agy 1.5.22" if flags == ["--version"] else b"  --input-format string   input format (text, stream-json)"
        return ProcessResult(stdout=b"" if timed_out else out, stderr=b"", timed_out=timed_out,
                             returncode=1 if timed_out else 0, pid=1, output_exceeded=False, duration_s=1)

    monkeypatch.setattr(common, "probe_cli", probe)
    decision = ag_transport.select_transport(lambda: ["agy"], {}, ".", "agy")
    assert (decision.transport, decision.source, decision.version) == expected


def test_wrapper_and_provider_can_be_dead_while_parent_is_alive(monkeypatch: pytest.MonkeyPatch) -> None:
    from peerhub.extensions import caller, liveness, process_tree
    from peerhub.extensions.bridge_ledger import BridgeLedger

    monkeypatch.setattr(liveness, "windows_host", lambda: False)  # legacy evidence; Windows needs a `win:` identity

    monkeypatch.setattr(caller, "host_id", lambda: "local")
    monkeypatch.setattr(caller, "pid_namespace", lambda: "scope")
    monkeypatch.setattr(process_tree, "process_created", lambda pid: 1.0 if pid == 100 else None)
    monkeypatch.setattr(process_tree, "provider_descendant", lambda *a: False)
    wrapper = json.dumps({"v": 1, "host": "local", "ns": "scope", "ask_pid": 101, "ask_created": 2.0,
                          "caller_pid": 100, "caller_created": 1.0})
    provider = json.dumps({"provider_pid": 102, "provider_created": 3.0})
    with closing(sqlite3.connect(":memory:")) as conn:
        conn.row_factory = sqlite3.Row
        row = conn.execute("SELECT 0 AS acked, 1 AS no_result, 'STARTED' AS certainty, 1 AS invocation_generation, "
                           "1 AS generation, NULL AS resolution, 'started' AS last_kind, 90 AS expires_at, "
                           "NULL AS launch_detail, ? AS caller_detail, ? AS provider_detail", (wrapper, provider)).fetchone()
    assert BridgeLedger.dead_ask_candidates([row], 10) == [row]
    assert liveness.ask_process_state(wrapper, provider) == "alive"
    monkeypatch.setattr(process_tree, "process_created", lambda pid: {100: 1.0, 102: 3.0}.get(pid))
    assert BridgeLedger.dead_ask_candidates([row], 10) == []


def test_quota_preflight_uses_fresh_plan_exhaustion(monkeypatch: pytest.MonkeyPatch) -> None:
    from peerhub.extensions import diag_quota, quota_refusal
    from peerhub.extensions.diag import DiagnosticReport, Section

    observation = {"kind": "quota", "subject_ref": "ag", "resource_pool_ref": "quota:ag:3P-7D",
                   "state": "MEASURED", "payload": {"remaining_fraction": 0, "resets_at": 3611}}
    report = DiagnosticReport("OK", 1.0, {}, {"observations": Section("observations", "OK", {"items": [observation]})})
    monkeypatch.setattr(diag_quota, "read_quota_snapshot", lambda *a, **kw: report)
    monkeypatch.setattr(Path, "is_file", lambda _: True)
    with pytest.raises(quota_refusal.QuotaBlockedError) as caught:
        quota_refusal.refuse_blocked_pool("unused.db", "ag", ["3P-7D"])
    assert caught.value.pool == "quota:ag:3P-7D" and caught.value.reset_in == "1h00m"
    quota_refusal.refuse_blocked_pool("unused.db", "ag", ["G-7D"])
    observation["state"] = "STALE"
    quota_refusal.refuse_blocked_pool("unused.db", "ag", ["3P-7D"])


def test_cached_quota_receipt_and_probe_override(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    from peerhub.extensions import quota_refusal

    reached: list[Path] = []
    def before_claim(db: Path) -> None:
        reached.append(db)
        raise AssertionError("dispatch reached")

    def block(_db: object, peer: str, pools: list[str], **_) -> None:
        assert "X-7D" in pools
        raise quota_refusal.QuotaBlockedError("cached pool exhausted", pool=f"quota:{peer}:X-7D", reset_in="2h00m")

    real_ask = ask_module.ask
    monkeypatch.setattr(ask_module, "ask", lambda *a, **kw: real_ask(*a, before_claim=before_claim, **kw))
    monkeypatch.setattr(quota_refusal, "refuse_blocked_pool", block)
    args = ["--db", str(tmp_path / "unused.db"), "ask", "cx", "brief", "--request-id", "q1"]
    assert main(args) == 2 and not reached
    captured = capsys.readouterr()
    assert re.fullmatch(r"ASK-RESULT id=q1 status=error class=quota pool=quota:cx:X-7D reset_in=2h00m "
                        r"profile=\? model=\? ms=\d+\n", captured.out)
    assert captured.err.splitlines() == ["[quota_blocked] ERROR: cached pool exhausted; next: peerhub explain quota_blocked"]
    assert main([*args, "--probe-quota"]) == 1
    assert len(reached) == 1


@pytest.mark.parametrize("finish_at", [900, None])
def test_deadline_checkpoint_fires_once_before_total_timeout(finish_at: int | None, monkeypatch: pytest.MonkeyPatch) -> None:
    from types import SimpleNamespace

    from peerhub._model_config import ASK_CHECKPOINT_SECONDS, resolve_ask_timeouts
    from peerhub.extensions.adapters import process

    clock = 0.0
    killed = False
    def sleep(_: float) -> None:
        nonlocal clock
        clock += 10

    def kill(_: object) -> bool:
        nonlocal killed
        killed = True
        return True

    monkeypatch.setattr(process, "time", SimpleNamespace(monotonic=lambda: clock, sleep=sleep))
    monkeypatch.setattr(process, "kill_process_tree", kill)
    monkeypatch.setattr(process, "snapshot_descendants", lambda _: {})
    monkeypatch.setattr(process, "descendants_stopped", lambda *_: True)
    policy = resolve_ask_timeouts(None, "cx", None, writable=True, profile="cx.effort", packaged_only=True)
    proc = process.BoundedProcess(["unused"], stdin=None, cwd=".", env={}, timeout_s=policy.total_seconds)
    def poll() -> int | None:
        if killed:
            return 1
        return 0 if finish_at is not None and clock >= finish_at else None

    def wait(**_kwargs):
        if poll() is None:
            sleep(0)
        rc = poll()
        if rc is None:
            raise process.subprocess.TimeoutExpired("unused", 1)
        return rc

    monkeypatch.setattr(proc, "_proc", SimpleNamespace(pid=1, poll=poll, wait=wait,
                                                      stdout=None, stderr=None, returncode=int(finish_at is None)))
    proc._stdin_done.set()
    notices: list[tuple[float, float]] = []
    result = proc.wait(checkpoint=(ASK_CHECKPOINT_SECONDS, lambda remaining: notices.append((clock, remaining))))
    if finish_at is None:
        assert notices == [(1740, 60)] and result.timed_out and result.termination_confirmed
    else:
        assert not notices and result.returncode == 0 and result.duration_s == finish_at and not result.timed_out


def test_read_only_ask_refuses_store_inside_workspace(tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
                                                     capsys: pytest.CaptureFixture[str]) -> None:
    from peerhub._exit_codes import INVALID_ARGUMENTS_EXIT
    from peerhub.cli import store_select
    from peerhub.extensions.runtime_contract import ReadOnlyWorkspaceStoreError

    repo = tmp_path / "repo"
    store_dir = repo / ".peerhub"
    db = store_dir / "core.db"
    sibling = repo / "sub"
    repo.mkdir()
    store_dir.mkdir()
    sibling.mkdir()

    def stop_at_store(*_args: object, **_kwargs: object) -> object:
        raise RuntimeError("reached_store")

    monkeypatch.setattr(ask_module, "Workspace", stop_at_store)

    # 1. Refused when workspace is an ancestor of the store, the store dir itself, or via --add-dir.
    for peer, ws, extra in (("cx", repo, ()), ("cx", store_dir, ()), ("cc", sibling, (repo,))):
        with pytest.raises(ReadOnlyWorkspaceStoreError) as exc_info:
            ask_module.ask(db, peer, "brief", workspace=ws, add_dirs=extra)
        msg = str(exc_info.value)
        assert str(db.resolve()) in msg
        assert "-w" in msg and "--db" in msg
    assert not db.exists()

    # 2. Not refused for sibling workspace outside the store, or when --writable is set.
    for ws, writable in ((sibling, False), (repo, True)):
        with pytest.raises(RuntimeError, match="reached_store"):
            ask_module.ask(db, "cx", "brief", workspace=ws, writable=writable)

    # 3. CLI surfaces the reason on ASK-RESULT (including --quiet), stderr, --json, and explain.
    monkeypatch.setattr(store_select, "report_missing_store", lambda *a, **kw: False)
    base_cmd = ["--db", str(db), "ask", "cx", "brief", "-w", str(repo)]
    escaped_db = json.dumps(str(db.resolve()))[1:-1]

    assert main(base_cmd) == INVALID_ARGUMENTS_EXIT
    captured = capsys.readouterr()
    assert "class=read_only_workspace_contains_store" in captured.out
    assert "reason=" in captured.out and escaped_db in captured.out
    assert "[read_only_workspace_contains_store]" in captured.err and str(db.resolve()) in captured.err

    assert main([*base_cmd, "--quiet"]) == INVALID_ARGUMENTS_EXIT
    quiet_out = capsys.readouterr().out
    assert "class=read_only_workspace_contains_store" in quiet_out
    assert "reason=" in quiet_out and escaped_db in quiet_out

    assert main([*base_cmd, "--json"]) == INVALID_ARGUMENTS_EXIT
    json_cap = capsys.readouterr()
    payload = json.loads(json_cap.out)
    assert payload["error"]["code"] == "read_only_workspace_contains_store"
    assert str(db.resolve()) in payload["error"]["message"]
    assert payload["guidance"]["code"] == "read_only_workspace_contains_store"
    assert "[read_only_workspace_contains_store]" in json_cap.err

    assert main(["explain", "read_only_workspace_contains_store"]) == 0
    assert "read_only_workspace_contains_store" in capsys.readouterr().out


def test_path_within_uses_filesystem_identity(tmp_path: Path) -> None:
    repo, other = tmp_path / "Repo", tmp_path / "other"
    repo.mkdir()
    other.mkdir()
    db = repo / ".peerhub" / "core.db"  # not created yet: its existing ancestors decide
    assert ask_module._path_within(db, repo)
    assert not ask_module._path_within(db, other)
    assert not ask_module._path_within(db, tmp_path / "missing")
    alias = tmp_path / "repo"
    if alias.exists():  # case-insensitive host: a case alias is the same directory
        assert ask_module._path_within(db, alias)


def test_read_only_store_guard_covers_git_root_dry_run_and_callbacks(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    from peerhub.extensions.runtime_contract import ReadOnlyWorkspaceStoreError

    repo = tmp_path / "repo"
    sub = repo / "sub"
    sub.mkdir(parents=True)
    subprocess.run(["git", "init", "-q", str(repo)], check=True)
    db = repo / ".peerhub" / "core.db"
    called: list[Path] = []
    for options in ({}, {"before_claim": called.append}):
        with pytest.raises(ReadOnlyWorkspaceStoreError, match="is inside the read-only workspace root"):
            ask_module.ask(db, "cx", "brief", workspace=sub, **options)

    def forbid_spawn(*args: object, **kwargs: object) -> None:
        pytest.fail("ask --dry-run must not spawn")

    with monkeypatch.context() as patch:
        patch.setattr(subprocess, "Popen", forbid_spawn)
        with pytest.raises(ReadOnlyWorkspaceStoreError, match="is inside the read-only workspace root"):
            ask_module.ask(db, "cx", "brief", workspace=sub, dry_run=True)
        preview = ask_module.ask(tmp_path / "outside.db", "cx", "brief", workspace=sub, dry_run=True)
        assert preview["store_exists"] is False
    assert not called and not db.exists() and not db.parent.exists()

    scratch_parent = tmp_path / "parent"
    (scratch_parent / ".peerhub").mkdir(parents=True)  # scratch beside a store that sits outside the workspace
    with pytest.raises(ReadOnlyWorkspaceStoreError):
        ask_module.ask(scratch_parent / "core.db", "cx", "brief", workspace=scratch_parent / ".peerhub")
    assert not (scratch_parent / "core.db").exists()


def _directory_alias(link: Path, destination: Path) -> None:
    if os.name == "nt":
        subprocess.run(["cmd", "/d", "/c", "mklink", "/J", str(link), str(destination)],
                       check=True, capture_output=True)
    else:
        link.symlink_to(destination, target_is_directory=True)


@pytest.mark.parametrize("layout", ["external-commondir", "empty-nested-dotgit", "gitdir-whitespace"])
def test_read_only_store_guard_uses_git_roots(tmp_path: Path, layout: str) -> None:
    from peerhub.extensions.runtime_contract import ReadOnlyWorkspaceStoreError

    repo = tmp_path / "repo"
    repo.mkdir()
    subprocess.run(["git", "init", "-q"], cwd=repo, check=True)
    dotgit = repo / ".git"
    metadata = tmp_path / "metadata"
    workspace = repo
    if layout == "external-commondir":
        dotgit.rename(metadata)
        dotgit.mkdir()
        shutil.copyfile(metadata / "HEAD", dotgit / "HEAD")
        (dotgit / "commondir").write_bytes(b"../../metadata\n")
        db = metadata / "core.db"
    elif layout == "empty-nested-dotgit":
        workspace = repo / "sub"
        (workspace / ".git").mkdir(parents=True)
        db = repo / "core.db"
    else:
        dotgit.rename(metadata)
        _directory_alias(repo / " metadata", metadata)
        dotgit.write_bytes(b"gitdir:  metadata\n")
        db = metadata / "core.db"

    assert subprocess.check_output(["git", "rev-parse", "--is-inside-work-tree"], cwd=workspace).strip() == b"true"
    with pytest.raises(ReadOnlyWorkspaceStoreError, match="is inside the read-only workspace root"):
        ask_module.ask(db, "cx", "brief", workspace=workspace)
    assert not db.exists()


@pytest.mark.parametrize("root_kind", ["above", "equal", "inside", "alias-add-dir"])
def test_read_only_store_guard_checks_scratch_overlap(tmp_path: Path, root_kind: str) -> None:
    from peerhub.extensions.runtime_contract import ReadOnlyWorkspaceStoreError

    db = tmp_path / "store" / "core.db"
    scratch = db.parent / ".peerhub" / "tmp"
    inside = scratch / "nested"
    inside.mkdir(parents=True)
    subprocess.run(["git", "init", "-q"], cwd=scratch, check=True)
    workspace = {"above": scratch.parent, "equal": scratch, "inside": inside}.get(root_kind, tmp_path / "other")
    add_dirs: tuple[Path, ...] = ()
    if root_kind == "alias-add-dir":
        workspace.mkdir()
        alias = tmp_path / "alias"
        _directory_alias(alias, scratch)
        add_dirs = (alias / "nested",)

    with pytest.raises(ReadOnlyWorkspaceStoreError):
        ask_module.ask(db, "cc", "brief", workspace=workspace, add_dirs=add_dirs)
    assert not db.exists()


def test_read_only_store_guard_refuses_quota_lock_symlink(tmp_path: Path) -> None:
    from peerhub.core.workspace import quota_refresh_lock_path
    from peerhub.extensions.runtime_contract import ReadOnlyWorkspaceStoreError

    repo = tmp_path / "repo"
    sub = repo / "sub"
    sub.mkdir(parents=True)
    subprocess.run(["git", "init", "-q", str(repo)], check=True)
    target = repo / "protected.txt"
    target.write_bytes(b"preserve this file\n")
    db = tmp_path / "store" / "core.db"
    lock = quota_refresh_lock_path(db)
    lock.parent.mkdir(parents=True)
    try:
        lock.symlink_to(target)
    except OSError as exc:
        if os.name != "nt" or getattr(exc, "winerror", None) != 1314:
            raise
        pytest.skip("file symlinks need privileges on this host")

    def unexpected_callback(*args: object) -> None:
        pytest.fail("store overlap must be refused before callbacks")

    with pytest.raises(ReadOnlyWorkspaceStoreError, match="quota refresh lock"):
        ask_module.ask(db, "cx", "brief", workspace=sub, before_claim=unexpected_callback,
                       before_dispatch=unexpected_callback)

    assert not db.exists()
    assert target.read_bytes() == b"preserve this file\n"
