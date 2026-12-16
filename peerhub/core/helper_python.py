"""Python helper interpreters bound to the PeerHub package that launched them (#1131)."""
from __future__ import annotations

import sys
from pathlib import Path

PACKAGE_ROOT = str(Path(__file__).resolve().parents[2])
# -E ignores PYTHON* variables such as PYTHONPATH, -P keeps the current directory off sys.path and -B writes no
# bytecode. The first argument then puts this package's root on sys.path, so a source checkout still runs itself.
_BIND = "import sys; root = sys.argv.pop(1); sys.path[:0] = [] if root in sys.path else [root]; "
MAIN_MODULE_CODE = "import runpy; runpy.run_module('peerhub', run_name='__main__', alter_sys=True)"


def helper_python(code: str, *args: str) -> list[str]:
    """argv for `python -c CODE ARGS` that imports `peerhub` only from PACKAGE_ROOT or the installed environment."""
    return [sys.executable, "-E", "-P", "-B", "-c", _BIND + code, PACKAGE_ROOT, *args]


def is_peerhub_main(code: str) -> bool:
    return code == _BIND + MAIN_MODULE_CODE
