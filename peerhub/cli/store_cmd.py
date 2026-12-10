"""Offline store maintenance commands."""
from __future__ import annotations

import argparse
import sqlite3
from pathlib import Path
from typing import TYPE_CHECKING

from peerhub.cli.output import emit
from peerhub.cli.store_select import report_missing_store
from peerhub.cli.support import error_line
from peerhub.core.schema_version import SchemaVersionError
from peerhub.core.text import clean_text

if TYPE_CHECKING:
    from peerhub.cli.arguments import Subparsers


def register_store_parser(subparsers: Subparsers) -> None:
    store = subparsers.add_parser("store", help="Maintain a settled store")
    actions = store.add_subparsers(dest="action", required=True, metavar="{retarget}")
    retarget = actions.add_parser("retarget", help="Preview or apply a workspace root move",
                                  description="Preview stored path changes after a workspace move. With --apply, "
                                              "update a settled store after verifying a backup.")
    retarget.add_argument("--from", dest="old_root", required=True, metavar="OLD", help="Previous absolute workspace root")
    retarget.add_argument("--to", dest="new_root", required=True, metavar="NEW", help="New absolute workspace root")
    retarget.add_argument("--apply", action="store_true", help="Write changes after verifying a backup")


def run_store(args: argparse.Namespace) -> int:
    from peerhub.cli.store_retarget import DRY_RUN, retarget

    db = Path(args.db).resolve()
    if report_missing_store(db, json_output=args.json, source=args.db_source,
                            selected=args.db_source in ("explicit", "env")):
        return 5
    try:
        report = retarget(db, args.old_root, args.new_root, apply=args.apply)
    except (OSError, sqlite3.Error, SchemaVersionError, ValueError) as exc:
        code = 6 if isinstance(exc, SchemaVersionError) else 2 if isinstance(exc, ValueError) else 4
        if args.json:
            emit({"status": "FAILED", "error": str(exc)}, True)
        else:
            error_line("store_retarget_failed", clean_text(str(exc)), "peerhub store retarget --help")
        return code

    if args.json:
        emit(report, True)
        return 0
    print(f"Store {clean_text(str(db))}")
    for name, column in report["columns"].items():
        print(f"{name}: {column['count']}")
        for sample in column["samples"]:
            print(f"  {clean_text(sample['before'])} -> {clean_text(sample['after'])}")
    print("Not rewritable (counts across the store):")
    for name, count in report["not_rewritable"].items():
        print(f"  {name}: {count}")
    print(report["consequence"])
    if args.apply:
        print(f"Remaining stale paths: {report.get('remaining_stale_count')} "
              f"({report.get('remaining_old_root_count')} paths under OLD)")
        print(f"Verified backup: {clean_text(report.get('backup_path'))}")
        print(clean_text(report.get("restore")))
    else:
        print(DRY_RUN)
    return 0
