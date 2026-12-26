"""Ask refusal evidence in each JSON output mode."""
from __future__ import annotations

import json
import sqlite3
import sys
from contextlib import closing

import pytest

from peerhub.cli.app import main
from peerhub.core.store import CoreStore
from peerhub.extensions import ask as ask_module
from peerhub.extensions import workspace_changes
from peerhub.extensions.adapters import CliRuntimeTarget
from peerhub.extensions.runtime_contract import reply_evidence
from tests.communication.adapters.conftest import FAKE
from tests.communication.helpers import READ_ONLY_HOST

BASELINE_NEXT = (
    "Review a copy of the needed files in a folder outside any Git repository "
    "(peerhub ask PEER -w COPY --query-file BRIEF.md)"
)
WITHHELD_NEXT = (
    "Check the changed paths; keep logs and reply files outside -w and every --add-dir, "
    "then ask again (peerhub ask PEER -w COPY --query-file BRIEF.md)"
)
ARGV = ["--db", "unused.db", "ask", "cx", "brief"]


@pytest.mark.parametrize("mode", ["--json", "--final-only", "--receipt-only"])
@pytest.mark.parametrize(("cause", "label"), [
    ("hash_file", "hash_budget"),
    ("hash_total", "hash_budget"),
    ("entry_limit", "entry_limit"),
    ("venv_entry_limit", "venv_entry_limit"),
    ("alias_path", "alias_path"),
    ("workspace_changed", "workspace_changed"),
    ("workspace_check_unavailable", "workspace_check_unavailable"),
])
def test_refusal_output(monkeypatch, capsys, mode, cause, label):
    withheld = cause.startswith("workspace_")
    message = ("Reply withheld. Changed paths include edited.txt." if withheld
               else f"Read-only baseline refused: {label} (fixture limit).")
    reason = cause if withheld else "read_only_baseline_partial"
    code = cause if withheld else "delivery_failed"
    guidance_code = "ask_reply_withheld" if withheld else "ask_read_only_refused"
    first_step = WITHHELD_NEXT if withheld else BASELINE_NEXT
    hint = f"{first_step}. details: peerhub explain {guidance_code}"
    result = {"status": cause if withheld else "failed_not_started", "reason": reason,
              "certainty": "TERMINAL" if withheld else "NOT_STARTED", "response": None}
    if withheld:
        result["error"] = {"code": code, "message": message}
    else:
        result["detail"] = {"error": message}
    monkeypatch.setattr(ask_module, "ask", lambda *args, **kwargs: result.copy())

    assert main([*ARGV, mode]) == 1
    captured = capsys.readouterr()
    payload = json.loads(captured.out)
    if mode == "--receipt-only":
        row, = payload["rows"]
        assert (row["reason"], row.get("message"), row.get("next")) == (reason, message, hint[:200])
    else:
        assert payload.get("reason") == reason
        assert payload.get("error") == {"code": code, "message": message, "next": hint}
        if mode == "--json":
            assert payload["guidance"]["code"] == guidance_code
    assert f"next: {hint}" in captured.err
    assert "diag health" not in captured.err


@pytest.mark.parametrize("mode", ["--final-only", "--receipt-only"])
def test_delivered_output_has_no_error(monkeypatch, capsys, mode):
    result = dict(status="delivered", certainty="TERMINAL", record_id="rec-123456789abc",
                  requested_record_id="rec-123456789abc", response="reply",
                  **reply_evidence(terminal=True, answer_loss=False))
    monkeypatch.setattr(ask_module, "ask", lambda *args, **kwargs: result.copy())
    assert main([*ARGV, mode]) == 0
    payload = json.loads(capsys.readouterr().out)
    if mode == "--receipt-only":
        payload, = payload["rows"]
        assert "message" not in payload and "next" not in payload
    assert "error" not in payload and "reason" not in payload


@pytest.mark.parametrize("mode", ["--json", "--final-only", "--receipt-only"])
def test_incomplete_reply_keeps_its_hint(monkeypatch, capsys, mode):
    message = "The provider reply was incomplete."
    result = dict(status="uncertain", reason="reply_incomplete", response=None, stream_id="review",
                  detail={"error": message})
    monkeypatch.setattr(ask_module, "ask", lambda *args, **kwargs: result.copy())
    assert main([*ARGV, mode]) == 1
    captured = capsys.readouterr()
    payload = json.loads(captured.out)
    hint = ("Ask 'cx' on the same stream 'review' with a new request ID for a report-only turn about the prior work. "
            "Details: peerhub explain reply_incomplete.")
    next_lines = [line for line in captured.err.splitlines() if "next: " in line]
    assert len(next_lines) == 1 and next_lines[0].endswith(f"next: {hint}")
    if mode == "--receipt-only":
        row, = payload["rows"]
        assert row["reason"] == "uncertain" and row["next_action"] == "resume_report_only"
        assert "message" not in row and "next" not in row
    elif mode == "--final-only":
        assert payload == {"response": None, "status": "uncertain", "requested_record_id": None, "session": None,
                           "next_action": "resume_report_only"}
    else:
        assert payload["reason"] == "reply_incomplete"
        assert payload["detail"] == {"error": message}
        assert "error" not in payload


@pytest.mark.parametrize(("path_part", "model_length", "keeps_hint"), [
    ("long-name", 100, True),
    ("x", 390, False),
    ("📝", 200, False),
])
def test_receipt_fits_diagnostics_without_displacing_existing_fields(monkeypatch, capsys, path_part,
                                                                      model_length, keeps_hint):
    record_id = "rec-123456789abc"
    path = "C:" + ("\\" + path_part) * 240 + "\\file.txt"
    message = f"Read-only baseline refused: hash_budget (8 MiB a file, 256 MiB total) at {path}. Review a copy."
    result = dict(status="workspace_changed", certainty="TERMINAL", record_id=record_id,
                  requested_record_id=record_id, stream_id="review", reason="workspace_changed",
                  answering_model="m" * model_length, error={"code": "workspace_changed", "message": message})
    monkeypatch.setattr(ask_module, "ask", lambda *args, **kwargs: result.copy())
    assert main([*ARGV, "--receipt-only"]) == 1
    stdout = capsys.readouterr().out
    row, = json.loads(stdout)["rows"]
    assert len(stdout.encode("utf-8")) <= 1000
    assert (row["reason"], row["evidence_ref"], row["inspect"]) == ("workspace_changed", record_id, True)
    assert row["answering_model"] == "m" * model_length
    prefix = row["message"]
    assert 0 < len(prefix) <= 400 and message.startswith(prefix)
    if keeps_hint:
        assert len(prefix) >= 120
        assert row["next"] == f"{WITHHELD_NEXT}. details: peerhub explain ask_reply_withheld"[:200]
    else:
        assert "next" not in row
    if len(prefix) < 400:
        row["message"] = message[:len(prefix) + 1]
        assert len((json.dumps({"batch_id": None, "rows": [row]}, separators=(",", ":")) + "\n").encode()) > 1000


@READ_ONLY_HOST
def test_withheld_guidance_fresh_replayed_and_queued(tmp_path, monkeypatch, capsys):
    workspace = tmp_path / "work"
    workspace.mkdir()
    db = tmp_path / "core.db"
    changed = workspace / "edited.txt"
    monkeypatch.setattr(ask_module, "CliRuntimeTarget", lambda kind, root, **options:
                        CliRuntimeTarget(kind, root, command=[sys.executable, FAKE], timeout_s=120,
                                         env_extra={"FAKE_KIND": kind, "FAKE_WRITE": str(changed)}))
    argv = ["--db", str(db), "ask", "cx", "brief", "-w", str(workspace), "--stream", "review",
            "--request-id", "r1", "--json"]
    deliveries = []
    for _ in range(2):
        assert main(argv) == 1
        payload = json.loads(capsys.readouterr().out)
        assert payload["status"] == "workspace_changed"
        assert payload["guidance"]["code"] == "ask_reply_withheld"
        assert "edited.txt" in payload["error"]["message"]
        deliveries.append(payload["delivery_id"])
    assert deliveries[0] == deliveries[1]

    store = CoreStore(db)
    first = next(record for record in store.read_records("review") if record.kind == "prompt")
    earlier = store.append_record(stream_id="review", author_peer_id=first.author_peer_id, kind="prompt",
                                  body="Earlier brief", targets=["cx"], metadata=first.metadata,
                                  idempotency_key="queued-fixture", created_at=first.created_at)
    changed.unlink()
    argv[argv.index("r1")] = "r2"
    assert main(argv) == 1
    payload = json.loads(capsys.readouterr().out)
    assert (payload["status"], payload["processed_status"], payload["record_id"]) == (
        "pending_earlier_record", "workspace_changed", earlier.record_id)
    assert payload["guidance"]["code"] == "ask_reply_withheld"


@READ_ONLY_HOST
def test_fresh_baseline_refusal_uses_stored_reason(tmp_path, monkeypatch, capsys):
    workspace = tmp_path / "work"
    workspace.mkdir()
    large_file = workspace / "large.txt"
    large_file.write_bytes(b"two bytes over limit")
    monkeypatch.setattr(workspace_changes, "MAX_HASH_BYTES", 2)
    monkeypatch.setattr(ask_module, "CliRuntimeTarget", lambda kind, root, **options:
                        CliRuntimeTarget(kind, root, command=["must-not-launch"]))
    db = tmp_path / "core.db"
    argv = ["--db", str(db), "ask", "cx", "brief", "-w", str(workspace), "--json",
            "--request-id"]
    assert main([*argv, "r1"]) == 1
    payload = json.loads(capsys.readouterr().out)
    assert payload.get("reason") == "read_only_baseline_partial"
    assert payload["error"]["message"].startswith("Read-only baseline refused: hash_budget ")
    assert f") at {large_file}. " in payload["error"]["message"]
    with closing(sqlite3.connect(db)) as conn:
        detail, = conn.execute(
            "SELECT detail FROM bridge_evidence WHERE delivery_id=? AND kind='prespawn_failure'",
            (payload["delivery_id"],),
        ).fetchone()
    assert json.loads(detail)["at"] == str(large_file)
    assert payload["guidance"]["code"] == "ask_read_only_refused"

    # A later ask settles the earlier refusal, so the old request can replay it without scanning again.
    assert main([*argv, "r2"]) == 1
    assert json.loads(capsys.readouterr().out)["reason"] == "read_only_baseline_partial"
    large_file.unlink()
    assert main([*argv, "r1"]) == 1
    replay = json.loads(capsys.readouterr().out)
    assert (replay["delivery_id"], replay["reason"], replay["error"]) == (
        payload["delivery_id"], payload["reason"], payload["error"])
    assert replay["guidance"]["code"] == "ask_read_only_refused"
