"""peerhub run: submit work to the run worker and read the completion inbox (off unless PEERHUB_RUN_WORKER=1)."""
from __future__ import annotations

import argparse
import json
import sqlite3
from contextlib import closing
from dataclasses import asdict
from pathlib import Path
from typing import TYPE_CHECKING, Any

from peerhub.cli.run_scope import RUNS_DB, RUNS_WAKE, read_run_generation, run_caller_id, run_scope
from peerhub.cli.support import error_line

if TYPE_CHECKING:
    from peerhub.cli.arguments import Subparsers
    from peerhub.extensions.run_worker import RunScope, RunStore, Wake


def register_run_parser(subparsers: Subparsers) -> None:
    run = subparsers.add_parser(
        "run", help="Submit detached runs and read the completion inbox (disabled by default)",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="Disabled by default. Set PEERHUB_RUN_WORKER=1 to enable.\n"
               "Use the same caller and store throughout:\n"
               "  peerhub run submit STREAM --request-key ID --ask-json JSON\n"
               "  peerhub run work\n"
               "  peerhub run await --timeout 30  (or peerhub run inbox)\n"
               "  peerhub result RUN_ID --full\n"
               "  peerhub run ack CURSOR          (from the last inbox row read)",
    )
    actions = run.add_subparsers(dest="run_action", required=True, metavar="{submit,inbox,await,ack,work}")
    submit = actions.add_parser("submit", help="Commit an ask snapshot and print its run ID")
    submit.add_argument("stream", help="Stream the run belongs to")
    submit.add_argument("--request-key", required=True, help="Idempotency key; a retry returns the same run ID")
    submit.add_argument("--ask-json", required=True,
                        help='Immutable ask parameters. Required strings: peer and prompt. '
                             'Minimal JSON object: {"peer":"cx","prompt":"Summarize this task"}')
    inbox = actions.add_parser("inbox", help="List unread completions and holds for this caller")
    inbox.add_argument("--ack", action="store_true", help="Acknowledge every row shown")
    wait = actions.add_parser("await", help="Wait for completions after a cursor")
    wait.add_argument("--after", help="Cursor from a previous inbox row (default: the acknowledged cursor)")
    wait.add_argument("--timeout", type=float, default=0, help="Seconds to wait (default %(default)s)")
    ack = actions.add_parser("ack", help="Advance the durable inbox cursor")
    ack.add_argument("cursor", help="Cursor from the last inbox row read")
    actions.add_parser("work", help="Deliver this caller's pending runs and queued follow-ups in the foreground, then exit",
                       description="Deliver this caller's pending runs and queued follow-ups in the foreground, then exit. "
                                   "Set PEERHUB_RUN_WORKER=1 to enable delivery.")


def run_run(args: argparse.Namespace) -> int:
    try:
        from peerhub.extensions import caller, run_worker
    except ImportError:
        error_line("run_unavailable", "the run worker extension is unavailable")
        return 5

    if not run_worker.enabled():
        error_line("run_disabled", f"detached runs are off; set {run_worker.ENABLE_ENV}=1 after row 101 approval")
        return 2
    base = Path(args.db).parent
    detail = caller.detect_caller()
    if not run_caller_id(detail):
        error_line("run_caller_unidentified", "no session or owner token; a label is not an identity")
        return 2
    scope = run_scope(detail, read_run_generation(args.db))
    if scope is None:
        error_line("run_generation_missing", "workspace.generation is missing or empty beside the database")
        return 2
    wake = run_worker.Wake(base / RUNS_WAKE)
    json_output = getattr(args, "json", False)
    with closing(sqlite3.connect(base / RUNS_DB, timeout=30)) as conn:
        store = run_worker.RunStore(conn)
        match args.run_action:
            case "submit":
                try:
                    if not isinstance(json.loads(args.ask_json), dict):
                        raise ValueError("ask must be a JSON object")
                    run_id = store.submit(scope, args.request_key, args.stream, args.ask_json)
                except ValueError as error:
                    error_line("run_submit_rejected", str(error))
                    return 2
                print(json.dumps({"run_id": run_id}) if json_output else run_id)
                wake.signal()
                return 0
            case "work":
                return _work(args.db, store, scope, wake, json_output)
            case "ack":
                try:
                    cursor = store.ack(scope, args.cursor)
                except ValueError as error:
                    error_line("run_ack_rejected", str(error))
                    return 2
                print(json.dumps({"cursor": cursor}) if json_output else cursor)
                return 0
            case "await":
                try:
                    rows = store.await_page(scope, after=args.after, timeout=args.timeout)
                except ValueError as error:
                    error_line("run_await_rejected", str(error))
                    return 2
            case _:
                try:
                    rows = store.inbox(scope)
                    if args.ack and rows:
                        store.ack(scope, rows[-1].cursor)
                except ValueError as error:
                    error_line("run_inbox_rejected", str(error))
                    return 2
    if json_output:
        print(json.dumps([{**asdict(row), "cursor": row.cursor} for row in rows]))
    else:
        for row in rows:
            print(f"{row.cursor}\t{row.run_id}\t{row.stream}\t{row.outcome}")
    return 0


def _work(db: str, store: RunStore, scope: RunScope, wake: Wake, json_output: bool) -> int:
    """One foreground drain: reconcile and launch runs, then recover and deliver queued follow-ups. No scheduler."""
    from peerhub.cli import followup_cmd
    from peerhub.extensions import ask as ask_module, run_launcher, run_worker

    def ask_fn(*args: Any, **kwargs: Any) -> dict[str, Any]:
        return ask_module.ask(*args, **kwargs)

    runs_error = None
    try:
        settled = run_worker.run_pending(store, scope, run_launcher.BridgeLauncher(db, ask_fn=ask_fn), wake,
                                         run_launcher.owner_alive, run_launcher.bridge_receipt(db))
    except Exception as error:  # a claimed run is left for owner-exit reconciliation; the follow-ups still drain
        settled, runs_error = 0, type(error).__name__
    try:
        from peerhub.extensions.followup_queue import FollowupScope
    except ImportError:
        streams: list[dict[str, Any]] = []
    else:
        streams = followup_cmd.drain(db, FollowupScope(scope.caller, scope.generation), ask_fn=ask_fn)
    failed = runs_error is not None or any(o["status"] == "error" for row in streams for o in row["outcomes"])
    if json_output:
        print(json.dumps({"runs_settled": settled, "runs_error": runs_error, "followups": streams}))
        return int(failed)
    print(f"runs_settled\t{settled}" + (f"\terror\t{runs_error}" if runs_error else ""))
    for stream in streams:
        for outcome in stream["outcomes"]:
            print(f"{stream['stream']}\t{stream['peer']}\t{outcome['status']}\t{outcome['reason'] or '-'}"
                  f"\t{outcome['receipt_ref'] or '-'}")
    return int(failed)
