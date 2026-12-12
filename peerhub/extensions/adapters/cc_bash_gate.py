"""#676: the cc PreToolUse gate. Claude Code runs it before every Bash command of a PeerHub ask.

Claude Code glob rules cannot express the grant (`*` crosses spaces, a rule cannot say "not a device name"), so the
gate splits the command with the shared token classifier (`grant_classifier`) and denies, with exit code 2, every
command the policy does not grant for the ask's mode. It never allows: a command it passes still has to match the
settings allow rules, which stay as a coarse backstop. Any failure inside `main` denies; the module imports only the
standard library before it, so only a missing interpreter or a hook timeout would end the hook without exit code 2.
"""
from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import cast

DENY_EXIT = 2


def _deny(reason: str) -> int:
    sys.stderr.write(f"PeerHub denied this command: {reason}. No approval is possible; continue without it and report.\n")
    return DENY_EXIT


def decide(event: dict[str, object], *, writable: bool, workspace: str, packages: tuple[str, ...]) -> str | None:
    """None when the policy grants the event's Bash command, else the reason to deny it."""
    from peerhub.extensions.adapters.grant_classifier import allows, command_words
    from peerhub.extensions.adapters.python_grant import inside_workspace, workspace_packages

    if event.get("tool_name") != "Bash":
        return None
    tool_input = event.get("tool_input")
    command = cast("dict[str, object]", tool_input).get("command") if isinstance(tool_input, dict) else None
    if not isinstance(command, str):
        return "no command"
    cwd = event.get("cwd")
    if not isinstance(cwd, str) or Path(cwd).resolve() != Path(workspace).resolve():
        return "commands run only in the workspace directory"
    # A package must exist now, not only at launch: a deleted one would fall back to an installed module.
    present = tuple(name for name in workspace_packages(workspace) if name in packages)
    if not allows(command, writable=writable, packages=present, read_only_checks=True, bash_only=True):
        return "the command is outside this ask's grant (one plain command, unquoted relative arguments)"
    words = command_words(command, bash_only=True)
    if words is None:
        return "the command cannot be read"
    if words[:1] == ["python"] and len(words) > 1 and words[1] != "-m" and not inside_workspace(workspace, words[1]):
        return "the script resolves outside the workspace"
    if words[:2] == ["python", "-m"] and words[2] not in ("pytest", "pyright"):
        if not inside_workspace(workspace, "/".join(words[2].split("."))):
            return "the module resolves outside the workspace"
    return None


def main(argv: list[str] | None = None) -> int:
    try:
        if argv is None:
            # Run as `python -I <this file>`: no working directory or PYTHONPATH on sys.path, so the workspace cannot
            # plant a module; import PeerHub from the tree this file belongs to.
            sys.path.insert(0, str(Path(__file__).resolve().parents[3]))
        args = sys.argv[1:] if argv is None else argv
        writable = "--writable" in args
        workspace = args[args.index("--workspace") + 1]
        packages = tuple(filter(None, args[args.index("--packages") + 1].split(","))) if "--packages" in args else ()
        event = json.loads(sys.stdin.read())
        reason = decide(event, writable=writable, workspace=workspace, packages=packages)
    except Exception as error:  # noqa: BLE001 - fail closed on anything
        return _deny(f"the PeerHub grant gate failed ({type(error).__name__})")
    return 0 if reason is None else _deny(reason)


if __name__ == "__main__":
    sys.exit(main())
