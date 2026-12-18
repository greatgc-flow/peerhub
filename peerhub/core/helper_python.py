"""Python helper interpreters bound to the PeerHub package that launched them (#1131)."""
from __future__ import annotations

import json
import sys
import sysconfig
from pathlib import Path

PACKAGE_DIR = str(Path(__file__).resolve().parents[1])
# -I ignores PYTHON* variables, the user site and the current directory, -S skips `site` (no .pth files,
# sitecustomize or usercustomize) and -B writes no bytecode. The bind code then appends only the interpreter's own
# site-packages passed by the launcher and registers the `peerhub` package from its absolute directory: the directory
# that holds it (a source checkout may be the caller's cwd) never joins sys.path, and no other installation can win.
# Exception (#1188): an embedded Python whose ._pth file holds `import site` imports `site` despite -S; see site_forced.
_BIND = ("import sys, json, importlib.util as u; d, *p = json.loads(bytes.fromhex(sys.argv.pop(1))); sys.path.extend(p); "
         "s = u.spec_from_file_location('peerhub', d + '/__init__.py', submodule_search_locations=[d]); "
         "m = sys.modules['peerhub'] = u.module_from_spec(s); s.loader.exec_module(m); ")
MAIN_MODULE_CODE = "import runpy; runpy.run_module('peerhub', run_name='__main__', alter_sys=True)"


def dependency_dirs() -> list[str]:
    """Only this interpreter's own site-packages (sysconfig purelib and platlib), never a directory that PYTHONPATH,
    PYTHONUSERBASE or the user site selects. Helpers therefore do not support a `pip install --user` PeerHub; pipx,
    uv tool, venv and source-checkout-with-venv installs keep their dependencies here. They need no .pth processing."""
    paths = sysconfig.get_paths()
    return list(dict.fromkeys((paths["purelib"], paths["platlib"])))


def helper_python(code: str, *args: str) -> list[str]:
    """argv for `python -c CODE ARGS` whose `peerhub` imports resolve only to PACKAGE_DIR. The directory list travels
    as hex JSON, which survives Windows PowerShell 5's native-argument quoting in printed commands."""
    dirs = json.dumps([PACKAGE_DIR, *dependency_dirs()]).encode().hex()
    return [sys.executable, "-I", "-S", "-B", "-c", _BIND + code, dirs, *args]


def is_peerhub_main(code: str) -> bool:
    return code == _BIND + MAIN_MODULE_CODE


def _dll_stem() -> str:
    abi = ("t" if sysconfig.get_config_var("Py_GIL_DISABLED") else "") + ("_d" if hasattr(sys, "gettotalrefcount") else "")
    return f"python{sys.version_info[0]}{sys.version_info[1]}{abi}"


def _own_dll(executable: Path) -> bool:
    """Windows: the Python DLL sits beside the executable, so that executable is the process that runs (it loads this
    DLL) rather than a venv redirector that starts its base interpreter."""
    return sys.platform == "win32" and executable.with_name(_dll_stem() + ".dll").is_file()


def _pth_names(executable: Path) -> list[Path]:
    """The ._pth files CPython's getpath reads for this executable, in its order: on Windows the one named after the
    Python DLL beside it (python3XX[t][_d]._pth), then the executable's name with `.exe`/`.dll` replaced (Windows) or
    with `._pth` appended (other names, and POSIX)."""
    if sys.platform == "win32":
        stem = executable.stem if executable.suffix.lower() in {".exe", ".dll"} else executable.name
        return [executable.with_name(_dll_stem() + "._pth"), executable.with_name(stem + "._pth")]
    return [executable.with_name(executable.name + "._pth")]


def _pth_imports_site(executable: Path) -> bool:
    for path in _pth_names(executable):
        try:
            text = path.read_text(encoding="utf-8-sig", errors="replace")
        except (FileNotFoundError, NotADirectoryError):
            continue
        except OSError:
            return True  # present but unreadable here: assume the interpreter may read it (fail closed)
        lines = text.splitlines()
        if not lines:
            continue  # getpath falls through an empty ._pth to the next name
        return any(line.partition("#")[0].strip() == "import site" for line in lines)
    return False


def site_forced(interpreter: str | None = None) -> bool:
    """#1188: whether an embedded-Python ._pth file makes `interpreter` (default sys.executable) import `site`, and so
    run .pth startup code, even under `-I -S`. A static check: the interpreter is not run. -I ignores PYTHONHOME, so
    the ._pth always applies. getpath checks the executable and its resolved real path (a POSIX venv symlink reaches
    the base's ._pth this way). A Windows executable with the Python DLL beside it (`_own_dll`) is the process that
    runs. Otherwise a Windows sys.executable may be a venv redirector that starts the base executable, so the base's
    ._pth files are checked too: that can report an interpreter as forced when it is not, never the reverse."""
    interpreter = interpreter or sys.executable
    path = Path(interpreter)
    candidates = [path]
    base = getattr(sys, "_base_executable", None)
    redirector = sys.platform == "win32" and not _own_dll(path)  # POSIX venvs symlink: resolve() covers them
    if interpreter == sys.executable and base and base != interpreter and redirector:
        candidates.append(Path(base))
    for candidate in list(candidates):
        try:
            candidates.append(candidate.resolve())
        except (OSError, RuntimeError):
            pass
    return any(_pth_imports_site(candidate) for candidate in dict.fromkeys(candidates))


def site_forced_issue() -> dict[str, str] | None:
    """#1188: {class, path, remediation} when PeerHub's own interpreter imports `site` despite -S, else None. Warn only:
    helpers that launch sys.executable have no safe alternative, so no launch changes."""
    if not site_forced(sys.executable):
        return None
    return {"class": "helper_python_site_forced", "path": sys.executable,
            "remediation": "this embedded Python's ._pth imports site, so PeerHub helpers run .pth startup code. "
                           "Install PeerHub in a venv (or pipx/uv tool)"}


def format_site_forced_issue(issue: dict[str, str]) -> str:
    return f"WARNING {issue['class']}: {issue['path']}; {issue['remediation']}."


def isolated_base_interpreter() -> str:
    """The interpreter for helpers that need the real (non-redirector) process: sys._base_executable as before, unless
    a ._pth forces `site` there (#1188) and sys.executable is itself a real interpreter that is not forced (a Windows
    venv copy with its own DLL; on POSIX a venv copy, since a symlink resolves to the forced base). Otherwise the base
    is still returned: no launch is refused, and that residual is documented in R-helper-python-isolation."""
    base = getattr(sys, "_base_executable", None) or sys.executable
    if base == sys.executable or not site_forced(base):
        return base
    own = sys.platform != "win32" or _own_dll(Path(sys.executable))
    return sys.executable if own and not site_forced(sys.executable) else base
