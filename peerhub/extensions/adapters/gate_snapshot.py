"""#676 review: a trusted copy of the cc Bash gate, outside every workspace.

With an editable install the gate's source files live in a checkout a writable peer can edit. Their bytes are read
once, when PeerHub loads this module (the same moment it loads the code it trusts), and written on first use to a
private temporary directory as a minimal `peerhub` package tree. Claude Code runs the gate from there under
`python -I -S`, which keeps the working directory, PYTHONPATH and site-packages off sys.path, so the snapshot and the
standard library are all the gate can import.
"""
from __future__ import annotations

import atexit
import shutil
import tempfile
from pathlib import Path

from peerhub.core.temp_names import GATE

GATE_MODULES = ("python_grant", "grant_classifier", "cc_bash_gate")  # stdlib-only modules, in import order
_PACKAGE = ("peerhub", "extensions", "adapters")
_SOURCES = {name: Path(__file__).with_name(f"{name}.py").read_bytes() for name in GATE_MODULES}
_directory: Path | None = None


def _write(root: Path) -> None:
    folder = root
    for name in _PACKAGE:
        folder = folder / name
        folder.mkdir()
        (folder / "__init__.py").write_bytes(b"")
    for name, source in _SOURCES.items():
        (folder / f"{name}.py").write_bytes(source)


def gate_script() -> Path:
    """The snapshot's `cc_bash_gate.py`, written once per PeerHub process and removed when it exits."""
    global _directory
    if _directory is None or not _directory.is_dir():
        root = Path(tempfile.mkdtemp(prefix=GATE)).resolve()
        _write(root)
        atexit.register(shutil.rmtree, root, True)
        _directory = root
    return _directory.joinpath(*_PACKAGE, "cc_bash_gate.py")


def snapshot_root() -> Path:
    return gate_script().parents[len(_PACKAGE)]
