"""Schedule quota refreshes for CLI watch and ask dispatch."""
from __future__ import annotations

import argparse
import atexit
import os
import sqlite3
import sys
import time
from contextlib import closing
from dataclasses import dataclass
from pathlib import Path
from threading import Event, Lock, Thread
from typing import TYPE_CHECKING, Any, Callable, ClassVar, Mapping, Sequence, cast

from peerhub.core.peer_kinds import ALIASES, CLI_PEER_ALIASES, QUOTA_CAPABLE_PEERS
from peerhub.core.quota_policy import (
    CLAUDE_QUOTA_MAX_AGE_SECONDS as CLAUDE_QUOTA_MAX_AGE_SECONDS,
    CLAUDE_REFRESH_LEAD_SECONDS as CLAUDE_REFRESH_LEAD_SECONDS,
    MONITOR_QUOTA_MAX_AGE_SECONDS,
    MONITOR_REFRESH_LEAD_SECONDS as MONITOR_REFRESH_LEAD_SECONDS,
    QUOTA_TTL_SECONDS,
)

if TYPE_CHECKING:
    from peerhub.extensions.quota_capture import QuotaRefreshGuard
    from peerhub.extensions.quota_probes.common import ProbeCancellation

MONITOR_REFRESH_JOIN_SECONDS = .75
MONITOR_TICK_SECONDS = 1.0

QUOTA_REFRESH_COOLDOWN_SECONDS = 60
# A peer whose refreshes keep answering without every required window (an agy pool it does not report, #1201) waits
# twice as long after each further such refresh instead of reprobing every 60 seconds. The cap is the normal refresh
# age, so the windows the partial refresh did report are refreshed before they expire.
PARTIAL_REFRESH_MAX_COOLDOWN_SECONDS = MONITOR_QUOTA_MAX_AGE_SECONDS
assert QUOTA_REFRESH_COOLDOWN_SECONDS <= PARTIAL_REFRESH_MAX_COOLDOWN_SECONDS


def _quota_refresh_age(kind: str | None) -> int:
    from peerhub.extensions.adapters.registry import SPECS

    spec = SPECS.get(kind) if kind is not None else None
    return spec.quota_refresh_age_seconds if spec is not None else MONITOR_QUOTA_MAX_AGE_SECONDS


def partial_refresh_cooldown(streak: int, *, peer: str | None = None) -> int:
    """Double the cooldown up to the provider's normal refresh age."""
    cap = _quota_refresh_age(peer)
    return min(QUOTA_REFRESH_COOLDOWN_SECONDS << max(0, min(streak, 16) - 1), cap)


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


def _recent_quota_peers(db_path: str | Path, max_age: float,
                        scopes: Mapping[str, str | None] | None = None) -> set[str]:
    from peerhub.extensions.diag_quota import foreign_scope, probe_quota_scope, quota_items

    account_scopes = dict(scopes or {})
    recent: set[str] = set()
    for item in quota_items(db_path):
        peer = item["subject_ref"]
        if not isinstance(peer, str) or item["age_seconds"] is None or item["age_seconds"] > max_age:
            continue
        kind = ALIASES.get(peer, peer)
        if scopes is not None and kind not in scopes:
            continue
        if kind not in account_scopes:
            account_scopes[kind] = probe_quota_scope(kind)
        if not foreign_scope(item, account_scopes[kind]):
            recent.add(kind)
    return recent


def monitor_auto_probe(args: argparse.Namespace) -> bool:
    return (not args.no_probe and sys.stdout.isatty()
            and os.environ.get("PEERHUB_MONITOR_PROBE", "").strip().lower() not in {"off", "0", "false", "no"})


@dataclass(frozen=True)
class _QuotaAttempt:
    key: str
    streak: int
    includes_unpublished_failure: bool = False


def _automatic_due(
    db: str | Path, peers: Sequence[str], fresh_kinds: Callable[[Mapping[str, str | None]], set[str]],
    *, group: bool = False, attempts: Mapping[str, tuple[float, int]], sys_dir: Path | None = None,
) -> tuple[dict[str, _QuotaAttempt], tuple[str, ...]]:
    from peerhub.extensions.diag_quota import probe_quota_scope, quota_probe_outcome
    from peerhub.extensions.quota_probes.common import resolve_sys_dir, resolve_workspace_root

    now = time.time()
    workspace = resolve_workspace_root(resolve_sys_dir(sys_dir)).resolve()
    scopes: dict[str, str | None] = {}
    retries: dict[str, _QuotaAttempt] = {}
    ordinary: dict[str, _QuotaAttempt] = {}
    backed_off: list[str] = []
    for peer in peers:
        kind = ALIASES.get(peer, peer)
        if kind in scopes or kind not in QUOTA_CAPABLE_PEERS:
            continue
        scope = scopes[kind] = probe_quota_scope(kind, workspace=workspace)
        streak, age = quota_probe_outcome(db, kind, read_at=now, scope=scope)
        observed_streak = streak
        key = f"{kind}:{scope or ''}"
        if (attempt := attempts.get(key)) is not None:
            stamp, count = attempt
            # Observations round capture clocks to microseconds. At equality, keep any extra unpublished failures.
            attempt_us = round(stamp * 1_000_000)
            observed_us = None if age is None else round(now * 1_000_000) - round(age * 1_000_000)
            if observed_us is None or attempt_us > observed_us or (attempt_us == observed_us and 0 < streak < count):
                streak, age = count, now - stamp
        if streak and age is not None:
            if age < partial_refresh_cooldown(streak):
                backed_off.append(peer)
            else:
                retries[peer] = _QuotaAttempt(key, min(streak + 1, 16), streak > observed_streak)
        else:
            ordinary[peer] = _QuotaAttempt(key, 1)
    if ordinary:
        fresh = fresh_kinds(scopes)
        if not group or not fresh & scopes.keys():
            retries.update((peer, attempt) for peer, attempt in ordinary.items() if ALIASES[peer] not in fresh)
    return retries, tuple(backed_off)


def _run_automatic_refresh(
    db: str | Path, due: Mapping[str, _QuotaAttempt], guard: QuotaRefreshGuard | bool,
    attempts: dict[str, tuple[float, int]], *, on_published: Callable[[dict[str, Any]], None] | None = None,
    **options: Any,
) -> dict[str, Any]:
    from peerhub.extensions.quota_capture import QuotaRefreshGuard

    if not isinstance(guard, QuotaRefreshGuard):
        return refresh_with_profile_pools(db, tuple(due), **options,
                                          **({"on_published": on_published} if on_published is not None else {}))
    started = time.time()
    for attempt in due.values():
        attempts[attempt.key] = started, attempt.streak
    guard.write_attempts(attempts)
    by_kind = {ALIASES[peer]: attempt for peer, attempt in due.items()}
    completed: set[str] = set()
    published: set[str] = set()
    published_success: set[str] = set()

    def record_completion(kind: str, stamp: float) -> None:
        attempt = by_kind[kind]
        attempts[attempt.key] = stamp, attempt.streak
        guard.write_attempts(attempts)
        completed.add(kind)

    def record_published(result: dict[str, Any]) -> None:
        for item in result.get("observations", ()):
            subject = item.get("subject_ref")
            if item.get("kind") == "quota" and isinstance(subject, str) and (kind := ALIASES.get(subject, subject)) in by_kind:
                published.add(kind)
                if item.get("state") not in {"ERROR", "UNAVAILABLE"}:
                    published_success.add(kind)
        if on_published is not None:
            on_published(result)

    if options.get("incremental"):
        options["on_published"] = record_published
    try:
        result = refresh_with_profile_pools(db, tuple(due), on_collected=record_completion, **options)
        record_published(result)
        if result.get("status") == "OK":
            published_success.update(by_kind.keys() - published)
            published.update(by_kind)
        return result
    finally:
        settled = time.time()
        for kind, attempt in by_kind.items():
            if kind in published and (kind in published_success or not attempt.includes_unpublished_failure):
                attempts.pop(attempt.key, None)
            elif kind not in completed:
                attempts[attempt.key] = settled, attempt.streak
        guard.write_attempts(attempts)


def _read_attempts(guard: QuotaRefreshGuard | bool) -> dict[str, tuple[float, int]]:
    from peerhub.extensions.observation_model import QUOTA_MAX_AGE_SECONDS
    from peerhub.extensions.quota_capture import QuotaRefreshGuard

    return guard.read_attempts(time.time(), QUOTA_MAX_AGE_SECONDS) if isinstance(guard, QuotaRefreshGuard) else {}


def refresh_monitor_quota(args: argparse.Namespace, *, cancellation: ProbeCancellation | None = None,
                          on_published: Callable[[dict[str, Any]], None] | None = None) -> dict[str, Any] | None:
    """Preserve group freshness while giving failed providers their own retry deadline."""
    from peerhub.extensions import quota_capture

    def fresh(scopes: Mapping[str, str | None]) -> set[str]:
        return _recent_quota_peers(args.db, QUOTA_TTL_SECONDS, scopes)

    try:
        guard = (quota_capture.quota_refresh_lock(args.db) if cancellation is None
                 else quota_capture.quota_refresh_lock(args.db, cancelled=cancellation.cancelled))
        with guard as acquired:
            if not acquired or cancellation is not None and cancellation.cancelled():
                return None
            attempts = _read_attempts(acquired)
            due, _ = _automatic_due(args.db, args.peers, fresh, group=True, attempts=attempts, sys_dir=args.sys_dir)
            if not due:
                return None
            return _run_automatic_refresh(args.db, due, acquired, attempts, sys_dir=args.sys_dir,
                                          deadline_sec=args.timeout, retry_timeouts=True, caller="monitor_scripted",
                                          incremental=True, on_published=on_published,
                                          **({"cancellation": cancellation} if cancellation is not None else {}))
    except (OSError, sqlite3.Error):
        return None


def refresh_dispatch_quota(db_path: Path, peer: str) -> None:
    """Start advisory quota collection alongside dispatch."""
    from peerhub.extensions.quota_probes.common import ProbeCancellation

    cancel = ProbeCancellation()
    settled = Event()
    stopping = Event()

    def refresh() -> None:
        try:
            from peerhub.extensions.diag_quota import has_recent_quota
            from peerhub.extensions.quota_capture import quota_refresh_lock

            def fresh(scopes: Mapping[str, str | None]) -> set[str]:
                kind = ALIASES.get(peer, peer)
                return {kind} if has_recent_quota(db_path, peer, scope=scopes[kind]) else set()

            with quota_refresh_lock(db_path, wait=False) as acquired, closing(cancel):
                if acquired and not cancel.cancelled():
                    attempts = _read_attempts(acquired)
                    due, _ = _automatic_due(db_path, (peer,), fresh, attempts=attempts)
                    if due:
                        _run_automatic_refresh(db_path, due, acquired, attempts, caller="dispatch", cancellation=cancel)
        except Exception:
            pass
        finally:
            settled.set()
            stopping.set()
            atexit.unregister(stop)

    def stop() -> None:
        stopping.set()
        worker.join(MONITOR_REFRESH_JOIN_SECONDS)

    def cancel_at_exit() -> None:
        stopping.wait()
        if not settled.is_set():
            cancel.stop()

    worker = Thread(target=refresh, daemon=True)
    atexit.register(stop)
    worker.start()
    if worker.is_alive():
        # Python only permits starting the cancellation thread before interpreter shutdown.
        Thread(target=cancel_at_exit, daemon=True).start()


def agy_token_command(result: dict[str, Any]) -> str | None:
    """The agy slash command that consumed model tokens in this refresh (`/credits` for an account probe, else `/usage`), or None."""
    hits = [o for o in result.get("observations", []) if o.get("payload", {}).get("evidence_ref") == "agy_usage_consumed_tokens"]
    if not hits:
        return None
    return "/credits" if any(o.get("kind") == "account" for o in hits) else "/usage"


def agy_token_stop_message(command: str) -> str:
    return (f"error: agy {command} consumed model tokens; stopping watch mode so quota is not burned every interval "
            "(pass --allow-agy-token-use to continue)")


def read_quota_readings(db: str | Path, sys_dir: Path | None = None) -> list[dict[str, Any]]:
    from peerhub.extensions.diag import ReadonlyDiag
    from peerhub.extensions.diag_quota import foreign_scope, probe_quota_scope
    from peerhub.extensions.quota_probes.common import resolve_sys_dir, resolve_workspace_root

    scopes: dict[str, str | None] = {}
    workspace = resolve_workspace_root(resolve_sys_dir(sys_dir)).resolve()

    def scope(peer: str) -> str | None:
        kind = ALIASES.get(peer, peer)
        if kind not in scopes:
            scopes[kind] = probe_quota_scope(kind, workspace=workspace)
        return scopes[kind]

    section = ReadonlyDiag(str(db), quota_scope=scope).render(["observations"]).sections.get("observations")
    return [item for item in section.data.get("items", [])
            if item["kind"] == "quota" and not foreign_scope(item["payload"], scope(item["subject_ref"]))] if section else []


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

    def __init__(self, required: Mapping[str, set[str]], *, failed_at: Mapping[str, float] | None = None) -> None:
        self.required = dict(required)
        self._evidence_due: dict[str, float] = {}
        self._retry_at: dict[str, float] = {}
        self._failed_at = dict(failed_at or {})
        self._outcomes: dict[str, tuple[str, str | None, float]] = {}
        self._partial_streak: dict[str, int] = {}

    def update(self, readings: Sequence[Mapping[str, Any]], now: float) -> None:
        from peerhub.extensions.observation_model import ABSENT_FACT_REASONS

        by_peer: dict[str, dict[str, Mapping[str, Any]]] = {}
        for item in readings:
            if item.get("kind") == "quota" and (pool := item.get("resource_pool_ref")):
                by_peer.setdefault(item["subject_ref"], {})[pool] = item
        for peer, required in self.required.items():
            kind = ALIASES.get(peer, peer)
            pools: dict[str, Mapping[str, Any]] = {}
            for alias in dict.fromkeys((peer, kind, CLI_PEER_ALIASES.get(kind, kind))):
                for pool, item in by_peer.get(alias, {}).items():
                    age = item.get("age_seconds")
                    if age is not None and (pool not in pools or age < pools[pool]["age_seconds"]):
                        pools[pool] = item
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
            max_age = _quota_refresh_age(kind)
            self._evidence_due[peer] = (now + max_age - max(usable[p] for p in needed)
                                        if needed and all(p in usable for p in needed) else now)
            failed_at = self._failed_at.get(peer)
            if (failed_at is not None and needed and all(
                pool in usable and now - usable[pool] > failed_at and pools[pool]["payload"].get("capture_complete") is True
                for pool in needed
            )):
                self._failed_at.pop(peer)
                self._retry_at.pop(peer, None)
                self._partial_streak.pop(peer, None)
                self._outcomes[peer] = "measured", None, now - max(usable[p] for p in needed)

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

    def failures(self, peers: Sequence[str]) -> dict[str, float]:
        return {peer: self._failed_at[peer] for peer in peers if peer in self._failed_at}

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
            subject = item.get("subject_ref")
            if item.get("kind") != "quota" or not isinstance(subject, str):
                continue
            peer = ALIASES.get(subject, subject)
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
            kind = ALIASES.get(peer, peer)
            pools = reported.get(kind)
            if kind in delayed:
                state, reason = "delayed_by_load", "quota_probe_delayed_by_load"
            elif result["status"] not in {"OK", "PARTIAL"} or kind in failed_peers:
                state, reason = "failed", "worker_exception" if result.get("_worker_exception") else "probe_failed"
            elif pools is None or not self.required[peer] <= pools:
                state, reason = "incomplete", "missing_windows"
            elif kind in incomplete_peers:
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
                self.deferred((peer,), now, lock=False, cooldown=partial_refresh_cooldown(streak, peer=kind))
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
    """One daemon collects quota and reports confirmed token use as providers publish."""

    _lock = Lock()
    _active: ClassVar[RefreshJob | None] = None

    def __init__(self, args: argparse.Namespace, peers: tuple[str, ...], required: Mapping[str, set[str]], *,
                 retry: Mapping[str, float] | None = None, scripted: bool = False) -> None:
        from peerhub.extensions.quota_probes.common import ProbeCancellation

        self.peers = peers
        self.backed_off: tuple[str, ...] = ()
        self.result: dict[str, Any] | None = None
        self.token_command: str | None = None
        self._token_reported = Event()
        self._cancel = ProbeCancellation()
        target, options = (self._run_scripted, (args,)) if scripted else (self._run, (args, required, retry))
        self._worker = Thread(target=target, args=options, name="peerhub-quota-refresh", daemon=True)

    @classmethod
    def start(cls, args: argparse.Namespace, peers: tuple[str, ...], *,
              required: Mapping[str, set[str]] | None = None, retry: Mapping[str, float] | None = None,
              scripted: bool = False) -> RefreshJob | None:
        job = cls(args, peers, required if required is not None else required_quota_pools(args.db, peers),
                  retry=retry, scripted=scripted)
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

    def _run_scripted(self, args: argparse.Namespace) -> None:
        try:
            with closing(self._cancel):
                self.result = refresh_monitor_quota(args, cancellation=self._cancel, on_published=self._published)
        except Exception as exc:
            if not self.cancelled():
                self.result = {"status": "FAILED", "warnings": [type(exc).__name__], "_worker_exception": True}
        finally:
            self._release()

    def _published(self, result: dict[str, Any]) -> None:
        if command := agy_token_command(result):
            self.token_command = command
            self._token_reported.set()

    def wait_for_token(self, seconds: float) -> None:
        """Wake a watch between frames as soon as a violation is published."""
        self._token_reported.wait(seconds)

    def _run(self, args: argparse.Namespace, required: Mapping[str, set[str]], retry: Mapping[str, float] | None) -> None:
        from peerhub.extensions import quota_capture

        try:
            with quota_capture.quota_refresh_lock(args.db, cancelled=self._cancel.cancelled) as acquired, closing(self._cancel):
                if not acquired or self.cancelled():
                    return
                check = RefreshSchedule({peer: required[peer] for peer in self.peers}, failed_at=retry)
                now = time.monotonic()
                check.update(read_quota_readings(args.db, args.sys_dir), now)
                due_now = set(check.due(now)) | check.failures(self.peers).keys()

                def fresh(_: Mapping[str, str | None]) -> set[str]:
                    return {ALIASES.get(peer, peer) for peer in self.peers if peer not in due_now}

                attempts = _read_attempts(acquired)
                due, self.backed_off = _automatic_due(
                    args.db, self.peers, fresh, attempts=attempts, sys_dir=args.sys_dir,
                )
                self.peers = tuple(due)
                if self.peers:
                    result = _run_automatic_refresh(args.db, due, acquired, attempts, sys_dir=args.sys_dir,
                                                    deadline_sec=args.timeout, cancellation=self._cancel, incremental=True,
                                                    caller="monitor_watch", on_published=self._published)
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
