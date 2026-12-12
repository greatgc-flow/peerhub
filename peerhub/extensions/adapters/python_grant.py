"""#676: the writable `python -m <workspace package>` and `python <relative script>.py` grant shared by cc and ag.

A writable peer can edit conftest.py and run pytest, so running its own packages and scripts adds no capability.
`python -c`, absolute or `..` paths, device names and any module outside the workspace stay denied.
"""
from __future__ import annotations

import re
import sys
from pathlib import Path

_IDENTIFIER = re.compile(r"[A-Za-z_][A-Za-z0-9_]*\Z")
# #815: the one canonical set of names Windows opens as devices, case-insensitively and with or without an extension.
# The classifier and the cc gate match it; tests check that ag's static `_SAFE_RUN` denies every name in it.
DEVICE_NAMES = ("con", "prn", "aux", "nul", "conin$", "conout$",
                *(f"{stem}{n}" for stem in ("com", "lpt") for n in "0123456789¹²³"))
DEVICE = re.compile("|".join(re.escape(name) for name in DEVICE_NAMES), re.IGNORECASE)  # use with fullmatch
_EXCLUDED = frozenset({"pytest", "pyright", "_pytest"}) | frozenset(sys.stdlib_module_names)
MAX_PACKAGES = 50


def workspace_packages(root: str | Path | None) -> tuple[str, ...]:
    """Top-level regular packages directly under `root`: identifier names, an `__init__.py`, no link, no stdlib name."""
    if root is None:
        return ()
    base = Path(root)
    found: list[str] = []
    try:
        for entry in sorted(base.iterdir(), key=lambda p: p.name):
            name = entry.name
            if (_IDENTIFIER.match(name) is None or name.startswith("_") or name in _EXCLUDED
                    or DEVICE.fullmatch(name) or _is_link(entry) or not entry.is_dir()
                    or _is_link(entry / "__init__.py") or not (entry / "__init__.py").is_file()):
                continue
            found.append(name)
            if len(found) >= MAX_PACKAGES:
                break
    except OSError:
        return ()
    return tuple(found)


def _is_link(path: Path) -> bool:
    return path.is_symlink() or getattr(path, "is_junction", lambda: False)()


def inside_workspace(root: str | Path, relative: str) -> bool:
    """#676 review: `relative` and every existing name on its way resolve inside `root` and none is a link or junction,
    so a script or module path cannot leave the workspace through a link."""
    base = Path(root).resolve()
    path = base
    for name in Path(relative).parts:
        path = path / name
        if _is_link(path):
            return False
    try:
        return path.resolve().is_relative_to(base)
    except OSError:
        return False
