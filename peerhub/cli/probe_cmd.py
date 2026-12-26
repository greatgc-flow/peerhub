"""Command-line entry point for live launch option checks."""
from __future__ import annotations

import argparse
from typing import TYPE_CHECKING

from peerhub.extensions import launch_probe

if TYPE_CHECKING:
    from peerhub.cli.arguments import Subparsers


def register_probe_parser(subparsers: Subparsers) -> None:
    parser = subparsers.add_parser("probe", help="Verify selected provider CLI launch options")
    parser.supports_json = False
    launch_probe.add_arguments(parser, require_only=True)


def run_probe(args: argparse.Namespace) -> int:
    if args.json:
        raise ValueError("peerhub probe does not support --json")
    return launch_probe.run_selected(args.only, args.ag_workspace)
