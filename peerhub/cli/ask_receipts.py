"""UTF-8 receipts for a single ask."""
from __future__ import annotations

import argparse
import json
import re
import sys
from typing import Any, cast

from peerhub.extensions.batch import format_receipt, receipt_scope
from peerhub.extensions.runtime_contract import reply_verification

_MAX_RECEIPT_BYTES = 1000
_CORE_ROW_FIELDS = frozenset({
    "task_id", "status", "scope", "verdict", "score", "report", "inspect", "stream", "response_record_id",
    "response_position", "reply_verification", "reason", "evidence_ref", "next_action", "web", "ag_command_denial",
})
_PROMPT_ID = re.compile(r"rec-[0-9a-f]{12}")
_CAUSE_CODE = re.compile(r"[a-z][a-z0-9_]{0,63}")
_ACTIONS = ("copy_cc_rules", "check_quota", "resume_report_only", "fresh_stream_for_independent_work", "fetch")
_ACTION_FOR_REASON = {
    "quota_blocked": "check_quota",
    "quota_exhausted": "check_quota",
    "usage_limit": "check_quota",
    "reply_incomplete": "resume_report_only",
    "job_unobservable": "fresh_stream_for_independent_work",
}


def _encode(receipt: dict[str, Any], *, ensure_ascii: bool = True) -> bytes:
    line = json.dumps(receipt, ensure_ascii=ensure_ascii, separators=(",", ":")) + "\n"
    return line.encode("utf-8", errors="backslashreplace")


def _receipt_bytes(args: argparse.Namespace, result: dict[str, Any]) -> bytes:
    requested = result.get("requested_record_id")
    evidence_ref = (requested if isinstance(requested, str) and _PROMPT_ID.fullmatch(requested)
                    and requested == result.get("record_id") and result.get("prompt_stored") is not False else None)
    error = result.get("error")
    cause = result.get("cause") or (cast(dict[str, Any], error).get("code") if isinstance(error, dict) else None)
    reason = result.get("reason") or cause
    cause_code = cause if isinstance(cause, str) and _CAUSE_CODE.fullmatch(cause) else "details_available"
    receipt: dict[str, Any] = json.loads(format_receipt([{
        **result, "class": args.task_class, "scope": receipt_scope(result, expected=bool(args.expect_paths)),
        "task_id": None, "reason": reason,
    }]))
    row: dict[str, Any] = receipt["rows"][0]
    if reason and "reason" not in row:
        row["reason"] = cause_code
    row["evidence_ref"] = evidence_ref
    denial = result.get("ag_command_denial")
    if row["status"] == "denied_empty" and isinstance(denial, str):
        row["ag_command_denial"] = denial

    action = result.get("next_action") or result.get("next")
    if action not in _ACTIONS:
        action = _ACTION_FOR_REASON.get(reason) if isinstance(reason, str) else None
    can_fetch = (evidence_ref is not None and row["status"] in ("delivered", "recovered_terminal")
                 and result.get("certainty") == "TERMINAL" and result.get("response_record_id")
                 and reply_verification(result) == "complete")
    if action or (row["inspect"] and can_fetch):
        row["next_action"] = action or "fetch"

    data = _encode(receipt)
    if len(data) <= _MAX_RECEIPT_BYTES:
        return data

    row.update(inspect=True, report=None, score=None)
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

    if "reason" in row:
        row["reason"] = cause_code
    data = _encode(receipt)
    if len(data) <= _MAX_RECEIPT_BYTES:
        return data

    core_row = {key: value for key, value in row.items() if key in _CORE_ROW_FIELDS}
    data = _encode({"batch_id": None, "rows": [core_row]})
    if len(data) <= _MAX_RECEIPT_BYTES:
        return data

    if "ag_command_denial" in core_row:
        minimal = {key: core_row[key] for key in ("status", "inspect", "evidence_ref", "ag_command_denial")}
        data = _encode({"batch_id": None, "rows": [minimal]}, ensure_ascii=False)
        if len(data) <= _MAX_RECEIPT_BYTES:
            return data

    return _encode({"batch_id": None, "rows": [{"status": "error", "inspect": True}]})


def emit_receipt(args: argparse.Namespace, result: dict[str, Any], rc: int) -> int:
    """Write one receipt with a literal LF and preserve the ask exit code."""
    data = _receipt_bytes(args, result)
    if hasattr(sys.stdout, "buffer"):
        sys.stdout.buffer.write(data)
        sys.stdout.buffer.flush()
    else:
        sys.stdout.write(data.decode("utf-8"))
        sys.stdout.flush()
    return rc
