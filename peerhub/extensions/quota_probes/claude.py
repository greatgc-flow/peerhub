"""Claude usage and account probes."""
import hashlib
import math
import os
import re
import stat
import subprocess
import sys
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable, Mapping, Optional, Sequence, TypedDict

from peerhub.core.quota_policy import WHOLE_PERCENT_STEP
from peerhub.extensions.observation_model import EvidenceState, account_text, valid_epoch_seconds
from peerhub.extensions.quota_types import (
    EvidenceRef,
    EvidenceValue,
    IdSource,
    UsageMeasurement,
    UsageObserved,
)

from . import common
from .common import AccountObserved, ProbeCancellation, TimezoneDatabaseMissingError, UnsupportedTimezoneError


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
        r"^(?:(?P<mon>[A-Za-z]+)\s+(?P<day>\d{1,2}),\s*)?"
        r"(?P<hour>\d{1,2})(?::(?P<minute>\d{2}))?\s*(?P<ampm>[ap]m)$",
        value,
        re.IGNORECASE,
    )
    if not m_date:
        return None
    mon_text = m_date.group("mon")
    now_in_tz = now.astimezone(tz)
    if mon_text:
        month = _MONTHS.get(mon_text.lower())
        day = int(m_date.group("day"))
        year = now_in_tz.year
    else:
        year = now_in_tz.year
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
    if mon_text and dt < now_in_tz - timedelta(days=30):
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
_INLINE_USAGE = re.compile(r"([^:]+):\s*([^\s%]+)%\s+used(?:\s*[,·|]\s*|\s+)resets?\s+(.+)", re.I)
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


def claude_login_binding(env: Mapping[str, str]) -> str | None:
    """Fingerprint the local login file's metadata without opening it or exposing its path."""
    if any(value and name.upper().startswith(("ANTHROPIC_", "CLAUDE_CODE_USE_", "CLAUDE_CODE_OAUTH_"))
           for name, value in env.items()):
        return None
    try:
        root = Path(env["CLAUDE_CONFIG_DIR"]) if env.get("CLAUDE_CONFIG_DIR") else Path.home() / ".claude"
        if not root.is_absolute():  # Probe and model turns can run in different working directories.
            return None
        root = root.resolve(strict=True)
        login = (root / ".credentials.json").resolve(strict=True)
        info = login.stat()
        if not stat.S_ISREG(info.st_mode) or not info.st_ino:
            return None
    except (OSError, RuntimeError, ValueError):
        return None
    metadata = (os.path.normcase(str(root)), os.path.normcase(str(login)), info.st_dev, info.st_ino,
                info.st_size, info.st_mtime_ns, info.st_ctime_ns)
    return hashlib.sha256(repr(metadata).encode()).hexdigest()


def claude_quota_env(env: Mapping[str, str] | None = None) -> dict[str, str]:
    launched = common.launch_env("cc", env)
    if root := launched.get("PEERHUB_CLAUDE_CONFIG_DIR"):
        launched["CLAUDE_CONFIG_DIR"] = root
    return launched


def poll_claude_usage(
    ids: IdSource,
    instance_id: str,
    profile_id: str,
    clock: Optional[Callable[[], float]] = None,
    deadline_sec: float = 15.0,
    freshness_ttl: int = 60,
    sys_dir: Optional[Path] = None,
    configured_pools: Sequence[str] | None = None,
    cancellation: ProbeCancellation | None = None,
) -> Sequence[UsageObserved]:
    """Poll claude.cmd /usage and return observations for each quota pool.

    A fully parsed report supports ABSENT for an omitted declared pool.
    A partial report leaves its unmeasured declared pools UNKNOWN."""
    resolved_sys = common.resolve_sys_dir(sys_dir)
    workspace_root = common.resolve_workspace_root(resolved_sys)
    clock_fn = clock if clock else (lambda: datetime.now(timezone.utc).timestamp())
    observed_at = int(clock_fn())

    claude_cmd = common.launch_command("cc", resolved_sys)
    if not claude_cmd:
        return (common.fail_closed(ids, instance_id, profile_id, EvidenceState.ABSENT, observed_at, freshness_ttl),)

    env = claude_quota_env()
    login_binding = claude_login_binding(env)

    # Direct binary invocation (bypassing claude.cmd wrapper per pattern a)
    # avoids both cmd.exe '&' splitting and orphaned grandchild process leaks.
    proc = None
    try:
        proc = common.spawn_probe(
            cancellation,
            [*claude_cmd, "/usage"],
            cwd=str(workspace_root),
            env=env,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            errors="replace",
            start_new_session=sys.platform != "win32",
        )
        try:
            stdout, stderr = proc.communicate(timeout=deadline_sec)
            run_ok = getattr(proc, "returncode", None) == 0  # a failed/unfinished run may print partial usage
        except subprocess.TimeoutExpired:
            return (common.fail_closed(ids, instance_id, profile_id, EvidenceState.ERROR, observed_at, freshness_ttl,
                                       extra={"reason": "claude_usage_timeout"}),)
    except Exception as exc:
        return (common.fail_closed(ids, instance_id, profile_id, EvidenceState.ERROR, observed_at, freshness_ttl,
                                   extra={"reason": f"claude_usage_spawn_failed:{type(exc).__name__}"}),)
    finally:
        if proc is not None:
            common.finish_probe(proc, cancellation)

    text = "\n".join(str(part) for part in (stdout, stderr) if part)
    dt_now = datetime.fromtimestamp(observed_at, tz=timezone.utc).astimezone()
    quotas, complete, timezone_error = _parse_claude_usage(text, dt_now)
    if not quotas:
        if isinstance(timezone_error, TimezoneDatabaseMissingError):
            return (common.fail_closed(ids, instance_id, profile_id, EvidenceState.UNAVAILABLE, observed_at, freshness_ttl,
                                       extra={"reason": "timezone_database_missing"}),)
        if isinstance(timezone_error, UnsupportedTimezoneError):
            return (common.fail_closed(ids, instance_id, profile_id, EvidenceState.UNAVAILABLE, observed_at, freshness_ttl,
                                       extra={"reason": f"unsupported_timezone:{timezone_error.tz_name}"}),)
        return (common.fail_closed(ids, instance_id, profile_id, EvidenceState.ERROR, observed_at, freshness_ttl,
                                   extra={"reason": "claude_usage_unparseable"}),)

    results: list[UsageObserved] = []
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
            captured_at=observed_at,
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
            )
        )

    reported = {q["label"] for q in quotas}
    for pool_scope in (_CC_CONFIGURED_POOLS if configured_pools is None else configured_pools):
        if pool_scope in reported:
            continue
        if run_ok and complete:
            results.append(common.absent_pool(ids, instance_id, profile_id, "cc", observed_at, freshness_ttl, pool_scope))
        else:
            results.append(common.fail_closed(ids, instance_id, profile_id, EvidenceState.UNKNOWN, observed_at, freshness_ttl,
                                              extra={"pool_scope": pool_scope, "reason": "claude_usage_partial"}))

    if login_binding is not None and claude_login_binding(env) == login_binding:
        results = [replace(row, extra={**row.extra, "claude_login_binding": login_binding}) for row in results]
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
                        sys_dir: Optional[Path] = None, cancellation: ProbeCancellation | None = None) -> AccountObserved:
    """`claude auth status` for the default account, with the quota probe's CLAUDE_CONFIG_DIR handling. No model turn."""
    ref, source = common.CLAUDE_ACCOUNT_REF, "claude_auth_status"
    observed_at = int((clock if clock else (lambda: datetime.now(timezone.utc).timestamp()))())
    resolved_sys = common.resolve_sys_dir(sys_dir)
    command = common.launch_command("cc", resolved_sys)
    if not command:
        return common.account_failure(ref, source, observed_at, EvidenceState.UNAVAILABLE, "cli_not_found")
    env = claude_quota_env()
    proc = None
    try:
        proc = common.spawn_probe(cancellation, [*command, "auth", "status"], cwd=str(common.resolve_workspace_root(resolved_sys)), env=env,
                                stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
                                errors="replace", start_new_session=sys.platform != "win32")
        try:
            stdout, _stderr = proc.communicate(timeout=deadline_sec)  # a logged-out CLI exits 1 but still prints the JSON
        except subprocess.TimeoutExpired:
            return common.account_failure(ref, source, observed_at, EvidenceState.ERROR, "timeout")
    except Exception:
        return common.account_failure(ref, source, observed_at, EvidenceState.ERROR, "spawn_failed")
    finally:
        if proc is not None:
            common.finish_probe(proc, cancellation)
    payload = parse_claude_auth_status(str(stdout or ""))
    if payload is None:
        return common.account_failure(ref, source, observed_at, EvidenceState.ERROR, "unparseable")
    return AccountObserved(ref, EvidenceState.MEASURED, source, observed_at, payload)
