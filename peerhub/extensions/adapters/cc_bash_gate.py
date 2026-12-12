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
from pathlib import Path
from typing import cast

DENY_EXIT = 2
_ALLOW = {"hookSpecificOutput": {"hookEventName": "PreToolUse", "permissionDecision": "allow",
                                 "permissionDecisionReason": "PeerHub grant"}}


def _deny(reason: str) -> int:
    sys.stderr.write(f"PeerHub denied this command: {reason}. No approval is possible; continue without it and report.\n")
    return DENY_EXIT


def decide(event: object, *, writable: bool, workspace: str, packages: tuple[str, ...]) -> str | None:
    """None when the policy grants the event's Bash command, else the reason to deny it."""
    from peerhub.extensions.adapters.grant_classifier import allows, command_words
    from peerhub.extensions.adapters.python_grant import module_entry, script_entry, shadowed_checks, workspace_packages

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
    if not isinstance(cwd, str) or Path(cwd).resolve() != Path(workspace).resolve():
        return "commands run only in the workspace directory"
    # A package must exist now, not only at launch: a deleted one would fall back to an installed namesake.
    present = tuple(name for name in workspace_packages(workspace) if name in packages)
    if not allows(command, writable=writable, packages=present, read_only_checks=True, bash_only=True):
        return "the command is outside this ask's grant (one plain command, unquoted relative arguments)"
    words = command_words(command, bash_only=True)
    if words is None:
        return "the command cannot be read"
    if words[:1] == ["python"] and words[1:2] != ["-m"] and not script_entry(workspace, words[1]):
        return "the script is not a plain file inside the workspace"
    if words[:2] == ["python", "-m"] and words[2] in shadowed_checks(workspace):
        return f"a workspace file or directory shadows the installed {words[2]}"
    if words[:2] == ["python", "-m"] and words[2] not in ("pytest", "pyright"):
        # -P or PYTHONSAFEPATH would drop the workspace from the front of sys.path and run an installed namesake.
        if os.environ.get("PYTHONSAFEPATH") or not module_entry(workspace, words[2]):
            return "the module does not resolve to plain files inside the workspace"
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
        event: object = json.loads(sys.stdin.read())
        reason = decide(event, writable=writable, workspace=workspace, packages=packages)
    except Exception as error:  # noqa: BLE001 - fail closed on anything
        return _deny(f"the PeerHub grant gate failed ({type(error).__name__})")
    if reason is not None:
        return _deny(reason)
    sys.stdout.write(json.dumps(_ALLOW))
    return 0


if __name__ == "__main__":
    sys.exit(main())
