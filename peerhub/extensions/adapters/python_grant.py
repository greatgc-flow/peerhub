"""#676: the writable `python -m <workspace package>` and `python <relative script>.py` grant shared by cc and ag.

A writable peer can edit conftest.py and run pytest, so running its own packages and scripts adds no capability.
`python -c`, absolute or `..` paths, device names and any module outside the workspace stay denied.
"""
from __future__ import annotations

# Standard library only: the cc gate runs a snapshot of this module under `python -I -S` (see `gate_snapshot`).
import importlib.machinery
import os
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


# #676 review: `python -m pytest` puts the working directory first on sys.path, so a workspace module or directory
# named like the check tool (or a module it imports first) runs instead of the installed one.
CHECK_NAMESAKES = {"pytest": ("pytest", "_pytest"), "pyright": ("pyright",)}


def shadowed_checks(root: str | Path | None) -> frozenset[str]:
    """The check modules (`pytest`, `pyright`) a file or directory directly under `root` would shadow. A workspace
    that cannot be read shadows all of them."""
    if root is None:
        return frozenset(CHECK_NAMESAKES)
    base = Path(root)
    suffixes = ("", *importlib.machinery.all_suffixes())
    try:
        names = {entry.name.lower() for entry in base.iterdir()}
    except OSError:
        return frozenset(CHECK_NAMESAKES)
    return frozenset(module for module, namesakes in CHECK_NAMESAKES.items()
                     if any(f"{name}{suffix}".lower() in names for name in namesakes for suffix in suffixes))


def _is_link(path: Path) -> bool:
    return path.is_symlink() or getattr(path, "is_junction", lambda: False)()


def _plain_file(base: Path, path: Path) -> bool:
    """A regular file inside `base`, not a link, junction or hard link (a hard link can share an outside file)."""
    try:
        return (not _is_link(path) and path.is_file() and os.stat(path).st_nlink == 1
                and path.resolve().is_relative_to(base))
    except OSError:
        return False


def _plain_dir(base: Path, path: Path) -> bool:
    try:
        return not _is_link(path) and path.is_dir() and path.resolve().is_relative_to(base)
    except OSError:
        return False


# Python's path finder prefers an extension module, then source, then a sourceless .pyc of the same name.
_SHADOWING_SUFFIXES = tuple(importlib.machinery.EXTENSION_SUFFIXES) + tuple(importlib.machinery.BYTECODE_SUFFIXES)


def _no_shadow(directory: Path, name: str) -> bool:
    return not any((directory / f"{name}{suffix}").exists() for suffix in _SHADOWING_SUFFIXES)


def script_entry(root: str | Path, relative: str) -> bool:
    """#676 review: `python <relative>` runs a plain workspace file: every directory on the way is a real directory
    inside `root` (no link or junction) and the script is a regular, singly linked `.py` file inside it."""
    base = Path(root).resolve()
    path = base
    parts = [part for part in Path(relative).parts if part != "."]
    for name in parts[:-1]:
        path = path / name
        if not _plain_dir(base, path):
            return False
    return bool(parts) and _plain_file(base, path / parts[-1]) and not _archive(path / parts[-1])


def _archive(path: Path) -> bool:
    """Python runs a file holding a ZIP end-of-central-directory record as an archive (its `__main__.py`), whatever
    its name; zipimport requires that signature, so a source file without it runs as source."""
    try:
        return b"PK\x05\x06" in path.read_bytes()
    except OSError:
        return True


def private_cache(root: str | Path, prefix: str | None) -> bool:
    """A read-only `-m` run reads bytecode only from PeerHub's fresh cache prefix: absolute, outside `root` and
    empty, so no cached code (`__pycache__` or an inherited prefix) replaces the checked sources (-B only stops writes)."""
    try:
        path = Path(prefix or "")
        return (path.is_absolute() and path.is_dir() and not path.resolve().is_relative_to(Path(root).resolve())
                and next(path.iterdir(), None) is None)
    except OSError:
        return False


def module_entry(root: str | Path, dotted: str) -> bool:
    """#676 review: `python -m <dotted>` with the workspace first on sys.path runs only workspace files.

    Every package on the way is a regular package directory (an `__init__.py`, no namespace package) and the target
    is either a `<name>.py` module or a package with `__main__.py`, as Python's path finder resolves them (a package
    directory before a module file), with no extension module or bytecode file of the same name that would win.
    Every file Python runs is a plain workspace file and every directory a real one inside `root`.
    """
    base = Path(root).resolve()
    names = dotted.split(".")
    path = base
    for name in names:
        if not _no_shadow(path, name):
            return False
        package = path / name
        if (package / "__init__.py").exists() or package.is_dir():
            if not (_plain_dir(base, package) and _plain_file(base, package / "__init__.py")
                    and _no_shadow(package, "__init__")):
                return False
            path = package
            continue
        # A module file ends the dotted name.
        return name == names[-1] and _plain_file(base, path / f"{name}.py")
    return _plain_file(base, path / "__main__.py") and _no_shadow(path, "__main__")
