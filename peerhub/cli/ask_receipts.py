"""UTF-8 receipts for a single ask."""
from __future__ import annotations

import argparse
import json
import re
import sys
from bisect import bisect_right
from typing import Any, cast

from peerhub._reply_completeness import REPLY_ISSUE_MESSAGES
from peerhub.extensions.batch import format_receipt, receipt_scope
from peerhub.extensions.recovery_classification import read_only_verdict
from peerhub.extensions.runtime_contract import CX_SANDBOX_START_FAILED, reply_verification

_MAX_RECEIPT_BYTES = 1000
_CORE_ROW_FIELDS = frozenset({
    "task_id", "status", "scope", "verdict", "score", "report", "inspect", "stream", "response_record_id",
    "response_position", "reply_verification", "reason", "evidence_ref", "next_action", "web", "ag_command_denial",
    "worker_exit", "receipt_truncated", "execpolicy_rules", "answering_model", "ag_sandbox_bypass", "ag_bypass_check",
    "read_only_check", "reply_issue", "workspace", "next",
})
_PROMPT_ID = re.compile(r"rec-[0-9a-f]{12}")
_CAUSE_CODE = re.compile(r"[a-z][a-z0-9_]{0,63}")
_ACTIONS = ("check_quota", "resume_report_only", "fix_stdout_wrapper", "fresh_stream_for_independent_work",
            "fetch", "inspect_output")
_ACTION_FOR_REASON = {
    "quota_blocked": "check_quota",
    "quota_exhausted": "check_quota",
    "usage_limit": "check_quota",
    "reply_incomplete": "resume_report_only",
    CX_SANDBOX_START_FAILED: "inspect_output",
    "job_unobservable": "fresh_stream_for_independent_work",
    "worker_exit_error": "inspect_output",
    "worker_output_invalid": "inspect_output",
    "worker_output_truncated": "inspect_output",
}


def _encode(receipt: dict[str, Any], *, ensure_ascii: bool = True) -> bytes:
    line = json.dumps(receipt, ensure_ascii=ensure_ascii, separators=(",", ":")) + "\n"
    return line.encode("utf-8", errors="backslashreplace")


def _message_prefix_length(message: str, available_bytes: int) -> int:
    # The empty JSON string is already in the receipt. Count only its escaped contents.
    return bisect_right(range(1, len(message) + 1), available_bytes,
                        key=lambda length: len(json.dumps(message[:length], ensure_ascii=True)) - 2)


def _receipt_bytes(args: argparse.Namespace, result: dict[str, Any], workspace: str | None = None) -> bytes:
    requested = result.get("requested_record_id")
    evidence_ref = (requested if isinstance(requested, str) and _PROMPT_ID.fullmatch(requested)
                    and requested == result.get("record_id") and result.get("prompt_stored") is not False else None)
    raw_error = result.get("error")
    error = cast(dict[str, Any], raw_error) if isinstance(raw_error, dict) else {}
    raw_limit = result.get("provider_limit")
    limit = cast(dict[str, Any], raw_limit) if isinstance(raw_limit, dict) else {}
    verdict = read_only_verdict(result.get("status"), result.get("reason") or error.get("code"))
    cause = verdict or limit.get("reason") or result.get("cause") or error.get("code")
    if result.get("response_output_cause") == "reply_incomplete":
        cause = "reply_incomplete"
    explicit_reason = verdict or limit.get("reason") or result.get("reason")
    reason = explicit_reason or cause
    reason_action = _ACTION_FOR_REASON.get(reason) if isinstance(reason, str) else None
    cause_code = cause if isinstance(cause, str) and _CAUSE_CODE.fullmatch(cause) else "details_available"
    receipt: dict[str, Any] = json.loads(format_receipt([{
        **result, "class": args.task_class, "scope": receipt_scope(result, expected=bool(args.expect_paths)),
        "task_id": None, "reason": reason,
    }]))
    row: dict[str, Any] = receipt["rows"][0]
    if workspace is not None:
        row["workspace"] = workspace
    if (error.get("next") and isinstance(explicit_reason, str)
            and _CAUSE_CODE.fullmatch(explicit_reason)):
        row["reason"] = explicit_reason
    elif reason and "reason" not in row:
        row["reason"] = cause_code
    row["evidence_ref"] = evidence_ref
    if ("reply_incomplete" in (cause, reason) and isinstance(issue := result.get("reply_issue"), str)
            and issue in REPLY_ISSUE_MESSAGES):
        row["reply_issue"] = issue
    if evidence_ref and isinstance(model := result.get("answering_model"), str):
        row["answering_model"] = model
    if isinstance(raw_exit := result.get("worker_exit"), dict):
        worker_exit = cast(dict[str, object], raw_exit)
        code = worker_exit.get("exit_code")
        row["worker_exit"] = {
            "exit_code": code if type(code) is int and -(2**31) <= code < 2**32 else None,
            **{flag: worker_exit.get(flag) is True for flag in ("stdout_truncated", "output_truncated", "display_truncated")},
        }
        if reason_action == "inspect_output" and row.get("reason") in (None, "uncertain"):
            row["reason"] = reason
    rules = result.get("execpolicy_rules")
    if isinstance(rules, dict) and isinstance(status := cast(dict[str, object], rules).get("status"), str):
        row["execpolicy_rules"] = status  # #978: "kept" means the ask ran with the owner's Codex rules applied
    denial = result.get("ag_command_denial")
    if row["status"] in ("denied_empty", "denied_partial") and isinstance(denial, str):
        row["ag_command_denial"] = denial
    # #1147: the commands agy ran outside its sandbox, and whether the check could read agy's record.
    bypassed = result.get("ag_sandbox_bypass")
    if isinstance(bypassed, list) and bypassed:
        row["ag_sandbox_bypass"] = [str(command) for command in cast(list[object], bypassed)]
        row["inspect"] = True
    check = result.get("ag_bypass_check")
    if isinstance(check, dict) and isinstance(status := cast(dict[str, object], check).get("status"), str):
        row["ag_bypass_check"] = status

    action = result.get("next_action") or result.get("next")
    if action not in _ACTIONS or (verdict and action == "check_quota"):
        action = reason_action
    can_fetch = (evidence_ref is not None and row["status"] in ("delivered", "recovered_terminal")
                 and result.get("certainty") == "TERMINAL" and result.get("response_record_id")
                 and reply_verification(result) == "complete")
    if action or (row["inspect"] and can_fetch):
        row["next_action"] = action or "fetch"

    if isinstance(message := error.get("message"), str) and isinstance(hint := error.get("next"), str):
        message = message[:400]
        row.update(message=message, next=hint[:200])
        data = _encode(receipt)
        if len(data) <= _MAX_RECEIPT_BYTES:
            return data
        row["message"] = ""
        length = _message_prefix_length(message, _MAX_RECEIPT_BYTES - len(_encode(receipt)))
        if length < 120 and reason != CX_SANDBOX_START_FAILED:
            del row["next"]
            length = _message_prefix_length(message, _MAX_RECEIPT_BYTES - len(_encode(receipt)))
        if length:
            row["message"] = message[:length]
            return _encode(receipt)
        del row["message"]

    data = _encode(receipt)
    if len(data) <= _MAX_RECEIPT_BYTES:
        return data

    row.update(inspect=True, report=None, score=None)
    if "worker_exit" in row:
        row["receipt_truncated"] = True
    if row["verdict"] != "OBJECT":
        row["verdict"] = None
    if can_fetch:
        row.setdefault("next_action", "fetch")
    data = _encode(receipt)
    if len(data) <= _MAX_RECEIPT_BYTES:
        return data

    row.update(stream=None, response_record_id=None, response_position=None)
    data = _encode(receipt)
    if len(data) <= _MAX_RECEIPT_BYTES:
        return data

    if "reason" in row and reason_action != "inspect_output":
        row["reason"] = cause_code
    data = _encode(receipt)
    if len(data) <= _MAX_RECEIPT_BYTES:
        return data

    core_row = {key: value for key, value in row.items() if key in _CORE_ROW_FIELDS}
    data = _encode({"batch_id": None, "rows": [core_row]})
    if len(data) <= _MAX_RECEIPT_BYTES:
        return data

    if reason == CX_SANDBOX_START_FAILED:
        required = ("status", "reason", "next_action", "next", "evidence_ref", "inspect")
        return _encode({"batch_id": None, "rows": [{key: row[key] for key in required if key in row}]})

    while len(core_row.get("ag_sandbox_bypass", ())) > 1:  # keep the first bypassed command over dropping the row
        core_row["ag_sandbox_bypass"] = core_row["ag_sandbox_bypass"][:-1]
        data = _encode({"batch_id": None, "rows": [core_row]})
        if len(data) <= _MAX_RECEIPT_BYTES:
            return data

    if "reply_issue" in core_row or "ag_sandbox_bypass" in core_row:
        minimal = {key: core_row[key] for key in ("status", "inspect", "reason", "reply_verification", "evidence_ref",
                                                 "next_action", "reply_issue", "read_only_check", "workspace", "scope",
                                                 "ag_sandbox_bypass", "ag_bypass_check", "ag_command_denial",
                                                 "worker_exit", "receipt_truncated") if key in core_row}
        fallback = {"batch_id": None, "rows": [minimal]}
        data = _encode(fallback)
        if len(data) <= _MAX_RECEIPT_BYTES:
            return data
        if commands := minimal.get("ag_sandbox_bypass"):
            minimal.update(ag_sandbox_bypass=[""], receipt_truncated=True)
        if len(_encode(fallback)) > _MAX_RECEIPT_BYTES:
            minimal.pop("ag_bypass_check", None)
        if len(_encode(fallback)) > _MAX_RECEIPT_BYTES:
            minimal.pop("ag_command_denial", None)
        if commands:
            length = _message_prefix_length(commands[0], _MAX_RECEIPT_BYTES - len(_encode(fallback)))
            minimal["ag_sandbox_bypass"] = [commands[0][:length]]
        return _encode(fallback)

    if "ag_command_denial" in core_row:
        minimal = {key: core_row[key] for key in ("status", "inspect", "evidence_ref", "ag_command_denial", "workspace",
                                                 "worker_exit", "receipt_truncated") if key in core_row}
        data = _encode({"batch_id": None, "rows": [minimal]}, ensure_ascii=False)
        if len(data) <= _MAX_RECEIPT_BYTES:
            return data
        if "worker_exit" in core_row:
            del core_row["ag_command_denial"]
            data = _encode({"batch_id": None, "rows": [core_row]})
            if len(data) <= _MAX_RECEIPT_BYTES:
                return data

    minimal = {"status": "error", "inspect": True}
    if workspace is not None:
        minimal["workspace"] = workspace
    return _encode({"batch_id": None, "rows": [minimal]})


def emit_receipt(args: argparse.Namespace, result: dict[str, Any], rc: int, workspace: str | None = None) -> int:
    """Write one receipt with a literal LF and preserve the ask exit code."""
    data = _receipt_bytes(args, result, workspace)
    if hasattr(sys.stdout, "buffer"):
        sys.stdout.buffer.write(data)
        sys.stdout.buffer.flush()
    else:
        sys.stdout.write(data.decode("utf-8"))
        sys.stdout.flush()
    return rc
