"""Antigravity stdin transport discovery and caching."""
from __future__ import annotations

import os
from dataclasses import dataclass
from typing import Any, Callable, Mapping

from peerhub._model_config import TRANSPORT_PROBE_SECONDS
from peerhub.core.load_limits import BUSY_PROBE_TIMEOUT_FACTOR, probe_timeout_factor
from peerhub.extensions.adapters import common
from peerhub.extensions.adapters.process import DEFAULT_MAX_BYTES, ProcessResult, SpawnFailure

AG_TRANSPORT_ENV = "PEERHUB_AG_TRANSPORT"
_AG_PROBE_TIMEOUT_S = TRANSPORT_PROBE_SECONDS


@dataclass(frozen=True)
class AgTransport:
    transport: str  # stream | argv | undetermined | invalid_config
    source: str  # env | help | timeout_fallback
    version: str | None
    error: str | None = None

    def metadata(self) -> dict[str, Any]:
        return {"ag_transport": self.transport, "ag_transport_source": self.source, "ag_cli_version": self.version}


class _HelpProbeFailure(ValueError):
    pass


class _HelpProbeTimeout(_HelpProbeFailure):
    pass


def _probe_help(base: list[str], env: Mapping[str, str], cwd: str, factor: float,
                renew: Callable[[], None] | None, probe: Callable[..., ProcessResult]) -> str:
    retry = True
    while True:
        if renew is not None:
            renew()
        timeout_s = _AG_PROBE_TIMEOUT_S * factor
        r = probe(base, ["--help"], env=env, cwd=cwd, timeout_s=timeout_s, max_bytes=DEFAULT_MAX_BYTES)
        if not retry or r.aborted or not any(getattr(r, flag) for flag in common.PROBE_TIMEOUT_FLAGS):
            break
        retry = False
        factor = max(factor, probe_timeout_factor())
    for flag in ("aborted", "timed_out", "silence_timed_out", "stdout_truncated", "output_truncated", "drain_timed_out"):
        if getattr(r, flag):
            if flag in common.PROBE_TIMEOUT_FLAGS:
                raise _HelpProbeTimeout(flag)
            raise _HelpProbeFailure(f"--help {flag}")
    if r.returncode != 0:
        raise _HelpProbeFailure(f"--help exit {r.returncode}")
    text = (r.stdout + r.stderr).decode("utf-8", "replace")
    if "--input-format" not in text:
        return "argv"
    if "stream-json" in text:
        return "stream"
    raise _HelpProbeFailure("--help lists --input-format without stream-json")


def _cached_help(base: list[str], env: Mapping[str, str], probe: Callable[[], str],
                 renew: Callable[[], None] | None) -> str:
    # Explicit command arguments may affect the help independently of the installed version.
    identity = common.command_identity(base, env, require_launcher_target=True) if len(base) == 1 else None
    if identity is None:
        return probe()
    try:
        path = common.probe_cache_path("ag-transport-v4", identity, env)
    except (OSError, RuntimeError, ValueError):
        return probe()
    with common.probe_cache_lock(path, 2 * _AG_PROBE_TIMEOUT_S * BUSY_PROBE_TIMEOUT_FACTOR, renew=renew) as lock:
        if lock == "acquired" and identity == common.command_identity(base, env, require_launcher_target=True):
            cached = common.read_probe_cache(path)
            if cached is not None:
                age, data = cached
                transport = data.get("transport")
                if age < common.VERSION_CACHE_MAX_AGE_SECONDS and isinstance(transport, str) and transport in ("stream", "argv"):
                    return transport
        transport = probe()
        if lock == "acquired" and identity == common.command_identity(base, env, require_launcher_target=True):
            common.write_probe_cache(path, {"transport": transport})
        return transport


def _detect_ag_transport(base: list[str], env: Mapping[str, str], cwd: str, *,
                         renew: Callable[[], None] | None = None,
                         probe: Callable[..., ProcessResult] | None = None) -> AgTransport:
    """Read the CLI version and determine whether help documents stream-json input."""
    def undetermined(why: str, version: str | None = None) -> AgTransport:
        return AgTransport("undetermined", "help", version, f"cannot determine agy stdin support: {why}")

    factor: float | None = None

    def probe_version() -> common.CliVersion:
        nonlocal factor
        if renew is not None:
            renew()
        factor = probe_timeout_factor()
        return common.run_version_probe(base, env=env, cwd=cwd, timeout_s=_AG_PROBE_TIMEOUT_S * factor,
                                        max_bytes=DEFAULT_MAX_BYTES, probe=probe)

    try:
        version = common.cached_cli_version(base, env, probe_version,
                                            wait_s=_AG_PROBE_TIMEOUT_S * BUSY_PROBE_TIMEOUT_FACTOR, renew=renew)
    except SpawnFailure as e:
        return undetermined(f"--version could not start ({e})")
    # R-ag-transport-version-timeout: a slow `--version` (a freshly updated agy's first start, a busy host) does not
    # decide the transport. Only `--help` shows stream-json support, and its probe retries a timeout once.
    if version.failure is not None and version.failure not in common.PROBE_TIMEOUT_FLAGS:
        return undetermined(f"--version {version.failure}")
    if version.failure is None and version.version is None:
        return undetermined("--version printed no version")
    try:
        transport = _cached_help(base, env, lambda: _probe_help(base, env, cwd, factor or probe_timeout_factor(),
                                                               renew, probe or common.probe_cli), renew)
    except SpawnFailure as e:
        return undetermined(f"--help could not start ({e})", version.version)
    except _HelpProbeTimeout:
        return AgTransport("argv", "timeout_fallback", version.version)
    except _HelpProbeFailure as e:
        return undetermined(str(e), version.version)
    return AgTransport(transport, "help", version.version)


def select_transport(resolve_command: Callable[[], list[str] | None], env: Mapping[str, str], cwd: str,
                     binary: str, *, renew: Callable[[], None] | None = None,
                     probe: Callable[..., ProcessResult] | None = None) -> AgTransport:
    """PEERHUB_AG_TRANSPORT=argv forces argv; unset or empty detects; anything else is a configuration error."""
    forced = env.get(AG_TRANSPORT_ENV)
    if forced == "argv":
        return AgTransport("argv", "env", None)
    if forced:
        return AgTransport("invalid_config", "env", None, f"{AG_TRANSPORT_ENV} must be unset, empty or 'argv'")
    if not os.path.isdir(cwd):  # every probe runs there: agy's `--version` would "could not start (NotADirectoryError ...)"
        return AgTransport("undetermined", "help", None, f"cannot determine agy stdin support: {common.WORKSPACE_NOT_A_DIRECTORY}")
    base = resolve_command()
    if base is None:
        return AgTransport("undetermined", "help", None, f"cannot determine agy stdin support: {common.executable_not_found(binary)}")
    return _detect_ag_transport(base, env, cwd, renew=renew, probe=probe)
