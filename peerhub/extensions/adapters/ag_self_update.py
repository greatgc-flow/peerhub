"""agy self-update facts for diag (#1201). Display only: these helpers read the file system and launch no process.

agy 1.5.32 spawns its background updater on `-p` launches even with `AGY_CLI_DISABLE_AUTO_UPDATE=1` set (measured
2026-12-18 on a scratch copy with an isolated USERPROFILE). The updater downloads the new release to a `.new` file
beside the executable and then swaps it in, so PeerHub's environment switch alone does not keep the measured version.
The durable block is host-side (docs/adapters/ag.md#self-update); diag reports what it can see."""
from __future__ import annotations

import os
import stat
from collections.abc import Sequence
from pathlib import Path
from typing import Any

from peerhub.extensions.adapters.ag_bypass import MEASURED_AGY_VERSIONS

STAGING_NAME = ".new"  # agy's download target beside the executable before the swap
SELF_UPDATE_DOC = "docs/adapters/ag.md#self-update"
_SHIM_SUFFIXES = (".cmd", ".bat")


def _shown(value: Path | str) -> str:
    """Text any console encoding can print that names exactly one value: printable ASCII that does not start with a
    quote as is, anything else as its quoted Python `ascii()` form (JSON keeps the original value)."""
    text = str(value)
    plain = text.isascii() and text.isprintable() and not text.startswith(("'", '"'))  # ascii() always starts with one
    return text if plain else ascii(text)


def inspect_staging(executables: Sequence[str]) -> tuple[list[tuple[Path, Path]], list[str]]:
    """(executable, stage) for each `.new` beside a real agy executable, and what could not be checked.

    Only the real executable's folder is inspected. A batch launcher or a link is disclosed as unchecked for the
    launcher's own folder instead of guessing where agy stages its download."""
    found: dict[str, tuple[Path, Path]] = {}
    unchecked: list[str] = []
    for executable in dict.fromkeys(executables):
        launcher = Path(executable)
        if launcher.suffix.lower() in _SHIM_SUFFIXES:
            unchecked.append(f"agy launcher {_shown(launcher)} is a batch file; its target folder was not inspected")
            continue
        try:
            real = launcher.resolve(strict=True)
        except (OSError, RuntimeError) as exc:
            unchecked.append(f"agy executable {_shown(launcher)} could not be resolved ({type(exc).__name__})")
            continue
        if launcher.is_symlink() or os.path.normcase(str(launcher.absolute())) != os.path.normcase(str(real)):
            unchecked.append(f"agy is started through the link {_shown(launcher)}; only {_shown(real.parent)} was inspected")
        candidate = real.parent / STAGING_NAME
        try:
            info = candidate.stat()
        except (FileNotFoundError, NotADirectoryError):
            continue
        except OSError as exc:
            unchecked.append(f"{_shown(candidate)} could not be read ({type(exc).__name__})")
            continue
        if stat.S_ISREG(info.st_mode):
            found.setdefault(str(candidate), (launcher, candidate))  # each swappable path, even a hard link
    return list(found.values()), unchecked


def self_update_alerts(executables: Sequence[str], versions: Sequence[tuple[str, str | None]] = (),
                       unchecked: Sequence[str] = ()) -> list[dict[str, Any]]:
    """ALERT rows: a pending or interrupted agy self-update, an agy folder diag could not inspect, and each installed
    agy (by executable) the bypass check has not measured. A failure to read one fact never hides another."""
    staged, more = inspect_staging(executables)
    alerts: list[dict[str, Any]] = []
    for executable, path in staged:
        alerts.append({"code": "ag_self_update_staged", "subject": "ag", "severity": "high", "path": str(path),
                       "executable": str(executable),
                       "kind": f"staging file {_shown(path)} beside the agy executable (a self-update swap may change agy)",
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
