"""PeerHub CLI entry point and command dispatch."""
from __future__ import annotations

import argparse
import os
import sqlite3
import sys
from pathlib import Path
from typing import Any, cast

from peerhub._console import tolerant_streams
from peerhub._exit_codes import INVALID_ARGUMENTS_EXIT
from peerhub._version import __version__
from peerhub.cli import (
    account_cmd, ask_cmd, batch_cmd, core_cmd, diag_cmd, download_cmd, followup_cmd, host_check_cmd, observation_cmd, profile_cmd,
    run_cmd, session_cmd, sandbox_cmd, statusline_cmd, store_cmd, temp_cmd,
)
from peerhub.cli.arguments import ArgumentParser
from peerhub.cli.ask_cmd import with_writable
from peerhub.cli.explain_cmd import register_explain_parser, run_explain
from peerhub.cli.guide import register_guide_parser, render_guide, run_guide
from peerhub.cli.job_views import register_result_parser, register_show_parser, run_result, run_show
from peerhub.cli.monitor import register_monitor_parser, run_monitor_command
from peerhub.cli.store_select import DEFAULT_DB_PATH, report_missing_store, select_store
from peerhub.cli.support import error_line, not_found, store_busy_line
from peerhub.cli.update import register_update_parser, run_update, validate_update_args
from peerhub.core.schema_version import SchemaVersionError
from peerhub.core.store import (
    CasMismatchError,
    IdempotencyConflictError,
    StorageCorruptError,
    StorageFullError,
    StorageReadOnlyError,
    UnknownReferenceError,
    is_storage_busy,
)

__all__ = ["build_parser", "main", "with_writable"]


def build_parser(prog: str = "peerhub") -> ArgumentParser:
    description = "PeerHub CLI"
    parser = ArgumentParser(
        prog=prog, description=description,
        epilog='Advanced: stream, record, offset. Start with peerhub guide and peerhub explain setup. '
               'First ask: peerhub --db DB ask <peer> "prompt" --profile <profile> '
               '--stream ID --request-id R1 --verbose',
    )
    parser.add_argument("--version", "-v", "-V", action="version", version=f"peerhub {__version__}")
    parser.add_argument("--db", default=DEFAULT_DB_PATH, help="Path to SQLite database")
    subparsers = parser.add_subparsers(dest="subcommand", required=True, metavar="COMMAND")

    core_cmd.register_core_parser(subparsers)
    ask_cmd.register_ask_parser(subparsers)
    account_cmd.register_account_parser(subparsers)
    batch_cmd.register_batch_parser(subparsers)
    run_cmd.register_run_parser(subparsers)
    followup_cmd.register_followup_parser(subparsers)
    profile_cmd.register_profile_parser(subparsers)
    ask_cmd.register_outcome_parser(subparsers)
    session_cmd.register_session_parser(subparsers)
    observation_cmd.register_observation_parser(subparsers)
    register_monitor_parser(subparsers)
    diag_cmd.register_diag_parser(subparsers)
    store_cmd.register_store_parser(subparsers)
    sandbox_cmd.register_sandbox_parser(subparsers)
    temp_cmd.register_temp_parser(subparsers)
    host_check_cmd.register_host_check_parser(subparsers)
    statusline_cmd.register_statusline_parser(subparsers)
    register_update_parser(subparsers)
    register_explain_parser(subparsers)
    register_guide_parser(subparsers)
    register_show_parser(subparsers)
    register_result_parser(subparsers)
    download_cmd.register_download_parser(subparsers)
    review = subparsers.add_parser("review", help="Inspect framed scoring reviews")
    review_actions = review.add_subparsers(dest="review_action", required=True, metavar="{summary}")
    summary = review_actions.add_parser("summary", help="Summarize scores and finding counts")
    summary.add_argument("paths", nargs="+", metavar="PATH", help="UTF-8 review file paths in output order")
    summary.add_argument("--expect-sha", metavar="SHA", help="Require every review's Reviewed-SHA to match SHA")

    def configure_options(node: argparse.ArgumentParser) -> None:
        if "--json" not in node._option_string_actions:
            node.add_argument("--json", action="store_true", default=argparse.SUPPRESS)
        node._option_string_actions["--json"].default = argparse.SUPPRESS
        node._option_string_actions["--json"].help = "Machine-readable JSON output"  # one text for every --json (#401)
        for action in node._actions:
            if action.dest == "record_id" and node.prog == f"{prog} show ask":
                action.help = "ID of the retained ask prompt"
            choices = cast(object, action.choices)
            if isinstance(choices, dict):
                for child in cast(dict[str, object], choices).values():
                    if isinstance(child, argparse.ArgumentParser):
                        configure_options(child)
    subparsers._choices_actions[:] = [action for action in subparsers._choices_actions
                                     if action.dest not in {"stream", "record", "offset"}]
    configure_options(parser)
    parser.set_defaults(json=False)
    return parser


def _dispatch_command(args: argparse.Namespace, parser: argparse.ArgumentParser) -> int:
    match args.subcommand:
        case "ask":
            return ask_cmd.run_ask(args)
        case "account":
            return account_cmd.run_account(args)
        case "batch":
            return batch_cmd.run_batch(args)
        case "run":
            return run_cmd.run_run(args)
        case "followup":
            return followup_cmd.run_followup(args)
        case "profile":
            return profile_cmd.run_profile(args)
        case "outcome":
            return ask_cmd.run_outcome(args)
        case "session":
            return session_cmd.run_session(args)
        case "monitor":
            return run_monitor_command(args, parser)
        case "observation":
            return observation_cmd.run_observation(args)
        case "diag":
            return diag_cmd.run_diag(args, parser)
        case "store":
            return store_cmd.run_store(args)
        case "sandbox":
            return sandbox_cmd.run_sandbox(args)
        case "temp":
            return temp_cmd.run_temp(args)
        case "host-check":
            return host_check_cmd.run_host_check(args)
        case "statusline":
            return statusline_cmd.run_statusline(args)
        case "update":
            return run_update(args)
        case "explain":
            return run_explain(args)
        case "show":
            return run_show(args)
        case "result":
            return run_result(args)
        case "download":
            return download_cmd.run_download(args)
        case "review":
            from peerhub.cli.review import run_review_summary

            return run_review_summary(args.paths, json_output=args.json, expect_sha=args.expect_sha)
        case "guide":
            return run_guide(args)
        case _:
            return core_cmd.run_core(args)


def _select_command_store(args: argparse.Namespace, explicit_db: bool) -> None:
    if args.subcommand == "statusline":
        if explicit_db:
            args._explicit_db = args.db
        return
    if args.subcommand == "batch" and args.chain:
        args.chain_store_input = args.db if explicit_db else os.environ.get("PEERHUB_DB")
    workspace = Path(args.workspace) if args.subcommand in ("ask", "profile") and getattr(args, "workspace", None) else None
    if getattr(args, "exclusive_writable_root", None) is not None:
        workspace = None  # #1301: that folder may hold no store, so discovery starts where the caller is
    offline = args.subcommand == "ask" and (args.dry_run or args.capabilities)
    selection = select_store(args.db, discover=not explicit_db, workspace_root=workspace, allow_process=not offline)
    args.db, args.db_source = selection.path, selection.source


def _report_command_missing_store(args: argparse.Namespace) -> bool:
    if args.subcommand == "ask" and args.capabilities:
        return False  # a built-in peer needs no store to answer
    monitor_action = getattr(args, "monitor_action", None)
    check_selected_store = args.subcommand in {"show", "result", "download", "followup"} or (
        args.subcommand == "monitor" and monitor_action == "orphan-override"
    )
    # Diag and batch check their own stores after validating their inputs.
    store_command = check_selected_store or args.subcommand in {
        "ask", "account", "session", "observation",
        "peer", "stream", "record", "offset", "collection",
    } or (args.subcommand == "monitor" and monitor_action in (None, "repair"))
    source = getattr(args, "db_source", None)
    selected = source in ("explicit", "env")
    if not store_command or (selected and not check_selected_store):
        return False
    ask = args.subcommand == "ask"
    if ask and ask_cmd.report_compact_missing_store(args):
        return True
    receipt_only = ask and args.receipt_only
    json_output = not receipt_only and (getattr(args, "json", False) or getattr(args, "format", None) == "json")
    if not report_missing_store(args.db, json_output=json_output, selected=selected, source=source):
        return False
    if receipt_only:
        ask_cmd.emit_receipt(args, {"status": "error", "reason": "store_missing"}, 5)
    return True


def _ask_json_requested(argv: list[str]) -> bool:
    arguments = iter(argv)
    for arg in arguments:
        if arg == "--db":
            next(arguments, None)
        elif not arg.startswith("-"):
            return arg == "ask" and "--json" in argv
    return False


def _record_lead_dir() -> None:
    """Best effort: let monitors of other workspaces find this run's Claude folder (#1056). Core-only runs skip it.

    Called only after an ask completed (rc 0, not a dry run), so every other or rejected invocation writes nothing."""
    try:
        from peerhub.extensions import lead_registry
    except ImportError:
        return
    lead_registry.record(os.environ)


def main(argv: list[str] | None = None, prog: str = "peerhub") -> int:
    from peerhub._model_config import pop_batch_timeouts, pop_chain_binding

    batch_timeout_payload = pop_batch_timeouts()
    chain_binding_payload = pop_chain_binding()
    tolerant_streams()
    parser = build_parser(prog=prog)
    actual = followup_cmd.normalize_argv(sys.argv[1:] if argv is None else argv)
    if not actual:
        print(render_guide())
        return 0
    try:
        args = parser.parse_args(actual)
    except SystemExit as exc:
        if exc.code == INVALID_ARGUMENTS_EXIT and _ask_json_requested(actual):
            return ask_cmd.report_ask_parse_error(exc)
        raise

    def error_output(code: str, message: str, rc: int, session: dict[str, Any] | None = None,
                     exception: BaseException | None = None) -> None:
        if args.subcommand == "ask":
            ask_cmd.report_ask_error(args, code, message, session, exception, rc)
        else:
            error_line(code, message)

    explicit_db = any(a == "--db" or a.startswith("--db=") for a in actual)
    try:
        # Pure ask usage errors must win over store discovery and missing stores.
        if batch_timeout_payload is not None and args.subcommand != "ask":
            raise ValueError("batch timeout policy requires an ask worker")
        if chain_binding_payload is not None and (args.subcommand != "ask" or batch_timeout_payload is None):
            raise ValueError("chain binding requires a scoped batch ask worker")
        if args.subcommand == "ask":
            args.batch_timeout_payload = batch_timeout_payload
            args.chain_binding_payload = chain_binding_payload
            ask_cmd.validate_ask_args(args, parser)
            args.prompt = None if args.capabilities else ask_cmd.read_ask_prompt(args)
            if args.prompt is None and not args.capabilities:
                ask_cmd.mark_ask_terminal(args, INVALID_ARGUMENTS_EXIT, "invalid_arguments")
                return INVALID_ARGUMENTS_EXIT
        if args.subcommand == "update":
            validate_update_args(args, parser)
        if args.subcommand == "download":
            download_cmd.validate_download_args(args, parser)
        if args.subcommand == "diag":
            diag_cmd.validate_health_args(args, parser)
        if args.subcommand not in {"review", "sandbox", "host-check", "temp"} and (explicit_db or args.db) and not getattr(args, "update_check", False):
            _select_command_store(args, explicit_db)
        if getattr(args, "json", False) and hasattr(args, "format"):
            args.format = "json"
        if _report_command_missing_store(args):
            if args.subcommand == "ask":
                ask_cmd.mark_ask_terminal(args, 5, "store_missing")
            return 5
        if args.subcommand == "monitor":
            args._provided_options = {item.split("=", 1)[0] for item in actual if item.startswith("--")}
        if getattr(args, "obs_db", None):
            args.obs_db = select_store(args.obs_db, use_env=False, discover=False).path
        rc = _dispatch_command(args, parser)
        if args.subcommand == "ask" and rc == 0 and not (args.dry_run or args.capabilities):
            _record_lead_dir()  # only a completed ask; batch workers are asks, and every other command writes nothing
        return rc

    except (StorageReadOnlyError, StorageFullError, StorageCorruptError) as e:
        error_output("storage_corrupt", f"STORAGE ERROR ({type(e).__name__}): {e}", 4, getattr(e, "session", None), exception=e)
        return 4
    except sqlite3.OperationalError as e:
        if not is_storage_busy(e):
            error_output("delivery_failed", f"ERROR: {e}", 1, getattr(e, "session", None), exception=e)
            return 1
        error_output("storage_busy", store_busy_line(e, args.db, explicit_db=explicit_db), 4,
                     getattr(e, "session", None), exception=e)
        return 4
    except UnknownReferenceError as e:
        if args.subcommand == "ask" or e.kind is None or e.name is None:  # ask keeps its JSON envelope and receipt
            error_output("delivery_failed", f"ERROR: {e}", 1, getattr(e, "session", None), exception=e)
            return 1
        return not_found(e.kind, e.name, args.db, explicit_db=explicit_db, json_output=args.json)
    except SchemaVersionError as e:
        error_output("schema_version_error", f"SCHEMA VERSION ERROR: {e}", 6, exception=e)
        return 6
    except IdempotencyConflictError as e:
        error_output("idempotency_conflict", f"CONFLICT ERROR: {e}", 2, exception=e)
        return 2
    except CasMismatchError as e:
        error_output("cas_conflict", f"CAS ERROR: {e}", 3, exception=e)
        return 3
    except ValueError as e:
        code = getattr(e, "code", "invalid_arguments")
        message = str(e) if code == "peer_not_found" else f"ERROR: {e}"
        rc = (INVALID_ARGUMENTS_EXIT if code == "invalid_arguments" or
              (args.subcommand == "ask" and code not in ("session_lost", "peer_not_found")) else 1)
        error_output(code, message, rc, exception=e)
        return rc
    except SystemExit as e:
        if args.subcommand == "ask" and e.code == INVALID_ARGUMENTS_EXIT:
            if args.json:
                return ask_cmd.report_ask_validation_error(e)
            ask_cmd.mark_ask_terminal(args, INVALID_ARGUMENTS_EXIT, "invalid_arguments")
        raise
    except BrokenPipeError:
        return 1
    except Exception as e:
        error_output("delivery_failed", f"ERROR: {e}", 1, getattr(e, "session", None), exception=e)
        return 1


if __name__ == "__main__":
    from peerhub.cli import main as cli_main  # the start-up guards (#1233) live in the entry point

    sys.exit(cli_main())
