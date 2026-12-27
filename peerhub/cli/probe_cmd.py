"""Command-line entry point for live launch option checks."""
from __future__ import annotations

import argparse
import json
from typing import TYPE_CHECKING

from peerhub._probe_args import add_arguments, breach_argument_error
from peerhub.cli.support import error_line

if TYPE_CHECKING:
    from peerhub.cli.arguments import Subparsers


def register_probe_parser(subparsers: Subparsers) -> None:
    parser = subparsers.add_parser("probe", help="Verify selected provider CLI launch options")
    add_arguments(parser, require_only=True)


def run_probe(args: argparse.Namespace) -> int:
    if (message := breach_argument_error(args.only, args.clear_breach or (), args.reason)) is not None:
        if args.json:
            print(json.dumps({"error": {"code": "invalid_arguments", "message": message}}))
        error_line("invalid_arguments", message, "peerhub probe --help")
        return 2
    try:
        from peerhub.extensions import launch_probe
    except ImportError:
        message = "the launch probe extension is unavailable"
        if args.json:
            print(json.dumps({
                "checks": [{"name": name, "status": "FAIL", "evidence": message, "saved": False}
                           for name in dict.fromkeys(args.only)],
                "error": {"code": "probe_unavailable", "message": message},
            }))
        error_line("probe_unavailable", message)
        return 5
    if args.json:
        checks: list[launch_probe.ProbeResult] = []
        rc = launch_probe.run_selected(args.only, args.ag_workspace, results=checks,
                                       clear_breaches=args.clear_breach or (), reason=args.reason)
        print(json.dumps({"checks": checks}))
        return rc
    return launch_probe.run_selected(args.only, args.ag_workspace,
                                     clear_breaches=args.clear_breach or (), reason=args.reason)
