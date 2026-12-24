"""#676: the cc PreToolUse gate, the only allow path for cc Bash commands.

The per-ask settings carry no Bash allow rule, so a Bash call runs only when this gate prints an explicit `allow`
decision. Claude Code treats a hook that times out, cannot start or exits with a code other than 0 or 2 as a
non-blocking error and falls back to the permission rules, which then grant nothing; exit code 2 denies outright.
The gate splits the command with the shared token classifier (`grant_classifier`) and allows only what the policy
grants for the ask's mode; anything else, including a malformed event, denies.

Claude Code runs a snapshot of this module and its two imports (`gate_snapshot`) under `python -I -S`, from a
directory outside the workspace, so edits in the checkout cannot change its decisions. It imports only the standard
library and the snapshot.
"""
from __future__ import annotations

import json
import os
import sys
from collections.abc import Callable
from pathlib import Path
from typing import cast

DENY_EXIT = 2
_ALLOW = {"hookSpecificOutput": {"hookEventName": "PreToolUse", "permissionDecision": "allow",
                                 "permissionDecisionReason": "PeerHub grant"}}


def _deny(reason: str) -> int:
    sys.stderr.write(f"PeerHub denied this command: {reason}. No approval is possible; continue without it and report.\n")
    return DENY_EXIT


_REPARSE_POINT = 0x400  # FILE_ATTRIBUTE_REPARSE_POINT: symlinks, junctions and other Windows reparse points


def path_check(workspace: str) -> Callable[[str, bool], bool]:
    """The classifier's `path_ok` (#787): a workspace-relative operand without a root, drive, `..`, `:` (drive, stream
    or `CON:` device alias) or device name, whose every component is read with lstat, never followed: no symlink,
    junction or other reparse point, directories on the way, and an ordinary file or directory at the end (no FIFO,
    socket or device, which could block). Every component must exist, except that with `may_be_new` the path may stop
    at a missing name: nothing below it can be a link. The operand is joined under the resolved workspace, so no
    case-folded comparison is involved."""
    import stat

    from peerhub.extensions.adapters.grant_classifier import names_device

    base = Path(workspace).resolve()

    def ok(word: str, may_be_new: bool) -> bool:
        parts = [part for part in word.split("/") if part not in ("", ".")]
        if word.startswith("/") or ":" in word or ".." in parts or names_device(word, "/"):
            return False
        current, mode = base, stat.S_IFDIR
        for part in parts:
            if not stat.S_ISDIR(mode):
                return False
            current = current / part
            try:
                info = os.lstat(current)
            except FileNotFoundError:
                return may_be_new
            except OSError:
                return False
            if stat.S_ISLNK(info.st_mode) or getattr(info, "st_file_attributes", 0) & _REPARSE_POINT:
                return False
            mode = info.st_mode
        return stat.S_ISDIR(mode) or stat.S_ISREG(mode)

    return ok


def native_rg(cwd: str, roots: tuple[str, ...]) -> bool:
    """S3c: whether the `rg` that Bash would run, found as close as the hook can (PATH in order, `rg` before
    `rg.exe`, a relative or empty entry under the cwd), is a regular file outside every ask root. On Windows it must
    be an `.exe`: an extensionless `rg` is a script whose MSYS shell can follow emulated links the lstat check passes.
    The hook cannot see Bash's own PATH changes, aliases or functions; PATH itself is host-controlled."""
    import stat

    bases = [Path(root).resolve() for root in roots]
    for entry in os.environ.get("PATH", "").split(os.pathsep):
        for name in ("rg", "rg.exe") if os.name == "nt" else ("rg",):
            try:
                found = Path(cwd, entry, name).resolve(strict=True)
                regular = stat.S_ISREG(os.stat(found).st_mode)
            except (OSError, RuntimeError):
                continue
            if regular and (os.name == "nt" or os.access(found, os.X_OK)):
                native = os.name != "nt" or found.suffix.lower() == ".exe"
                return native and not any(found.is_relative_to(base) for base in bases)
    return False


def decide(event: object, *, writable: bool, workspace: str, packages: tuple[str, ...],
           roots: tuple[str, ...] = ()) -> str | None:
    """None when the policy grants the event's Bash command, else the reason to deny it."""
    from peerhub.extensions.adapters.grant_classifier import allows, command_words, python_command
    from peerhub.extensions.adapters.python_grant import (
        module_entry, private_cache, script_entry, shadowed_checks, workspace_packages)

    if not isinstance(event, dict):
        return "malformed hook event"
    fields = cast("dict[str, object]", event)
    if fields.get("hook_event_name") != "PreToolUse" or fields.get("tool_name") != "Bash":
        return "malformed hook event"
    tool_input = fields.get("tool_input")
    command = cast("dict[str, object]", tool_input).get("command") if isinstance(tool_input, dict) else None
    if not isinstance(command, str) or not command:
        return "no command"
    cwd = fields.get("cwd")
    try:
        # Directory identity, not a case-folded path comparison: on case-sensitive NTFS `ws` and `WS` are distinct.
        same = isinstance(cwd, str) and os.path.samefile(cwd, workspace)
    except (OSError, ValueError):
        same = False
    if not same:
        return "commands run only in the workspace directory"
    # A package must exist now, not only at launch: a deleted one would fall back to an installed namesake.
    present = tuple(name for name in workspace_packages(workspace) if name in packages)
    if not allows(command, writable=writable, packages=present, read_only_checks=True, bash_only=True,
                  path_ok=path_check(workspace)):
        if command.split(maxsplit=1)[:1] == ["git"]:
            return (
                "this Git command is not granted. Git commands run from the working directory. Write one plain "
                "command without quotes, % or absolute paths, and name a commit by hash, branch or tag, not HEAD^ or "
                "HEAD~1. For the full HEAD hash, use git log -1 --format=raw. Git reads are git status, ls-files, grep "
                "and log, with common flags only (such as --oneline, --stat or -3); diff and show need "
                "--no-ext-diff --no-textconv first, as does log -p, -G WORD or -S WORD")
        return "the command is outside this ask's grant (one plain command, unquoted relative arguments)"
    words = command_words(command, bash_only=True)
    if words is None:
        return "the command cannot be read"
    if words[:1] == ["rg"] and not native_rg(workspace, (workspace, *roots)):
        return "the rg on PATH is not a native program outside the ask's roots"
    if (python := python_command(words)) is None:
        return None
    flags, words = python  # `allows` granted it, so words is `-m MODULE ...` or `SCRIPT ...`
    # Owner decision 2026-12-16: a read-only `-I -B SCRIPT` runs. -I keeps the script's directory and the working
    # directory off sys.path. If the script adds the workspace to sys.path itself, checkout `__pycache__` bytecode (for
    # example from an earlier writable ask) may load, because -I ignores the private PYTHONPYCACHEPREFIX. Accepted: -B
    # stops writes, so the read-only ask adds no bytecode. `-I` with `-m` (pytest, Pyright, modules) stays denied.
    if not writable and "-I" in flags and words[:1] == ["-m"]:
        return "-I ignores the private bytecode cache prefix of read-only asks; run -m without -I"
    if words[:1] != ["-m"] and not script_entry(workspace, words[0]):
        return "the script is not a plain file inside the workspace"
    # Isolated mode (-I) keeps the working directory off sys.path, so only a plain run can import a namesake.
    if words[:1] == ["-m"] and "-I" not in flags and words[1] in shadowed_checks(workspace):
        return f"a workspace file or directory shadows the installed {words[1]}"
    if words[:1] == ["-m"] and words[1] not in ("pytest", "pyright"):
        # -P or PYTHONSAFEPATH would drop the workspace from the front of sys.path and run an installed namesake.
        if os.environ.get("PYTHONSAFEPATH") or not module_entry(workspace, words[1]):
            return "the module does not resolve to plain files inside the workspace"
        if not writable and not private_cache(workspace, os.environ.get("PYTHONPYCACHEPREFIX")):
            return "cached bytecode could replace the module's sources (no private PYTHONPYCACHEPREFIX)"
    return None


def main(argv: list[str] | None = None) -> int:
    try:
        if argv is None:
            # `python -I -S <snapshot>/peerhub/extensions/adapters/cc_bash_gate.py`: no working directory, PYTHONPATH
            # or site-packages on sys.path, so PeerHub imports resolve to the snapshot only.
            sys.path.insert(0, str(Path(__file__).resolve().parents[3]))
        args = sys.argv[1:] if argv is None else argv
        writable = "--writable" in args
        workspace = args[args.index("--workspace") + 1]
        packages = tuple(filter(None, args[args.index("--packages") + 1].split(","))) if "--packages" in args else ()
        roots = tuple(args[index + 1] for index, arg in enumerate(args) if arg == "--root")
        event: object = json.loads(sys.stdin.read())
        reason = decide(event, writable=writable, workspace=workspace, packages=packages, roots=roots)
    except Exception as error:  # noqa: BLE001 - fail closed on anything
        return _deny(f"the PeerHub grant gate failed ({type(error).__name__})")
    if reason is not None:
        return _deny(reason)
    sys.stdout.write(json.dumps(_ALLOW))
    return 0


if __name__ == "__main__":
    sys.exit(main())
