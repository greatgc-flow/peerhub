"""Command-line entry point for live launch option checks."""
from __future__ import annotations

import argparse
from typing import TYPE_CHECKING

from peerhub._probe_args import add_arguments
from peerhub.cli.support import error_line

if TYPE_CHECKING:
    from peerhub.cli.arguments import Subparsers


def register_probe_parser(subparsers: Subparsers) -> None:
    parser = subparsers.add_parser("probe", help="Verify selected provider CLI launch options")
    parser.supports_json = False
    add_arguments(parser, require_only=True)


def run_probe(args: argparse.Namespace) -> int:
    if args.json:
        raise ValueError("peerhub probe does not support --json")
    try:
        from peerhub.extensions import launch_probe
    except ImportError:
        error_line("probe_unavailable", "the launch probe extension is unavailable")
        return 5
    return launch_probe.run_selected(args.only, args.ag_workspace)
