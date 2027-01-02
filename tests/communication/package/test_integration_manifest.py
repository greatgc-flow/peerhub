"""Public integration and approved CLI changes for I00."""
from __future__ import annotations

import argparse
import ast
import hashlib
import json
import re
import sqlite3
import subprocess
from pathlib import Path

import pytest

from peerhub.cli import app, store_select
from peerhub.core.shell import format_shell_command
from peerhub.extensions import ask, bridge_recovery, delivery_reads
from peerhub.extensions.adapters.profiles import DispatchConfigError
from peerhub.extensions.quota_refusal import QuotaBlockedError
from tests.communication.e2e.test_wait_job_views import PROMPT, RESPONSE, _seed_show
from tests.communication.package.test_lead_output_contract import _review
from tests.communication.package.test_orphan_operator_exit import (  # noqa: F401
    DB, blocked_ask, hold, ledger, orphan_tape,
)
from tests.communication.package.test_receipt_budget import FAILURE, SUCCESS, _result
from tools import ci_check_tracked_text, command_inventory


_INVENTORY_SHA256 = "ca53086d75c10bad0eae115599dafba203e12a31a804f45d2325d60cf5ca99c2"
_HELP_SHA256 = {
    "peerhub": "d01b18bd96e3efce1af23781eb42cd4482403e5f85b4e3ce4f20576fb2052f91",
    "monitor": "0deb512e734ab34153aad3db21812acc318112eb3a2caf1f9f6764807b26ee9c",
    "monitor-orphan-override": "f55650392bc066688ff5f657275987270b8c5aba5e9b0742ba22823233dab313",
    "probe": "7c5eccb7aa39631c65e2213344d6941b230873f7b8d31f6359f995d549647dc1",
    "review": "eb2e3e2a8654ee3441a3609a18ee8219a95de199f4b36c0013daddb44c630913",
    "review-summary": "28a2d5fd4e5884976c510fa4f69a27515d8cc8f213002d50d53a16f0df5fcd60",
    "show": "a2df292a345108da60bcd9c3c08038ada4e30508d83390122bdd898b6d696bcb",
    "show-ask": "e8e6fbedd52dd76f36e3e416dddb0a2f0cae1b108bf45fb39ce96ef4aa5e85be",
    "statusline": "0d0a537227017e75d9bb235501094fb1ccf4c687d0501fd7377791d364970121",
    "statusline-install": "f48ffb680be3b9f0e729237dfd746569377e12850dd9c49a3e47a1534a8e29b7",
    "statusline-status": "d5047332cbe995182fbe60f118d025bea5e49504c167ad26f8cd2c7df0593cad",
    "statusline-uninstall": "f4890d7e15bc30c34d2da0d00ad1ddfe759e7bc8335f18636e64e721006ccf13",
    "store": "9c4607a398c0ec90fb2a76778c5ef6ef7934b9cf4bc509f5c006684569d2a9fd",
    "store-retarget": "a06466a7711643cb57cf4c5d232c13b0020e41aac170ba27e0a709ef0449ba88",
}

# These slots add no extension-to-extension imports. The architecture and
# continuity gates cover that boundary separately.
_SLOTS = {
    "B19a": ("show ask", {"show": {"--json"}, "show ask": {"record_id", "--full", "--json"}},
             {("app", "job_views"), ("ask_cmd", "terminal_marker")}, "R-i00-scoped-show"),
    "B08": ("ask", {}, {("ask_cmd", "ask_capture_hint")}, "R-i00-ask-report-only"),
    "B18": ("ask", {}, {("ask_cmd", "ask_receipts")}, "R-i00-ask-receipt"),
    "B20a": ("review summary", {"review": {"--json"}, "review summary": {"paths", "--expect-sha", "--json"}},
             {("app", "review")}, "R-i00-review-summary"),
    "B07": ("monitor orphan-override",
            {"monitor orphan-override": {"--delivery", "--invocation", "--apply", "--expect-fence", "--reason", "--json"}},
            {("ask_cmd", "ask_hold"), ("monitor", "extensions.bridge_recovery")}, "R-i00-orphan-hold"),
    "B02": ("ask", {}, set(), "R-i00-ask-rules"),
}


def _show_help(*flags: str) -> dict[str, str]:
    parser = argparse.ArgumentParser(prog="peerhub show ask")
    parser.add_argument("PROMPT_ID")
    for flag in flags:
        parser.add_argument(flag, action="store_true")
    return {"show ask": parser.format_help()}


def _compare_help_flags(parent, candidate, additions, removals=()):
    def flags(help_by_command):
        return {(command, flag) for command, help_text in help_by_command.items()
                for line in help_text.splitlines() if line.startswith("  -")
                for flag in re.findall(r"(?<!\S)--?[\w][\w-]*", re.split(r" {2,}", line.strip(), maxsplit=1)[0])}

    expected = (flags(parent) - set(removals)) | additions
    actual = flags(candidate)
    unexpected, missing = sorted(actual - expected), sorted(expected - actual)
    return unexpected, missing, int(bool(unexpected or missing))


def test_help_golden_diff_contains_only_listed_flags():
    parent = _show_help()
    candidate = _show_help("--full", "--debug")
    assert _compare_help_flags(parent, candidate, {("show ask", "--full")}) == (
        [("show ask", "--debug")], [], 1)


def test_declared_help_delta_passes():
    assert _compare_help_flags(_show_help(), _show_help("--full"), {("show ask", "--full")}) == ([], [], 0)


def test_undeclared_help_removal_is_reported():
    assert _compare_help_flags(_show_help("--existing"), _show_help("--full"), {("show ask", "--full")}) == (
        [], [("show ask", "--existing")], 1)


def _text_pin(data: bytes) -> str:
    return hashlib.sha256(data.replace(b"\r\n", b"\n")).hexdigest()


def test_logical_text_pins_ignore_checkout_endings() -> None:
    golden = command_inventory.ROOT / "tests" / "golden" / "cli" / "help"
    pins = {command_inventory.INVENTORY: _INVENTORY_SHA256}
    pins.update({golden / f"{name}.txt": digest for name, digest in _HELP_SHA256.items()})
    for path, expected in pins.items():
        lf = path.read_bytes().replace(b"\r\n", b"\n")
        assert _text_pin(lf) == _text_pin(lf.replace(b"\n", b"\r\n")) == expected, path
        assert _text_pin(lf.replace(b"\n", b"\r\n", 1)) == expected, path
        assert _text_pin(lf + b"x") != expected, path


@pytest.mark.parametrize("line_endings", [True, False])
def test_raw_pin_rejects_line_endings_and_byte_edits(monkeypatch: pytest.MonkeyPatch, line_endings: bool) -> None:
    from tools import release_ci

    root = command_inventory.ROOT
    plan = root / release_ci.SHARD_PLAN_REL
    raw = plan.read_bytes()
    expected = hashlib.sha256(subprocess.check_output(
        ["git", "show", f"HEAD:{release_ci.SHARD_PLAN_REL}"], cwd=root,
    )).hexdigest()
    release_ci.resolve_candidate_topology(plan=plan, plan_sha256=expected)

    def read_bytes(_: Path) -> bytes:
        return raw.replace(b"\n", b"\r\n") if line_endings else raw + b" "

    monkeypatch.setattr(Path, "read_bytes", read_bytes)
    with pytest.raises(release_ci.CandidateVerificationError, match="differs from the protected candidate plan"):
        release_ci.resolve_candidate_topology(plan=plan, plan_sha256=expected)


def test_tracked_text_lf_guard(monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    entries = (
        b"i/lf    w/crlf  attr/text=auto eol=lf\tworktree name.txt\0"
        b"i/mixed w/lf    attr/text=auto eol=lf\tindex name.txt\0"
        b"i/lf    w/lf    attr/text=auto eol=lf\tclean.txt\0"
        b"i/crlf  w/crlf  attr/-text            \tfrozen.csv\0"
        b"i/-text w/-text attr/text=auto eol=lf\tbinary.dat\0"
    )

    def git(cmd: list[str], *, timeout: int) -> bytes:
        assert cmd == ["git", "ls-files", "--eol", "-z"]
        assert timeout > 0
        return entries

    monkeypatch.setattr(ci_check_tracked_text.subprocess, "check_output", git)
    assert ci_check_tracked_text.main([]) == 1
    assert capsys.readouterr().out.splitlines() == [
        "Tracked text must use LF (worktree): worktree name.txt",
        "Tracked text must use LF (index): index name.txt",
        "Fix worktree: python -m tools.ci_check_tracked_text --fix",
        "Fix index: git --literal-pathspecs add --renormalize -- 'index name.txt'",
    ]


def test_tracked_text_lf_guard_fails_closed(monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    def git(cmd: list[str], *, timeout: int) -> bytes:
        raise subprocess.TimeoutExpired(cmd, timeout)

    monkeypatch.setattr(ci_check_tracked_text.subprocess, "check_output", git)
    assert ci_check_tracked_text.main([]) == 1
    assert "Tracked text LF check failed" in capsys.readouterr().err


def test_public_integration_manifest():
    from tools import cli_snapshot

    manifest_flags = {path: flags for _, commands, _, _ in _SLOTS.values() for path, flags in commands.items()}
    manifest_flags.update({
        "probe": {"--live", "--only", "--ag-workspace", "--clear-breach", "--reason", "--json"},
        "store": {"--json"},
        "store retarget": {"--from", "--to", "--apply", "--json"},
    })
    inventory = json.loads(command_inventory.INVENTORY.read_text(encoding="utf-8"))
    assert inventory == command_inventory.derive()
    actual_flags = {node["command"]: {flag for option in node["options"] for flag in option["flags"]}
                    for node in [*inventory["groups"], *inventory["commands"]] if node["command"] in manifest_flags}
    assert actual_flags == manifest_flags
    assert _text_pin(command_inventory.render(inventory).encode("utf-8")) == _INVENTORY_SHA256

    root = command_inventory.ROOT
    expected_edges = {edge for _, _, edges, _ in _SLOTS.values() for edge in edges}
    edges_by_module = {}
    for module in {module for module, _ in expected_edges}:
        source = root / "peerhub" / "cli" / f"{module}.py"
        edges_by_module[module] = {node.module.removeprefix("peerhub.cli.").removeprefix("peerhub.")
                                   for node in ast.walk(ast.parse(source.read_text(encoding="utf-8")))
                                   if isinstance(node, ast.ImportFrom) and node.module}
    assert {(source, target) for source, target in expected_edges if target in edges_by_module[source]} == expected_edges
    assert "review" not in edges_by_module["ask_cmd"]
    assert "release_flow" not in edges_by_module["app"]

    requirements = (root / "docs" / "requirements.md").read_text(encoding="utf-8")
    for _, _, _, pin in _SLOTS.values():
        line, = [line for line in requirements.splitlines() if line.startswith(f"| {pin} |")]
        assert "tests/communication/package/test_integration_manifest.py::" in line

    captured = cli_snapshot.capture()
    assert {path: _text_pin(captured[f"help/{path}.txt"].encode("utf-8"))
            for path in _HELP_SHA256} == _HELP_SHA256


def test_show_full(monkeypatch, capsys):
    monkeypatch.setattr("peerhub.extensions.caller.host_id", lambda: "fixture-host")
    db, trace = _seed_show(monkeypatch)
    monkeypatch.setenv("PEERHUB_DB", str(db))
    assert app.main(["show", "ask", PROMPT, "--full"]) == 0
    assert json.loads(capsys.readouterr().out) == {
        "requested_record_id": PROMPT, "response_record_id": RESPONSE, "response": "complete answer",
        "stream": "s", "response_position": 2,
    }
    assert trace and all(sql.lstrip().upper().startswith(("BEGIN", "SELECT", "PRAGMA")) for sql in trace)


def test_show_generation_changes_during_read(monkeypatch, capsys):
    monkeypatch.setattr("peerhub.extensions.caller.host_id", lambda: "fixture-host")
    db, _ = _seed_show(monkeypatch)
    generations = iter(["g1", "g2"])
    monkeypatch.setattr(delivery_reads, "running_workspace_generation", lambda _: next(generations))
    assert app.main(["--db", str(db), "show", "ask", PROMPT, "--full"]) == 1
    assert json.loads(capsys.readouterr().out) == {"reason": "scope_changed", "records_returned": 0}


@pytest.fixture
def missing_store(monkeypatch):
    db = Path(__file__).with_name("i00-missing.sqlite")
    assert not db.exists()
    monkeypatch.setattr(app, "DEFAULT_DB_PATH", str(db))
    monkeypatch.setattr(store_select, "DEFAULT_DB_PATH", str(db))
    monkeypatch.setattr(store_select, "_main_worktree", lambda _: None)
    monkeypatch.delenv("PEERHUB_DB", raising=False)
    return db


@pytest.mark.parametrize("source", ["default", "env", "explicit"])
@pytest.mark.parametrize("subject", ["show", "override-preview", "override-apply"])
def test_missing_store(source, subject, missing_store, monkeypatch, capsys):
    db = missing_store
    prefix = ["--db", str(db)] if source == "explicit" else []
    if source == "env":
        monkeypatch.setenv("PEERHUB_DB", str(db))
    args = (["show", "ask", PROMPT, "--full"] if subject == "show" else
            ["monitor", "orphan-override", "--delivery", "d", "--invocation", "1"])
    if subject == "override-apply":
        args.extend(["--apply", "--expect-fence", "digest", "--reason", "Reviewed"])
    monkeypatch.setattr(bridge_recovery, "orphan_override", lambda *a, **kw: pytest.fail("unexpected override"))
    monkeypatch.setattr(ask, "open_ask_snapshot", lambda *a: pytest.fail("unexpected store open"))
    assert app.main([*prefix, *args, "--json"]) == 5
    output = capsys.readouterr()
    assert "store_missing" in output.err and f"(source: {source})" in output.err
    assert json.loads(output.out) == {"status": "UNAVAILABLE", "error": f"database not found: {db}"}
    assert not db.exists()


def test_show_store_disappears_on_open(missing_store, monkeypatch, capsys):
    stat_is_file = Path.is_file
    present = True

    def is_file(path):
        return present if path == missing_store else stat_is_file(path)

    def open_store(_path):
        nonlocal present
        present = False
        raise sqlite3.OperationalError("unable to open database file")

    monkeypatch.setattr(Path, "is_file", is_file)
    monkeypatch.setattr(ask, "open_ask_snapshot", open_store)
    assert app.main(["--db", str(missing_store), "show", "ask", PROMPT, "--full"]) == 5
    assert "store_missing" in capsys.readouterr().err
    assert not missing_store.exists()


def test_override_preview_and_apply(hold, monkeypatch, capsys):
    original_is_file = Path.is_file
    monkeypatch.setattr(Path, "is_file", lambda path: path == DB or original_is_file(path))
    monkeypatch.setenv("PEERHUB_DB", str(DB))
    args = ["monitor", "orphan-override", "--delivery", "d", "--invocation", "1", "--json"]
    before = hold.state()
    assert app.main(args) == 0
    receipt = json.loads(capsys.readouterr().out)
    assert receipt["status"] == "preview" and hold.state() == before
    apply = receipt["apply_argv"][1:-1]
    assert apply[:2] == ["--db", str(DB)]
    assert app.main([*apply, "REASON", "--json"]) == 2
    assert json.loads(capsys.readouterr().out)["reason"] == "override_reason_required"
    stale = apply.copy()
    stale[stale.index("--expect-fence") + 1] = "stale"
    assert app.main([*stale, "Inspected effects", "--json"]) == 2
    assert json.loads(capsys.readouterr().out)["reason"] == "override_fence_changed"
    assert hold.state() == before
    assert app.main([*apply, "Inspected effects", "--json"]) == 0
    result = json.loads(capsys.readouterr().out)
    assert result["status"] == "applied" and result["outcome"] == "UNCERTAIN"
    assert result["termination_confirmed"] is None and result["audit_id"] > 0


def test_two_files_two_lines(monkeypatch, capsys):
    reviews = {"a": _review(95), "b": _review(91)}
    monkeypatch.setattr(Path, "read_text", lambda path, **kw: reviews[str(path)])
    monkeypatch.setattr(app, "select_store", lambda *a, **kw: pytest.fail("unexpected store selection"))
    assert app.main(["review", "summary", "a", "b"]) == 0
    assert capsys.readouterr() == ("a VERDICT AGREE SCORE 95 SAFETY 0 PRE 0 EDGE 0\nb VERDICT AGREE SCORE 91 SAFETY 0 PRE 0 EDGE 0\n", "")
    reviews["b"] = "malformed"
    assert app.main(["review", "summary", "a", "b"]) == 2
    assert capsys.readouterr() == (
        "", "[review_format_invalid] b:1: 'malformed'; next: expected VERDICT: AGREE or VERDICT: OBJECT\n",
    )


def test_golden_success(monkeypatch, capsysbinary):
    monkeypatch.delenv("PEERHUB_TERMINAL_MARKER", raising=False)
    monkeypatch.setattr(ask, "ask", lambda *a, **kw: _result())
    args = ["--db", str(Path(__file__)), "ask", "worker", "fixture"]
    assert app.main([*args, "--receipt-only"]) == 0
    assert capsysbinary.readouterr() == (SUCCESS, b"")
    assert app.main([*args, "--quiet"]) == 0
    ordinary = capsysbinary.readouterr()
    assert ordinary.err == b""
    monkeypatch.setenv("PEERHUB_TERMINAL_MARKER", "1")
    assert app.main([*args, "--quiet"]) == 0
    out, err = capsysbinary.readouterr()
    assert b" started_at=" in out
    clock = rb" (?:started_at=\S+|ms=\d+)"  # the two facts of the call itself
    assert re.sub(clock, b"", out) == re.sub(clock, b"", ordinary.out)
    assert out.splitlines()[-1] == b"OK"
    assert err.splitlines()[-1] == b"DONE"


@pytest.mark.parametrize(("error_type", "rc", "reason"), [
    (RuntimeError, 1, "delivery_failed"),
    (ValueError, 2, "invalid_arguments"),
], ids=["generic", "value-error"])
def test_ask_exception_marks_terminal_once(monkeypatch, capsys, error_type, rc, reason):
    monkeypatch.setenv("PEERHUB_TERMINAL_MARKER", "1")

    def fail(args, parser):
        assert args.subcommand == "ask"
        raise error_type("fixture failure")

    monkeypatch.setattr(app, "_dispatch_command", fail)
    assert app.main(["--db", __file__, "ask", "worker", "fixture"]) == rc
    out, err = capsys.readouterr()
    assert "STOP:" not in out
    assert [line for line in err.splitlines() if line.startswith("STOP:")] == [f"STOP: {reason}"]


def test_receipt_names_pre_store_failure(missing_store, capsysbinary):
    assert app.main(["ask", "worker", "fixture", "--receipt-only"]) == 5
    out, err = capsysbinary.readouterr()
    assert out.endswith(b"\n") and out.count(b"\n") == 1
    row, = json.loads(out)["rows"]
    assert row["evidence_ref"] is None and row["reason"] == "store_missing"
    assert b"store_missing" in err


def test_receipt_keeps_quota_action(monkeypatch, capsysbinary):
    monkeypatch.setenv("PEERHUB_TERMINAL_MARKER", "1")
    def blocked(*args, **kwargs):
        raise QuotaBlockedError("Cached plan blocks this ask")

    monkeypatch.setattr(ask, "ask", blocked)
    assert app.main(["--db", str(Path(__file__)), "ask", "worker", "fixture", "--receipt-only"]) == 2
    out, err = capsysbinary.readouterr()
    expected, = json.loads(FAILURE)["rows"]
    assert out == json.dumps({"batch_id": None, "rows": [{
        **expected, "message": "ERROR: Cached plan blocks this ask",
        "next": "peerhub explain quota_blocked",
    }]}, separators=(",", ":")).encode() + b"\n"
    assert b"quota_blocked" in err and b"STOP:" not in err


@pytest.mark.parametrize("status, reason", [("uncertain", "reply_incomplete"), ("delivered", None)])
def test_incomplete_hint_report_only(monkeypatch, capsys, status, reason):
    monkeypatch.setenv("PEERHUB_TERMINAL_MARKER", "1")
    monkeypatch.setattr(ask, "ask", lambda *a, **kw: _result(
        status=status, reason=reason, response=None, response_record_id=None, reply_complete=False))
    args = ["--db", str(Path(__file__)), "ask", "worker", "fixture"]
    assert app.main([*args, "--quiet"]) == 1
    out, err = capsys.readouterr()
    assert "same stream 's'" in out and "new request ID" in out and "report-only" in out
    assert err.splitlines()[-1] == "STOP: reply_incomplete"
    assert app.main([*args, "--json"]) == 1
    assert json.loads(capsys.readouterr().out)["next_action"] == "resume_report_only"


def test_compact_hold_has_action(blocked_ask, monkeypatch, capsys):
    monkeypatch.setenv("PEERHUB_TERMINAL_MARKER", "1")
    real_ask, runtime, provider, _ = blocked_ask
    monkeypatch.setattr(ask, "ask", lambda *args, **kwargs: real_ask(*args, runtime=runtime, **kwargs))
    args = ["--db", str(DB), "ask", "cx", "question", "--stream", "s", "--request-id", "new"]
    assert app.main([*args, "--quiet"]) == 1
    out, err = capsys.readouterr()
    assert "fresh_stream_for_independent_work" in out
    assert "--fresh --stream" in out and "NEW_UNIQUE_STREAM" in out and "NEW_REQUEST" in out
    assert err.splitlines()[-1] == "STOP: job_unobservable"
    assert app.main([*args, "--receipt-only"]) == 1
    row, = json.loads(capsys.readouterr().out)["rows"]
    assert row["evidence_ref"] is None and row["next_action"] == "fresh_stream_for_independent_work"
    assert app.main([*args, "--json"]) == 1
    full = json.loads(capsys.readouterr().out)
    assert full["recovery_command"] == format_shell_command(
        ["peerhub", "monitor", "orphan-override", "--delivery", "d", "--invocation", "1"])
    provider.assert_not_called()


def test_compact_local_settings_fact_and_denial(monkeypatch, capsys):
    args = ["--db", str(Path(__file__)), "ask", "worker", "fixture"]
    result = _result(cc_local_settings="absent")
    monkeypatch.setattr(ask, "ask", lambda *a, **kw: result.copy())
    assert app.main([*args, "--quiet"]) == 0
    assert "cc_local_settings=absent" in capsys.readouterr().out

    result.update(status="denied_empty")
    assert app.main([*args, "--quiet"]) == 1
    out = capsys.readouterr().out
    assert "class=tool_denied" in out and "copy_cc_rules" not in out

    result["cc_local_settings"] = "unchecked"
    assert app.main([*args, "--quiet"]) == 1
    out = capsys.readouterr().out
    assert "cc_local_settings=unchecked" in out and "copy_cc_rules" not in out


@pytest.mark.parametrize("result", [{"status": "unexpected"}, {}, {"status": ["preview"]}])
def test_override_unexpected_status_fails_closed(result, monkeypatch, capsys):
    monkeypatch.setattr(bridge_recovery, "orphan_override", lambda *a, **kw: result)
    assert app.main(["--db", __file__, "monitor", "orphan-override",
                     "--delivery", "d", "--invocation", "1", "--json"]) == 2
    assert json.loads(capsys.readouterr().out) == result


@pytest.mark.parametrize("command", [
    ["show", "ask", PROMPT, "--full"],
    ["monitor", "orphan-override", "--delivery", "d", "--invocation", "1"],
])
def test_empty_explicit_store_is_reported_missing(command, capsys):
    assert app.main(["--db", "", *command, "--json"]) == 5
    out, err = capsys.readouterr()
    assert "(source: explicit)" in err
    assert json.loads(out) == {"status": "UNAVAILABLE", "error": f"database not found: {Path.cwd()}"}


@pytest.mark.parametrize("mode", [[], ["--quiet"], ["--verbose"]])
@pytest.mark.parametrize("failure, rc, reason", [
    ("store", 5, "store_missing"), ("quota", 2, "quota_blocked"),
    ("dispatch", 1, "profile_config_error"), ("query", 2, "invalid_arguments"),
    ("prompt", 2, "invalid_arguments"),
])
def test_enabled_ask_log_marks_early_failure(failure, rc, reason, mode, missing_store, monkeypatch, capsys):
    monkeypatch.setenv("PEERHUB_TERMINAL_MARKER", "1")
    prefix = [] if failure == "store" else ["--db", __file__]
    if failure == "query":
        prompt = ["--query-file", str(missing_store)]
    else:
        prompt = [] if failure == "prompt" else ["fixture"]

    def fail(*args, **kwargs):
        if failure == "quota":
            raise QuotaBlockedError("Cached plan blocks this ask")
        if failure == "dispatch":
            raise DispatchConfigError("Bad dispatch configuration")
        pytest.fail("unexpected ask dispatch")

    monkeypatch.setattr(ask, "ask", fail)
    try:
        result = app.main([*prefix, "ask", "worker", *prompt, *mode])
    except SystemExit as exc:
        result = exc.code
    assert result == rc
    out, err = capsys.readouterr()
    assert "STOP:" not in out
    assert [line for line in err.splitlines() if line.startswith("STOP:")] == [f"STOP: {reason}"]
    assert err.splitlines()[-1] == f"STOP: {reason}"
