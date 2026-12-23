"""Version and help probes for maintainer tools."""
from __future__ import annotations

from collections.abc import Mapping

from peerhub.core.load_limits import read_resources
from peerhub.extensions.adapters import common
from peerhub.extensions.adapters.process import ProcessResult

PROVIDER_PROBE_TIMEOUT_S = 60


def run_provider_probe(base: list[str], args: list[str], *, env: Mapping[str, str], cwd: str, max_bytes: int,
                       timeout_s: float = PROVIDER_PROBE_TIMEOUT_S) -> ProcessResult:
    result = common.probe_cli(base, args, env=env, cwd=cwd, timeout_s=timeout_s, max_bytes=max_bytes)
    if any(getattr(result, flag) for flag in common.PROBE_TIMEOUT_FLAGS):
        return common.probe_cli(base, args, env=env, cwd=cwd, timeout_s=timeout_s, max_bytes=max_bytes)
    return result


def run_provider_version(base: list[str], *, env: Mapping[str, str], cwd: str) -> common.CliVersion:
    return common.run_version_probe(base, env=env, cwd=cwd, timeout_s=PROVIDER_PROBE_TIMEOUT_S, max_bytes=4096,
                                    probe=run_provider_probe)


def timeout_detail(failure: str) -> str:
    busy = read_resources().cpu_busy_pct
    load = f", CPU {busy:.0f}% when sampled" if busy is not None else ""
    return f"{failure} ({PROVIDER_PROBE_TIMEOUT_S}s per attempt{load})"
