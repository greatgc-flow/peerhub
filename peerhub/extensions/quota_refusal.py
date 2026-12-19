"""A provider's quota refusal becomes a quota gate (R-quota-refusal-gate, 0.29.2).

On 2026-11-26 agy refused ten asks in an hour with `Individual quota reached (Resets in 50m1s)` because nothing turned
the refusal into quota evidence. Now the refusal writes one zero-remaining observation for the profile's pool, which
`diag --plan`, readiness and the monitor already read as `out`/`blocked`, and the next ask to a profile on that pool
is refused before any provider call until the reset (or until a newer probe reading replaces it).
"""
from __future__ import annotations

from contextlib import closing
from datetime import datetime, timezone
import json
import math
from pathlib import Path
import re
import sqlite3
import time
import uuid
from typing import Any, Mapping, Sequence, cast

from peerhub.core.peer_kinds import quota_config_root

REFUSAL_SOURCE = "provider_refusal"
_QUOTA_REASONS = ("quota_exhausted", "usage_limit")
_DURATION = re.compile(r"(\d+)([wdhms])", re.IGNORECASE)
_SECONDS = {"w": 604800, "d": 86400, "h": 3600, "m": 60, "s": 1}
_THIRD_PARTY = re.compile(r"third-party", re.IGNORECASE)


class QuotaBlockedError(ValueError):
    code = "quota_blocked"

    def __init__(self, message: str, *, pool: str | None = None, reset_in: str | None = None) -> None:
        super().__init__(message)
        self.pool = pool
        self.reset_in = reset_in


def _quota_block(peer: str, pool: str, seconds: float | None, *, provider_refusal: bool = False) -> QuotaBlockedError:
    left = int(seconds) if seconds is not None else None
    reset_in = f"{left // 3600}h{left % 3600 // 60:02d}m" if left is not None else None
    cause = "was refused by the provider" if provider_refusal else "is exhausted in the cached plan"
    reset = f"; it resets in {reset_in}" if reset_in else ""
    return QuotaBlockedError(f"{peer} {pool} quota {cause}{reset}. "
                             "Pick a profile on another pool (peerhub diag --plan) or wait for the reset",
                             pool=f"quota:{peer}:{pool}", reset_in=reset_in)


def reset_in_seconds(text: str) -> float | None:
    """Seconds until a relative provider reset (`Resets in 50m1s`, `try again in 2h`); None for a clock time."""
    from peerhub.extensions.adapters.common import reset_match
    found = reset_match(text)
    if found is None or not re.search(r"\bin\s*$", found.group(0)[: found.start(1) - found.start(0)], re.IGNORECASE):
        return None
    parts = _DURATION.findall(found.group(1))
    return float(sum(int(number) * _SECONDS[unit.lower()] for number, unit in parts)) if parts else None


def refusal_text(result: dict[str, Any]) -> str | None:
    """The provider's quota refusal text in an ask result, from the refusal fields or the runtime error; else None."""
    from peerhub.extensions.adapters.common import limit_reason
    error: object = result.get("error")
    detail: object = result.get("detail")
    texts = [str(cast(dict[str, Any], error).get("message") or "") if isinstance(error, dict) else str(error or ""),
             *((str(cast(dict[str, Any], detail).get(key) or "") for key in ("error", "message"))
               if isinstance(detail, dict) else (str(detail or ""),)),
             *(str(result.get(key) or "") for key in ("message", "refusal_reason"))]
    # #1226: an ag turn a limit ended after tool steps settles as `incomplete` and names the limit in refusal_reason
    limited = result.get("reason") in _QUOTA_REASONS or result.get("refusal_reason") in _QUOTA_REASONS
    if limited and isinstance(result.get("reset_time"), str):
        reset = f"Resets in {result['reset_time']}"
        if not reset_in_seconds(reset):
            return None
        # keep the third-party marker of the provider's text, which picks the 3P pools
        return reset + (" (Third-party quota)" if any(_THIRD_PARTY.search(text) for text in texts) else "")
    for text in texts:
        if text and limit_reason(text) in _QUOTA_REASONS:
            return text
    return None


def covering_pool(pools: Sequence[str], seconds: float, *, third_party: bool) -> str | None:
    """The shortest configured pool whose window covers the reset: every pool of the profile gates the same profiles,
    so the reset time, not the pool label, is what blocks; `3P-*` pools only for a third-party quota."""
    from peerhub.extensions.quota_windows import UNKNOWN_WINDOW_SECONDS, parse_window
    windows = [(parse_window(pool)[0], pool) for pool in pools if pool.upper().startswith("3P-") == third_party]
    if not windows:  # a profile with one kind of pool only: its own pools are the ones refused
        windows = [(parse_window(pool)[0], pool) for pool in pools]
    covering = [(window, pool) for window, pool in windows if window != UNKNOWN_WINDOW_SECONDS and window >= seconds]
    return min(covering)[1] if covering else None


def record_refusal(db: str | Path, peer: str, pools: Sequence[str], result: dict[str, Any], *,
                   now: float | None = None) -> str | None:
    """Persist the zero-remaining observation for a quota refusal in `result`; the pool ref, or None."""
    text = refusal_text(result)
    seconds = reset_in_seconds(text) if text else None
    if not text or not seconds:
        return None
    pool = covering_pool(pools, seconds, third_party=bool(_THIRD_PARTY.search(text)))
    if pool is None:
        return None
    from peerhub.extensions.observation import ObservationStore
    from peerhub.extensions.observation_model import EvidenceState, Observation, ResourcePool
    from peerhub.extensions.quota_windows import parse_window
    now = time.time() if now is None else now
    resets_at = math.ceil(now + seconds)  # never lift the block before the provider's reset
    ref = f"quota:{peer}:{pool}"
    stamp = datetime.fromtimestamp(now, timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%fZ")
    store = ObservationStore(str(db))
    store.register_resource_pool(ResourcePool(resource_pool_id=ref, provider=peer, kind="QUOTA"))
    store.persist(Observation(
        observation_id=uuid.uuid4().hex, subject_ref=peer, kind="quota", resource_pool_ref=ref, source=REFUSAL_SOURCE,
        state=EvidenceState.MEASURED, observed_at=stamp, captured_at=stamp,
        payload={"remaining_fraction": 0.0, "resets_at": resets_at, "window_started_at": resets_at - parse_window(pool)[0],
                 "evidence_ref": f"{REFUSAL_SOURCE}:{result.get('requested_record_id') or result.get('record_id') or '-'}"}))
    return ref


def resolve_ask_quota_scope(peer: str, *, env: Mapping[str, str], workspace: str | Path) -> str | None:
    """Resolve the quota scope from the selected child's environment and workspace."""
    from peerhub.extensions.diag_quota import runtime_quota_scope

    try:
        root = quota_config_root(peer, env)
        if root is None:
            return None
        config_root = Path(root)
        # The child interprets relative config roots from its workspace.
        if config_root.parts[:1] != ("~",):
            config_root = Path(workspace).absolute() / config_root
        return runtime_quota_scope(peer, config_root=config_root, env=env)
    except (OSError, RuntimeError, ValueError, TypeError):
        return None


def refuse_blocked_pool(db: str | Path, peer: str, pools: Sequence[str], *, now: float | None = None,
                        account_scope: str | None = None) -> None:
    """Refuse current plan exhaustion and a recorded provider refusal that has yet to reset."""
    from peerhub.extensions.diag_quota import current_probe_captures, quota_capture_row, quota_verdict, read_quota_snapshot
    from peerhub.extensions.diag_read_model import plan_observations
    from peerhub.extensions.observation_model import FreshnessPolicy
    from peerhub.extensions.pool_health import pool_health

    path = Path(db)
    if not pools or not path.is_file():
        return
    report = read_quota_snapshot(db, read_at=now)
    now = report.read_at
    refs = {f"quota:{peer}:{pool}": pool for pool in pools}
    try:
        with closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)) as conn:
            if not conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='observations'").fetchone():
                return
            for pool in pools:
                row = conn.execute(
                    "SELECT source, payload_json FROM observations WHERE subject_ref=? AND kind='quota' "
                    "AND resource_pool_ref=? AND state='MEASURED' ORDER BY observed_at DESC LIMIT 1",
                    (peer, f"quota:{peer}:{pool}")).fetchone()
                if row is None or row[0] != REFUSAL_SOURCE:
                    continue
                resets_at = json.loads(row[1] or "{}").get("resets_at")
                if isinstance(resets_at, (int, float)) and resets_at > now:
                    raise _quota_block(peer, pool, resets_at - now, provider_refusal=True)
    except sqlite3.Error:
        pass  # A store that cannot be read here reports its own error later.
    if account_scope:
        frame = datetime.fromtimestamp(now, timezone.utc)
        ttl = FreshnessPolicy().ttl_for("quota")
        candidates = (item for item in plan_observations(report, current_only=True) if item.get("subject_ref") == peer)
        for item in current_probe_captures(candidates, scope_for=lambda _: account_scope):
            ref = item.get("resource_pool_ref")
            if isinstance(ref, str) and ref in refs:
                state, _ = quota_verdict(quota_capture_row(item), account_scope=account_scope, now=frame, max_age_s=ttl)
                if state == "blocked":
                    raise _quota_block(peer, refs[ref], item["payload"]["resets_at"] - now)
        return
    for item in plan_observations(report):
        ref = item.get("resource_pool_ref")
        if not isinstance(ref, str) or ref not in refs:
            continue
        health = pool_health(item, None, now)
        if health["state"] == "out":
            raise _quota_block(peer, refs[ref], health["reset_in_seconds"])
