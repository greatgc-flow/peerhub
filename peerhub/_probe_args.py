"""Launch probe names and arguments shared by the CLI and checkout wrapper."""
from __future__ import annotations

import argparse
from pathlib import Path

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
    "ag.read_only_tools",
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
