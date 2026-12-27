"""Launch probe names and arguments shared by the CLI and checkout wrapper."""
from __future__ import annotations

import argparse
from collections.abc import Sequence
from pathlib import Path

BREACH_CLEAR_PROBE = "ag.read_only_tools"

PROBE_NAMES = (
    "cc.setting_sources",
    "cc.restricted",
    "cc.disable_claude_mds",
    "cc.no_session_persistence",
    "cc.no_write_tools",
    "cx.ephemeral",
    "cx.bounded_retries",
    "cc.structured_output",
    "cx.structured_output",
    "ag.sandbox_read_only",
    "ag.sandbox_writable",
    BREACH_CLEAR_PROBE,
)


def add_arguments(parser: argparse.ArgumentParser, *, require_only: bool) -> None:
    parser.add_argument("--live", action="store_true", required=True, help="opt in to provider CLI launches and quota use")
    choices_help = "probe just this named option (repeatable)"
    if require_only:
        choices_help += ". Choices: %(choices)s"
    parser.add_argument("--only", action="append", choices=PROBE_NAMES, required=require_only,
                        metavar="PEER.OPTION" if require_only else None, help=choices_help)
    parser.add_argument("--ag-workspace", type=Path,
                        help="trusted parent for disposable ag workspaces (default: current directory)")
    parser.add_argument("--clear-breach", action="append", metavar="ID",
                        help="clear this active breach after a full PASS (repeatable, requires only ag.read_only_tools)")
    parser.add_argument("--reason", help="record why the named breaches were reviewed and cleared")


def breach_argument_error(only: Sequence[str] | None, clear_breaches: Sequence[str], reason: str | None) -> str | None:
    if not clear_breaches:
        return "--reason requires --clear-breach" if reason is not None else None
    if tuple(only or ()) != (BREACH_CLEAR_PROBE,):
        return f"--clear-breach requires {BREACH_CLEAR_PROBE} as the sole --only"
    if not reason or not reason.strip():
        return "--clear-breach requires a nonblank --reason"
    return None
