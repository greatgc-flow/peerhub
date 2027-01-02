"""Shared command resolution, probe lifecycle, parsing and evidence helpers."""
import json
import math
import os
import subprocess
from contextlib import contextmanager, suppress
from dataclasses import dataclass
from datetime import timedelta, timezone, tzinfo
from decimal import Decimal, InvalidOperation
from pathlib import Path
from shutil import which
from threading import Event, Lock, local
from time import monotonic, sleep
from typing import Any, Generator, Mapping, Optional, Sequence, TypeGuard, cast
from weakref import WeakKeyDictionary
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

import peerhub.extensions.win_job as win_job
from peerhub.extensions.binary_resolution import CLAUDE_CMD, CODEX_CMD
from peerhub.extensions.process_tree import kill_process_tree
from peerhub.extensions.observation_model import EvidenceState, NOT_REPORTED_REASON
from peerhub.extensions.quota_types import (
    EvidenceRef,
    EvidenceValue,
    IdSource,
    UsageMeasurement,
    UsageObserved,
)


def usage_fractions(used_percent: str | int | float | Decimal) -> tuple[float, float] | None:
    """Convert used and remaining independently so a tiny reserve survives."""
    try:
        percent = Decimal(str(used_percent))
    except InvalidOperation:
        return None
    if not percent.is_finite() or not 0 <= percent <= 100:
        return None
    return float(percent / 100), float((100 - percent) / 100)


def resolve_sys_dir(sys_dir: Optional[Path] = None) -> Path:
    """Resolve the _sys directory from explicit parameter, env var, or workspace-relative default.

    No hard-coded drive letters or Engram-specific paths.
    """
    if sys_dir is not None:
        return sys_dir

    env_sys = os.environ.get("PEERHUB_SYS_DIR")
    if env_sys:
        p = Path(env_sys)
        if p.exists() and p.is_dir():
            return p

    return Path.cwd() / "_sys"


def resolve_workspace_root(sys_dir: Path) -> Path:
    """Derive workspace root from _sys dir (parent of _sys)."""
    return sys_dir.parent


def _real_binary(peer: str, sys_dir: Optional[Path] = None) -> Optional[str]:
    names = {"ag": ("agy.exe", "agy"), "cc": (CLAUDE_CMD, "claude"), "cx": (CODEX_CMD, "codex")}
    if peer not in names:
        return None
    override_key = f"PEERHUB_{peer.upper()}_BINARY"
    override = os.environ.get(override_key)
    if override is not None:
        cand = Path(override)
        if not override or not cand.is_file():
            raise FileNotFoundError(f"{override_key} points to a missing file: {override!r}")
        cand = cand.absolute()  # `./codex` would print as `codex`, a PATH lookup
    else:
        npm = os.environ.get("PEERHUB_NPM_GLOBAL_DIR")
        configured = Path(npm) / names[peer][0] if npm and peer in ("cc", "cx") else None
        discovered = str(configured) if configured and configured.is_file() else next(
            (found for name in names[peer] if (found := which(name))), None)
        if discovered is None:
            return None
        cand = Path(discovered)
    resolved = cand.resolve()
    cli_dir = (resolve_sys_dir(sys_dir) / "cli").resolve()
    if resolved == cli_dir or cli_dir in resolved.parents:
        raise RuntimeError(f"refusing wrapper binary for {peer}: {resolved}")
    return str(cand.absolute())  # keep literal paths: resolved junction targets may contain cmd.exe metacharacters


def real_command(peer: str, sys_dir: Optional[Path] = None) -> Optional[list[str]]:
    raw_bin = _real_binary(peer, sys_dir)
    if not raw_bin:
        return None
    cand = Path(raw_bin)
    from peerhub.extensions.binary_resolution import resolve_direct_binary
    if peer in ("cc", "cx"):
        if cand.suffix.lower() == ".cmd":
            result = resolve_direct_binary(cand)
            if result is not None:
                return result
        return [raw_bin]
    return [raw_bin]


def launch_args(peer: str) -> list[str]:
    """The provider's launch arguments (R-cli-no-self-update), placed right after the binary."""
    from peerhub.extensions.adapters import SPECS

    return SPECS[peer].launch_prefix(Path.cwd())


def launch_command(peer: str, sys_dir: Optional[Path] = None) -> Optional[list[str]]:
    """`real_command` plus the launch arguments. Every probe or catalog read of a peer CLI starts from this (or composes
    `real_command` with `launch_args` and `launch_env`); `peerhub update` keeps the plain `real_command`."""
    command = real_command(peer, sys_dir)
    return None if command is None else [*command, *launch_args(peer)]


def launch_env(peer: str, env: Optional[Mapping[str, str]] = None) -> dict[str, str]:
    """The environment of a launch of the peer CLI: `env` (default: this process's) with its self-update switch set."""
    from peerhub.extensions.adapters import SPECS, launch_environment

    return launch_environment(SPECS[peer], os.environ if env is None else env)


PROBE_TREE_KILL_TIMEOUT_SECONDS = .25
PROBE_EXIT_WAIT_SECONDS = .25
_POPEN_TYPE = subprocess.Popen


class ProbeTreeExitUnconfirmed(OSError):
    """The owner could not confirm that a strict probe tree exited."""


class ProbeTokenUse:
    """Latch the first parsed token violation for the lifetime of a watch."""

    def __init__(self) -> None:
        self._reported = Event()
        self._lock = Lock()
        self.command: str | None = None
        self._write_failures: set[str] = set()

    def report(self, command: str) -> None:
        with self._lock:
            if self.command is None:
                self.command = command
                self._reported.set()

    def wait(self, seconds: float) -> None:
        self._reported.wait(seconds)

    def write_failed(self, exc: Exception) -> None:
        with self._lock:
            self._write_failures.add(type(exc).__name__)

    def failures(self) -> list[str]:
        with self._lock:
            return sorted(self._write_failures)


class ProbeInterrupted(OSError):
    """The collection prevented or terminated this probe."""


class ProbeCancellation:
    """Own the subprocesses of one cancellable collection, including account probes."""

    def __init__(self, token_use: ProbeTokenUse | None = None, *, stop_on_token_use: bool = False) -> None:
        self.token_use = token_use
        self._stop_on_token_use = stop_on_token_use
        self._stopped = Event()
        self._lock = Lock()
        self._closed = False
        self._processes: dict[subprocess.Popen[str], win_job.Job | None] = {}
        self._probe = local()
        self._running_probes: dict[subprocess.Popen[str], Event] = {}
        self._strict_trees: set[subprocess.Popen[str]] = set()
        self._tree_exits: WeakKeyDictionary[subprocess.Popen[str], bool] = WeakKeyDictionary()
        self._warnings: list[str] = []

    def cancelled(self) -> bool:
        return self._stopped.is_set()

    @contextmanager
    def probe(self) -> Generator[None]:
        if self.cancelled():
            raise ProbeInterrupted("quota collection cancelled")
        marker = self._probe.interrupted = Event()
        try:
            yield
        finally:
            del self._probe.interrupted
            if marker.is_set():
                raise ProbeInterrupted("quota collection cancelled")

    def interrupted(self) -> bool:
        marker = getattr(self._probe, "interrupted", None)
        return marker.is_set() if marker is not None else self.cancelled()

    def _reject_spawn(self) -> None:
        if (marker := getattr(self._probe, "interrupted", None)) is not None:
            marker.set()
        raise ProbeInterrupted("quota collection cancelled")

    def take_warnings(self) -> list[str]:
        with self._lock:
            warnings, self._warnings = self._warnings, []
            return warnings

    def spawn(self, command: Sequence[str], *, require_tree: bool = False, **options: Any) -> subprocess.Popen[str]:
        with self._lock:
            if self._closed or self.cancelled() or self._token_stop():
                self._reject_spawn()
            if os.name == "nt":
                try:
                    proc = self._spawn_windows(command, options, require_tree=require_tree)
                    if require_tree and self._processes[proc] is not None:
                        self._strict_trees.add(proc)
                except win_job.ProbeResumeError as exc:
                    self._warnings.append(str(exc))
                    raise
            else:
                options["start_new_session"] = True
                proc = subprocess.Popen(command, **options)
                self._processes[proc] = None
                if require_tree and is_native_probe(proc):
                    self._strict_trees.add(proc)
            if (marker := getattr(self._probe, "interrupted", None)) is not None:
                self._running_probes[proc] = marker
            return proc

    def _spawn_windows(self, command: Sequence[str], options: dict[str, Any], *,
                       require_tree: bool = False) -> subprocess.Popen[str]:
        resume = win_job.resolve_resume_process()
        no_window: int = getattr(subprocess, "CREATE_NO_WINDOW")
        options["creationflags"] = options.get("creationflags", 0) | no_window | win_job.CREATE_SUSPENDED
        options["start_new_session"] = False
        proc: subprocess.Popen[str] = subprocess.Popen(command, **options)
        job = None
        try:
            # A substituted launcher can return a process double that was never suspended.
            if not is_native_probe(proc) and not hasattr(proc, "_handle"):
                self._processes[proc] = None
                return proc
            try:
                handle = int(getattr(proc, "_handle"))
            except (AttributeError, TypeError, ValueError, OverflowError):
                handle = 0
            if not handle:
                raise win_job.ProbeResumeError("NtResumeProcess could not access the probe process handle")
            try:
                job = win_job.Job(handle)
            except OSError as exc:
                if require_tree:
                    raise win_job.ProbeResumeError("Windows probe job assignment failed") from exc
                self._warnings.append(f"Windows quota probe has no tree containment ({exc})")
            if self.cancelled() or self._token_stop():
                self._reject_spawn()
            resume(handle)
            self._processes[proc] = job
            return proc
        except BaseException:
            try:
                if require_tree:
                    try:
                        if job is not None:
                            exited = self._finish_strict_job(proc, job)
                        else:  # Job setup failed before resume, so only the suspended process can exist.
                            with suppress(OSError):
                                proc.kill()
                            proc.wait(timeout=PROBE_EXIT_WAIT_SECONDS)
                            exited = True
                    except Exception as exc:
                        raise ProbeTreeExitUnconfirmed("Windows probe tree exit could not be confirmed") from exc
                    if not exited:
                        raise ProbeTreeExitUnconfirmed("Windows probe tree exit could not be confirmed")
                else:
                    with suppress(Exception):
                        proc.kill()
                    if job is not None:
                        job.terminate_and_close()
                    with suppress(Exception):
                        proc.wait(timeout=PROBE_EXIT_WAIT_SECONDS)
            finally:
                for pipe in (proc.stdin, proc.stdout, proc.stderr):
                    if pipe is not None:
                        with suppress(Exception):
                            pipe.close()
            raise

    def _token_stop(self) -> bool:
        return self._stop_on_token_use and self.token_use is not None and self.token_use.command is not None

    @staticmethod
    def _terminate(proc: subprocess.Popen[str], job: win_job.Job | None, *,
                   confirm_group: bool = False) -> bool | None:
        if os.name == "nt":
            with suppress(Exception):
                if job is not None:
                    job.terminate_and_close()
                elif proc.poll() is None:
                    proc.kill()
                else:
                    return None
            with suppress(Exception):
                proc.wait(timeout=PROBE_EXIT_WAIT_SECONDS)
            return None
        import psutil

        # An exited leader can leave children in its group. poll() reaps it, so a live process under its pid is
        # someone else's: the id was reused and the group is not ours to signal.
        poll = getattr(proc, "poll", None)
        if not callable(poll) or (poll() is not None and psutil.pid_exists(proc.pid)):
            return False if confirm_group else None
        deadline = monotonic() + PROBE_EXIT_WAIT_SECONDS
        try:
            if not kill_process_tree(proc, timeout=PROBE_TREE_KILL_TIMEOUT_SECONDS):
                with suppress(OSError):
                    proc.kill()
        finally:
            with suppress(AttributeError, OSError, subprocess.TimeoutExpired):
                proc.wait(timeout=max(0.0, deadline - monotonic()) if confirm_group else PROBE_EXIT_WAIT_SECONDS)
        if not confirm_group:
            return None
        while True:
            try:
                os.killpg(proc.pid, 0)
            except ProcessLookupError:
                return True
            except OSError:
                return False
            remaining = deadline - monotonic()
            if remaining <= 0:
                return False
            sleep(min(.01, remaining))

    @staticmethod
    def _finish_strict_job(proc: subprocess.Popen[str], job: win_job.Job) -> bool:
        deadline = monotonic() + PROBE_EXIT_WAIT_SECONDS
        try:
            if job.active():
                job.terminate()
            while job.active():
                remaining = deadline - monotonic()
                if remaining <= 0:
                    return False
                sleep(min(.01, remaining))
            proc.wait(timeout=max(0.0, deadline - monotonic()))
            return True
        except (OSError, subprocess.TimeoutExpired):
            return False
        finally:
            job.close()  # Kill-on-close remains in force if confirmation failed.

    def _finish(self, proc: subprocess.Popen[str]) -> bool | None:
        self._running_probes.pop(proc, None)
        if proc in self._processes:
            if proc in self._strict_trees:
                self._tree_exits[proc] = False
            job = self._processes.pop(proc)
            if proc in self._strict_trees:
                self._strict_trees.remove(proc)
                if job is not None:
                    self._tree_exits[proc] = self._finish_strict_job(proc, job)
                else:
                    self._tree_exits[proc] = self._terminate(proc, None, confirm_group=True) is True
            else:
                self._terminate(proc, job)
        return self._tree_exits.get(proc)

    def finish(self, proc: subprocess.Popen[str]) -> bool | None:
        """Finish ownership and return exit evidence for a strict job or process group."""
        with self._lock:
            return self._finish(proc)

    def stop(self) -> None:
        self._stopped.set()
        self.close()

    def close(self) -> None:
        with self._lock:
            self._closed = True
            while self._processes:
                proc = next(iter(self._processes))
                # An exit already visible before cancellation belongs to the provider.
                if self.cancelled() and (marker := self._running_probes.get(proc)) is not None and proc.poll() is None:
                    marker.set()
                self._finish(proc)


_synchronous_probe_owners: dict[subprocess.Popen[str], ProbeCancellation] = {}


def is_native_probe(proc: object) -> bool:
    return isinstance(proc, _POPEN_TYPE)


_PEER_MARKERS = {"PEERHUB_PEER", "PEERHUB_STREAM"}  # #514: a probe is not a peer process


def _probe_options(options: dict[str, Any]) -> dict[str, Any]:
    env: object = options.get("env")
    source: Mapping[str, str] = cast("dict[str, str]", env) if isinstance(env, dict) else os.environ
    return {"encoding": "utf-8", "errors": "replace", **options,  # the CLIs write UTF-8, whatever the host code page
            "env": {k: v for k, v in source.items() if k.upper() not in _PEER_MARKERS}}


def spawn_probe(cancellation: ProbeCancellation | None, command: Sequence[str], *, require_tree: bool = False,
                **options: Any) -> subprocess.Popen[str]:
    options = _probe_options(options)
    if cancellation is not None:
        return cancellation.spawn(command, **({"require_tree": True} if require_tree else {}), **options)
    if os.name == "nt" or require_tree:
        owner = ProbeCancellation()
        proc = owner.spawn(command, require_tree=require_tree, **options)
        _synchronous_probe_owners[proc] = owner
        return proc
    return subprocess.Popen(command, **options)


def run_text_probe(command: Sequence[str], *, timeout: float, cancellation: ProbeCancellation | None,
                   **options: Any) -> subprocess.CompletedProcess[str]:
    options = _probe_options(options)
    if cancellation is not None:
        return _run_owned_text_probe(cancellation, command, timeout, options)
    if os.name != "nt":
        return subprocess.run(command, capture_output=True, text=True, timeout=timeout, check=False, **options)
    # #1201: a private kill-on-close job ends the whole tree when the probe returns, so a provider
    # self-updater the CLI spawned in the background (agy) cannot outlive a single-peer refresh.
    owner = ProbeCancellation()
    try:
        return _run_owned_text_probe(owner, command, timeout, options)
    finally:
        owner.close()


def _run_owned_text_probe(cancellation: ProbeCancellation, command: Sequence[str], timeout: float,
                          options: dict[str, Any]) -> subprocess.CompletedProcess[str]:
    options.setdefault("stdin", subprocess.DEVNULL)
    proc = cancellation.spawn(command, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, **options)
    try:
        stdout, stderr = proc.communicate(timeout=timeout)
        return subprocess.CompletedProcess(command, proc.returncode, stdout, stderr)
    finally:
        cancellation.finish(proc)
        for pipe in (proc.stdout, proc.stderr):  # a timed-out probe leaves them open
            if pipe is not None:
                with suppress(Exception):
                    pipe.close()


def finish_probe(proc: subprocess.Popen[str], cancellation: ProbeCancellation | None) -> bool | None:
    if cancellation is None:
        cancellation = _synchronous_probe_owners.pop(proc, None)
    if cancellation is None:
        _cleanup_probe(proc)
        return None
    return cancellation.finish(proc)


def _cleanup_probe(proc: subprocess.Popen[str]) -> None:
    with suppress(Exception):  # best-effort cleanup preserves the probe result
        if os.name == "nt":
            if getattr(proc, "returncode", None) is None:
                proc.kill()
        else:
            kill_process_tree(proc)


def valid_fraction(value: object) -> TypeGuard[int | float]:
    return (isinstance(value, (int, float)) and not isinstance(value, bool)
            and 0.0 <= value <= 1.0 and math.isfinite(value))


class UnsupportedTimezoneError(ValueError):
    def __init__(self, tz_name: str) -> None:
        super().__init__(f"unsupported timezone: {tz_name}")
        self.tz_name = tz_name


class TimezoneDatabaseMissingError(RuntimeError):
    """IANA timezone data is unavailable; install the declared tzdata dependency."""


_KNOWN_TZ_ABBREVIATIONS: dict[str, timezone] = {
    "EDT": timezone(timedelta(hours=-4)),
    "EST": timezone(timedelta(hours=-5)),
    "CDT": timezone(timedelta(hours=-5)),
    "CST": timezone(timedelta(hours=-6)),
    "MDT": timezone(timedelta(hours=-6)),
    "MST": timezone(timedelta(hours=-7)),
    "PDT": timezone(timedelta(hours=-7)),
    "PST": timezone(timedelta(hours=-8)),
    "AKDT": timezone(timedelta(hours=-8)),
    "AKST": timezone(timedelta(hours=-9)),
    "HDT": timezone(timedelta(hours=-9)),
    "HST": timezone(timedelta(hours=-10)),
    "UTC": timezone.utc,
    "GMT": timezone.utc,
    "BST": timezone(timedelta(hours=1)),
    "CET": timezone(timedelta(hours=1)),
    "CEST": timezone(timedelta(hours=2)),
    "EET": timezone(timedelta(hours=2)),
    "EEST": timezone(timedelta(hours=3)),
    "WET": timezone.utc,
    "WEST": timezone(timedelta(hours=1)),
    "IST": timezone(timedelta(hours=5, minutes=30)),
    "KST": timezone(timedelta(hours=9)),
    "JST": timezone(timedelta(hours=9)),
    "HKT": timezone(timedelta(hours=8)),
    "SGT": timezone(timedelta(hours=8)),
    "AEST": timezone(timedelta(hours=10)),
    "AEDT": timezone(timedelta(hours=11)),
    "ACST": timezone(timedelta(hours=9, minutes=30)),
    "ACDT": timezone(timedelta(hours=10, minutes=30)),
    "AWST": timezone(timedelta(hours=8)),
    "NZST": timezone(timedelta(hours=12)),
    "NZDT": timezone(timedelta(hours=13)),
}


def resolve_explicit_tz(tz_name: Optional[str], default_tz: Optional[tzinfo]) -> Optional[tzinfo]:
    if not tz_name:
        return default_tz
    raw = tz_name.strip()
    upper = raw.upper()
    if upper in _KNOWN_TZ_ABBREVIATIONS:
        return _KNOWN_TZ_ABBREVIATIONS[upper]
    try:
        return ZoneInfo(raw)
    except ZoneInfoNotFoundError as exc:
        # A missing database and an unknown key both raise the same exception.
        # Probe a standard IANA key to distinguish the environment from the input.
        try:
            ZoneInfo("Etc/UTC")
        except ZoneInfoNotFoundError:
            raise TimezoneDatabaseMissingError("timezone_database_missing") from exc
        raise UnsupportedTimezoneError(raw) from exc
    except ValueError as exc:
        raise UnsupportedTimezoneError(raw) from exc


def _json_object(candidate: str) -> Optional[dict[str, Any]]:
    try:
        raw = json.loads(candidate)
    except (json.JSONDecodeError, ValueError):
        return None
    return cast(dict[str, Any], raw) if isinstance(raw, dict) else None


def json_object_from_output(text: str) -> Optional[dict[str, Any]]:
    """The JSON object in probe stdout: the whole text; else the last object written on one line; else the first
    pretty-printed one, from a line that starts with `{` to the next line that is `}`, unindented both. One forward
    pass, each line decoded alone and at most once more as part of a block."""
    whole = _json_object(text.strip())
    if whole is not None:
        return whole
    lines = text.split("\n")  # LF only (#373)
    one_line = before_block = pretty = None
    opened: Optional[int] = None
    for index, line in enumerate(lines):
        found = _json_object(line.strip())
        if found is not None:
            one_line = found
        elif line.startswith("{"):
            opened, before_block = index, one_line
        elif opened is not None and line.startswith("}") and line.rstrip() == "}":
            block = _json_object("\n".join(lines[opened:index + 1]))
            if block is not None:
                one_line = before_block  # a line inside the block is part of it, not a reply of its own
                pretty = block if pretty is None else pretty
            opened = None
    return one_line if one_line is not None else pretty


def fail_closed(
    ids: IdSource,
    instance_id: str,
    profile_id: str,
    state: EvidenceState,
    observed_at: int,
    freshness_ttl: int,
    peer: str = "cc",
    evidence_ref_override: Optional[str] = None,
    extra: Optional[dict[str, Any]] = None,
    source_tag_override: Optional[str] = None,
    *,
    captured_at: int | None = None,
) -> UsageObserved:
    if peer == "cx":
        source_tag = "codex_app_server"
        provider_id = "peerhub.telemetry.cx"
        evidence_ref = EvidenceRef("probe:cx:app-server")
    elif peer == "ag":
        source_tag = "agy_statusline"
        provider_id = "peerhub.telemetry.ag"
        evidence_ref = EvidenceRef("probe:ag:statusline")
    else:
        source_tag = "claude_cli_usage"
        provider_id = "peerhub.telemetry.cc"
        evidence_ref = EvidenceRef("probe:cc:usage")

    evidence = EvidenceValue[UsageMeasurement](
        state=state,
        source_tag=source_tag_override or source_tag,
        provider_id=provider_id,
        provider_version="1.0",
        observed_at=observed_at,
        captured_at=observed_at if captured_at is None else captured_at,
        freshness_ttl=freshness_ttl,
        evidence_ref=EvidenceRef(evidence_ref_override) if evidence_ref_override else evidence_ref,
        value=None,
    )
    return UsageObserved(
        observation_id=ids.new_id("usage-observation"),
        instance_id=instance_id,
        profile_id=profile_id,
        evidence=evidence,
        extra=dict(extra or {}),
    )


def absent_pool(ids: IdSource, instance_id: str, profile_id: str, peer: str, observed_at: int, freshness_ttl: int,
                 pool_scope: str, plan: str = "unknown") -> UsageObserved:
    return fail_closed(ids, instance_id, profile_id, EvidenceState.ABSENT, observed_at, freshness_ttl, peer=peer,
                        extra={"pool_scope": pool_scope, "reason": f"{NOT_REPORTED_REASON}; plan={plan}"})


# Account / login / plan probes (#329). Each reads one provider surface that spends no model turn and
# keeps ONLY normalized fields: nothing identifying (email, org, account id, token, raw text) is returned,
# so nothing identifying can be persisted. UNKNOWN = could not be determined; "n/a" = the provider does not expose it.
@dataclass(frozen=True)
class AccountObserved:
    evidence_ref: str
    state: EvidenceState
    source_tag: str
    observed_at: int
    payload: dict[str, Any]
    warning: Optional[str] = None


CLAUDE_ACCOUNT_REF = "probe:cc:auth-status"
CODEX_ACCOUNT_REF = "probe:cx:account-read"
AGY_ACCOUNT_REF = "probe:ag:credits"


ACCOUNT_REFS = {"cc": CLAUDE_ACCOUNT_REF, "cx": CODEX_ACCOUNT_REF, "ag": AGY_ACCOUNT_REF}


def account_payload(evidence_ref: str, *, logged_in: object, plan: Optional[str], plan_status: str, expires: Optional[int] = None,
                     expiry_status: str = "n/a", auth_method: Optional[str] = None,
                     endpoint_access: Optional[str] = None) -> dict[str, Any]:
    """The whole stored account fact. Nothing identity-derived exists in it (no email, org, id, hash or reference)."""
    return {"logged_in": logged_in, "plan": plan, "plan_status": plan_status, "login_token_expires_at": expires,
            "login_expiry_status": expiry_status, "auth_method": auth_method,
            "endpoint_access": endpoint_access, "evidence_ref": evidence_ref}


def account_failure(ref: str, source: str, observed_at: int, state: EvidenceState, reason: str,
                     warning: Optional[str] = None, evidence_ref: Optional[str] = None, error_type: Optional[str] = None) -> AccountObserved:
    payload: dict[str, Any] = {"condition": "account_probe_failed", "reason": reason, "evidence_ref": evidence_ref or ref}
    if error_type:
        payload["error_type"] = error_type
    return AccountObserved(ref, state, source, observed_at, payload, warning)
