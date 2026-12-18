"""agy self-update facts for diag (#1201). Display only: these helpers read the file system and launch no process.

agy 1.5.32 spawns its background updater on `-p` launches even with `AGY_CLI_DISABLE_AUTO_UPDATE=1` set (measured
2026-12-18 on a scratch copy with an isolated USERPROFILE). The updater downloads the new release to a `.new` file
beside the executable and then swaps it in, so PeerHub's environment switch alone does not keep the measured version.
The durable block is host-side (docs/adapters/ag.md#self-update); diag reports what it can see."""
from __future__ import annotations

from collections.abc import Iterable, Sequence
from pathlib import Path
from typing import Any

from peerhub.extensions.adapters.ag_bypass import MEASURED_AGY_VERSIONS

STAGING_NAME = ".new"  # agy's download target beside the executable before the swap
SELF_UPDATE_DOC = "docs/adapters/ag.md#self-update"
_SHIM_SUFFIXES = (".cmd", ".bat")


def _shown(path: Path | str) -> str:
    """A path for text output that any console encoding can print (JSON keeps the original in `path`)."""
    return str(path).encode("ascii", "backslashreplace").decode("ascii")


def inspect_staging(executables: Iterable[str]) -> tuple[list[Path], list[str]]:
    """`.new` files beside each agy executable and beside its link target, and the reasons any could not be checked."""
    staged: dict[str, Path] = {}
    unchecked: list[str] = []
    for executable in executables:
        literal = Path(executable)
        if literal.suffix.lower() in _SHIM_SUFFIXES:
            unchecked.append(f"agy launcher {_shown(literal)} is a batch shim; its target was not inspected")
        try:
            folders = {literal.parent, literal.resolve().parent}
            for folder in sorted(folders, key=str):
                candidate = folder / STAGING_NAME
                if candidate.is_file():
                    staged.setdefault(str(candidate.resolve()).casefold(), candidate)
        except (OSError, RuntimeError, ValueError) as exc:
            unchecked.append(f"agy folder of {_shown(literal)} could not be read ({type(exc).__name__})")
    return list(staged.values()), unchecked


def self_update_alerts(executables: Sequence[str], version: str | None,
                       unchecked: Sequence[str] = ()) -> list[dict[str, Any]]:
    """ALERT rows: a pending or interrupted agy self-update, an agy folder diag could not inspect, and an installed agy
    the bypass check has not measured. A failure to read one fact never hides another."""
    staged, more = inspect_staging(dict.fromkeys(executables))
    alerts: list[dict[str, Any]] = []
    for path in staged:
        alerts.append({"code": "ag_self_update_staged", "subject": "ag", "severity": "high", "path": str(path),
                       "kind": f"agy self-update staging file {_shown(path)} (a swap may change the agy version)",
                       "action": f"check the file and the agy version before ag asks; block the updater ({SELF_UPDATE_DOC})"})
    for reason in dict.fromkeys([*unchecked, *more]):
        alerts.append({"code": "ag_self_update_unchecked", "subject": "ag", "severity": "high",
                       "kind": f"agy staging check unavailable: {reason}",
                       "action": f"check for a .new file beside agy by hand ({SELF_UPDATE_DOC})"})
    if version is not None and version not in MEASURED_AGY_VERSIONS:
        measured = ", ".join(sorted(MEASURED_AGY_VERSIONS))
        alerts.append({"code": "ag_version_unmeasured", "subject": "ag", "severity": "high",
                       "kind": f"agy {_shown(version)} not measured (measured {measured}); the ag bypass check is unverified",
                       "action": "use a measured agy for read-only ag asks (peerhub diag permissions)"})
    return alerts
