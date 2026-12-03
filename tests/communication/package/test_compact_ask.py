"""Offline regressions for compact ask and plan output."""
from __future__ import annotations

import json
import sqlite3
from contextlib import closing
from pathlib import Path
from typing import Any

import pytest

from peerhub.cli import ask_cmd
from peerhub.cli.app import build_parser, main
from peerhub.extensions import ask as ask_module
from peerhub.extensions.adapters import ag_transport, common

REAL_DETECT = ag_transport._detect_ag_transport  # captured before the communication conftest forces argv


def test_compact_ask_only_displays_settled_reply(monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    def deliver(*_: object, **options: Any) -> dict[str, Any]:
        if options["on_output"]:
            options["on_output"]("progress narrative\n")
        return {"status": "delivered", "requested_record_id": "ask-id", "response": r"C:\work\reply",
                "workspace_changes": {"status": "observed", "count": 2, "summary": "changed: 2 files"}}

    monkeypatch.setattr(ask_module, "ask", deliver)
    assert main(["--db", "unused.db", "ask", "ag", "brief", "--quiet"]) == 0
    captured = capsys.readouterr()
    receipt, reply = captured.out.splitlines()
    assert receipt.startswith("ASK-RESULT rc=0 ")
    assert "ask=ask-id" in receipt and "changed=2" in receipt and "chars=13" in receipt
    assert reply == r"C:\work\reply"
    assert captured.err == ""


@pytest.mark.parametrize(("status", "facts", "expected"), [
    ("not_executed", {"reason": "quota_exhausted", "reset_time": "42m37s"}, "class=quota reset_in=42m37s"),
    ("denied_empty", {"denied_actions": ["read_file"]}, "class=tool_denied"),
    ("uncertain", {"timeout_event": {"cause": "total"}}, "class=timeout"),
    ("failed_not_started", {"detail": {"error": "cannot determine agy stdin support"}}, "class=transport"),
    ("delivered", {"response": ""}, "class=empty_response"),
])
def test_compact_ask_classifies_outcomes(status: str, facts: dict[str, Any], expected: str,
                                        monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    monkeypatch.setattr(ask_module, "ask", lambda *a, **kw: {"status": status, **facts})
    rc = main(["--db", "unused.db", "ask", "ag", "brief", "--quiet"])
    captured = capsys.readouterr()
    assert len(captured.out.splitlines()) == 1
    assert captured.out.startswith(f"ASK-RESULT rc={rc} ") and expected in captured.out
    assert captured.err == ""


def test_output_file_and_json_keep_the_exact_reply(monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    calls: list[tuple[Path, bytes]] = []
    reply = "First line\n" + r"C:\work\a.txt"
    monkeypatch.setattr(ask_cmd, "_write_response", lambda path, value: calls.append((path, value)))

    def deliver(*_: object, **options: Any) -> dict[str, Any]:
        monkeypatch.setattr("peerhub.core.load_limits.load_warnings", lambda _: ["CPU busy"])
        options["launch_gate"](lambda _: object())
        return {"status": "delivered", "response": reply}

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


def test_writable_effort_timeout_fits_fifteen_minutes(monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    monkeypatch.setattr("peerhub.extensions.dispatch_policy.stale_pool_warning", lambda *a: None)
    monkeypatch.setattr("peerhub._model_config.profile_config_paths", lambda _: [])
    monkeypatch.setattr("peerhub.extensions.adapters.profiles.profile_config_paths", lambda *_: [])
    prefix = ["--db", "unused.db", "ask", "cx", "brief", "-p", "effort", "--dry-run", "--json"]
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


@pytest.mark.parametrize("timeout_at", ["--version", "--help"])
def test_ag_probe_timeout_falls_back_to_argv(timeout_at: str, monkeypatch: pytest.MonkeyPatch) -> None:
    from peerhub.extensions.adapters.process import ProcessResult

    monkeypatch.setattr(ag_transport, "_detect_ag_transport", REAL_DETECT)
    monkeypatch.setattr(common, "command_identity", lambda *a, **kw: None)
    monkeypatch.setattr(ag_transport, "probe_timeout_factor", lambda: 1)
    def probe(_: object, flags: list[str], **_options: object) -> ProcessResult:
        timed_out = flags == [timeout_at]
        return ProcessResult(stdout=b"" if timed_out else b"agy 1.5.22", stderr=b"", timed_out=timed_out,
                             returncode=1 if timed_out else 0, pid=1, output_exceeded=False, duration_s=1)

    monkeypatch.setattr(common, "probe_cli", probe)
    decision = ag_transport.select_transport(lambda: ["agy"], {}, ".", "agy")
    assert decision.transport == "argv" and decision.source == "timeout_fallback"


def test_wrapper_and_provider_can_be_dead_while_parent_is_alive(monkeypatch: pytest.MonkeyPatch) -> None:
    from peerhub.extensions import caller, liveness, process_tree
    from peerhub.extensions.bridge_ledger import BridgeLedger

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


def test_cached_quota_receipt_and_probe_override(monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    from peerhub.extensions import quota_refusal

    reached: list[Path] = []
    def before_claim(db: Path) -> None:
        reached.append(db)
        raise AssertionError("dispatch reached")

    def block(_: object, peer: str, pools: list[str]) -> None:
        assert "X-7D" in pools
        raise quota_refusal.QuotaBlockedError("cached pool exhausted", pool=f"quota:{peer}:X-7D", reset_in="2h00m")

    real_ask = ask_module.ask
    monkeypatch.setattr(ask_module, "ask", lambda *a, **kw: real_ask(*a, before_claim=before_claim, **kw))
    monkeypatch.setattr(quota_refusal, "refuse_blocked_pool", block)
    args = ["--db", "unused.db", "ask", "cx", "brief", "--quiet"]
    assert main(args) == 2 and not reached
    out = capsys.readouterr().out
    assert "class=quota reset_in=2h00m pool=quota:cx:X-7D" in out and len(out.splitlines()) == 1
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
    policy = resolve_ask_timeouts(None, "cx", None, writable=True, profile="cx.effort", packaged_only=True)
    proc = process.BoundedProcess(["unused"], stdin=None, cwd=".", env={}, timeout_s=policy.total_seconds)
    def poll() -> int | None:
        if killed:
            return 1
        return 0 if finish_at is not None and clock >= finish_at else None

    monkeypatch.setattr(proc, "_proc", SimpleNamespace(pid=1, poll=poll, wait=lambda **_: poll(),
                                                      stdout=None, stderr=None, returncode=int(finish_at is None)))
    proc._stdin_done.set()
    notices: list[tuple[float, float]] = []
    result = proc.wait(checkpoint=(ASK_CHECKPOINT_SECONDS, lambda remaining: notices.append((clock, remaining))))
    if finish_at is None:
        assert notices == [(1740, 60)] and result.timed_out and result.termination_confirmed
    else:
        assert not notices and result.returncode == 0 and result.duration_s == finish_at and not result.timed_out
