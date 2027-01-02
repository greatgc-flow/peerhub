"""Explicit quota collection into M1 Observation; never imported by Readonly Diag.

Provider parsing/transport is owned by quota_probes; no v0 runtime is loaded.
"""
from __future__ import annotations

import json
import math
import os
import re
import subprocess
import sys
import time
import uuid
from contextlib import ExitStack, contextmanager, nullcontext, suppress
from dataclasses import dataclass
from functools import partial
from pathlib import Path
from queue import Empty, Queue
from tempfile import NamedTemporaryFile
from threading import Thread
from typing import TYPE_CHECKING, Any, BinaryIO, Callable, Generator, Iterator, Mapping, Sequence, cast

from peerhub.core.load_limits import ResourceSample, probe_timeout_factor
from peerhub.core.models import utc_now_iso
from peerhub.core.peer_kinds import ALIASES, CLI_PEER_ALIASES, QUOTA_CAPABLE_PEERS, quota_account_scope
from peerhub.core.quota_policy import QUOTA_PROBE_DEFAULT_TIMEOUT_SECONDS
from peerhub.core.workspace import quota_refresh_lock_path
from peerhub.extensions.adapters.registry import SPECS
from peerhub.extensions.observation import ObservationStore
from peerhub.extensions.observation_model import (
    ABSENT_FACT_REASONS, QUOTA_PROBE_LOAD_DELAY, QUOTA_PROBE_LOAD_LABEL, EvidenceState, Observation,
    ResourcePool, changed_account_plan, epoch_to_iso, quota_probe_timed_out,
)
from peerhub.extensions.quota_types import ResetCreditObserved, UsageObserved

if TYPE_CHECKING:
    from peerhub.extensions.quota_probes import AccountObserved, ClaudeProbeLauncher, ProbeCancellation

VERSION_PROBE_TIMEOUT_SECONDS = 3.0
QUOTA_LOCK_WAIT_SECONDS = 3.0
QUOTA_LOCK_POLL_SECONDS = .05


def _try_file_lock(file: BinaryIO) -> bool:
    try:
        if sys.platform == "win32":
            import msvcrt
            file.seek(4096)  # Lock a byte beyond the PID so the owner can still be read on Windows.
            msvcrt.locking(file.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            import fcntl
            fcntl.flock(file, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        return False
    return True


@dataclass(frozen=True)
class QuotaRefreshGuard:
    """Attempt records use the same lock as collection, independent of observation writes."""

    attempts_path: Path

    def read_attempts(self, now: float, max_age: float) -> dict[str, tuple[float, int]]:
        try:
            with self.attempts_path.open("rb") as file:
                raw: object = json.loads(file.read(65_536))
        except (FileNotFoundError, ValueError):
            return {}
        attempts: dict[str, tuple[float, int]] = {}
        if isinstance(raw, dict):
            for key, entry in cast(dict[str, object], raw).items():
                if not isinstance(entry, list) or len(cast(list[object], entry)) != 2:
                    continue
                stamp, streak = cast(list[object], entry)
                if (type(stamp) in (float, int) and now - max_age <= cast(float, stamp) <= now
                        and type(streak) is int and 1 <= streak <= 16):
                    attempts[key] = (cast(float, stamp), streak)
        return attempts

    def write_attempts(self, attempts: Mapping[str, tuple[float, int]]) -> None:
        replacement = None
        try:
            with NamedTemporaryFile(mode="w", dir=self.attempts_path.parent, prefix="quota-attempts-",
                                    encoding="utf-8", delete=False) as file:
                replacement = Path(file.name)
                json.dump(attempts, file)
            replacement.replace(self.attempts_path)
        finally:
            if replacement is not None:
                with suppress(FileNotFoundError):
                    replacement.unlink()


@contextmanager
def quota_refresh_lock(db_path: str | Path, *, cancelled: Callable[[], bool] | None = None,
                       wait: bool = True) -> Generator[QuotaRefreshGuard | bool, None, None]:
    """Hold a PID lock until the refresh finishes or its process exits."""
    import psutil

    lock = quota_refresh_lock_path(db_path)
    lock.parent.mkdir(parents=True, exist_ok=True)
    deadline = time.monotonic() + (QUOTA_LOCK_WAIT_SECONDS if wait else 0)
    # Keep a stable file identity so two contenders cannot lock different files during dead-owner recovery.
    with lock.open("a+b") as file:
        while not _try_file_lock(file):
            remaining = deadline - time.monotonic()
            if remaining <= 0 or (cancelled is not None and cancelled()):
                yield False
                return
            time.sleep(min(QUOTA_LOCK_POLL_SECONDS, remaining))
        file.seek(0)
        raw = file.read(32).strip()
        owner = int(raw) if raw.isdigit() else 0
        while 0 < owner <= 0x7fffffff and psutil.pid_exists(owner):
            remaining = deadline - time.monotonic()
            if remaining <= 0 or (cancelled is not None and cancelled()):
                yield False
                return
            time.sleep(min(QUOTA_LOCK_POLL_SECONDS, remaining))
        file.seek(0)
        file.truncate()
        file.write(str(os.getpid()).encode("ascii"))
        file.flush()
        try:
            yield QuotaRefreshGuard(lock.with_name(f"{Path(db_path).name}.quota-attempts.json"))
        finally:
            file.seek(0)
            file.truncate()  # Closing releases the OS lock. An interrupted owner leaves its PID for the next caller.


class _Ids:
    def new_id(self, prefix: str) -> str:
        return f"{prefix}-{uuid.uuid4().hex}"


def _account_error(kind: str, reason: str, error_type: str | None = None) -> AccountObserved:
    from peerhub.extensions.quota_probes import ACCOUNT_REFS, account_failure
    return account_failure(ACCOUNT_REFS[kind], f"account_probe:{kind}", int(time.time()), EvidenceState.ERROR, reason, error_type=error_type)


ACCOUNT_RETRY_SECONDS = 300.0  # failed probes and plan mismatches wait this long, not every monitor cycle


def _account_is_fresh(store: ObservationStore, peer: str) -> bool:
    """No probe is due for a measured reading within TTL unless a plan mismatch outlives the retry backoff.

    Failures and persistent plan mismatches are retried at most once per ACCOUNT_RETRY_SECONDS.
    """
    view = store.latest(peer, "account")
    if view is None:
        return False
    if view.stored_state == EvidenceState.MEASURED:
        quota = store.latest(peer, "quota")
        return view.state == EvidenceState.MEASURED and (
            changed_account_plan(view.observation, quota.observation if quota else None) is None
            or (view.age_seconds or 0) < ACCOUNT_RETRY_SECONDS)
    return view.age_seconds is not None and view.age_seconds < ACCOUNT_RETRY_SECONDS


class AccountCollection:
    """Account readings per peer under ONE deadline. Construction starts the probes (in parallel, once per provider kind: aliases share
    the reading; peers whose account observation is still fresh are skipped), so they overlap whatever the caller does next;
    `finish()` joins all providers, or one given `kind`, and returns {peer: AccountObserved} for the peers due for a probe. A probe that
    raises or outlives `start + budget + 1 s` becomes an ERROR reading with a fixed reason."""

    def __init__(self, store: ObservationStore, targets: Sequence[tuple[str, str]], pollers: dict[str, Callable[[], Any]],
                 budget: float, *, on_ready: Callable[[str], None] | None = None,
                 cancellation: ProbeCancellation | None = None) -> None:
        from peerhub.extensions.quota_probes import common

        self._cancellation = cancellation
        peers_by_kind: dict[str, list[str]] = {}
        for peer, kind in targets:
            if kind in pollers and peer not in peers_by_kind.setdefault(kind, []):
                peers_by_kind[kind].append(peer)
        due = {kind: [p for p in peers if not _account_is_fresh(store, p)] for kind, peers in peers_by_kind.items()}
        self._due = {kind: peers for kind, peers in due.items() if peers}
        self._readings: dict[str, AccountObserved | None] = {}

        def run(kind: str) -> None:
            try:
                with cancellation.probe() if cancellation is not None else nullcontext():
                    reading = pollers[kind]()
                self._readings[kind] = reading
            except common.ProbeInterrupted:
                self._readings[kind] = None
            except Exception as exc:
                self._readings[kind] = _account_error(kind, "probe_exception", type(exc).__name__)
            finally:
                if on_ready is not None:
                    on_ready(kind)

        self._threads = {kind: Thread(target=run, args=(kind,), daemon=True) for kind in self._due}
        self._end = time.monotonic() + budget + 1.0  # the pollers themselves honour `budget`
        for thread in self._threads.values():
            thread.start()

    @property
    def providers(self) -> set[str]:
        return set(self._due)

    def remaining(self) -> float:
        return max(0.0, self._end - time.monotonic())

    def readings(self, kind: str, *, timed_out: bool = False) -> dict[str, AccountObserved]:
        if timed_out and kind not in self._readings and not (self._cancellation and self._cancellation.cancelled()):
            reading = _account_error(kind, "timeout")
        else:
            reading = self._readings.get(kind)
        return dict.fromkeys(self._due[kind], reading) if reading is not None else {}

    def finish(self, kind: str | None = None) -> dict[str, AccountObserved]:
        if kind is not None and kind not in self._threads:
            return {}
        providers = self._threads if kind is None else (kind,)
        results: dict[str, AccountObserved] = {}
        for provider in providers:
            thread = self._threads[provider]
            thread.join(self.remaining())
            results.update(self.readings(provider, timed_out=thread.is_alive()))
        return results


def default_account_pollers(sys_dir: Path | None, deadline_sec: float,
                            cancellation: ProbeCancellation | None = None) -> dict[str, Callable[..., Any]]:
    """The real account probes, bounded by the refresh deadline; only the builtin default accounts are collected."""
    from peerhub.extensions.quota_probes import poll_agy_account, poll_claude_account, poll_codex_account
    options: dict[str, Any] = {"sys_dir": sys_dir, "deadline_sec": deadline_sec}
    if cancellation is not None:
        options["cancellation"] = cancellation
    return {"cc": partial(poll_claude_account, **options), "cx": partial(poll_codex_account, **options),
            "ag": partial(poll_agy_account, **options)}


def _probe_cli_version(kind: str, sys_dir: Path | None, *, timeout: float = VERSION_PROBE_TIMEOUT_SECONDS,
                       cancellation: ProbeCancellation | None = None,
                       launcher: ClaudeProbeLauncher | None = None) -> str | None:
    """Read a CLI version on a best-effort basis, propagating cancellation."""
    from peerhub.extensions.adapters.common import CliVersion, cached_cli_version, parse_cli_version, provider_text
    from peerhub.extensions.adapters.sanitize import Sanitizer, env_secrets
    from peerhub.extensions.quota_probes import (
        launch_args, launch_env, real_command, resolve_sys_dir, restricted_version_launcher, run_text_probe,
    )

    _check_cancelled(cancellation)
    peer = ALIASES.get(kind, kind)
    try:
        with ExitStack() as cleanup:
            if launcher is None:
                launcher = restricted_version_launcher(peer, sys_dir)
                if launcher is not None:
                    cleanup.callback(launcher.close)
            cmd = launcher.command if launcher is not None else real_command(peer, resolve_sys_dir(sys_dir))
            if not cmd:
                return None
            env = launcher.env if launcher is not None else launch_env(peer)

            def probe() -> CliVersion:
                _check_cancelled(cancellation)
                try:
                    proc = (launcher.run_version(timeout, cancellation)
                            if launcher is not None else
                            run_text_probe([*cmd, *launch_args(peer), "--version"],
                                           timeout=timeout, cancellation=cancellation, env=env))
                except (subprocess.TimeoutExpired, TimeoutError):
                    return CliVersion(failure="timed_out", timeout_s=timeout)
                if proc.returncode != 0:
                    return CliVersion(failure=f"exit {proc.returncode}")
                return parse_cli_version(provider_text(proc.stdout or proc.stderr, Sanitizer(env_secrets(env)), None))

            observed = cached_cli_version(cmd, env, probe, wait_s=timeout,
                                          cancelled=cancellation.cancelled if cancellation is not None else None)
    except Exception:
        _check_cancelled(cancellation)
        return None
    _check_cancelled(cancellation)
    return observed.version if observed.failure is None else None


def _packaged_observed_versions() -> dict[str, str]:
    import importlib.resources as resources
    import tomllib
    try:
        packaged = resources.files("peerhub.config_data").joinpath("model-defaults.toml")
        with packaged.open("rb") as handle:
            layer = tomllib.load(handle)
        return dict(layer.get("observed_versions") or {})
    except Exception:
        return {}


def _read_latest_facts_report(store: ObservationStore) -> dict[str, Any] | None:
    import json
    try:
        with store.read_tx() as conn:
            rows = conn.execute(
                "SELECT payload_json FROM observations "
                "WHERE kind='quota' "
                "ORDER BY capture_seq DESC LIMIT 20"
            ).fetchall()
            for (p_str,) in rows:
                if not p_str or "facts_report" not in p_str:
                    continue
                try:
                    data_obj: object = json.loads(p_str)
                    if isinstance(data_obj, dict):
                        rep_obj: object = cast(dict[str, Any], data_obj).get("facts_report")
                        if isinstance(rep_obj, dict):
                            return cast(dict[str, Any], rep_obj)
                except (ValueError, TypeError):
                    continue
    except Exception:
        pass
    return None


def _poll_quota(poll: Callable[..., Any], *, retry_timeouts: bool, **options: Any) -> Sequence[UsageObserved | ResetCreditObserved]:
    cancellation = options.get("cancellation")
    if retry_timeouts:
        try:
            readings = poll(**options)
        except (TimeoutError, subprocess.TimeoutExpired):
            if cancellation is not None and cancellation.cancelled():
                raise
        else:
            if (cancellation is not None and cancellation.cancelled()
                    or not any(isinstance(r, UsageObserved) and r.evidence.state == EvidenceState.ERROR
                               and quota_probe_timed_out(r.extra.get("reason")) for r in readings or ())):
                return readings
    return poll(**options)


def _check_cancelled(cancellation: ProbeCancellation | None) -> None:
    if cancellation is not None and cancellation.cancelled():
        from peerhub.extensions.quota_probes import common

        raise common.ProbeInterrupted("quota collection cancelled")


_QuotaReadings = Sequence[UsageObserved | ResetCreditObserved] | Exception


@dataclass(frozen=True)
class _ProviderResult:
    version: str | None
    readings: _QuotaReadings | None
    accounts: dict[str, AccountObserved]
    account_scope: str | None
    completed_at: float


def _probe_account_scope(kind: str, *, workspace: Path | None = None) -> str | None:
    """Resolve the quota account used by the actual probe."""
    return quota_account_scope(kind, probe=True, workspace=workspace)


def _complete_capture(readings: Sequence[UsageObserved | ResetCreditObserved]) -> bool:
    measured: set[str] = set()
    for row in readings:
        if isinstance(row, ResetCreditObserved):
            continue
        annotations: dict[str, Any] | None = getattr(row, "extra", None)
        extra = annotations or {}
        if row.evidence.state == EvidenceState.ABSENT and str(extra.get("reason")).startswith(ABSENT_FACT_REASONS):
            continue
        value = row.evidence.value
        if (row.evidence.state != EvidenceState.MEASURED or value is None
                or value.quota_pool_scope in measured
                or extra.get("capture_complete", annotations is not None) is not True):
            return False
        measured.add(value.quota_pool_scope)
    return bool(measured)


def refresh_quota(db_path: str | Path, peers: list[str], *, sys_dir: Path | None = None,
                  deadline_sec: float | None = None, pollers: dict[str, Callable[..., Any]] | None = None,
                  version_checker: Callable[[str], str | None] | None = None,
                  cx_pools: Sequence[str] | None = None, cc_pools: Sequence[str] | None = None,
                  ag_pools: Sequence[str] | None = None,
                  account_pollers: dict[str, Callable[[], Any]] | None = None,
                  retry_timeouts: bool = False, cancellation: ProbeCancellation | None = None,
                  resource_reader: Callable[[], ResourceSample] | None = None,
                  incremental: bool = False, caller: str = "direct",
                  on_collected: Callable[[str, float], None] | None = None,
                  on_published: Callable[[dict[str, Any]], None] | None = None) -> dict[str, Any]:
    if not peers or (deadline_sec is not None and (not math.isfinite(deadline_sec) or deadline_sec <= 0)):
        raise ValueError("provide peers and a positive probe timeout")
    if not Path(db_path).is_file():
        raise FileNotFoundError(f"database not found: {db_path}")
    peers = list(dict.fromkeys(peers))
    kinds: list[str] = []
    for peer in peers:
        kind = ALIASES.get(peer)
        if kind is None or kind not in QUOTA_CAPABLE_PEERS:
            # #852: name the rejected value and the accepted form; "cx/codex" read as an argument value.
            kinds_text = " ".join(QUOTA_CAPABLE_PEERS)
            aliases = " ".join(CLI_PEER_ALIASES[peer] for peer in QUOTA_CAPABLE_PEERS)
            raise ValueError(f"not a quota provider: {peer!r}; give space-separated peers from {kinds_text} "
                             f"(or {aliases}), e.g. --peers {kinds_text}")
        kinds.append(kind)
    timeout_factor = probe_timeout_factor(resource_reader)
    deadlines = {kind: timeout_factor * (deadline_sec if deadline_sec is not None else SPECS[kind].quota_usage_timeout_seconds)
                 for kind in kinds}
    account_deadline = timeout_factor * (QUOTA_PROBE_DEFAULT_TIMEOUT_SECONDS if deadline_sec is None else deadline_sec)
    from peerhub.extensions.quota_probes import common

    probe_workspace = common.resolve_workspace_root(common.resolve_sys_dir(sys_dir))
    injected_pollers = pollers is not None
    positions: dict[str, list[int]] = {}
    for i, kind in enumerate(kinds):
        positions.setdefault(kind, []).append(i)
    parallel = len(positions) > 1
    store = ObservationStore(db_path, require_existing=True)
    owns_cancellation = parallel and cancellation is None and not injected_pollers
    with ExitStack() as cleanup:
        launchers: dict[str, ClaudeProbeLauncher] = {}
        if pollers is None:
            from peerhub.extensions.quota_probes import ClaudeProbeLauncher, poll_agy_usage, poll_claude_usage, poll_codex_usage

            usage_probes = {"cx": (poll_codex_usage, None), "cc": (poll_claude_usage, ClaudeProbeLauncher),
                            "ag": (poll_agy_usage, None)}
            pollers = {}
            for kind in positions:
                poll, make_launcher = usage_probes[kind]
                if make_launcher is not None:
                    launcher = make_launcher(sys_dir)
                    cleanup.callback(launcher.close)
                    launchers[kind] = launcher
                    poll = partial(poll, launcher=launcher, caller=caller)
                pollers[kind] = poll
        if owns_cancellation:
            from peerhub.extensions.quota_probes import ProbeCancellation

            cancellation = ProbeCancellation()
            cleanup.callback(cancellation.close)
        probe_options: dict[str, Any] = {"cancellation": cancellation} if cancellation is not None else {}
        if account_pollers is None:
            default_polls = {} if injected_pollers else default_account_pollers(sys_dir, account_deadline, cancellation)
            for kind, launcher in launchers.items():
                if kind in default_polls:
                    default_polls[kind] = partial(default_polls[kind], launcher=launcher)
            account_pollers = default_polls
        def current_scope(kind: str) -> str | None:
            launcher = launchers.get(kind)
            return (launcher.account_scope() if launcher is not None
                    else _probe_account_scope(kind, workspace=probe_workspace))

        def scope_matches(kind: str, scope: str | None) -> bool:
            launcher = launchers.get(kind)
            return scope == current_scope(kind) and (launcher is None or launcher.login_path_matches())

        initial_scopes = {kind: current_scope(kind) for kind in positions}
        ready: Queue[tuple[str, _ProviderResult | BaseException | None]] = Queue()

        def account_ready(kind: str) -> None:
            ready.put((kind, None))

        accounts = AccountCollection(store, list(zip(peers, kinds)), account_pollers, account_deadline,
                                     on_ready=account_ready if incremental else None, cancellation=cancellation)

        def collect(kind: str, polls: dict[str, Callable[..., Any]]) -> _ProviderResult:
            _check_cancelled(cancellation)
            account_scope = initial_scopes[kind]
            timeout = VERSION_PROBE_TIMEOUT_SECONDS * timeout_factor
            if cancellation is not None and not owns_cancellation:
                timeout = min(deadlines[kind], timeout)
            try:
                version_options = {"launcher": launchers[kind]} if kind in launchers else {}
                version = (version_checker(kind) if version_checker is not None else
                           _probe_cli_version(kind, sys_dir, timeout=timeout, cancellation=cancellation, **version_options))
            except Exception:
                version = None
            configured = {"cx": cx_pools, "cc": cc_pools, "ag": ag_pools}[kind]
            pool_options: dict[str, Any] = {"configured_pools": configured} if configured is not None else {}
            if not injected_pollers and SPECS[kind].quota_exit_grace:
                pool_options["allow_exit_grace"] = True
            _check_cancelled(cancellation)
            readings: _QuotaReadings
            try:
                with cancellation.probe() if cancellation is not None else nullcontext():
                    readings = _poll_quota(polls[kind], retry_timeouts=retry_timeouts, ids=_Ids(),
                                           instance_id=peers[positions[kind][0]], profile_id="default",
                                           deadline_sec=deadlines[kind], sys_dir=sys_dir, **probe_options, **pool_options)
                    if not readings:
                        _check_cancelled(cancellation)
            except common.ProbeInterrupted:
                raise
            except Exception as exc:
                readings = exc
            account_readings = {} if incremental else accounts.finish(kind)
            if not incremental:
                _check_cancelled(cancellation)
            if not scope_matches(kind, account_scope):
                failure = RuntimeError("quota account changed during collection")
                return _ProviderResult(version, failure, {}, None, time.time())
            return _ProviderResult(version, readings, account_readings, account_scope, time.time())

        def commit(results: dict[str, _ProviderResult]) -> dict[str, Any]:
            readings = {kind: result.readings for kind, result in results.items() if result.readings is not None}
            return _commit_quota(
                store, [(peer, kind, readings[kind]) for peer, kind in zip(peers, kinds) if kind in readings],
                {peer: account for result in results.values() for peer, account in result.accounts.items()},
                {kind: results[kind].version for kind in readings}, busy=timeout_factor > 1,
                cancellation=None if incremental else cancellation,
                account_scopes={kind: result.account_scope for kind, result in results.items()},
                completed_at={kind: result.completed_at for kind, result in results.items()})

        def publish(kind: str, result: _ProviderResult) -> dict[str, Any]:
            try:
                return commit({kind: result})
            except Exception as exc:
                if cancellation is not None and cancellation.token_use is not None:
                    cancellation.token_use.write_failed(exc)
                return {"status": "FAILED", "warnings": [f"evidence write failed: {type(exc).__name__}"]}

        def completed(polls: dict[str, Callable[..., Any]]) -> Iterator[tuple[str, _ProviderResult]]:
            pending_accounts: set[str] = accounts.providers if incremental else set()
            if not parallel and not pending_accounts:
                yield kinds[0], collect(kinds[0], polls)
                return

            def worker(kind: str) -> None:
                try:
                    ready.put((kind, collect(kind, polls)))
                except BaseException as exc:
                    ready.put((kind, exc))

            def account_result(kind: str, *, timed_out: bool = False) -> _ProviderResult:
                scope = initial_scopes[kind]
                readings = accounts.readings(kind, timed_out=timed_out) if scope_matches(kind, scope) else {}
                return _ProviderResult(None, None, readings, scope, time.time())

            # Bounded by the supported providers. Daemon workers preserve the monitor's bounded exit on interruption.
            for kind in positions:
                Thread(target=worker, args=(kind,), name=f"peerhub-quota-{kind}", daemon=True).start()
            pending_quota = len(positions)
            interrupted = False
            while pending_quota or pending_accounts:
                try:
                    kind, result = ready.get(timeout=accounts.remaining() if pending_accounts else None)
                except Empty:
                    for kind in sorted(pending_accounts):
                        yield kind, account_result(kind, timed_out=True)
                    pending_accounts.clear()
                    continue
                if result is None:
                    if kind in pending_accounts:
                        pending_accounts.remove(kind)
                        yield kind, account_result(kind)
                    continue
                pending_quota -= 1
                if isinstance(result, BaseException):
                    if incremental and isinstance(result, common.ProbeInterrupted):
                        interrupted = True
                        continue
                    raise result
                yield kind, result
            if interrupted:
                raise common.ProbeInterrupted("quota collection cancelled")

        results: dict[str, _ProviderResult] = {}
        committed: dict[str, list[dict[str, Any]]] = {kind: [] for kind in positions}
        try:
            for kind, result in completed(pollers):
                write_warning = None
                if on_collected is not None and result.readings is not None:
                    try:
                        on_collected(kind, result.completed_at)
                    except OSError as exc:
                        if not incremental:
                            raise
                        write_warning = f"refresh attempt write failed: {type(exc).__name__}"
                        if cancellation is not None and cancellation.token_use is not None:
                            cancellation.token_use.write_failed(exc)
                if incremental:
                    if result.readings is None and not result.accounts:
                        continue
                    # Deliver completed evidence even if cancellation interrupted its sibling probe.
                    publication = publish(kind, result)
                    if write_warning is not None:
                        publication["warnings"].append(write_warning)
                    committed[kind].append(publication)
                    if result.readings is not None and on_published is not None:
                        on_published(publication)
                else:
                    results[kind] = result
        except BaseException as exc:
            if owns_cancellation and cancellation is not None and not isinstance(exc, Exception):
                cancellation.stop()
            raise

        def cleanup_warnings() -> list[str]:
            return [warning for launcher in launchers.values() if (warning := launcher.close()) is not None]

        if not incremental:
            result = commit({kind: results[kind] for kind in positions})
            if warnings := cleanup_warnings():
                result["warnings"].extend(warnings)
            if cancellation is not None:
                result["warnings"].extend(cancellation.take_warnings())
            return result
        _check_cancelled(cancellation)
        publications = [result for group in committed.values() for result in group]
        statuses = {result["status"] for result in publications}
        status = "OK" if statuses == {"OK"} else "FAILED" if statuses == {"FAILED"} else "PARTIAL"
        warnings = [warning for result in publications for warning in result.get("warnings", [])]
        warnings.extend(cleanup_warnings())
        if cancellation is not None:
            warnings.extend(cancellation.take_warnings())
        return {"status": status, "observations": [obs for result in publications for obs in result.get("observations", [])],
                "warnings": warnings}


def _commit_quota(store: ObservationStore, targets: Sequence[tuple[str, str, _QuotaReadings]],
                  accounts: dict[str, AccountObserved], probed_versions: dict[str, str | None], *,
                  busy: bool, cancellation: ProbeCancellation | None,
                  account_scopes: Mapping[str, str | None] | None = None,
                  completed_at: Mapping[str, float] | None = None) -> dict[str, Any]:
    _check_cancelled(cancellation)
    observed_versions = _packaged_observed_versions()
    prior_report = _read_latest_facts_report(store)
    prior_checks: dict[str, str] = prior_report.get("checks", {}) if isinstance(prior_report, dict) else {}
    prior_check_dates: dict[str, str] = prior_report.get("check_dates", {}) if isinstance(prior_report, dict) else {}
    prior_reasons: list[str] = prior_report.get("reasons", []) if isinstance(prior_report, dict) else []
    prior_unknown_pools: list[str] = [str(p) for p in prior_report.get("unknown_pools", [])] if isinstance(prior_report, dict) else []

    pool_check_ok: dict[str, bool] = {}
    unknown_pools: dict[str, list[str]] = {}
    pending_obs: list[tuple[str, str | None, str, EvidenceState, dict[str, Any], str, str, str]] = []  # last item: observation kind
    warnings: list[str] = []

    def report_load_delay(peer: str, payload: dict[str, Any]) -> None:
        payload["reason"] = QUOTA_PROBE_LOAD_DELAY
        warnings.append(f"{peer}: {QUOTA_PROBE_LOAD_DELAY}: {QUOTA_PROBE_LOAD_LABEL}")

    capture_ids = {kind: uuid.uuid4().hex for kind in dict.fromkeys(kind for _, kind, _ in targets)}
    for peer, kind, readings in targets:
        _check_cancelled(cancellation)
        spec = SPECS[kind]
        capture_id = capture_ids[kind]
        scope = (account_scopes or {}).get(kind)
        collected = (completed_at or {}).get(kind, time.time())
        complete = False
        try:
            if isinstance(readings, Exception):
                raise readings
            if not readings:
                raise ValueError("probe returned no evidence")
            if spec.quota_pool_check is not None:
                # "not reported by provider" ABSENT rows come from a complete report, so they do not make the probe incomplete.
                pool_check_ok[kind] = all(
                    not isinstance(r, ResetCreditObserved)
                    and r.evidence.state == EvidenceState.MEASURED and r.evidence.value is not None
                    for r in readings
                    if not (not isinstance(r, ResetCreditObserved) and r.evidence.state == EvidenceState.ABSENT
                            and isinstance(getattr(r, "extra", None), dict) and "pool_scope" in r.extra)
                )
                for r in readings:
                    extra_obj: object = getattr(r, "extra", None)
                    extra_dict: dict[str, Any] = cast(dict[str, Any], extra_obj) if isinstance(extra_obj, dict) else {}
                    raw_pools: object = extra_dict.get("unknown_pools")
                    if isinstance(raw_pools, list):
                        unknown_pools.setdefault(kind, []).extend(str(p) for p in cast(list[object], raw_pools))
        except Exception as exc:
            details: dict[str, Any] = {"condition": "probe_failed",
                                       "quota_capture_id": capture_id, "account_scope": scope, "capture_complete": complete}
            details["error_type"] = spec.quota_error_type(type(exc))
            if isinstance(exc, (TimeoutError, subprocess.TimeoutExpired)):
                if busy:
                    report_load_delay(peer, details)
                else:
                    details["reason"] = "quota_probe_timeout"
            pending_obs.append((
                peer, None, f"quota_probe:{kind}", EvidenceState.ERROR, details,
                epoch_to_iso(collected), epoch_to_iso(collected), "quota",
            ))
            continue
        complete = _complete_capture(readings)
        for reading in readings:
            if isinstance(reading, ResetCreditObserved):
                pool_ref = f"credit:{kind}:reset"
                store.register_resource_pool(ResourcePool(resource_pool_id=pool_ref, provider=kind, kind="ACCOUNT"))
                rc_payload: dict[str, Any] = {"evidence_ref": reading.evidence_ref, **reading.payload}
                if reading.state == EvidenceState.ERROR:
                    rc_payload["condition"] = "reset_credits_malformed"
                pending_obs.append((
                    peer, pool_ref, reading.source_tag, reading.state, rc_payload,
                    epoch_to_iso(reading.observed_at), epoch_to_iso(reading.captured_at), "reset_credit",
                ))
                continue
            evidence = reading.evidence
            extra: dict[str, Any] = getattr(reading, "extra", None) or {}
            state = EvidenceState(evidence.state.value)
            measurement = evidence.value
            payload: dict[str, Any] = {"evidence_ref": str(evidence.evidence_ref), "quota_capture_id": capture_id,
                                       "account_scope": None if evidence.source_tag == "agy_statusline" else scope,
                                       "capture_complete": complete}
            pool_ref = None
            if measurement is not None and state == EvidenceState.MEASURED:
                pool_ref = f"quota:{kind}:{measurement.quota_pool_scope}"
                store.register_resource_pool(ResourcePool(resource_pool_id=pool_ref, provider=kind, kind="QUOTA"))
                payload.update(remaining_fraction=measurement.remaining_fraction,
                               window_started_at=measurement.window_started_at, resets_at=measurement.resets_at)
                if (step := getattr(measurement, "remaining_step", None)) is not None:
                    payload["remaining_step"] = step
            elif state in (EvidenceState.ABSENT, EvidenceState.UNKNOWN):
                pool_scope, reason = extra.get("pool_scope"), extra.get("reason")
                if isinstance(pool_scope, str) and pool_scope and isinstance(reason, str):
                    pool_ref = f"quota:{kind}:{pool_scope}"
                    store.register_resource_pool(ResourcePool(resource_pool_id=pool_ref, provider=kind, kind="QUOTA"))
                    payload["reason"] = spec.quota_missing_reasons.get(state.value, reason)
            elif state in (EvidenceState.ERROR, EvidenceState.UNAVAILABLE):
                payload["condition"] = "provider_probe_" + state.value.lower()
                payload.update(spec.quota_failure_payload(extra))
                if busy and quota_probe_timed_out(payload.get("reason")):
                    report_load_delay(peer, payload)
                elif spec.reports_quota_warnings and extra.get("warning"):
                    warnings.append(f"{peer}: {extra.get('reason', 'probe_warning')}: {extra['warning']}")
            source_at = extra.get("source_observed_at", evidence.observed_at)
            pending_obs.append((
                peer, pool_ref, evidence.source_tag, state, payload,
                epoch_to_iso(evidence.captured_at if source_at is None else source_at),
                epoch_to_iso(collected if state in (EvidenceState.ERROR, EvidenceState.UNAVAILABLE)
                             else evidence.captured_at), "quota",
            ))

    # Only normalized account fields reach `pending_obs`.
    for peer, account in accounts.items():
        if account.warning:
            warnings.append(f"{peer}: account_probe: {account.warning}")
        stamp = epoch_to_iso(account.observed_at)
        # The account scope lets a reader skip another account's row (#822).
        payload = {**account.payload, "account_scope": (account_scopes or {}).get(ALIASES.get(peer, peer))}
        pending_obs.append((peer, None, account.source_tag, account.state, payload, stamp, stamp, "account"))

    today = utc_now_iso()[:10]
    checks: dict[str, str] = {}
    check_dates: dict[str, str] = {}
    reasons: set[str] = set()

    sanitized_unknown_pools: list[str] = []
    for kind, spec in SPECS.items():
        if (check := spec.quota_pool_check) is None:
            continue
        pool_reason = f"{kind}: unknown_pool"
        if kind in probed_versions and pool_check_ok.get(kind):
            check_dates[check] = today
            if pools := unknown_pools.get(kind):
                checks[check] = "drift"
                reasons.add(pool_reason)
                cleaned = [re.sub(r"[^\w\-\:\.]", "", p).strip() for p in pools]
                sanitized_unknown_pools.extend(sorted({pool for pool in cleaned if pool})[:5])
            else:
                checks[check] = "ok"
        elif prior_checks.get(check) == "drift":
            checks[check] = "drift"
            check_dates[check] = prior_check_dates.get(check, today)
            sanitized_unknown_pools.extend(prior_unknown_pools[:5])
            if pool_reason in prior_reasons:
                reasons.add(pool_reason)
        else:
            checks[check] = prior_checks.get(check, "unknown")
            if check in prior_check_dates:
                check_dates[check] = prior_check_dates[check]

    ver_targets = [("ag", "ag_version", "agy"), ("cc", "cc_version", "claude"), ("cx", "cx_version", "codex-cli")]
    for p_kind, chk_key, obs_key in ver_targets:
        version_reason = f"{p_kind}: version_drift"
        v_val = probed_versions.get(p_kind)
        if v_val is not None:
            expected = observed_versions.get(p_kind) or observed_versions.get(obs_key)
            check_dates[chk_key] = today
            if not expected:
                checks[chk_key] = "unknown"
            elif v_val != expected:
                checks[chk_key] = "drift"
                reasons.add(version_reason)
            else:
                checks[chk_key] = "ok"
        elif p_kind in probed_versions:
            checks[chk_key] = "unknown"
        else:
            checks[chk_key] = prior_checks.get(chk_key, "unknown")
            if chk_key in prior_check_dates:
                check_dates[chk_key] = prior_check_dates[chk_key]
            if checks[chk_key] == "drift" and version_reason in prior_reasons:
                reasons.add(version_reason)

    if reasons:
        report_status = "needs_recheck"
    elif any(v == "ok" for v in checks.values()):
        report_status = "ok"
    else:
        report_status = "unverified"

    ok_dates = [check_dates[k] for k, v in checks.items() if v == "ok" and k in check_dates]
    report_checked_at: str | None = max(ok_dates) if ok_dates else (today if report_status == "ok" else None)

    facts_report = {
        "status": report_status,
        "reasons": sorted(reasons),
        "checks": checks,
        "check_dates": check_dates,
        "unknown_pools": sanitized_unknown_pools,
        "checked_at": report_checked_at,
    }

    captures: dict[str, list[Observation]] = {}
    observations_to_write: list[Observation] = []
    for peer_id, pool_ref, src, st, pld, obs_at, cap_at, kind_name in pending_obs:
        _check_cancelled(cancellation)
        if kind_name == "quota":
            pld["facts_report"] = facts_report
        obs = Observation(
            observation_id=uuid.uuid4().hex,
            subject_ref=peer_id,
            kind=kind_name,
            resource_pool_ref=pool_ref,
            source=src,
            state=st,
            payload=pld,
            observed_at=obs_at,
            captured_at=cap_at,
        )
        captures.setdefault(pld.get("quota_capture_id", obs.observation_id), []).append(obs)
        observations_to_write.append(obs)

    for observations in captures.values():
        _check_cancelled(cancellation)
        if len(observations) == 1:
            store.persist(observations[0])
        else:
            # Publish complete captures in one transaction so a partial write cannot gate dispatch.
            with store.write_tx() as conn:
                for obs in observations:
                    store.append(conn, obs)

    written = [obs.model_dump(mode="json") for obs in observations_to_write]
    return {"schema_version": "1.0", "status": "PARTIAL" if any(o["state"] == "ERROR" and o["kind"] != "account" for o in written) else "OK",  # account evidence never degrades quota status
            "observations": written, "warnings": warnings}
