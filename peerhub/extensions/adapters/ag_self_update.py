"""agy self-update facts for diag (#1201). Display only: this reads the file system and never launches agy.

agy 1.5.32 spawns its background updater on `-p` launches even with `AGY_CLI_DISABLE_AUTO_UPDATE=1` set (measured
2026-12-18 on a scratch copy with an isolated USERPROFILE). The updater downloads the new release to a `.new` file
beside the executable and then swaps it in, so PeerHub's environment switch alone does not keep the measured version.
The durable block is host-side (docs/adapters/ag.md#self-update); diag reports what it can see."""
from __future__ import annotations

from collections.abc import Sequence
from pathlib import Path
from typing import Any

from peerhub.extensions.adapters.ag_bypass import MEASURED_AGY_VERSIONS

STAGING_NAME = ".new"  # agy's download target beside the executable before the swap
SELF_UPDATE_DOC = "docs/adapters/ag.md#self-update"


def staging_file(command: Sequence[str] | None) -> Path | None:
    """The `.new` file beside the resolved agy executable, when one exists."""
    if not command:
        return None
    candidate = Path(command[0]).with_name(STAGING_NAME)
    try:
        return candidate if candidate.is_file() else None
    except OSError:
        return None


def self_update_alerts(command: Sequence[str] | None, version: str | None) -> list[dict[str, Any]]:
    """ALERT rows: a pending or interrupted agy self-update, and an installed agy the bypass check has not measured."""
    alerts: list[dict[str, Any]] = []
    if (staged := staging_file(command)) is not None:
        alerts.append({"code": "ag_self_update_staged", "subject": "ag", "severity": "high",
                       "kind": f"agy self-update staging file {staged} (a swap may change the agy version)",
                       "action": f"check the file and the agy version before ag asks; block the updater ({SELF_UPDATE_DOC})"})
    if version is not None and version not in MEASURED_AGY_VERSIONS:
        measured = ", ".join(sorted(MEASURED_AGY_VERSIONS))
        alerts.append({"code": "ag_version_unmeasured", "subject": "ag", "severity": "high",
                       "kind": f"agy {version} not measured (measured {measured}); the ag bypass check is unverified",
                       "action": "use a measured agy for read-only ag asks (peerhub diag permissions)"})
    return alerts
