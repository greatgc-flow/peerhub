"""Provider-neutral runtime port for the logical Execution Kernel.

This module intentionally imports neither the concrete Bridge nor a vendor adapter.
Importers of the historical bridge symbols continue to get these *same* class objects.
The port describes capabilities; it never owns execution certainty or persistence.
"""
from __future__ import annotations

from typing import Any, Iterable, Mapping, Protocol


REPLY_COMPLETENESS_VERSION = 1


def has_complete_reply(result: Mapping[str, object]) -> bool:
    """Apply completeness evidence to a reply whose delivery is already settled."""
    if result.get("partial_response") is not None or result.get("reply_complete") is False:
        return False
    # The original flag on capped records did not track reply-buffer eviction.
    version = result.get("reply_completeness_version")
    return (not result.get("output_truncated")
            or (result.get("reply_complete") is True
                and type(version) is int and version == REPLY_COMPLETENESS_VERSION))


class RuntimeTargetError(RuntimeError):
    """Ambiguous runtime failure (process/session may have started)."""

    def __init__(self, message: str = "", *, termination_confirmed: bool | None = None,
                 provider_telemetry: object = None) -> None:
        super().__init__(message)
        self.termination_confirmed = termination_confirmed
        self.provider_telemetry = provider_telemetry


class PrespawnError(RuntimeTargetError):
    """Failure proven to be before any process/session start (resolves the invocation marker; certainty stays NOT_STARTED)."""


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


class SteerableTarget(Protocol):
    def steer(self, external_session_id: str, record: Any) -> None: ...
