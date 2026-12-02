"""Bounded-parallel batch commands."""
from __future__ import annotations

import argparse
import json
import os
import sqlite3
import sys
from pathlib import Path
from typing import TYPE_CHECKING, Any, cast

from peerhub.core.load_limits import load_warnings
from peerhub.cli.arguments import ArgumentParser
from peerhub.cli.ask_cmd import resolve_dispatch_kind
from peerhub.cli.support import error_line, print_warnings
from peerhub.core.peer_kinds import TASK_CLASSES
from peerhub.core.store import classify_storage_error

if TYPE_CHECKING:
    from peerhub.cli.arguments import Subparsers


class _BatchRunParser(ArgumentParser):
    def format_help(self, *args: Any, **kwargs: Any) -> str:
        # Core commands build the parser even when extensions are disabled.
        try:
            from peerhub.extensions.batch import manifest_help
        except ImportError:
            pass
        else:
            self.epilog = manifest_help()
        return super().format_help(*args, **kwargs)


def register_batch_parser(subparsers: Subparsers) -> None:
    batch_parser = subparsers.add_parser("batch", help="Flat bounded-parallel asks")
    batch_sub = batch_parser.add_subparsers(dest="action", required=True, parser_class=_BatchRunParser)
    batch_run = batch_sub.add_parser("run", help="Run a validated task manifest",
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    batch_run.add_argument("manifest", nargs="?", help="Path to the JSON manifest (see the example below); or use --prompt-file with --to")
    batch_run.add_argument("--prompt-file", dest="prompt_file", metavar="PATH",
                           help="Inline the material in this prompt file: every --to target starts fresh in an empty folder")
    batch_run.add_argument("--to", dest="targets", action="append", default=[], metavar="PEER[:PROFILE]",
                           help="A consultation target (repeatable). Inline the material in --prompt-file; every target starts in an empty folder under the store")
    batch_run.add_argument("--class", dest="task_class", choices=TASK_CLASSES, default=None, metavar="CLASS",
                           help=f"With --to: the task class of every task ({', '.join(TASK_CLASSES)}); review when unset")
    batch_run.add_argument("--timeout-seconds", dest="timeout_seconds", type=float, default=None,
                           help="With --to: seconds per task; unset keeps the task timeout")
    batch_run.add_argument("--batch-id", required=True, help="Batch ID; stream and request IDs derive from it")
    batch_run.add_argument("--max-parallel", required=True, type=int, help="Run up to N tasks simultaneously (N >= 1)")
    batch_run.add_argument("--dry-run", action="store_true", help="Validate the manifest and list the tasks without running them")
    batch_run.add_argument("--json", action="store_true")
    batch_run.add_argument("--responses", action="store_true", help="Include each completed task's reply text in the report")


def _batch_load_sample(db: str) -> dict[str, Any]:
    try:
        from peerhub.extensions.diag_running import sample_load

        return sample_load(db)
    except Exception:  # diagnostic sampling is best-effort and cannot affect manifest validation
        from peerhub.core.load_limits import ResourceSample, load_snapshot

        return load_snapshot(None, ResourceSample())


def _load_tasks(args: argparse.Namespace, batch: Any, db: str) -> list[Any]:
    """A manifest, or the one-command consultation (#523); never both."""
    targets: list[str] = getattr(args, "targets", None) or []
    prompt_file = getattr(args, "prompt_file", None)
    if (args.manifest is not None) == bool(targets or prompt_file) or bool(targets) != bool(prompt_file):
        raise batch.ManifestError("give either a manifest or --prompt-file with --to")
    if args.manifest is not None:
        if getattr(args, "task_class", None) is not None or getattr(args, "timeout_seconds", None) is not None:
            raise batch.ManifestError("--class and --timeout-seconds belong to the --to form; a manifest row carries its own")
        return batch.load_manifest(args.manifest, batch_id=args.batch_id)
    return batch.targets_manifest(prompt_file, targets, batch_id=args.batch_id, store_dir=Path(db).parent,
                                  task_class=args.task_class or "review", timeout_s=args.timeout_seconds)


def run_batch(args: argparse.Namespace) -> int:
    import signal
    import threading
    from functools import cache

    from peerhub.extensions import batch
    from peerhub.extensions.adapters.profiles import DispatchConfigError
    from peerhub.extensions.ask import build_ask_target, open_ask_snapshot, provider_traits, read_replay_counts
    from peerhub.extensions.dispatch_policy import DispatchExcluded, stale_pool_warning
    from peerhub.extensions.runtime_contract import PrespawnError

    db = os.path.abspath(args.db)
    warnings: list[str] | None = [] if args.dry_run else None

    @cache
    def dispatch_kind(peer: str, workspace: Path) -> str | None:
        return resolve_dispatch_kind(db, peer, workspace)

    @cache
    def resolved_profile(kind: str, workspace: str, profile: str | None, writable: bool) -> str | None:
        # Target construction resolves local settings without contacting providers.
        return build_ask_target(kind, workspace, profile=profile, writable=writable).session_binding()["profile"]

    try:
        max_parallel = batch.check_max_parallel(args.max_parallel)
        tasks = _load_tasks(args, batch, db)
        kinds: dict[str, str | None] = {}
        for task in tasks:
            try:
                kinds[task.peer] = dispatch_kind(task.peer, task.workspace or Path.cwd())
            except (DispatchExcluded, DispatchConfigError, sqlite3.DatabaseError) as exc:
                if isinstance(exc, sqlite3.DatabaseError):
                    primary = (getattr(exc, "sqlite_errorcode", None) or 0) & 0xFF
                    if primary in (sqlite3.SQLITE_BUSY, sqlite3.SQLITE_LOCKED):
                        code = "storage_busy"
                    elif classify_storage_error(exc) is not None:
                        code = "storage_corrupt"
                    else:
                        raise
                    exit_code = 4
                else:
                    code, exit_code = exc.code, exc.exit_code
                message = f"task {task.task_id}: {exc}"
                if args.json:
                    print(json.dumps(dict(status="error", error=dict(code=code, message=message))))
                error_line(code, message, f"peerhub explain {code}")
                return exit_code
        workspaces = batch.validate_tasks(tasks, kind_of=kinds.get, traits_of=provider_traits, warnings=warnings)
        profiles: dict[str, str | None] = {}
        selected_profiles: set[tuple[str, str, str, Path]] = set()
        for task in tasks:
            kind = cast(str, kinds[task.peer])
            workspace = task.workspace or Path.cwd()
            try:
                profile = resolved_profile(kind, str(workspace), task.profile, task.writable)
                profiles[task.task_id] = profile
                if profile:
                    selected_profiles.add((task.peer, kind, profile, workspace))
            except (OSError, ValueError, PrespawnError) as exc:
                raise batch.ManifestError(f"task {task.task_id}: invalid runtime settings: {exc}") from exc
        warning = stale_pool_warning(db, selected_profiles, open_ask_snapshot)
        if warning:
            print(warning, file=sys.stderr)
        if warnings is not None:
            from peerhub.core.load_limits import format_load

            load = _batch_load_sample(db)
            warnings.extend(load_warnings(load))
            rows: list[dict[str, Any]] = []
            for task in tasks:
                stream, request = batch.derive_ids(args.batch_id, task.task_id)
                profile = profiles[task.task_id]
                display = task.profile or (batch.RESOLVED_DEFAULT_PROFILE_DISPLAY.format(profile=profile)
                                           if profile else batch.DEFAULT_PROFILE_DISPLAY)
                rows.append(dict(task_id=task.task_id, peer=task.peer, stream=stream,
                                 request_id=request, writable=task.writable, profile=task.profile,
                                 profile_display=display,
                                 workspace=workspaces[task.task_id]))
                if task.task_class is not None:
                    rows[-1]["class"] = task.task_class
            replay = read_replay_counts(Path(db), ((row["stream"], row["peer"], row["request_id"]) for row in rows))
            if args.json:
                dry_report: dict[str, Any] = dict(dry_run=True, batch_id=args.batch_id, max_parallel=max_parallel,
                                                  tasks=rows, load=load)
                if replay is not None:
                    dry_report["replay"] = replay
                dry_report["warnings"] = warnings
                print(json.dumps(dry_report, indent=2, ensure_ascii=True))
            else:
                print(f"Dry run: {args.batch_id} (max_parallel={max_parallel})")
                print("TASK PEER STREAM REQUEST_ID WRITABLE PROFILE WORKSPACE")
                for row in rows:
                    print(f"{row['task_id']} {row['peer']} {row['stream']} {row['request_id']} {row['writable']} "
                          f"{row['profile_display']} {row['workspace']}")
                if replay is not None:
                    print(batch.REPLAY_LINE.format(**replay))
                print(format_load(load))
                for warning in warnings:
                    print(warning)
            return 0
        if getattr(args, "db_source", "default") not in ("explicit", "env"):
            from peerhub.cli.store_select import report_missing_store
            if report_missing_store(db, json_output=bool(getattr(args, "json", False)),
                                    selected=False, source=getattr(args, "db_source", "default")):
                return 5
        # Workers race to create workspace.generation on first use of a new workspace (WinError 32): create it once here.
        from peerhub.core.workspace import Workspace
        from peerhub.extensions.bridge_ledger import reap_dead_asks
        Workspace(Path(db).parent)
        reap_dead_asks(db)
        cancel = threading.Event()

        def request_cancel(signum: int, frame: object) -> None:
            cancel.set()

        signals = [signal.SIGINT, signal.SIGTERM]
        if sys.platform == "win32":
            signals.append(signal.SIGBREAK)
        previous: dict[int, Any] = {}
        try:
            for signum in signals:
                previous[signum] = signal.signal(signum, request_cancel)
            report = batch.run_batch(tasks, batch_id=args.batch_id, max_parallel=max_parallel,
                                     db=db, cancel=cancel, argv_builder=batch.default_argv_builder,
                                     responses=args.responses)
        finally:
            for signum, handler in previous.items():
                signal.signal(signum, handler)
        print(json.dumps(report, indent=2, ensure_ascii=True) if args.json else batch.render_text(report))
        return batch.exit_code(report)
    except batch.ManifestError as exc:
        if args.json:
            error: dict[str, Any] = dict(status="error", error=dict(code="invalid_manifest", message=str(exc)))
            if warnings is not None:
                error["warnings"] = warnings
            print(json.dumps(error, ensure_ascii=True))
        cause = exc.__cause__
        if isinstance(cause, json.JSONDecodeError):
            hint = f"invalid JSON at line {cause.lineno} in {args.manifest!r} (or run peerhub batch run --help)"
        elif isinstance(cause, OSError) or (cause is None and str(exc).startswith("cannot read manifest ")):
            hint = (f"check manifest path {args.manifest!r} (or run peerhub batch run --help)" if args.manifest is not None
                    else f"check --prompt-file {getattr(args, 'prompt_file', None)!r} (or run peerhub batch run --help)")
        else:
            hint = "peerhub batch run --help"
        error_line("invalid_manifest", str(exc), hint)
        if not args.json and warnings:
            print_warnings({"warnings": warnings})
        return 1
