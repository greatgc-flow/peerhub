"""agy self-update facts for diag (#1201). Display only: these helpers read the file system and launch no process.

agy 1.5.32 spawns its background updater on `-p` launches even with `AGY_CLI_DISABLE_AUTO_UPDATE=1` set (measured
2026-12-18 on a scratch copy with an isolated USERPROFILE). The updater downloads the new release to a `.new` file
beside the executable and then swaps it in, so PeerHub's environment switch alone does not keep the measured version.
The durable block is host-side (docs/adapters/ag.md#self-update); diag reports what it can see."""
from __future__ import annotations

import os
import stat
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

from peerhub.extensions.adapters.ag_bypass import MEASURED_AGY_VERSIONS
from peerhub.extensions.adapters.common import _launcher_target  # pyright: ignore[reportPrivateUsage]

STAGING_NAME = ".new"  # agy's download target beside the executable before the swap
SELF_UPDATE_DOC = "docs/adapters/ag.md#self-update"
_SHIM_SUFFIXES = (".cmd", ".bat")


def _shown(path: Path | str) -> str:
    """Text any console encoding can print (JSON keeps the original in `path`)."""
    return str(path).encode("ascii", "backslashreplace").decode("ascii")


def _folders(launcher: Path, env: Mapping[str, str]) -> list[tuple[str, Path]]:
    """(role, folder) pairs to inspect: the real agy executable's folder, and a link's own folder when it differs
    (agy may name either one as its executable). Raises ValueError for a target that cannot be identified."""
    if launcher.suffix.lower() in _SHIM_SUFFIXES:
        target = _launcher_target(launcher, env)
        if target is None:
            raise ValueError(f"agy launcher {_shown(launcher)} is a batch shim without a recognizable target")
        launcher = target
    real = launcher.resolve(strict=True)
    folders = [("agy executable", real.parent)]
    if os.path.normcase(str(launcher.parent.absolute())) != os.path.normcase(str(real.parent)):
        folders.append(("agy link", launcher.parent))
    return folders


def _stage(folder: Path) -> tuple[Path, os.stat_result] | None:
    """The `.new` regular file in `folder`; None when absent. Other read failures raise OSError."""
    candidate = folder / STAGING_NAME
    try:
        info = candidate.stat()
    except (FileNotFoundError, NotADirectoryError):
        return None
    return (candidate, info) if stat.S_ISREG(info.st_mode) else None


def inspect_staging(executables: Sequence[str], env: Mapping[str, str] | None = None
                    ) -> tuple[list[tuple[str, Path, Path]], list[str]]:
    """(role, executable, stage) for each `.new` found, and the reasons any executable could not be checked."""
    env = os.environ if env is None else env
    found: dict[tuple[int, int], tuple[str, Path, Path]] = {}
    unchecked: list[str] = []
    for executable in dict.fromkeys(executables):
        launcher = Path(executable)
        try:
            for role, folder in _folders(launcher, env):
                if (hit := _stage(folder)) is not None:
                    path, info = hit
                    found.setdefault((info.st_dev, info.st_ino), (role, launcher, path))
        except ValueError as exc:
            unchecked.append(str(exc))
        except (OSError, RuntimeError) as exc:
            unchecked.append(f"agy folder of {_shown(launcher)} could not be read ({type(exc).__name__})")
    return list(found.values()), unchecked


def self_update_alerts(executables: Sequence[str], versions: Sequence[tuple[str, str | None]] = (),
                       unchecked: Sequence[str] = ()) -> list[dict[str, Any]]:
    """ALERT rows: a pending or interrupted agy self-update, an agy folder diag could not inspect, and each installed
    agy (by executable) the bypass check has not measured. A failure to read one fact never hides another."""
    staged, more = inspect_staging(executables)
    alerts: list[dict[str, Any]] = []
    for role, executable, path in staged:
        alerts.append({"code": "ag_self_update_staged", "subject": "ag", "severity": "high", "path": str(path),
                       "executable": str(executable),
                       "kind": f"staging file {_shown(path)} beside the {role} (a self-update swap may change agy)",
                       "action": f"check the file and the agy version before ag asks; block the updater ({SELF_UPDATE_DOC})"})
    for reason in dict.fromkeys([*unchecked, *more]):
        alerts.append({"code": "ag_self_update_unchecked", "subject": "ag", "severity": "high",
                       "kind": f"agy staging check unavailable: {reason}",
                       "action": f"check for a .new file beside agy by hand ({SELF_UPDATE_DOC})"})
    measured = ", ".join(sorted(MEASURED_AGY_VERSIONS))
    for executable, version in dict.fromkeys(versions):
        if version is not None and version not in MEASURED_AGY_VERSIONS:
            alerts.append({"code": "ag_version_unmeasured", "subject": "ag", "severity": "high", "executable": executable,
                           "kind": f"agy {_shown(version)} at {_shown(executable)} not measured (measured {measured}); "
                                   "the ag bypass check is unverified",
                           "action": "use a measured agy for read-only ag asks (peerhub diag permissions)"})
    return alerts
