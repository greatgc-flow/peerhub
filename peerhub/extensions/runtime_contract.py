"""Provider-neutral runtime port for the logical Execution Kernel.

This module intentionally imports neither the concrete Bridge nor a vendor adapter.
Importers of the historical bridge symbols continue to get these *same* class objects.
The port describes capabilities; it never owns execution certainty or persistence.
"""
from __future__ import annotations

import json
from typing import Any, Iterable, Protocol

from peerhub._reply_completeness import (
    REPLY_COMPLETENESS_VERSION as REPLY_COMPLETENESS_VERSION,
    REPLY_EVIDENCE_KEYS as REPLY_EVIDENCE_KEYS,
    REPLY_OMISSION as REPLY_OMISSION,
    has_complete_reply as has_complete_reply,
    reply_evidence as reply_evidence,
    reply_record_omission as reply_record_omission,
    reply_verification as reply_verification,
)

CX_SANDBOX_START_FAILED = "cx_sandbox_start_failed"
CX_SANDBOX_START_MESSAGE = "Codex repeatedly failed to start sandboxed commands ({})."
INCOMPLETE_CODES = ("truncated", "incomplete", CX_SANDBOX_START_FAILED)


def unique_json_object(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    """Reject ambiguous JSON objects before their contents can supply reply evidence."""
    out: dict[str, Any] = {}
    for key, value in pairs:
        if key in out:
            raise json.JSONDecodeError("duplicate_json_key", "", 0)
        out[key] = value
    return out


class RuntimeTargetError(RuntimeError):
    """Ambiguous runtime failure (process/session may have started)."""

    def __init__(self, message: str = "", *, termination_confirmed: bool | None = None,
                 provider_telemetry: object = None, worker_exit: dict[str, Any] | None = None,
                 reason: str | None = None, evidence_detail: dict[str, Any] | None = None) -> None:
        super().__init__(message)
        self.evidence_detail = evidence_detail  # structured fields the Bridge can persist with failure evidence
        self.termination_confirmed = termination_confirmed
        self.provider_telemetry = provider_telemetry
        self.worker_exit = worker_exit
        self.reason = reason


class PrespawnError(RuntimeTargetError):
    """Failure proven to be before any process/session start (resolves the invocation marker; certainty stays NOT_STARTED)."""


class InvalidWebGrant(ValueError):
    code = "invalid_web_grant"

    @classmethod
    def check_mode(cls, *, web: bool, writable: bool) -> None:
        if web and writable:
            raise cls("--web requires a read-only ask. Remove --writable for research or remove --web for edits.")


class ReadOnlyWorkspaceStoreError(ValueError):
    code = "read_only_workspace_contains_store"


class ContextLostError(PrespawnError):
    """Adapter reports context/session loss (compaction, context limit) before the run began: safe NOT_STARTED retry on a fresh generation."""


RuntimeEvent = tuple[str, Any] | tuple[str, Any, Any] | tuple[str, Any, Any, Any]  # ("started", exec_id[, process_identity]) | ("timeout", seconds[, termination_confirmed[, cause]]) | ...


class RuntimeTarget(Protocol):
    runtime_kind: str

    @property
    def resumable(self) -> bool: ...  # read capability; custom attributes also satisfy this boundary

    def fingerprint(self) -> str: ...
    def binding(self) -> str: ...  # model/profile binding; a mapping is only resumable under the same binding
    def create_session(self) -> str: ...
    def resume_session(self, external_session_id: str, *, vendor_session_id: str | None = None) -> str: ...  # "ok" | "missing" | "unsupported" | "rejected"
    def deliver(self, external_session_id: str, record: Any, catch_up: list[Any]) -> Iterable[RuntimeEvent]: ...


class SessionMemoryTarget(Protocol):
    """Optional: a runtime that needs fields of a resumed native session's earlier terminal results (#1209). After a
    native resume the Bridge calls `remember_session` with the `session_memory_keys` fields of each earlier terminal
    turn of that session, oldest first, or None when it could not read them all."""
    session_memory_keys: tuple[str, ...]

    def remember_session(self, external_session_id: str, prior_turns: list[dict[str, Any]] | None) -> None: ...


class SteerableTarget(Protocol):
    def steer(self, external_session_id: str, record: Any) -> None: ...
