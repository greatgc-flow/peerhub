"""Python helper interpreters bound to the PeerHub package that launched them (#1131)."""
from __future__ import annotations

import json
import os
import site
import sys
import sysconfig
from pathlib import Path

PACKAGE_DIR = str(Path(__file__).resolve().parents[1])
# -I ignores PYTHON* variables, the user site and the current directory, -S skips `site` (no .pth files,
# sitecustomize or usercustomize) and -B writes no bytecode. The bind code then appends only the dependency
# directories passed by the launcher and registers the `peerhub` package from its absolute directory: the directory
# that holds it (a source checkout may be the caller's cwd) never joins sys.path, and no other installation can win.
_BIND = ("import sys, json, importlib.util as u; d, *p = json.loads(bytes.fromhex(sys.argv.pop(1))); sys.path.extend(p); "
         "s = u.spec_from_file_location('peerhub', d + '/__init__.py', submodule_search_locations=[d]); "
         "m = sys.modules['peerhub'] = u.module_from_spec(s); s.loader.exec_module(m); ")
MAIN_MODULE_CODE = "import runpy; runpy.run_module('peerhub', run_name='__main__', alter_sys=True)"


def dependency_dirs() -> list[str]:
    """This interpreter's purelib and platlib, plus the user site, each only when this process has it on sys.path.
    PeerHub's runtime dependencies need no .pth processing."""
    paths = sysconfig.get_paths()
    candidates = [paths["purelib"], paths["platlib"], site.getusersitepackages()]
    on_path = {os.path.normcase(os.path.abspath(entry)) for entry in sys.path if entry}
    return list(dict.fromkeys(c for c in candidates if os.path.normcase(os.path.abspath(c)) in on_path))


def helper_python(code: str, *args: str) -> list[str]:
    """argv for `python -c CODE ARGS` whose `peerhub` imports resolve only to PACKAGE_DIR. The directory list travels
    as hex JSON, which survives Windows PowerShell 5's native-argument quoting in printed commands."""
    dirs = json.dumps([PACKAGE_DIR, *dependency_dirs()]).encode().hex()
    return [sys.executable, "-I", "-S", "-B", "-c", _BIND + code, dirs, *args]


def is_peerhub_main(code: str) -> bool:
    return code == _BIND + MAIN_MODULE_CODE
