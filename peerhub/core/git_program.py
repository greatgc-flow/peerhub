"""Git by absolute path for PeerHub's own Git reads (#1233).

On Windows, starting the bare name `git` searches the current folder before `PATH` unless
`NoDefaultCurrentDirectoryInExePath` is set, and `cwd=`/`-C` do not help: the executable is found before the child's
working folder applies. A `git.exe` that a writable peer leaves in the workspace could then run as the user. Every
PeerHub Git call therefore starts the program `git_program` returns: the first git on the absolute `PATH` entries,
never in the current folder's tree, a relative entry or an entry inside an excluded (writable) root.

A writable peer can also change the repository's config (`.git/config`, a linked worktree's `config.worktree` or the
`.git` file that names its Git folder) and attributes. `run_trusted_git` runs a read with that config neutralised
(#1236): every inherited `GIT_*` variable dropped, and every setting that makes a read start a program or write the
repository pinned in the command scope, which outranks every config file and include.
"""
from __future__ import annotations

import os
import re
import subprocess
import sys
import threading
import time
from collections import Counter
from typing import Callable, Iterable, Mapping, Sequence

GIT_NAME = "git.exe" if sys.platform == "win32" else "git"
_NO_CWD_SEARCH = "NoDefaultCurrentDirectoryInExePath"
_HELD: Counter[str] = Counter()  # root forms excluded for every Git call while an ask holds them
_HELD_LOCK = threading.Lock()


class GitUnavailable(OSError):
    """No git on `PATH` outside the current folder and the excluded roots. Not a FileNotFoundError, so callers that
    read a missing git as "no Git here" fail closed instead."""


def _forms(path: str) -> set[str]:
    """The lexical and the resolved form of `path`, case-folded as the platform compares paths."""
    return {os.path.normcase(os.path.abspath(path)), os.path.normcase(os.path.realpath(path))}


def _inside(path: set[str], roots: set[str]) -> bool:
    return any(form == root or form.startswith(root.rstrip("\\/") + os.sep) for form in path for root in roots)


def hold_excluded_roots(roots: Iterable[str | os.PathLike[str]]) -> Callable[[], None]:
    """Exclude `roots` (an ask's writable roots) from every `git_program` call in this process until the returned
    release runs, so a Git read that names only one root still skips the others. Concurrent holds add up."""
    forms: set[str] = set()
    for root in roots:
        forms |= _forms(os.fspath(root))
    with _HELD_LOCK:
        _HELD.update(forms)
    released = False

    def release() -> None:
        nonlocal released
        with _HELD_LOCK:
            if not released:
                released = True
                _HELD.subtract(forms)
                for form in forms:
                    if _HELD[form] <= 0:
                        del _HELD[form]
    return release


def git_program(exclude: Iterable[str | os.PathLike[str]] = ()) -> str:
    """The absolute path of the first git on the absolute `PATH` entries. An entry is skipped when it is relative, when
    it lies inside the current folder (only equal to it when that folder is a drive or filesystem root), or when it or
    the git in it lies inside an `exclude` root or a held root (lexically or once links are resolved). Raise
    GitUnavailable when no git remains."""
    roots: set[str] = set()
    for root in exclude:
        roots |= _forms(os.fspath(root))
    with _HELD_LOCK:
        roots |= set(_HELD)
    here: set[str] = set()
    try:
        here = _forms(os.getcwd())
    except OSError:  # a removed current folder: relative entries are skipped anyway
        pass
    here_tree = {form for form in here if os.path.dirname(form) != form}  # a cwd of "/" or "D:\" excludes only itself
    for entry in os.environ.get("PATH", "").split(os.pathsep):
        entry = entry.strip().strip('"')
        if not entry or not os.path.isabs(entry):
            continue
        folder = _forms(entry)
        if folder & here or _inside(folder, here_tree) or _inside(folder, roots):
            continue
        candidate = os.path.join(os.path.abspath(entry), GIT_NAME)
        if not os.path.isfile(candidate) or _inside(_forms(candidate), roots | here_tree):
            continue
        if sys.platform != "win32" and not os.access(candidate, os.X_OK):
            continue
        return candidate
    raise GitUnavailable("git was not found on PATH outside the current folder and the writable roots; install Git "
                         "or put its folder on PATH")


def block_current_folder_search() -> None:
    """Windows: stop this process, and the programs it starts, from finding executables in the current folder."""
    if sys.platform == "win32":
        os.environ[_NO_CWD_SEARCH] = "1"


class GitUnhardened(OSError):
    """A hardened Git read could not be set up (its filter drivers could not be listed) or the drivers changed while it
    ran, so its result may come from a program the repository config named. Callers fail closed, as for no Git."""


# #1236: pinned in the command scope, which Git reads after the system, global, repository and worktree files and
# their includes. No fsmonitor hook or daemon; no hook, traditional (the hooks folder is a path under the Git program
# file, so it never exists) or configured (`hook.<event>.enabled`), on the index or ref writes a read must not make
# anyway; no index refresh write; no submodule recursion, which would start Git under the submodule's own config; no
# signature program; no transport, so no lazy fetch can start an ssh command or a remote helper (`protocol.allow` is
# backed by an empty GIT_ALLOW_PROTOCOL, which outranks every `protocol.<scheme>.allow`); no replace objects, which
# could make HEAD read as a commit that hides a change.
_PINNED_CONFIG = (("core.fsmonitor", "false"), ("core.untrackedCache", "false"), ("diff.autoRefreshIndex", "false"),
                  ("diff.ignoreSubmodules", "dirty"), ("status.submoduleSummary", "false"),
                  ("submodule.recurse", "false"), ("log.showSignature", "false"), ("protocol.allow", "never"),
                  ("hook.post-index-change.enabled", "false"), ("hook.reference-transaction.enabled", "false"),
                  ("gc.auto", "0"), ("maintenance.auto", "false"))
_TRUSTED_ENV = {"GIT_OPTIONAL_LOCKS": "0", "GIT_TERMINAL_PROMPT": "0", "GIT_NO_LAZY_FETCH": "1", "GIT_PAGER": "cat",
                "GIT_ALLOW_PROTOCOL": "", "GIT_NO_REPLACE_OBJECTS": "1"}
_MAX_PARENT_PAIRS = 64
# Reads that pass work-tree content through the clean filter. A filter runs for a path whose attributes (the work
# tree's, the index's or `.git/info/attributes`, all writable by the peer) name a driver, so drivers are pinned off
# by name (an empty command is no filter; `required` off keeps an emptied required driver from failing the read).
_FILTERING = frozenset({"status", "diff"})
# Flags no config can supply: diff runs no external diff or textconv program and, like status, does not start Git
# in a submodule to see whether its work tree is dirty (a moved submodule commit still shows).
_FLAGS = {"diff": ("--no-ext-diff", "--no-textconv", "--ignore-submodules=dirty"),
          "status": ("--ignore-submodules=dirty",)}
FILTER_KEYS = re.compile(r"^filter\.(.+)\.(clean|smudge|process)$", re.IGNORECASE)


def trusted_git_env(program: str, parent: Mapping[str, str] | None = None, *, drivers: Iterable[str] = (),
                    peer_view: bool = False) -> dict[str, str]:
    """`parent` (default: this process's environment) without any `GIT_*` variable, so no inherited `GIT_DIR`,
    `GIT_CONFIG_*`, `GIT_EXTERNAL_DIFF`, `GIT_SSH_COMMAND`, `GIT_EXEC_PATH`, `GIT_ATTR_SOURCE` or trace target applies,
    plus the pinned settings and `drivers` pinned off as `GIT_CONFIG_*` pairs (a driver name may hold `=`, which `-c`
    would misread). `peer_view` is for a probe that must see the config a peer launched with `parent` sees (its
    filter drivers and submodules): it keeps `parent`'s `GIT_*` variables but `GIT_CONFIG`, which redirects only
    `git config`, and `GIT_CONFIG_PARAMETERS`, which Git reads after the pairs and the peer's own launch clears
    (`common.git_display_env`), and appends the pins after the parent's valid pairs."""
    parent = os.environ if parent is None else parent
    start = 0
    if peer_view:
        env = {name: value for name, value in parent.items()
               if name.upper() not in {"GIT_CONFIG", "GIT_CONFIG_PARAMETERS"}}
        count = {name.upper(): value for name, value in parent.items()}.get("GIT_CONFIG_COUNT", "0").strip()
        start = int(count) if re.fullmatch("[0-9]+", count) and int(count) <= _MAX_PARENT_PAIRS else 0
    else:
        env = {name: value for name, value in parent.items() if not name.upper().startswith("GIT_")}
    pins = [*_PINNED_CONFIG, ("core.hooksPath", os.path.join(program, "hooks"))]
    for driver in drivers:
        pins.extend((f"filter.{driver}.{key}", "") for key in ("clean", "smudge", "process"))
        pins.append((f"filter.{driver}.required", "false"))
    written = {**_TRUSTED_ENV, "GIT_CONFIG_COUNT": str(start + len(pins))}
    for offset, (key, value) in enumerate(pins, start):
        written[f"GIT_CONFIG_KEY_{offset}"] = key
        written[f"GIT_CONFIG_VALUE_{offset}"] = value
    if sys.platform == "win32":
        written[_NO_CWD_SEARCH] = "1"
    replaced = {name.upper() for name in written}  # one spelling on Windows, where names ignore case
    return {**{name: value for name, value in env.items() if name.upper() not in replaced}, **written}


def trusted_git_argv(program: str, location: Sequence[str], args: Sequence[str]) -> list[str]:
    """`program`, the global options of a hardened read, `location` (`-C DIR` or `--git-dir=DIR`), then `args` with
    the flags its subcommand needs right after the subcommand."""
    command, rest = (args[0], list(args[1:])) if args else ("", [])
    return [program, "--no-pager", "--no-optional-locks", *location, *([command] if command else []),
            *_FLAGS.get(command, ()), *rest]


def _run(program: str, location: Sequence[str], args: Sequence[str], env: Mapping[str, str],
         timeout: float) -> subprocess.CompletedProcess[bytes]:
    return subprocess.run(trusted_git_argv(program, location, args), cwd=os.path.dirname(program), env=dict(env),
                          capture_output=True, timeout=timeout, check=False, stdin=subprocess.DEVNULL)


def list_filter_drivers(program: str, location: Sequence[str], parent: Mapping[str, str] | None = None, *,
                        timeout: float = 30, peer_view: bool = False) -> tuple[str, ...] | None:
    """Names of the filter drivers the config of the repository at `location` defines in any scope, read by a
    hardened Git; None when Git fails or prints something else."""
    env = trusted_git_env(program, parent, peer_view=peer_view)
    try:
        done = _run(program, location, ("config", "-z", "--name-only", "--get-regexp", FILTER_KEYS.pattern), env,
                    timeout)
    except (OSError, subprocess.SubprocessError):
        return None
    if done.returncode == 1 and not done.stdout:  # no key matched
        return ()
    if done.returncode != 0 or not done.stdout.endswith(b"\0"):
        return None
    drivers: dict[str, None] = {}
    for key in done.stdout[:-1].decode("utf-8", "surrogateescape").split("\0"):
        match = FILTER_KEYS.fullmatch(key)
        if match is None:
            return None
        drivers[match.group(1)] = None
    return tuple(drivers)


def run_trusted_git(location: Sequence[str], *args: str, exclude: Iterable[str | os.PathLike[str]] = (),
                    timeout: float, parent: Mapping[str, str] | None = None, peer_view: bool = False,
                    program: str | None = None) -> subprocess.CompletedProcess[bytes]:
    """Run one Git read (`args`) on the repository `location` names with the config a writable peer controls
    neutralised (#1236). Git is `program` or `git_program(exclude)`, started from its own folder. A `status` or
    `diff` first lists the filter drivers and pins each off, then lists them again; a failed listing or a changed set
    raises GitUnhardened. Residual: a driver a concurrent config writer adds after the first listing runs during the
    read; the second listing fails the read closed only when the driver is still there (docs/permissions.md). The
    Git processes share one `timeout`. Raises GitUnavailable, GitUnhardened, OSError or subprocess.SubprocessError;
    the caller reads the return code."""
    program = program or git_program(exclude)
    deadline = time.monotonic() + timeout

    def remaining() -> float:
        left = deadline - time.monotonic()
        if left <= 0:
            raise subprocess.TimeoutExpired(trusted_git_argv(program, location, args), timeout)
        return left

    drivers: tuple[str, ...] = ()
    filtering = bool(args) and args[0] in _FILTERING
    if filtering:
        listed = list_filter_drivers(program, location, parent, timeout=remaining(), peer_view=peer_view)
        if listed is None:
            raise GitUnhardened("cannot list the repository's Git filter drivers to pin them off")
        drivers = listed
    done = _run(program, location, args, trusted_git_env(program, parent, drivers=drivers,
                                                         peer_view=peer_view), remaining())
    if filtering and list_filter_drivers(program, location, parent, timeout=remaining(),
                                         peer_view=peer_view) != drivers:
        raise GitUnhardened("the repository's Git filter drivers changed during the read")
    return done
