"""`peerhub host-check`: inspect, verify and approve the owner's host-check allowlist (#1213). Nothing is run."""
from __future__ import annotations

import argparse
import os
from pathlib import Path
from typing import TYPE_CHECKING, Any

from peerhub.cli.arguments import WORKSPACE_OPTIONS
from peerhub.cli.output import emit

if TYPE_CHECKING:
    from peerhub.cli.arguments import Subparsers


def register_host_check_parser(subparsers: Subparsers) -> None:
    parser = subparsers.add_parser("host-check", help="Inspect and approve host checks for writable cx asks (Windows)",
                                   description="Host checks are owner-approved commands PeerHub may run on the host "
                                               "after a writable cx turn (`peerhub ask cx --host-check ID`). "
                                               "The allowlist is <config home>/host-checks.toml; see peerhub explain host_check.")
    actions = parser.add_subparsers(dest="host_check_action", required=True, metavar="{list,show,verify,approve}")
    actions.add_parser("list", help="List the allowlist entries and whether the file is approved")
    show = actions.add_parser("show", help="Print one entry")
    show.add_argument("id", help="Host check id from the allowlist")
    verify = actions.add_parser("verify", help="Run every static check for an entry and workspace without running it")
    verify.add_argument("id", help="Host check id from the allowlist")
    verify.add_argument(*WORKSPACE_OPTIONS, help="Workspace the ask would use (the current directory when omitted)")
    verify.add_argument("--host-check-arg", action="append", default=[], metavar="NAME=VALUE",
                        help="A slot value, as for peerhub ask --host-check-arg (repeatable)")
    verify.add_argument("--expect-paths", action="append", default=[], metavar="GLOB",
                        help="The globs the ask would pass (repeatable; every path when omitted)")
    actions.add_parser("approve", help="Record the digests of the allowlist and its programs as approved")


def _entry(entry: Any) -> dict[str, Any]:
    return {"id": entry.id, "argv": list(entry.argv), "slots": dict(entry.slots), "env": list(entry.env),
            "timeout_seconds": entry.timeout_seconds, "appdata_in_scratch": entry.appdata_in_scratch}


def run_host_check(args: argparse.Namespace) -> int:
    from peerhub.extensions.adapters import host_check

    action = args.host_check_action
    if action == "approve":
        record = host_check.approve()
        emit({"status": "approved", "allowlist": str(host_check.allowlist_path()),
              "allowlist_sha256": record["allowlist_sha256"], "programs": record["programs"]}, args.json)
        return 0
    allowlist = host_check.read_allowlist()
    if action == "list":
        approved: str = "yes"
        try:
            for repo in allowlist.repos:
                for entry in repo.checks.values():
                    host_check.check_approved(allowlist, entry)
        except host_check.HostCheckRefusal as exc:
            approved = exc.reason
        emit({"allowlist": str(allowlist.path), "allowlist_sha256": allowlist.digest, "approved": approved,
              "repos": [{"root": repo.root, "checks": sorted(repo.checks)} for repo in allowlist.repos]}, args.json)
        return 0
    found = allowlist.entry(args.id)
    if found is None:
        raise host_check.HostCheckRefusal("unknown_check", f"no host check {args.id!r} in {allowlist.path}")
    repo, entry = found
    if action == "show":
        emit({"root": repo.root, **_entry(entry)}, args.json)
        return 0
    expect = [glob.strip() for value in args.expect_paths for glob in value.split(",") if glob.strip()] or ["**"]
    plan = host_check.plan(args.id, args.host_check_arg, workspace=Path(args.workspace or os.getcwd()), writable=True,
                           kind="cx", expect_paths=expect)
    emit({"status": "ready", "id": entry.id, "root": repo.root, "base": plan.base, "argv": host_check.redacted_argv(plan),
          "expect_paths": expect,
          "program_fingerprint": plan.program_fingerprint, "integrity": "low", "network": "not_restricted"}, args.json)
    return 0
