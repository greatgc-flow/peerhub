"""Provider-neutral runtime port for the logical Execution Kernel.

This module intentionally imports neither the concrete Bridge nor a vendor adapter.
Importers of the historical bridge symbols continue to get these *same* class objects.
The port describes capabilities; it never owns execution certainty or persistence.
"""
from __future__ import annotations

import json
from typing import Any, Iterable, Mapping, Protocol


REPLY_COMPLETENESS_VERSION = 2


def reply_evidence(*, terminal: bool, answer_loss: bool) -> dict[str, bool | int]:
    """Derive the persisted reply decision from the selected answer and its terminal proof.

    | Path | Evidence required |
    | --- | --- |
    | Final and fallback buffers | The selected buffer retained every fragment. |
    | Oversized records | Discard in a multi-fragment answer leaves a gap. An intact authoritative single result can supersede an earlier event. |
    | Stdout cap | An intact reply must be recovered by the incremental parser. |
    | Stderr and live display | Caps and previews do not cut the authoritative reply. Plain output suppresses the settled text only if the display delivered the same text. |
    | Malformed, partial or invalid UTF-8 records | An unclassified gap defeats proof. |
    | Parser reset or feed after close | A discontinuous parse cannot prove completeness. |
    | Multiple turns or missing completion | Require one unambiguous completed answer and no unfinished fragments. |
    | API response | Require a successful complete outcome and unambiguous text blocks. |
    | Output transformations | Masking replaces secrets explicitly. Display slicing never supplies the stored body. |
    | Replay | Consume the persisted current-version decision. Missing or old evidence is unknown. |
    | Response file, compact and final output | Use that decision with request attribution before emitting a reply. |
    | Batch classification and review receipts | Require an intact worker envelope or a durable reply with proof. Incomplete and unknown replies cannot authorize a verdict. |
    """
    return {"reply_complete": terminal and not answer_loss, "reply_completeness_version": REPLY_COMPLETENESS_VERSION}


def has_complete_reply(result: Mapping[str, object]) -> bool:
    """Apply completeness evidence to a reply whose delivery is already settled."""
    version = result.get("reply_completeness_version")
    return (result.get("reply_complete") is True and type(version) is int
            and version == REPLY_COMPLETENESS_VERSION)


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
