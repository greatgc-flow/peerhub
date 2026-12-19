"""Schedule quota refreshes for CLI watch and ask dispatch."""
from __future__ import annotations

import argparse
import os
import sqlite3
import sys
from contextlib import closing
from pathlib import Path
from threading import Lock, Thread
from typing import Any, Callable, ClassVar, Mapping, Sequence, cast

from peerhub._model_config import QUOTA_HEAD_START_SECONDS
from peerhub.core.peer_kinds import ALIASES, QUOTA_CAPABLE_PEERS
from peerhub.core.quota_policy import QUOTA_TTL_SECONDS

MONITOR_REFRESH_JOIN_SECONDS = .75
MONITOR_REFRESH_LEAD_SECONDS = 90
MONITOR_TICK_SECONDS = 1.0
MONITOR_QUOTA_MAX_AGE_SECONDS = QUOTA_TTL_SECONDS - MONITOR_REFRESH_LEAD_SECONDS
MONITOR_PROBE_MAX_TIMEOUT_SECONDS = MONITOR_REFRESH_LEAD_SECONDS - MONITOR_TICK_SECONDS
assert 0 < MONITOR_PROBE_MAX_TIMEOUT_SECONDS < MONITOR_REFRESH_LEAD_SECONDS < QUOTA_TTL_SECONDS

QUOTA_REFRESH_COOLDOWN_SECONDS = 60
DISPATCH_QUOTA_WAIT_SECONDS = QUOTA_HEAD_START_SECONDS
# A peer whose refreshes keep answering without every required window (an agy pool it does not report, #1201) waits
# twice as long after each further such refresh instead of reprobing every 60 seconds. The cap is the normal refresh
# age, so the windows the partial refresh did report are refreshed before they expire.
PARTIAL_REFRESH_MAX_COOLDOWN_SECONDS = MONITOR_QUOTA_MAX_AGE_SECONDS
assert QUOTA_REFRESH_COOLDOWN_SECONDS <= PARTIAL_REFRESH_MAX_COOLDOWN_SECONDS


def partial_refresh_cooldown(streak: int) -> int:
    """Cooldown after the `streak`-th refresh in a row that missed a required window: 60, 120, then 210 seconds."""
    return min(QUOTA_REFRESH_COOLDOWN_SECONDS << max(0, min(streak, 16) - 1), PARTIAL_REFRESH_MAX_COOLDOWN_SECONDS)


def probe_backed_off(db_path: str | Path, peer: str) -> bool:
    """True while the stored probe failures of `peer` say another probe would only add load (#1245).

    The store is the shared memory, so every monitor process sees the same wait. It never freshens a reading: the aged
    or missing quota stays as the policy reads it, and only the launch of one more probe is skipped. The wait is the
    partial-refresh cooldown (60, 120, then 210 seconds) counted in consecutive failed probes.
    """
    from peerhub.extensions.diag_quota import quota_probe_failures

    streak, age = quota_probe_failures(db_path, ALIASES.get(peer, peer))
    return streak > 0 and age is not None and age < partial_refresh_cooldown(streak)


def quota_workspace(db_path: str | Path) -> Path:
    database = Path(db_path).resolve()
    return database.parent.parent if database.parent.name == ".peerhub" else database.parent


def configured_pools(db_path: str | Path, peers: Sequence[str], kind: str) -> list[str] | None:
    """Return configured pools for the requested provider kind, or None if it was not requested."""
    if not any(ALIASES.get(peer) == kind for peer in peers):
        return None
    from peerhub.extensions.adapters.profiles import list_profiles
    profiles = list_profiles(quota_workspace(db_path))
    return sorted({str(pool) for profile in profiles if str(profile["profile"]).startswith(f"{kind}.")
                   for pool in cast(list[object], profile["fields"]["pools"]["value"] or [])})


def refresh_with_profile_pools(db_path: str | Path, peers: Sequence[str], **options: Any) -> dict[str, Any]:
    """Collect quota for the configured profile pools."""
    from peerhub.extensions.quota_capture import refresh_quota

    return refresh_quota(
        db_path, list(peers), cx_pools=configured_pools(db_path, peers, "cx"),
        cc_pools=configured_pools(db_path, peers, "cc"), ag_pools=configured_pools(db_path, peers, "ag"), **options)


def _recent_quota_peers(db_path: str | Path, max_age: float) -> set[str]:
    from peerhub.extensions.diag_quota import foreign_scope, probe_quota_scope, quota_items

    scopes: dict[str, str | None] = {}
    recent: set[str] = set()
    for item in quota_items(db_path):
        peer = item["subject_ref"]
        if peer is None or item["age_seconds"] is None or item["age_seconds"] > max_age:
            continue
        if peer not in scopes:
            scopes[peer] = probe_quota_scope(peer)
        if not foreign_scope(item, scopes[peer]):  # another account's probe does not refresh this one (#816)
            recent.add(peer)
    return recent


def monitor_auto_probe(args: argparse.Namespace) -> bool:
    return (not args.no_probe and sys.stdout.isatty()
            and os.environ.get("PEERHUB_MONITOR_PROBE", "").strip().lower() not in {"off", "0", "false", "no"})


def refresh_monitor_quota(args: argparse.Namespace, before_probe: Callable[[], None] | None = None) -> dict[str, Any] | None:
    """Preserve the automatic collection cadence of the scripted monitor."""
    from peerhub.extensions import quota_capture

    peers = set(args.peers)
    peers.update(ALIASES.get(peer, peer) for peer in args.peers)
    try:
        if peers & _recent_quota_peers(args.db, QUOTA_TTL_SECONDS):
            return None
        due = [p for p in args.peers if not probe_backed_off(args.db, p)]  # failed ones wait (#1245)
        if not due:
            return None
        with quota_capture.quota_refresh_lock(args.db) as acquired:
            if not acquired or peers & _recent_quota_peers(args.db, QUOTA_TTL_SECONDS):
                return None
            due = [p for p in due if not probe_backed_off(args.db, p)]
            if not due:
                return None
            if before_probe is not None:
                before_probe()
            return refresh_with_profile_pools(args.db, due, sys_dir=args.sys_dir,
                                              deadline_sec=args.timeout, retry_timeouts=True)
    except (OSError, sqlite3.Error):
        return None


def refresh_dispatch_quota(db_path: Path, peer: str) -> None:
    """Give advisory quota collection a short head start before dispatch."""
    def refresh() -> None:
        try:
            from peerhub.extensions.diag_quota import has_recent_quota

            if has_recent_quota(db_path, peer):
                return
            from peerhub.extensions import quota_capture

            with quota_capture.quota_refresh_lock(db_path, wait=False) as acquired:
                if acquired and not has_recent_quota(db_path, peer):
                    refresh_with_profile_pools(db_path, (peer,))
        except Exception:
            pass

    worker = Thread(target=refresh, daemon=True)
    worker.start()
    worker.join(DISPATCH_QUOTA_WAIT_SECONDS)


def agy_token_command(result: dict[str, Any]) -> str | None:
    """The agy slash command that consumed model tokens in this refresh (`/credits` for an account probe, else `/usage`), or None."""
    hits = [o for o in result.get("observations", []) if o.get("payload", {}).get("evidence_ref") == "agy_usage_consumed_tokens"]
    if not hits:
        return None
    return "/credits" if any(o.get("kind") == "account" for o in hits) else "/usage"


def agy_token_stop_message(command: str) -> str:
    return (f"error: agy {command} consumed model tokens; stopping watch mode so quota is not burned every interval "
            "(pass --allow-agy-token-use to continue)")


def read_quota_readings(db: str | Path) -> list[dict[str, Any]]:
    from peerhub.extensions.diag import ReadonlyDiag

    section = ReadonlyDiag(str(db)).render(["observations"]).sections.get("observations")
    return [item for item in section.data.get("items", []) if item["kind"] == "quota"] if section else []


def required_quota_pools(db: str | Path, peers: Sequence[str]) -> dict[str, set[str]]:
    try:
        configured = {kind: configured_pools(db, peers, kind) or [] for kind in QUOTA_CAPABLE_PEERS}
    except (OSError, ValueError):
        configured = {}  # The worker reports the configuration error if it needs to collect.
    required: dict[str, set[str]] = {}
    for peer in peers:
        kind = ALIASES.get(peer, peer)
        required[peer] = {f"quota:{kind}:{pool}" for pool in configured.get(kind, [])}
    return required


class RefreshSchedule:
    """Schedule on monotonic deadlines derived from the last committed readings."""

    def __init__(self, required: Mapping[str, set[str]]) -> None:
        self.required = dict(required)
        self._evidence_due: dict[str, float] = {}
        self._retry_at: dict[str, float] = {}
        self._failed_at: dict[str, float] = {}
        self._outcomes: dict[str, tuple[str, str | None, float]] = {}
        self._partial_streak: dict[str, int] = {}

    def update(self, readings: Sequence[Mapping[str, Any]], now: float) -> None:
        from peerhub.extensions.observation_model import ABSENT_FACT_REASONS

        by_peer: dict[str, dict[str, Mapping[str, Any]]] = {}
        for item in readings:
            if item.get("kind") == "quota" and (pool := item.get("resource_pool_ref")):
                by_peer.setdefault(item["subject_ref"], {})[pool] = item
        for peer, required in self.required.items():
            pools = by_peer.get(peer, by_peer.get(ALIASES.get(peer, peer), {}))
            usable: dict[str, float] = {}
            for pool, item in pools.items():
                age, payload = item.get("age_seconds"), item["payload"]
                if age is None:
                    continue
                if item["stored_state"] == "MEASURED" and payload.get("remaining_fraction") is not None:
                    usable[pool] = age
                elif item["stored_state"] == "ABSENT" and str(payload.get("reason", "")).startswith(ABSENT_FACT_REASONS):
                    usable[pool] = age
            needed = required or pools.keys()
            self._evidence_due[peer] = (now + MONITOR_QUOTA_MAX_AGE_SECONDS - max(usable[p] for p in needed)
                                        if needed and all(p in usable for p in needed) else now)

    def _due_at(self, peer: str) -> float:
        evidence_due = self._evidence_due.get(peer, float("-inf"))
        if peer in self._retry_at:
            # A failed peer waits out its cooldown; a merely deferred one (the lock was held elsewhere) is also not due
            # while fresh evidence says so, or a refresh by another process would restart jobs every tick.
            return self._retry_at[peer] if peer in self._failed_at else max(self._retry_at[peer], evidence_due)
        return evidence_due

    def due(self, now: float) -> tuple[str, ...]:
        return tuple(peer for peer in self.required if self._due_at(peer) <= now)

    def next_in(self, now: float) -> float | None:
        return max(0, min(map(self._due_at, self.required)) - now) if self.required else None

    def failed(self, peer: str) -> bool:
        return peer in self._failed_at

    def failed_ago(self, now: float) -> float | None:
        return now - max(self._failed_at.values()) if self._failed_at else None

    def retry_in(self, now: float) -> float | None:
        return max(0, min(map(self._due_at, self._failed_at)) - now) if self._failed_at else None

    def deferred(self, peers: Sequence[str], now: float, *, lock: bool = True,
                 cooldown: float = QUOTA_REFRESH_COOLDOWN_SECONDS) -> None:
        self._retry_at.update(dict.fromkeys(peers, now + cooldown))
        if lock:
            self._outcomes.update(dict.fromkeys(peers, ("lock_deferred", "refresh_lock", now)))

    def completed(self, peers: Sequence[str], result: Mapping[str, Any], now: float) -> None:
        from peerhub.extensions.monitor_view_model import refresh_outcome

        reported: dict[str, set[str]] = {}
        failed_peers: set[str] = set()
        incomplete_peers: set[str] = set()
        delayed: set[str] = set()
        for item in cast(list[dict[str, Any]], result.get("observations", [])):
            if item.get("kind") != "quota":
                continue
            peer = item["subject_ref"]
            pool = item.get("resource_pool_ref")
            payload = cast(Mapping[str, object], item.get("payload") or {})
            if refresh_outcome(item["state"], payload.get("reason") or payload.get("condition"))[0] == "delayed_by_load":
                delayed.add(peer)
            if pool and item["state"] in {"MEASURED", "ABSENT"}:
                reported.setdefault(peer, set()).add(pool)
            elif item["state"] == "ERROR":
                failed_peers.add(peer)
            else:
                incomplete_peers.add(peer)
        for peer in peers:
            alias = ALIASES.get(peer, peer)
            pools = reported.get(peer, reported.get(alias))
            if peer in delayed or alias in delayed:
                state, reason = "delayed_by_load", "quota_probe_delayed_by_load"
            elif result["status"] not in {"OK", "PARTIAL"} or peer in failed_peers or alias in failed_peers:
                state, reason = "failed", "worker_exception" if result.get("_worker_exception") else "probe_failed"
            elif pools is None or not self.required[peer] <= pools:
                state, reason = "incomplete", "missing_windows"
            elif peer in incomplete_peers or alias in incomplete_peers:
                state, reason = "incomplete", "probe_incomplete"
            elif self._evidence_due.get(peer, now) <= now:
                state, reason = "incomplete", "stale_commit"
            else:
                state, reason = "measured", None
            self._outcomes[peer] = state, reason, now
            streak = self._partial_streak.pop(peer, 0) + 1
            if reason == "missing_windows":
                self._partial_streak[peer] = streak
            else:
                streak = 0
            if state != "measured":
                self._failed_at[peer] = now
                self.deferred((peer,), now, lock=False, cooldown=partial_refresh_cooldown(streak))
            else:
                self._failed_at.pop(peer, None)
                self._retry_at.pop(peer, None)

    def outcomes(self, now: float, *, active: Sequence[str] = (), started: float = 0.0) -> dict[str, Any]:
        rows: dict[str, Any] = {}
        for peer in self.required:
            state, reason, at = self._outcomes.get(peer, ("unavailable", None, None))
            if peer in active:
                state, reason, at = "refreshing", None, started
            due = self._due_at(peer)
            rows[peer] = {"state": state, "reason": reason, "age_s": None if at is None else max(0.0, now - at),
                          "retry_in_s": max(0.0, due - now) if peer in self._retry_at else None}
        return rows


class RefreshJob:
    """One daemon collects and commits quota; the UI observes its result after exit."""

    _lock = Lock()
    _active: ClassVar[RefreshJob | None] = None

    def __init__(self, args: argparse.Namespace, peers: tuple[str, ...], required: Mapping[str, set[str]], *,
                 retry: tuple[str, ...]) -> None:
        from peerhub.extensions.quota_probes.common import ProbeCancellation

        self.peers = peers
        self.backed_off: tuple[str, ...] = ()
        self.result: dict[str, Any] | None = None
        self._cancel = ProbeCancellation()
        self._worker = Thread(target=self._run, args=(args, required, retry), name="peerhub-quota-refresh", daemon=True)

    @classmethod
    def start(cls, args: argparse.Namespace, peers: tuple[str, ...], *,
              required: Mapping[str, set[str]] | None = None, retry: tuple[str, ...] = ()) -> RefreshJob | None:
        job = cls(args, peers, required if required is not None else required_quota_pools(args.db, peers),
                  retry=retry)
        try:
            with cls._lock:
                if cls._active is not None:
                    return None
                cls._active = job
            job._worker.start()
        except BaseException:
            job._cancel.stop()  # Thread.start can be interrupted after the thread has been launched.
            job._release()
            raise
        return job

    def _release(self) -> None:
        cls = type(self)
        with cls._lock:
            if cls._active is self:
                cls._active = None

    def _run(self, args: argparse.Namespace, required: Mapping[str, set[str]], retry: tuple[str, ...]) -> None:
        from peerhub.extensions import quota_capture

        try:
            with quota_capture.quota_refresh_lock(args.db, cancelled=self._cancel.cancelled) as acquired, closing(self._cancel):
                if not acquired or self.cancelled():
                    return
                check = RefreshSchedule({peer: required[peer] for peer in self.peers})
                check.update(read_quota_readings(args.db), 0)
                due = set(check.due(0)) | set(retry)
                self.peers = tuple(peer for peer in self.peers if peer in due)
                self.backed_off = tuple(peer for peer in self.peers if probe_backed_off(args.db, peer))
                self.peers = tuple(peer for peer in self.peers if peer not in self.backed_off)
                timeout = args.timeout
                if timeout >= MONITOR_REFRESH_LEAD_SECONDS:
                    timeout = MONITOR_PROBE_MAX_TIMEOUT_SECONDS
                if self.peers:
                    result = refresh_with_profile_pools(args.db, self.peers, sys_dir=args.sys_dir, deadline_sec=timeout,
                                                        cancellation=self._cancel, incremental=True)
                    if not self.cancelled():
                        self.result = result
        except Exception as exc:
            if not self.cancelled():
                self.result = {"status": "FAILED", "warnings": [type(exc).__name__], "_worker_exception": True}
        finally:
            self._release()

    def done(self) -> bool:
        return not self._worker.is_alive()

    def cancelled(self) -> bool:
        return self._cancel.cancelled()

    def stop(self) -> None:
        self._cancel.stop()
        self._worker.join(MONITOR_REFRESH_JOIN_SECONDS)
