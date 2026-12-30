"""Window identity, account-scoped parentage, and retirement from quota evidence."""
from __future__ import annotations

import re
from collections.abc import Callable, Iterable, Mapping, Sequence
from typing import Any, TypeVar, cast

from peerhub.core.scalars import finite_number
from peerhub.core.text import clean_text
from peerhub.extensions.observation_model import ABSENT_FACT_REASONS, DISABLED_REASON, NOT_REPORTED_REASON, account_text, instant_us
from peerhub.extensions.quota_projection import scoped_parent_ref

WEEK_SECONDS = 7 * 86400
UNKNOWN_WINDOW_SECONDS = 999999999
EXPIRED_WINDOW_REASON = "quota window expired"


def parse_window(pool_ref: str) -> tuple[int, str]:
    token = pool_ref.split(":")[-1] if ":" in pool_ref else pool_ref
    part = token.split("-")[-1] if "-" in token else token
    match = re.match(r"^(\d+)([a-zA-Z]+)$", part)
    if match:
        num, unit = int(match.group(1)), match.group(2).upper()
        mult = 3600 if unit == "H" else 86400 if unit == "D" else 60 if unit == "M" else 1
        return (num * mult, f"{num}{unit}")
    return (UNKNOWN_WINDOW_SECONDS, token)


FAMILIES = {"G": "gemini", "A": "argon", "3P": "claude-via-ag", "C": "claude",
            "F": "fable", "X": "codex"}


def pool_family(pool: str) -> str:
    family, _, window = pool.partition("-")
    return family if family in FAMILIES and re.fullmatch(r"[0-9]+[HD]", window) else "?"


def quota_reset_is_anchored(reading: Mapping[str, object], payload: Mapping[str, object]) -> bool:
    return finite_number(payload.get("resets_at"), overflow_is_missing=True) is not None or (
        isinstance(reading.get("observed_at"), str)
        and finite_number(payload.get("reset_in_seconds"), overflow_is_missing=True) is not None)


def quota_reset_at(reading: Mapping[str, object], payload: Mapping[str, object], frame_time: float) -> float | None:
    """Resolve the reset instant from an absolute time or an anchored duration."""
    absolute = finite_number(reading.get("resets_at"), overflow_is_missing=True)
    if absolute is None:
        absolute = finite_number(payload.get("resets_at"), overflow_is_missing=True)
    if absolute is not None:
        return absolute
    # Stored durations use their observation clock. An evaluated countdown
    # outside the payload uses the snapshot clock when supplied.
    duration = finite_number(payload.get("reset_in_seconds"), overflow_is_missing=True)
    snapshot_at = finite_number(reading.get("read_at"), overflow_is_missing=True)
    if duration is None:
        duration = finite_number(reading.get("reset_in_seconds"), overflow_is_missing=True)
        if snapshot_at is not None and duration is not None:
            return snapshot_at + duration
    if duration is None:
        return None
    observed_at = reading.get("observed_at")
    if isinstance(observed_at, str):
        try:
            return instant_us(observed_at) / 1_000_000 + duration
        except (ValueError, OverflowError):
            pass
    age = finite_number(reading.get("age_seconds"), overflow_is_missing=True)
    anchor = snapshot_at if snapshot_at is not None else frame_time - (age or 0)
    return anchor + duration


def quota_window_timing(item: Mapping[str, Any], read_at: float) -> tuple[float | None, float | None]:
    """Seconds before expiry (reset or maximum age) and the reported reset instant."""
    pool = item.get("pool_ref") or item.get("resource_pool_ref")
    if (not pool or item.get("kind", "quota") != "quota"
            or item.get("stored_state", item.get("state")) not in {"MEASURED", "STALE"}):
        return None, None
    raw = item.get("last_measurements") or item.get("measurements") or item.get("payload")
    if not isinstance(raw, Mapping):
        return None, None
    measurements = cast(Mapping[str, object], raw)
    remaining = finite_number(measurements.get("remaining_fraction"), overflow_is_missing=True)
    if remaining is None or not 0 <= remaining <= 1:
        return None, None
    reading = {**item, "read_at": read_at} if item.get("pool_ref") else item
    reset = quota_reset_at(reading, measurements, read_at)
    age = finite_number(item.get("age_seconds"), overflow_is_missing=True)
    window, _ = parse_window(str(pool))
    limits = [reset - read_at] if reset is not None else []
    if age is not None and 0 < window < UNKNOWN_WINDOW_SECONDS:
        limits.append(window - age)
    return min(limits, default=None), reset


_Pool = TypeVar("_Pool", bound=Mapping[str, Any])


def scoped_weekly_parents(rows: Sequence[_Pool], *, require_consumers: bool = True,
                          strictness: Callable[[_Pool], Any] | None = None) -> dict[int, _Pool]:
    """Fable's scoped weekly window depends on the all-models window when configured consumers confirm it.

    With profile metadata, require a strict consumer-set inclusion. Without it, callers may use the
    known dependency by pool ref. The parent is matched by its account-scoped pool ref. When two peers
    report that same parent, the consumers of every report establish the dependency, then the lowest
    `strictness` key picks the reading (the first row without one), and every report of the child gets it (#498).
    """
    rows = [row for row in rows if not row["retired"] and row.get("state") != "n/a"]
    parents: dict[int, _Pool] = {}
    for child in rows:
        parent_ref = scoped_parent_ref(str(child["pool_ref"]))
        if parent_ref is None:
            continue
        # Match by the account-scoped pool ref: another account's pools (or its ABSENT readings) never break the link.
        common = [row for row in rows if row["pool_ref"] == parent_ref]
        if not common:
            continue
        members = {profile for row in rows if row["pool_ref"] == child["pool_ref"] for profile in row["profiles"]}
        consumers = {profile for row in common for profile in row["profiles"]}
        if not require_consumers or (members and members < consumers):
            parents[id(child)] = min(common, key=strictness) if strictness is not None else common[0]
    return parents


def _reported(row: Mapping[str, Any]) -> bool:
    """A measured or provider-confirmed absent window, fresh or aged (an aged row keeps its stored outcome)."""
    stored, state = row.get("stored_state", row.get("state")), row.get("state")
    if stored == "MEASURED":
        return state in {"MEASURED", "STALE"}
    return (stored == "ABSENT" and state in {"ABSENT", "STALE"}
            and clean_text(row.get("reason") or "").startswith(ABSENT_FACT_REASONS))


def _row_scope(item: Mapping[str, Any]) -> str:
    """The account scope a quota row was captured under; "" for unscoped rows and monitor items without a payload."""
    payload = item.get("payload")
    scope = cast(Mapping[str, object], payload).get("account_scope") if isinstance(payload, Mapping) else None
    return scope if isinstance(scope, str) else ""


def _scoped_plan_omissions(observations: list[dict[str, Any]],
                           plans: Mapping[str, str]) -> dict[tuple[str, str], dict[str, Any]]:
    replacements: dict[tuple[str, str], dict[str, Any]] = {}
    for item in observations:
        peer, pool = str(item.get("peer_id")), item.get("pool_ref")
        capture = item.get("_omitting_capture")
        if (not pool or capture is None or item.get("state") != "STALE"
                or item.get("stored_state") != "MEASURED"):
            continue
        at = finite_number(item.get("effective_at_us"))
        if at is None or (at, item.get("_capture_seq") or 0) >= capture:
            continue
        plan = plans.get(peer)
        reason = f"{NOT_REPORTED_REASON}; plan={plan}" if plan else NOT_REPORTED_REASON
        replacements[peer, str(pool)] = {**item, "state": "ABSENT", "stored_state": "ABSENT",
            "reason": reason, "display_plan": plan, "display_retired": True,
            "effective_at_us": capture[0], "_capture_seq": capture[1], "age_seconds": None,
            "account_scope": _row_scope({"payload": item.get("last_measurements")}),
            "measurements": None, "last_measurements": None, "projection": {}, "resets_at": None, "reset_in_seconds": None}
    return replacements


def omitted_plan_windows(observations: list[dict[str, Any]],
                         plans: Mapping[str, str], *, scoped_only: bool = False) -> dict[tuple[str, str], dict[str, Any]]:
    """Retire stale windows behind a newer successful quota report from the same account and source.

    The newer report counts by its stored outcome, also after it ages or a later probe fails: a window the plan
    stopped reporting stays retired until a later report brings it back. Reports compare within one account scope:
    another config root's newer report does not retire this one's windows (#852); an unscoped (pre-B09) row compares
    with the newest report of any scope."""
    if scoped_only:
        return _scoped_plan_omissions(observations, plans)

    def account_key(item: dict[str, Any], *, reader: bool = True) -> tuple[str, str, str | None]:
        scope = _row_scope(item)
        ref = str(item.get("pool_ref") or "")
        return str(item.get("peer_id")), ref.rpartition(":")[0], None if reader and not scope else scope

    latest: dict[tuple[str, str, str | None], list[dict[str, Any]]] = {}
    for item in observations:
        if item.get("kind", "quota") != "quota" or finite_number(item.get("effective_at_us"), overflow_is_missing=True) is None:
            continue
        own = account_key(item, reader=False)
        for account in dict.fromkeys((own, own[:2] + (None,))):  # its own scope, and any scope
            previous = latest.get(account, [])
            if not previous or item["effective_at_us"] > previous[0]["effective_at_us"]:
                latest[account] = [item]
            elif item["effective_at_us"] == previous[0]["effective_at_us"]:
                previous.append(item)
    replacements: dict[tuple[str, str], dict[str, Any]] = {}
    for item in observations:
        peer = str(item.get("peer_id"))
        report = latest.get(account_key(item), [])
        unscoped = latest.get((peer, "", account_key(item)[2]), [])
        # A failure in the same probe makes the report incomplete; a later failed attempt says nothing about the plan.
        if report and unscoped and unscoped[0]["effective_at_us"] == report[0]["effective_at_us"]:
            continue
        if (peer not in plans or not report or item.get("state") != "STALE" or not item.get("pool_ref")
                or clean_text(item.get("reason") or "").startswith(DISABLED_REASON)):
            continue
        source = item.get("source")
        if not source or any(row.get("source") != source for row in report):
            continue
        successful = all(row.get("pool_ref") and _reported(row) for row in report)
        at = finite_number(item.get("effective_at_us"), overflow_is_missing=True)
        if not successful or at is None or at >= report[0]["effective_at_us"]:
            continue
        replacements[(peer, str(item["pool_ref"]))] = {**item, "state": "ABSENT", "stored_state": "ABSENT",
            "reason": f"{NOT_REPORTED_REASON}; plan={plans[peer]}", "display_plan": plans[peer], "display_retired": True,
            "age_seconds": report[0].get("age_seconds"), "ttl_seconds": report[0].get("ttl_seconds"),
            "account_scope": account_key(item, reader=False)[2],
            "measurements": None, "last_measurements": None, "projection": {}, "resets_at": None, "reset_in_seconds": None}
    return replacements


def quota_observations(items: Iterable[Mapping[str, object]]) -> list[Mapping[str, object]]:
    """Project quota evidence with account-plan retirement for diagnostic readers."""
    plans: dict[str, str] = {}
    quota: list[dict[str, Any]] = []
    for item in items:
        raw = item.get("payload")
        payload: Mapping[str, object] = cast(Mapping[str, object], raw) if isinstance(raw, Mapping) else {}
        if item.get("kind") == "quota":
            quota.append({**item, "peer_id": item.get("subject_ref"), "pool_ref": item.get("resource_pool_ref"),
                          "reason": payload.get("reason")})
        elif (item.get("kind") == "account" and item.get("stored_state", item.get("state")) == "MEASURED"
              and item.get("state") in {"MEASURED", "STALE"}
              and not item.get("plan_changed")
              and payload.get("plan_status") == "reported" and (plan := account_text(payload.get("plan")))):
            plans[str(item.get("subject_ref"))] = plan
    omitted = omitted_plan_windows(quota, plans)

    def retired_view(item: dict[str, Any]) -> dict[str, Any] | None:
        retired = omitted.get((str(item["peer_id"]), str(item["pool_ref"])))
        if retired is None or retired["account_scope"] != _row_scope(item):  # only the retired scope's row (#852)
            return None
        payload = {"reason": retired["reason"]}
        return {**item, **retired, "payload": {**payload, "account_scope": retired["account_scope"]}
                if retired["account_scope"] else payload}

    return [retired if (retired := retired_view(item)) is not None else item for item in quota]
