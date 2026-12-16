"""Python helper interpreters bound to the PeerHub package that launched them (#1131)."""
from __future__ import annotations

import sys
from pathlib import Path

PACKAGE_DIR = str(Path(__file__).resolve().parents[1])
# -E ignores PYTHON* variables such as PYTHONPATH, -P keeps the current directory off sys.path and -B writes no
# bytecode. The bind code then registers only the `peerhub` package from its absolute directory: the directory that
# holds it (a source checkout may be the caller's cwd) never joins sys.path, and no other installation can win.
_BIND = ("import sys, importlib.util as u; d = sys.argv.pop(1); "
         "s = u.spec_from_file_location('peerhub', d + '/__init__.py', submodule_search_locations=[d]); "
         "m = sys.modules['peerhub'] = u.module_from_spec(s); s.loader.exec_module(m); ")
MAIN_MODULE_CODE = "import runpy; runpy.run_module('peerhub', run_name='__main__', alter_sys=True)"


def helper_python(code: str, *args: str) -> list[str]:
    """argv for `python -c CODE ARGS` whose `peerhub` imports resolve only to PACKAGE_DIR."""
    return [sys.executable, "-E", "-P", "-B", "-c", _BIND + code, PACKAGE_DIR, *args]


def is_peerhub_main(code: str) -> bool:
    return code == _BIND + MAIN_MODULE_CODE
