"""Provider probe evidence DTOs. No v0 dispatch, telemetry projection or runtime imports."""
from dataclasses import dataclass, field
import math
from typing import Any, Generic, NewType, Protocol, TypeVar, cast

import peerhub.extensions.observation_model as observation_model

T = TypeVar("T")
EvidenceRef = NewType("EvidenceRef", str)


PROBE_FAILURE_CALLERS = frozenset({"direct", "explicit", "dispatch", "monitor_scripted", "monitor_watch", "other"})
PROBE_FAILURE_MAX_TIMING_MS = 86_400_000
PROBE_FAILURE_MAX_OS_CODE = 0xFFFFFFFF
_PROBE_FAILURE_LABELS = {
    "caller": PROBE_FAILURE_CALLERS,
    "phase": frozenset({"launcher", "login", "scratch", "launch_gate", "companion_exit", "spawn", "response",
                        "tree_exit", "parse"}),
    "detail": frozenset({"login_path_unresolved", "login_path_changed", "previous_tree_exit_unconfirmed",
                         "unsupported_timezone", "timezone_database_missing"}),
}
_PROBE_FAILURE_LIMITS = {
    "elapsed_ms": PROBE_FAILURE_MAX_TIMING_MS,
    "timeout_ms": PROBE_FAILURE_MAX_TIMING_MS,
    "response_budget_ms": PROBE_FAILURE_MAX_TIMING_MS,
    "errno": PROBE_FAILURE_MAX_OS_CODE,
    "winerror": PROBE_FAILURE_MAX_OS_CODE,
}


def normalize_probe_failure(value: object) -> dict[str, str | int]:
    if not isinstance(value, dict):
        return {}
    fields = cast(dict[str, object], value)
    result: dict[str, str | int] = {}
    for key, allowed in _PROBE_FAILURE_LABELS.items():
        label = fields.get(key)
        if type(label) is str and label in allowed:
            result[key] = label
    for key, limit in _PROBE_FAILURE_LIMITS.items():
        number = fields.get(key)
        if type(number) is int and 0 <= number <= limit:
            result[key] = number
    return result if {"caller", "phase", "elapsed_ms", "timeout_ms"} <= result.keys() else {}


class IdSource(Protocol):
    def new_id(self, prefix: str) -> str: ...


@dataclass(frozen=True)
class UsageMeasurement:
    quota_pool_scope: str
    used_fraction: float
    remaining_fraction: float
    window_started_at: int
    resets_at: int
    remaining_step: float | None = None

    def __post_init__(self):
        if not self.quota_pool_scope:
            raise ValueError("quota pool must have a scope")
        for value in (self.used_fraction, self.remaining_fraction):
            if type(value) is not float or not math.isfinite(value) or not 0 <= value <= 1:
                raise ValueError("quota fractions must be finite and between 0 and 1")
        if self.window_started_at < 0 or self.resets_at < self.window_started_at:
            raise ValueError("invalid quota window")
        step = self.remaining_step
        if step is not None and (type(step) is not float or not 0 < step <= 1):
            raise ValueError("quota resolution must be a positive fraction")


@dataclass(frozen=True)
class EvidenceValue(Generic[T]):
    state: observation_model.EvidenceState
    source_tag: str
    provider_id: str
    provider_version: str
    observed_at: int | None
    captured_at: int
    freshness_ttl: int
    evidence_ref: EvidenceRef
    value: T | None

    def __post_init__(self):
        if self.state == observation_model.EvidenceState.MEASURED and (self.value is None or self.observed_at is None):
            raise ValueError("measured evidence requires a value and source time")
        if self.state not in (observation_model.EvidenceState.MEASURED, observation_model.EvidenceState.STALE) and self.value is not None:
            raise ValueError("unmeasured evidence must not carry a measurement")
        if self.captured_at < 0 or self.freshness_ttl < 0:
            raise ValueError("invalid capture time or freshness TTL")
        if self.observed_at is not None and not 0 <= self.observed_at <= self.captured_at:
            raise ValueError("invalid observation time")


@dataclass(frozen=True)
class UsageObserved:
    observation_id: str
    instance_id: str
    profile_id: str
    evidence: EvidenceValue[UsageMeasurement]
    # Probe-side annotation for non-measurement facts (reason, consumed_tokens, warning); only persisted on ERROR/UNAVAILABLE evidence.
    extra: dict[str, Any] = field(default_factory=lambda: dict[str, Any]())


@dataclass(frozen=True)
class ResetCreditObserved:
    """Codex reset-credit evidence (kind `reset_credit`); payload holds available_count/credits/nearest_expires_at only when MEASURED."""
    observation_id: str
    instance_id: str
    profile_id: str
    state: observation_model.EvidenceState
    source_tag: str
    observed_at: int
    captured_at: int
    evidence_ref: str
    payload: dict[str, Any]
