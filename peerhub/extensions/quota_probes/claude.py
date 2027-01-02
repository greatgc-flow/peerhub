"""Claude usage and account probes."""
import logging
import math
import re
import subprocess
import sys
import time
from collections.abc import Generator
from contextlib import contextmanager, suppress
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from functools import cached_property
from pathlib import Path
from tempfile import TemporaryDirectory, gettempdir
from threading import Condition
from typing import Any, Callable, Optional, Sequence, TypedDict

from peerhub.core.peer_kinds import quota_account_scope, quota_config_path
from peerhub.core.quota_policy import CLAUDE_USAGE_DEFAULT_TIMEOUT_SECONDS, WHOLE_PERCENT_STEP
from peerhub.core.temp_names import windows_known_folder
from peerhub.extensions.observation_model import EvidenceState, account_text, valid_epoch_seconds
from peerhub.extensions.quota_types import (
    PROBE_FAILURE_CALLERS,
    PROBE_FAILURE_MAX_TIMING_MS,
    EvidenceRef,
    EvidenceValue,
    IdSource,
    UsageMeasurement,
    UsageObserved,
    normalize_probe_failure,
)

from . import common
from .common import (
    AccountObserved, ProbeCancellation, ProbeInterrupted, ProbeTreeExitUnconfirmed, TimezoneDatabaseMissingError,
    UnsupportedTimezoneError,
)


# P4: pools each peer's profiles declare; a complete, successfully parsed report that omits one records it ABSENT.
# Callers may inject the profile-derived list (configured_pools); the probes import no profile code.
_CC_CONFIGURED_POOLS = ("C-5H", "C-7D", "F-7D")


_CLAUDE_USAGE_SECTIONS = {
    "current session": ("C-5H", 5.0),
    "current week (all models)": ("C-7D", 168.0),
    "current week (fable)": ("F-7D", 168.0),
}

_MONTHS = {
    "jan": 1, "feb": 2, "mar": 3, "apr": 4, "may": 5, "jun": 6,
    "jul": 7, "aug": 8, "sep": 9, "sept": 9, "oct": 10, "nov": 11, "dec": 12,
}

class ClaudeQuotaDict(TypedDict):
    label: str
    used_frac: float
    remaining_frac: float
    reset_at: datetime
    window_hours: float
    remaining_step: float | None


def _parse_claude_usage_reset(text: str, now: Optional[datetime] = None) -> Optional[datetime]:
    if not text.strip():
        return None
    now = now or datetime.now().astimezone()
    value = text.strip()
    tz_name = None
    m_tz = re.search(r"\(([^)]+)\)\s*$", value)
    if m_tz:
        tz_name = m_tz.group(1).strip()
        value = value[:m_tz.start()].strip()
    tz = common.resolve_explicit_tz(tz_name, now.tzinfo)

    m_date = re.match(
        r"^(?:(?P<mon>[A-Za-z]+)\s+(?P<day>\d{1,2}),\s*(?:(?P<year>\d{4}),\s*)?)?"
        r"(?P<hour>\d{1,2})(?::(?P<minute>\d{2}))?\s*(?P<ampm>[ap]m)$",
        value,
        re.IGNORECASE,
    )
    if not m_date:
        return None
    mon_text = m_date.group("mon")
    year_text = m_date.group("year")
    now_in_tz = now.astimezone(tz)
    year = int(year_text) if year_text is not None else now_in_tz.year
    if mon_text:
        month = _MONTHS.get(mon_text.lower())
        day = int(m_date.group("day"))
    else:
        month = now_in_tz.month
        day = now_in_tz.day
    if not month:
        return None
    hour = int(m_date.group("hour"))
    minute = int(m_date.group("minute") or 0)
    ampm = m_date.group("ampm").lower()
    if hour == 12:
        hour = 0
    if ampm == "pm":
        hour += 12
    try:
        dt = datetime(year, month, day, hour, minute, tzinfo=tz)
    except ValueError:
        return None
    if mon_text and year_text is None and dt < now_in_tz - timedelta(days=30):
        try:
            dt = datetime(year + 1, month, day, hour, minute, tzinfo=tz)
        except ValueError:
            pass
    elif not mon_text and dt < now_in_tz:
        dt = dt + timedelta(days=1)
    return dt

def _claude_usage_emit(section: str, used_pct: str | float, reset_text: str, now: Optional[datetime] = None) -> Optional[ClaudeQuotaDict]:
    key = str(section or "").strip().lower()
    spec = _CLAUDE_USAGE_SECTIONS.get(key)
    if not spec:
        return None
    reset_at = _parse_claude_usage_reset(reset_text, now=now)
    if reset_at is None:
        return None
    fractions = common.usage_fractions(used_pct)
    if fractions is None:
        return None
    used_frac, remaining_frac = fractions
    label, window_hours = spec
    return {
        "label": label,
        "used_frac": used_frac,
        "remaining_frac": remaining_frac,
        "reset_at": reset_at,
        "window_hours": window_hours,
        "remaining_step": WHOLE_PERCENT_STEP if isinstance(used_pct, str) and used_pct.isdecimal() else None,
    }

# The line grammar matters: a percentage or reset after an unfamiliar heading
# must never complete the previous known section.
# claude 2.1.346 adds segments such as "· day 4 of 7" between "used" and "resets"; they are skipped.
_INLINE_USAGE = re.compile(
    r"([^:]+):\s*([^\s%]+)%\s+used(?:\s*[,·|]\s*(?!resets?\b)[^,·|]+)*(?:\s*[,·|]\s*|\s+)resets?\s+(.+)", re.I)
_USAGE_BAR = re.compile(r"^(?:\[[=#. █▉▊▋▌▍▎▏░▒▓━─■□\-]+\]|[█▉▊▋▌▍▎▏░▒▓━─■□]+)\s*")
_PERCENT_USED = re.compile(r"([^\s%]+)%\s+used", re.I)
_RESET_LINE = re.compile(r"resets?\s+(.+)", re.I)
_USAGE_CHROME = re.compile(r"usage|settings:\s+status\s+config\s+usage|esc to (?:cancel|close)"
                           r"|you are currently using your \w+ to power your claude code usage", re.I)
# claude 2.1.33x: the windows end where the usage-contributions tips begin; tips and sign-in warnings are not windows.
_USAGE_TIPS = re.compile(r"what's contributing to your usage\??", re.I)


def _parse_claude_usage(
    text: str, now: datetime,
) -> tuple[list[ClaudeQuotaDict], bool, TimezoneDatabaseMissingError | UnsupportedTimezoneError | None]:
    rows: list[ClaudeQuotaDict] = []
    complete = True
    timezone_error = None
    section = pct = None

    def emit(label: str, used: str, reset: str) -> None:
        nonlocal complete, timezone_error
        try:
            row = _claude_usage_emit(label, used, reset, now=now)
        except (TimezoneDatabaseMissingError, UnsupportedTimezoneError) as exc:
            timezone_error = exc
            row = None
        if row is None:
            complete = False
        else:
            rows.append(row)

    for raw_line in text.splitlines():
        line = raw_line.strip()
        if not line or _USAGE_CHROME.fullmatch(line):
            continue
        if _USAGE_TIPS.fullmatch(line):
            break
        heading = line.removesuffix(":").strip().casefold()
        inline = _INLINE_USAGE.fullmatch(line)
        percent = _PERCENT_USED.fullmatch(_USAGE_BAR.sub("", line, count=1))
        reset = _RESET_LINE.fullmatch(line)
        if section is not None and pct is None and percent:
            pct = percent[1]
            continue
        if section is not None and pct is not None and reset:
            emit(section, pct, reset[1])
            section = pct = None
            continue
        if section is not None:
            complete = False
            section = pct = None
        if inline and (label := inline[1].strip().casefold()) in _CLAUDE_USAGE_SECTIONS:
            emit(label, inline[2], inline[3])
        elif heading in _CLAUDE_USAGE_SECTIONS:
            section = heading
        else:
            complete = False
    return rows, complete and section is None, timezone_error


_SCRATCH_CLEANUP_FAILED = "claude_probe_scratch_cleanup_failed"


def _system_temp_parent() -> Path:
    if sys.platform != "win32":
        return Path("/tmp")
    # FOLDERID_LocalAppData with KF_FLAG_DONT_VERIFY.
    appdata = windows_known_folder("f1b32785-6fba-4fcf-9d55-7b8e7f157091", flags=0x4000)
    if appdata is None:
        raise OSError("Claude probe system temp parent is unavailable")
    return appdata / "Temp"


def _diagnostic_ms(seconds: float) -> int:
    return round(min(PROBE_FAILURE_MAX_TIMING_MS / 1000, max(0.0, seconds)) * 1000)


def _check_cancelled(cancellation: ProbeCancellation | None) -> None:
    if cancellation is not None and cancellation.cancelled():
        raise ProbeInterrupted("quota collection cancelled")


@dataclass
class _ClaudeProbeAttempt:
    started: float
    phase: str = "launcher"
    detail: str | None = None
    response_budget: float | None = None

    def check_prelaunch_cancellation(self, cancellation: ProbeCancellation | None) -> None:
        # Before spawn there is no process registered with the owner's per-probe marker.
        if self.response_budget is None:
            _check_cancelled(cancellation)

    def failure(self, caller: str, elapsed: float, timeout: float, exc: Exception | None) -> dict[str, str | int]:
        fields: dict[str, object] = {
            "caller": caller if caller in PROBE_FAILURE_CALLERS else "other",
            "phase": self.phase,
            "elapsed_ms": _diagnostic_ms(elapsed),
            "timeout_ms": _diagnostic_ms(timeout),
            "detail": self.detail,
        }
        if self.response_budget is not None:
            fields["response_budget_ms"] = _diagnostic_ms(self.response_budget)
        if isinstance(exc, OSError):
            cause = exc.__cause__ if isinstance(exc.__cause__, OSError) else None
            for key in ("errno", "winerror"):
                value = getattr(exc, key, None)
                fields[key] = value if value is not None else getattr(cause, key, None)
        return normalize_probe_failure(fields)


class ClaudeProbeLauncher:
    """Keep one isolated directory alive across the calls in a Claude refresh."""

    def __init__(self, sys_dir: Path | None) -> None:
        self.sys_dir = common.resolve_sys_dir(sys_dir)
        self.workspace = common.resolve_workspace_root(self.sys_dir).resolve()
        self.env = common.launch_env("cc")
        root = self.env.get("PEERHUB_CLAUDE_CONFIG_DIR") or self.env.get("CLAUDE_CONFIG_DIR")
        self._login_path = quota_config_path("cc", self.env, workspace=self.workspace, probe=True)
        self._implicit_login = not root
        self._login_unresolved = bool(root) and self._login_path is None
        if root and self._login_path is not None:
            self.env["CLAUDE_CONFIG_DIR"] = str(self._login_path)
        self._directory: TemporaryDirectory[str] | None = None
        self._lock = Condition()
        self._active = 0
        self._finishing = 0
        self._closed = False
        self._cleanup_unconfirmed = False
        self._cleanup_failed = False

    def login_path_matches(self) -> bool:
        """An implicit login remains implicit, so Claude resolves its default on every launch."""
        if not self._implicit_login:
            return True
        try:
            return quota_config_path("cc", self.env, workspace=self.workspace, probe=True) == self._login_path
        except (OSError, RuntimeError, ValueError):
            return False

    def account_scope(self) -> str | None:
        """Read the identity used by this launch, including changes within a fixed config directory."""
        return (quota_account_scope("cc", config_root=self._login_path, env=self.env)
                if self._login_path is not None else None)

    @cached_property
    def command(self) -> list[str] | None:
        return common.launch_command("cc", self.sys_dir)

    def _cleanup(self) -> None:
        if not self._closed or self._active or self._cleanup_failed:
            return
        if not self._cleanup_unconfirmed and self._directory is not None:
            try:
                self._directory.cleanup()
            except OSError:
                pass
            else:
                self._directory = None
                return
        if self._cleanup_unconfirmed or self._directory is not None:
            self._cleanup_failed = True
            logging.getLogger(__name__).warning(_SCRATCH_CLEANUP_FAILED)

    def close(self) -> str | None:
        with self._lock:
            self._closed = True
            self._cleanup()
            return _SCRATCH_CLEANUP_FAILED if self._cleanup_unconfirmed or self._cleanup_failed else None

    def run_version(self, timeout: float, cancellation: ProbeCancellation | None) -> subprocess.CompletedProcess[str]:
        return self.run(["--setting-sources=", "--version"], timeout, cancellation)

    def _allocate_scratch(self, candidate: str | Path) -> TemporaryDirectory[str]:
        parent = Path(candidate).resolve()
        home = Path.home().resolve()
        if parent.is_relative_to(self.workspace) or any(
            (root / ".git").exists() or (root != home and (root / ".claude").exists())
            for root in (parent, *parent.parents)
        ):
            raise OSError("Claude probe scratch is inside project discovery")
        # Explicit cleanup restores read-only permissions and keeps the exit check in control of deletion.
        return TemporaryDirectory(prefix="peerhub-claude-probe-", dir=parent, delete=False)

    @contextmanager
    def _cwd(self, attempt: _ClaudeProbeAttempt) -> Generator[str, None, None]:
        attempt.phase = "launch_gate"
        with self._lock:
            attempt.phase = "scratch"
            if self._cleanup_unconfirmed:
                raise ProbeTreeExitUnconfirmed("Claude probe tree exit could not be confirmed")
            if self._closed:
                raise OSError("Claude probe launcher is closed")
            if self._directory is None:
                try:
                    self._directory = self._allocate_scratch(gettempdir())
                except (OSError, RuntimeError, ValueError) as caller_error:
                    try:
                        self._directory = self._allocate_scratch(_system_temp_parent())
                    except (OSError, RuntimeError, ValueError):
                        raise caller_error from None
            cwd = self._directory.name
            self._active += 1
        try:
            yield cwd
        finally:
            with self._lock:
                self._active -= 1
                self._cleanup()

    def run(self, args: list[str], timeout: float, cancellation: ProbeCancellation | None, *,
            attempt: _ClaudeProbeAttempt | None = None) -> subprocess.CompletedProcess[str]:
        attempt = attempt if attempt is not None else _ClaudeProbeAttempt(time.monotonic())
        deadline = attempt.started + timeout
        if self._login_unresolved:
            attempt.phase, attempt.detail = "login", "login_path_unresolved"
            raise OSError("Claude probe login path could not be resolved")
        command = self.command
        if not command:
            raise FileNotFoundError("Claude launcher unavailable")
        argv = [*command, *args]
        attempt.phase = "scratch"
        _check_cancelled(cancellation)
        if time.monotonic() >= deadline:
            raise subprocess.TimeoutExpired(argv, timeout)
        with self._cwd(attempt) as cwd:
            _check_cancelled(cancellation)
            if time.monotonic() >= deadline:
                raise subprocess.TimeoutExpired(argv, timeout)
            attempt.phase = "launch_gate"
            with self._lock:
                remaining = deadline - time.monotonic()
                attempt.phase = "companion_exit" if self._finishing or self._cleanup_unconfirmed else "launch_gate"
                while self._finishing and not self._cleanup_unconfirmed and remaining > 0:
                    _check_cancelled(cancellation)
                    self._lock.wait(remaining if cancellation is None else min(remaining, 0.1))
                    remaining = deadline - time.monotonic()
                _check_cancelled(cancellation)
                if self._cleanup_unconfirmed:
                    raise ProbeTreeExitUnconfirmed("Claude probe tree exit could not be confirmed")
                if remaining <= 0:
                    raise subprocess.TimeoutExpired(argv, timeout)
                if self._closed:
                    raise OSError("Claude probe launcher is closed")
                attempt.phase = "login"
                login_matches = self.login_path_matches()
                _check_cancelled(cancellation)
                if not login_matches:
                    attempt.detail = "login_path_changed"
                    raise OSError("Claude probe login path changed")
                attempt.phase = "scratch"
                if time.monotonic() >= deadline:
                    raise subprocess.TimeoutExpired(argv, timeout)
                attempt.phase = "spawn"
                try:
                    proc = common.spawn_probe(
                        cancellation, argv, cwd=cwd, env=self.env, require_tree=True,
                        stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                        text=True, errors="replace", start_new_session=sys.platform != "win32",
                    )
                except ProbeTreeExitUnconfirmed:
                    self._cleanup_unconfirmed = True
                    raise
            try:
                response_failed = True
                try:
                    remaining = deadline - time.monotonic()
                    attempt.response_budget = max(0.0, remaining)
                    if remaining <= 0:
                        raise subprocess.TimeoutExpired(argv, timeout)
                    attempt.phase = "response"
                    stdout, stderr = proc.communicate(timeout=remaining)
                    response_failed = False
                finally:
                    # Defer new launches while confirming exit without holding the lock over a process wait.
                    previous_phase, attempt.phase = attempt.phase, "tree_exit"
                    with self._lock:
                        self._finishing += 1
                    confirmed = False
                    try:
                        exited = common.finish_probe(proc, cancellation)
                        confirmed = exited is True or (exited is None and not common.is_native_probe(proc))
                    except Exception as exc:
                        if not response_failed:
                            raise ProbeTreeExitUnconfirmed("Claude probe tree exit could not be confirmed") from exc
                    finally:
                        with self._lock:
                            if not confirmed:
                                self._cleanup_unconfirmed = True
                            self._finishing -= 1
                            self._lock.notify_all()
                    if confirmed:
                        attempt.phase = previous_phase
                    elif not response_failed:
                        raise ProbeTreeExitUnconfirmed("Claude probe tree exit could not be confirmed")
                if not self.login_path_matches():
                    attempt.phase, attempt.detail = "login", "login_path_changed"
                    raise OSError("Claude probe login path changed")
                return subprocess.CompletedProcess(argv, getattr(proc, "returncode", -1), stdout, stderr)
            except subprocess.TimeoutExpired:
                if common.is_native_probe(proc):
                    with suppress(subprocess.TimeoutExpired, OSError):
                        proc.communicate(timeout=common.PROBE_EXIT_WAIT_SECONDS)
                raise
            finally:
                for name in ("stdout", "stderr"):
                    if (pipe := getattr(proc, name, None)) is not None:
                        with suppress(OSError):
                            pipe.close()


def restricted_version_launcher(peer: str, sys_dir: Path | None) -> ClaudeProbeLauncher | None:
    """Own a restricted launcher for a standalone version lookup when this provider requires it."""
    return ClaudeProbeLauncher(sys_dir) if peer == "cc" else None


def _settings_sources_rejected(result: subprocess.CompletedProcess[str]) -> bool:
    if not result.returncode:
        return False
    return any("setting-sources" in line and any(
        reason in line for reason in (
            "unknown", "unrecognized", "unexpected", "unsupported", "not supported", "invalid",
            "expected one argument", "argument missing", "requires an argument", "missing argument",
        )
    ) for line in f"{result.stderr or ''}\n{result.stdout or ''}".lower().splitlines())


def poll_claude_usage(
    ids: IdSource,
    instance_id: str,
    profile_id: str,
    clock: Optional[Callable[[], float]] = None,
    deadline_sec: float = CLAUDE_USAGE_DEFAULT_TIMEOUT_SECONDS,
    freshness_ttl: int = 60,
    sys_dir: Optional[Path] = None,
    configured_pools: Sequence[str] | None = None,
    cancellation: ProbeCancellation | None = None,
    launcher: ClaudeProbeLauncher | None = None,
    caller: str = "direct",
) -> Sequence[UsageObserved]:
    """Poll claude.cmd /usage and return observations for each quota pool.

    A fully parsed report supports ABSENT for an omitted declared pool.
    A partial report leaves its unmeasured declared pools UNKNOWN."""
    clock_fn = clock if clock else (lambda: datetime.now(timezone.utc).timestamp())
    observed_at = int(clock_fn())
    attempt = _ClaudeProbeAttempt(time.monotonic())

    def failure(reason: str, exc: Exception | None = None, *, state: EvidenceState = EvidenceState.ERROR) -> tuple[UsageObserved]:
        attempt.check_prelaunch_cancellation(cancellation)
        detail = attempt.failure(caller, time.monotonic() - attempt.started, deadline_sec, exc)
        return (common.fail_closed(ids, instance_id, profile_id, state, observed_at, freshness_ttl,
                                   captured_at=max(observed_at, int(clock_fn())),
                                   extra={"reason": reason, "probe_failure": detail}),)

    try:
        _check_cancelled(cancellation)
        probe = launcher if launcher is not None else ClaudeProbeLauncher(sys_dir)
        try:
            _check_cancelled(cancellation)
            command = probe.command
            _check_cancelled(cancellation)
            if not command:
                return (common.fail_closed(ids, instance_id, profile_id, EvidenceState.ABSENT, observed_at, freshness_ttl),)
            result = probe.run(["--setting-sources=", "--no-session-persistence", "/usage"], deadline_sec, cancellation,
                               attempt=attempt)
        finally:
            if launcher is None:
                probe.close()
    except ProbeTreeExitUnconfirmed as exc:
        if attempt.phase == "scratch":
            attempt.phase, attempt.detail = "companion_exit", "previous_tree_exit_unconfirmed"
        elif attempt.phase == "spawn":
            attempt.phase = "tree_exit"
        return failure("claude_usage_tree_exit_unconfirmed", exc)
    except subprocess.TimeoutExpired as exc:
        if attempt.phase == "tree_exit":
            return failure("claude_usage_tree_exit_unconfirmed", exc)
        return failure("claude_usage_timeout", exc)
    except ProbeInterrupted:
        raise
    except Exception as exc:
        return failure("claude_usage_spawn_failed", exc)

    attempt.phase = "parse"
    if _settings_sources_rejected(result):
        return failure("claude_usage_settings_unsupported")
    run_ok = result.returncode == 0
    text = "\n".join(str(part) for part in (result.stdout, result.stderr) if part)
    dt_now = datetime.fromtimestamp(observed_at, tz=timezone.utc).astimezone()
    quotas, complete, timezone_error = _parse_claude_usage(text, dt_now)
    if not quotas:  # A zone diagnostic describes a zero-row capture only. Parsed rows remain usable.
        if isinstance(timezone_error, TimezoneDatabaseMissingError):
            attempt.detail = "timezone_database_missing"
            return failure("timezone_database_missing", state=EvidenceState.UNAVAILABLE)
        if isinstance(timezone_error, UnsupportedTimezoneError):
            attempt.detail = "unsupported_timezone"
            return failure("unsupported_timezone", state=EvidenceState.UNAVAILABLE)
        return failure("claude_usage_unparseable")

    results: list[UsageObserved] = []
    captured_at = max(observed_at, int(clock_fn()))
    for q in quotas:
        reset_at_dt = q["reset_at"]
        reset_at_ts = int(reset_at_dt.timestamp())
        window_sec = int(float(q["window_hours"]) * 3600)
        window_started_at = reset_at_ts - window_sec

        measurement = UsageMeasurement(
            quota_pool_scope=q["label"],
            used_fraction=q["used_frac"],
            remaining_fraction=q["remaining_frac"],
            window_started_at=window_started_at,
            resets_at=reset_at_ts,
            remaining_step=q["remaining_step"],
        )

        evidence = EvidenceValue[UsageMeasurement](
            state=EvidenceState.MEASURED,
            source_tag="claude_cli_usage",
            provider_id="peerhub.telemetry.cc",
            provider_version="1.0",
            observed_at=observed_at,
            captured_at=captured_at,
            freshness_ttl=freshness_ttl,
            evidence_ref=EvidenceRef("probe:cc:usage"),
            value=measurement,
        )

        results.append(
            UsageObserved(
                observation_id=ids.new_id("usage-observation"),
                instance_id=instance_id,
                profile_id=profile_id,
                evidence=evidence,
                extra={"capture_complete": run_ok and complete},
            )
        )

    reported = {q["label"] for q in quotas}
    for pool_scope in (_CC_CONFIGURED_POOLS if configured_pools is None else configured_pools):
        if pool_scope in reported:
            continue
        if run_ok and complete:
            results.append(common.absent_pool(ids, instance_id, profile_id, "cc", captured_at, freshness_ttl, pool_scope))
        else:
            results.append(common.fail_closed(ids, instance_id, profile_id, EvidenceState.UNKNOWN, captured_at, freshness_ttl,
                                              extra={"pool_scope": pool_scope, "reason": "claude_usage_partial"}))

    return tuple(results)


def _login_expiry(value: object) -> Optional[int]:
    """Epoch seconds of the login-token expiry, or None unless it is a representable UTC instant (1970..9999)."""
    seconds = _login_expiry_seconds(value)
    return seconds if seconds is not None and valid_epoch_seconds(seconds) else None


def _login_expiry_seconds(value: object) -> Optional[int]:
    if isinstance(value, bool):
        return None
    if isinstance(value, int):  # bound the int before any float conversion: 10**309 does not fit a float
        if not 0 < value <= 10**18:
            return None
    if isinstance(value, (int, float)):
        if not math.isfinite(value) or value <= 0:
            return None
        scaled = value / 1000.0 if value > 1e12 else value  # epoch milliseconds
        return int(scaled) if scaled <= 1e18 else None
    if isinstance(value, str):
        text = value.strip()
        try:
            return _login_expiry_seconds(float(text))
        except ValueError:
            pass
        try:
            stamp = datetime.fromisoformat(text.replace("Z", "+00:00"))
            return int((stamp if stamp.tzinfo else stamp.replace(tzinfo=timezone.utc)).timestamp())
        except (ValueError, OverflowError, OSError):
            return None
    return None


def parse_claude_auth_status(text: str) -> Optional[dict[str, Any]]:
    """`claude auth status` JSON -> normalized payload, or None when it is not a JSON object."""
    env = common.json_object_from_output(text)
    if env is None:
        return None
    flag = env.get("loggedIn")
    logged_in: object = flag if isinstance(flag, bool) else "UNKNOWN"
    if logged_in is False:
        return common.account_payload(common.CLAUDE_ACCOUNT_REF, logged_in=False, plan=None, plan_status="n/a", expiry_status="n/a",
                                      auth_method=account_text(env.get("authMethod")))
    method, provider = account_text(env.get("authMethod")), account_text(env.get("apiProvider"))
    # API-key / Bedrock / Vertex style logins have no subscription plan or login-token expiry to expose: n/a, not "could not determine".
    subscription = (method is None or method.lower() == "claude.ai") and (provider is None or provider.lower() == "firstparty")
    plan = (account_text(env.get("subscriptionType")) or account_text(env.get("planTier"))) if subscription else None  # residue is ignored
    expires = _login_expiry(env.get("loginExpiresAt")) if subscription else None  # a missing expiry never means logged out
    return common.account_payload(common.CLAUDE_ACCOUNT_REF, logged_in=logged_in, plan=plan,
                                  plan_status="reported" if plan else "UNKNOWN" if subscription else "n/a",
                                  expires=expires, expiry_status="reported" if expires else "UNKNOWN" if subscription else "n/a",
                                  auth_method=method)


def poll_claude_account(*, clock: Optional[Callable[[], float]] = None, deadline_sec: float = 10.0,
                        sys_dir: Optional[Path] = None, cancellation: ProbeCancellation | None = None,
                        launcher: ClaudeProbeLauncher | None = None) -> AccountObserved:
    """`claude auth status` for the default account, with the quota probe's CLAUDE_CONFIG_DIR handling. No model turn."""
    started = time.monotonic()
    deadline = started + deadline_sec
    attempt = _ClaudeProbeAttempt(started)
    ref, source = common.CLAUDE_ACCOUNT_REF, "claude_auth_status"
    observed_at = int((clock if clock else (lambda: datetime.now(timezone.utc).timestamp()))())

    def failure(state: EvidenceState, reason: str) -> AccountObserved:
        attempt.check_prelaunch_cancellation(cancellation)
        return common.account_failure(ref, source, observed_at, state, reason)

    try:
        _check_cancelled(cancellation)
        if time.monotonic() >= deadline:
            return failure(EvidenceState.ERROR, "timeout")
        probe = launcher if launcher is not None else ClaudeProbeLauncher(sys_dir)
        try:
            _check_cancelled(cancellation)
            if time.monotonic() >= deadline:
                return failure(EvidenceState.ERROR, "timeout")
            command = probe.command
            _check_cancelled(cancellation)
            if time.monotonic() >= deadline:
                return failure(EvidenceState.ERROR, "timeout")
            if not command:
                return failure(EvidenceState.UNAVAILABLE, "cli_not_found")
            result = probe.run(["--setting-sources=", "auth", "status"], deadline_sec, cancellation, attempt=attempt)
            if _settings_sources_rejected(result):
                _check_cancelled(cancellation)
                if time.monotonic() >= deadline:
                    return failure(EvidenceState.ERROR, "timeout")
                attempt = _ClaudeProbeAttempt(started)
                result = probe.run(["auth", "status"], deadline_sec, cancellation, attempt=attempt)
        finally:
            if launcher is None:
                probe.close()
    except ProbeTreeExitUnconfirmed:
        return failure(EvidenceState.ERROR, "tree_exit_unconfirmed")
    except subprocess.TimeoutExpired:
        return failure(EvidenceState.ERROR, "timeout")
    except ProbeInterrupted:
        raise
    except Exception:
        return failure(EvidenceState.ERROR, "spawn_failed")
    payload = parse_claude_auth_status(result.stdout or "")  # Logged out can exit 1 with valid JSON.
    if payload is None:
        return failure(EvidenceState.ERROR, "unparseable")
    return AccountObserved(ref, EvidenceState.MEASURED, source, observed_at, payload)
