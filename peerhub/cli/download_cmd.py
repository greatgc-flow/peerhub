"""`peerhub download`: save the files a verified peer reply lists (#987). The work is in `peerhub.extensions.download`,
which loads only when this command runs."""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import TYPE_CHECKING, Any

from peerhub._exit_codes import INVALID_ARGUMENTS_EXIT
from peerhub.cli.job_views import read_result
from peerhub.cli.support import error_line
from peerhub.core.text import clean_text

if TYPE_CHECKING:
    from peerhub.cli.arguments import ArgumentParser, Subparsers


def register_download_parser(subparsers: Subparsers) -> None:
    parser = subparsers.add_parser(
        "download", help="Show or save the files a verified reply lists",
        description="Read the file list in a verified reply (peerhub result ID). Without --to it prints the full URLs, "
                    "including signed queries, and connects to nothing. With --to and --host it saves over HTTPS in "
                    "a new private folder (Windows only). The receipt records hosts without URLs. "
                    "See peerhub explain download_refused for the brief to send.",
    )
    parser.add_argument("record_id", metavar="ID", help="Prompt ID, reply ID, STREAM@POSITION or run ID")
    parser.add_argument("--to", metavar="DIR",
                        help="Full path of a new folder below an approved root in <config home>/download-roots.toml. "
                             "PEERHUB_CONFIG_HOME moves the roots file.")
    parser.add_argument("--host", dest="hosts", action="append", default=[], metavar="HOST[,HOST]",
                        help="A host the files may come from, redirects included (repeatable, no wildcards). Name only "
                             "hosts you trust; it is not enough that the list has them")


def validate_download_args(args: argparse.Namespace, parser: ArgumentParser) -> None:
    from peerhub.extensions.download import valid_host

    if (args.to is None) != (not args.hosts):
        parser.error("download --to and --host need each other")
    hosts = [host.strip() for value in args.hosts for host in value.split(",")]
    if not all(host.isascii() and valid_host(host.lower()) for host in hosts):
        parser.error("download --host takes full host names such as files.example.org, separated by commas")
    args.hosts = list(dict.fromkeys(host.lower() for host in hosts))


def _print_text(result: dict[str, Any]) -> None:
    from peerhub.extensions.download import split_url

    files: list[dict[str, Any]] = result["files"]
    if result["status"] == "listed":
        print(f"listed {len(files)} files from {', '.join(result['hosts'])}; nothing was saved")
        for item in files:
            host, _ = split_url(item["url"]) or ("-", "")
            print(f"{item['n']:02d} {host} {item['name']} {clean_text(item['url'])}")
        return
    saved = sum(item["status"] == "saved" for item in files)
    print(f"{result['status']}: {saved} of {len(files)} files saved in {result['to']}")
    for item in files:
        known = (item["bytes"], item["sha256"]) if item["status"] == "saved" else (item["reason"], item["detail"] or "-")
        print(f"{item['n']:02d} {item['status']} {known[0]} {known[1]} {item['name']}")


def run_download(args: argparse.Namespace) -> int:
    from peerhub.extensions import download

    try:
        if args.to is not None:
            download.require_supported()
        code, row, _, _ = read_result(args)
        if row is None:
            return code
        reply: object = json.loads(row["body_json"])
        ids = {"prompt_id": row["prompt_id"], "response_record_id": row["record_id"]}
        result = (download.preview(reply, ids) if args.to is None else
                  download.save(reply, ids, to=args.to, hosts=args.hosts, db=Path(args.db)))
    except download.DownloadRefusal as exc:
        error_line(exc.code, str(exc))
        return INVALID_ARGUMENTS_EXIT
    print(json.dumps(result)) if args.json else _print_text(result)
    failed = sum(item["status"] == "failed" for item in result["files"])
    unwritten = args.to is not None and result["receipt"] is None
    if failed:
        print(f"{failed} of {len(result['files'])} files failed; next: peerhub explain download_refused", file=sys.stderr)
    if unwritten:
        detail = result["receipt_detail"]
        leftover = f" ({detail})" if detail else ""
        print(f"the receipt could not be written{leftover}; the saved files stay", file=sys.stderr)
    return 1 if failed or unwritten else 0
