"""Classify ask outcomes and dispatch exceptions for recovery guidance."""
from __future__ import annotations

import re

from peerhub.core.store import is_storage_busy
from peerhub.extensions.runtime_contract import CX_SANDBOX_START_FAILED

__all__ = ["is_storage_busy", "read_only_verdict", "select_guidance_code"]

_WITHHELD_REASONS = ("workspace_changed", "workspace_check_unavailable")
_READ_ONLY_VERDICTS = (*_WITHHELD_REASONS, "ag_sandbox_bypass", "ag_subagent_unverified")


def read_only_verdict(status: str | None, reason: str | None) -> str | None:
    return reason if reason in _READ_ONLY_VERDICTS else status if status in _READ_ONLY_VERDICTS else None


def _is_baseline_refusal_text(text: object) -> bool:
    return isinstance(text, str) and text.startswith("Read-only baseline refused:")


def _is_launch_failure_text(text: object) -> bool:
    if not isinstance(text, str):
        return False
    low = text.lower()
    return "executable not found" in low or "cannot spawn" in low


def _is_prompt_too_large_text(text: object) -> bool:
    return isinstance(text, str) and re.search(r"exceeding the \w+ inline limit", text) is not None


def _is_read_dir_refusal_text(text: object) -> bool:
    """#997: a delivery refusal of --read-dir, which names its guidance in the error text."""
    return isinstance(text, str) and text.startswith("read_dir_refused ")


def _failed_not_started_code(detail_error: object) -> str:
    if _is_baseline_refusal_text(detail_error):
        return "ask_read_only_refused"
    if _is_read_dir_refusal_text(detail_error):
        return "read_dir_refused"
    if _is_prompt_too_large_text(detail_error):
        return "ask_prompt_too_large"
    return "ask_launch_failed" if _is_launch_failure_text(detail_error) else "ask_delivery_failed"


def select_guidance_code(
    *,
    status: str | None = None,
    processed_status: str | None = None,
    certainty: str | None = None,
    reason: str | None = None,
    detail_error: object = None,
    exception: BaseException | None = None,
) -> str:
    """Select a recovery code from an ask result or a dispatch exception."""
    if exception is not None:
        from peerhub.extensions.bridge_claims import ClaimHeldError
        from peerhub.extensions.runtime_contract import PrespawnError
        from peerhub.extensions.bridge_errors import (
            SessionBridgeError,
            ConflictingSessionFlagsError,
            InvalidSessionHandleSyntaxError,
        )
        from peerhub.extensions.ask import LegacySelectorUnsupported, PeerNotFoundError, StreamPeerMismatchError
        from peerhub.core.schema_version import SchemaVersionError
        from peerhub.core.store import CasMismatchError, IdempotencyConflictError, StorageReadOnlyError, StorageFullError, StorageCorruptError

        if is_storage_busy(exception):
            return "storage_busy"
        if isinstance(exception, SchemaVersionError):
            return "ask_schema_version_error"
        if isinstance(exception, CasMismatchError):
            return "ask_cas_conflict"
        if isinstance(exception, IdempotencyConflictError):
            return "ask_idempotency_conflict"
        if isinstance(exception, ClaimHeldError):
            return "ask_claim_held"
        if isinstance(exception, StreamPeerMismatchError):
            return "ask_stream_peer_mismatch"
        if isinstance(exception, PeerNotFoundError):
            return "peer_not_found"  # a user error (#401): the shared entry, as for `peer get`
        if isinstance(exception, (SessionBridgeError, LegacySelectorUnsupported, ConflictingSessionFlagsError, InvalidSessionHandleSyntaxError)):
            return "ask_selector_error"
        if isinstance(exception, PrespawnError):
            if _is_baseline_refusal_text(str(exception)):
                return "ask_read_only_refused"
            if _is_prompt_too_large_text(str(exception)):
                return "ask_prompt_too_large"
            return "ask_launch_failed" if _is_launch_failure_text(str(exception)) else "ask_delivery_failed"
        if isinstance(exception, (StorageReadOnlyError, StorageFullError, StorageCorruptError)):
            return "ask_delivery_failed"
        from peerhub.extensions.adapters.api import RequestRejected

        if isinstance(exception, RequestRejected):  # API peers (#378): refused before anything was stored or sent
            return "request_rejected"
        if getattr(exception, "code", None) in ("stream_heavy", "quota_blocked", "ask_downstream_unavailable",
                                                "invalid_web_grant", "read_only_workspace_contains_store", "host_check",
                                                "exclusive_root_refused", "read_dir_refused"):
            return str(getattr(exception, "code"))
        if isinstance(exception, ValueError) and "session" in type(exception).__name__.lower():
            return "ask_selector_error"
        if isinstance(exception, ValueError) and getattr(exception, "code", None) not in ("session_lost", "peer_not_found"):
            # The CLI exits 2 for every other ask ValueError (app.py), so the guidance must document exit 2.
            return "invalid_arguments"
        return "ask_unexpected_failure"

    if verdict := read_only_verdict(status, reason):
        return "ask_reply_withheld" if verdict in _WITHHELD_REASONS else verdict
    if status in ("delivered", "recovered_terminal"):
        return ""
    if status == "abandoned" or (status == "cancelled" and reason == "operator_closed"):
        return "abandoned"
    if (status in ("denied_empty", "denied_partial")
            or (status == "pending_earlier_record" and processed_status in ("denied_empty", "denied_partial"))):
        return "ask_denied_empty"
    if status == "pending_earlier_record":
        # #1325: nothing of this prompt ran; the last is the dry run's. A pause settles nothing, so it keeps the warning
        # of the turn ahead that may have run.
        if processed_status in _WITHHELD_REASONS:
            return "ask_reply_withheld"
        if processed_status == "paused" and certainty in ("STARTED", "MAY_HAVE_STARTED"):
            return "ask_blocked_uncertain"
        if processed_status in ("delivered", "recovered_terminal", "truncated", "incomplete", "paused", "cancelled",
                                "would_run_earlier"):
            return ""
        if processed_status == "not_executed":
            return "ask_refusal"
        if processed_status == "failed_not_started":
            return _failed_not_started_code(detail_error)
        return "ask_blocked_uncertain"
    if status == "blocked_uncertain" or processed_status in ("uncertain", "blocked_uncertain"):
        return "ask_blocked_uncertain"
    if status in ("truncated", "incomplete"):
        return CX_SANDBOX_START_FAILED if status == "incomplete" and reason == CX_SANDBOX_START_FAILED else status
    if status == "uncertain" or (certainty in ("STARTED", "MAY_HAVE_STARTED") and status != "not_executed"):
        return "ask_uncertain"
    if status == "not_executed" or reason in ("quota_exhausted", "usage_limit", "invalid_model", "auth_failure", "refusal"):
        return "ask_refusal"
    if status == "session_unavailable":
        return "ask_selector_error"
    if status == "failed_not_started":
        return _failed_not_started_code(detail_error)
    return "ask_unexpected_failure"


