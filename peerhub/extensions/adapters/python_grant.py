"""#676: the writable `python -m <workspace package>` and `python <relative script>.py` grant shared by cc and ag.

A writable peer can edit conftest.py and run pytest, so running its own packages and scripts adds no capability.
`python -c`, absolute or `..` paths, device names and any module outside the workspace stay denied.
"""
from __future__ import annotations

import itertools
import re
import sys
from pathlib import Path

_IDENTIFIER = re.compile(r"[A-Za-z_][A-Za-z0-9_]*\Z")
# Windows opens these names as devices, with or without an extension (see ag._SAFE_RUN).
_DEVICE = re.compile(r"(con|prn|aux|nul|com[0-9¹²³]|lpt[0-9¹²³])\Z", re.IGNORECASE)
DEVICE_NAMES = ("con", "prn", "aux", "nul", *(f"{stem}{n}" for stem in ("com", "lpt") for n in "123456789"))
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
                    or _DEVICE.match(name) or entry.is_symlink() or getattr(entry, "is_junction", lambda: False)()
                    or not entry.is_dir() or not (entry / "__init__.py").is_file()):
                continue
            found.append(name)
            if len(found) >= MAX_PACKAGES:
                break
    except OSError:
        return ()
    return tuple(found)


def case_variants(name: str) -> list[str]:
    """Every upper/lower spelling of `name`, for case-sensitive glob denies of case-insensitive Windows names."""
    return ["".join(chars) for chars in itertools.product(*((c.lower(), c.upper()) if c.isalpha() else (c,) for c in name))]
