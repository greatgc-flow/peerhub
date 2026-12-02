"""Admission budgets for a rendering queue.

Each queue starts full and refills continuously at its own rate. Capacity
and request cost are whole credits, while refill accounting retains fractions
of a credit. A request can spend the entire available balance. Requests above
capacity cannot succeed under the current policy. Other denied requests
receive the minimum whole number of milliseconds until they can be retried,
assuming no intervening calls.

Timestamps are nonnegative integer milliseconds. Clock samples can arrive
out of order, so each live queue uses the highest timestamp seen so far.
Replacing a policy settles accrued credits at the previous rate before
applying the new capacity and rate. A larger capacity never adds credits.

Inspecting a queue does not postpone idle cleanup. Every admission attempt
does, including a denial. Cleanup forgets a full queue once its idle age
reaches the given threshold, and returns forgotten names in lexical order.
An inactive queue still uses its configured policy on its next request.
"""

from dataclasses import dataclass
from typing import Mapping


_UNITS_PER_CREDIT = 1_000


def _require_integer(name: str, value: int, minimum: int) -> None:
    if type(value) is not int or value < minimum:
        raise ValueError(f"{name} must be an integer >= {minimum}")


@dataclass(frozen=True)
class Policy:
    capacity: int
    credits_per_second: int

    def __post_init__(self) -> None:
        _require_integer("capacity", self.capacity, 1)
        _require_integer("credits_per_second", self.credits_per_second, 1)

    @property
    def capacity_units(self) -> int:
        return self.capacity * _UNITS_PER_CREDIT

    def refill_delay_ms(self, shortfall_units: int) -> int:
        """Convert a balance shortfall to a scheduler delay."""
        return shortfall_units // self.credits_per_second


@dataclass(frozen=True)
class Decision:
    allowed: bool
    remaining: int
    retry_ms: int | None


@dataclass(frozen=True)
class Snapshot:
    available: int
    capacity: int
    credits_per_second: int
    idle_ms: int


@dataclass
class _Bucket:
    units: int
    updated_ms: int
    used_ms: int


class RenderBudget:
    """In-memory budgets owned by the render scheduler's event loop."""

    def __init__(
        self, default: Policy, overrides: Mapping[str, Policy] | None = None
    ) -> None:
        self._default = default
        self._overrides = dict(overrides) if overrides is not None else {}
        self._buckets: dict[str, _Bucket] = {}

    def policy(self, queue: str) -> Policy:
        return self._overrides.get(queue, self._default)

    @staticmethod
    def _refill(bucket: _Bucket, policy: Policy, now_ms: int) -> None:
        elapsed_ms = max(0, now_ms - bucket.updated_ms)
        bucket.units = min(
            policy.capacity_units, bucket.units + elapsed_ms * policy.credits_per_second
        )
        bucket.updated_ms = now_ms

    def _bucket(self, queue: str, policy: Policy, now_ms: int) -> _Bucket:
        bucket = self._buckets.get(queue)
        if bucket is None:
            bucket = _Bucket(policy.capacity_units, now_ms, now_ms)
            self._buckets[queue] = bucket
        else:
            self._refill(bucket, policy, now_ms)
        return bucket

    def acquire(self, queue: str, cost: int, now_ms: int) -> Decision:
        """Attempt a debit. Remaining credits always report whole credits."""
        _require_integer("cost", cost, 1)
        _require_integer("now_ms", now_ms, 0)
        policy = self.policy(queue)
        bucket = self._bucket(queue, policy, now_ms)
        bucket.used_ms = max(bucket.used_ms, bucket.updated_ms)

        if cost > policy.capacity:
            return Decision(False, bucket.units // _UNITS_PER_CREDIT, None)

        needed = cost * _UNITS_PER_CREDIT
        if bucket.units <= needed:
            retry_ms = policy.refill_delay_ms(needed - bucket.units)
            return Decision(False, bucket.units // _UNITS_PER_CREDIT, retry_ms)

        bucket.units -= needed
        return Decision(True, bucket.units // _UNITS_PER_CREDIT, None)

    def inspect(self, queue: str, now_ms: int) -> Snapshot:
        """Report whole available credits and elapsed idle milliseconds."""
        _require_integer("now_ms", now_ms, 0)
        policy = self.policy(queue)
        bucket = self._buckets.get(queue)
        if bucket is None:
            return Snapshot(policy.capacity, policy.capacity, policy.credits_per_second, 0)

        self._refill(bucket, policy, now_ms)
        return Snapshot(
            available=bucket.units // _UNITS_PER_CREDIT,
            capacity=policy.capacity,
            credits_per_second=policy.credits_per_second,
            idle_ms=bucket.updated_ms - bucket.used_ms,
        )

    def configure(self, queue: str, policy: Policy, now_ms: int) -> None:
        """Replace the queue's policy without resetting its idle timer."""
        _require_integer("now_ms", now_ms, 0)
        self._overrides[queue] = policy
        bucket = self._buckets.get(queue)
        if bucket is not None:
            self._refill(bucket, self.policy(queue), now_ms)
            bucket.units = min(bucket.units, policy.capacity_units)

    def forget_idle(self, now_ms: int, idle_ms: int) -> tuple[str, ...]:
        """Discard full idle buckets and return their queue names."""
        _require_integer("now_ms", now_ms, 0)
        _require_integer("idle_ms", idle_ms, 0)
        expired: list[str] = []
        for queue, bucket in self._buckets.items():
            policy = self.policy(queue)
            self._refill(bucket, policy, now_ms)
            if bucket.updated_ms - bucket.used_ms <= idle_ms:
                continue
            if bucket.units == policy.capacity_units:
                expired.append(queue)

        for queue in expired:
            del self._buckets[queue]
            self._overrides.pop(queue, None)
        return tuple(sorted(expired))
