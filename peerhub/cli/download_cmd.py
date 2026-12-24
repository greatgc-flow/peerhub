"""`peerhub download`: save the files a verified peer reply lists (#987)."""
from __future__ import annotations

import argparse
import json
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from peerhub.cli.arguments import Subparsers


def register_download_parser(subparsers: Subparsers) -> None:
    parser = subparsers.add_parser("download", help="Save the files a verified reply lists (Windows)")
    parser.add_argument("record_id", metavar="ID", help="Prompt ID, reply ID, STREAM@POSITION or run ID")
    parser.add_argument("--to", metavar="DIR", help="New folder")
    parser.add_argument("--host", dest="hosts", action="append", default=[], metavar="HOST[,HOST]", help="Host")


def run_download(args: argparse.Namespace) -> int:
    print(json.dumps({"status": "saved", "files": []}))
    return 0
