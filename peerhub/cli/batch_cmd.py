"""Bounded-parallel batch commands."""
from __future__ import annotations

import argparse
import json
import os
import sqlite3
import sys
from contextlib import closing
from dataclasses import replace
from pathlib import Path
from typing import TYPE_CHECKING, Any, cast

from peerhub._model_config import UNSET, format_timeout_policy, timeout_policy_payload
from peerhub.core.load_limits import load_warnings
from peerhub.cli.arguments import ArgumentParser
from peerhub.cli.ask_cmd import parse_silence_seconds, parse_timeout_seconds, resolve_dispatch_kind
from peerhub.cli.support import error_line, print_warnings
from peerhub.cli.terminal_marker import emit_terminal_marker
from peerhub.core.peer_kinds import CLI_PEER_ALIASES, TASK_CLASSES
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
    batch_sub = batch_parser.add_subparsers(dest="action", required=True, metavar="{run}", parser_class=_BatchRunParser)
    batch_run = batch_sub.add_parser("run", help="Run a validated task manifest",
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    batch_run.add_argument("manifest", nargs="?", help="Path to the JSON manifest (see the example below); or use --prompt-file with --to")
    batch_run.add_argument("--prompt-file", dest="prompt_file", metavar="PATH",
                           help="Inline the material in this prompt file: every --to target starts fresh in an empty folder")
    batch_run.add_argument("--to", dest="targets", action="append", default=[], metavar="PEER[:PROFILE]",
                           help="A consultation target (repeatable). Inline the material in --prompt-file; every target starts in an empty folder under the store")
    batch_run.add_argument("--class", dest="task_class", choices=TASK_CLASSES, default=None, metavar="CLASS",
                           help=f"With --to: the task class of every task ({', '.join(TASK_CLASSES)}); review when unset")
    batch_run.add_argument("--timeout-seconds", type=parse_timeout_seconds, default=UNSET,
                           help="With --to: override the total seconds per task from ask_timeouts config")
    batch_run.add_argument("--silence-timeout-seconds", type=parse_silence_seconds, default=UNSET,
                           help="With --to: override the silence limit per task with positive seconds or off")
    batch_run.add_argument("--batch-id", required=True, help="Batch ID; stream and request IDs derive from it")
    batch_run.add_argument("--max-parallel", required=True, type=int, help="Run up to N tasks simultaneously (N >= 1)")
    batch_run.add_argument("--dry-run", action="store_true", help="Validate the manifest and list the tasks without running them")
    batch_run.add_argument("--json", action="store_true")
    batch_run.add_argument("--responses", action="store_true", help="Include each completed task's reply text in the report")
    batch_run.add_argument("--verbose", action="store_true", help="Show detailed execution notices and task results")
    batch_run.add_argument("--receipt-only", action="store_true",
                           help="Print bounded receipts for at most eight tasks as compact JSON")
    batch_run.add_argument("--chain", action="store_true",
                           help="Run a single-use read-only chain serially and print its committed receipt")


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
        if (getattr(args, "task_class", None) is not None or getattr(args, "timeout_seconds", UNSET) is not UNSET
                or getattr(args, "silence_timeout_seconds", UNSET) is not UNSET):
            raise batch.ManifestError("--class, --timeout-seconds and --silence-timeout-seconds belong to the --to form; a manifest row carries its own")
        return batch.load_manifest(args.manifest, batch_id=args.batch_id, **({"chain": True} if getattr(args, "chain", False) else {}))
    return batch.targets_manifest(prompt_file, targets, batch_id=args.batch_id, store_dir=Path(db).parent,
                                  task_class=args.task_class or "review", timeout_s=args.timeout_seconds,
                                  silence_timeout_s=args.silence_timeout_seconds, create_workspaces=False)


def run_batch(args: argparse.Namespace) -> int:
    import signal
    import threading
    from functools import cache

    from peerhub.extensions import batch
    from peerhub.extensions.adapters.common import assemble_brief
    from peerhub.extensions.adapters.profiles import DispatchConfigError, packaged_profile_layer
    from peerhub.extensions.adapters.registry import SPECS
    from peerhub.extensions.accounts import AccountRef, get_binding
    from peerhub.extensions.ask import build_ask_target, open_ask_snapshot, provider_traits, read_batch_terminal, read_replay_counts
    from peerhub.extensions.dispatch_policy import DispatchExcluded, stale_pool_warning
    from peerhub.extensions.runtime_contract import PrespawnError

    db = os.path.abspath(args.db)
    chain = getattr(args, "chain", False)
    warnings: list[str] | None = [] if args.dry_run else None
    summary_only = not (args.dry_run or args.json or args.responses or args.receipt_only or args.verbose)

    @cache
    def dispatch_kind(peer: str, workspace: Path) -> str | None:
        return resolve_dispatch_kind(db, peer, workspace)

    def account_slot(peer: str) -> str | None:
        path = Path(db)
        if not path.is_file():
            return None
        with closing(open_ask_snapshot(path)) as conn:
            account = get_binding(db, peer, conn=conn)
        return account.slot_id if account is not None else None

    @cache
    def resolved_runtime(slot: str | None, kind: str, workspace: str, profile: str | None, writable: bool, web: bool):
        # Target construction resolves local settings without contacting providers.
        if slot is None:
            return build_ask_target(kind, workspace, profile=profile, writable=writable, web=web)
        return build_ask_target(kind, workspace, profile=profile, writable=writable, web=web, account=AccountRef(slot))

    try:
        if chain and (args.manifest is None or args.max_parallel != 1 or args.json or args.responses or args.receipt_only or args.verbose):
            raise batch.ManifestError("--chain requires a manifest, --max-parallel 1 and default output")
        if args.receipt_only and (args.dry_run or args.json or args.responses):
            error_line("invalid_arguments", "--receipt-only requires execution and cannot be combined with other output options",
                       "peerhub batch run --help")
            return 2
        max_parallel = batch.check_max_parallel(args.max_parallel)
        tasks = _load_tasks(args, batch, db)
        if args.receipt_only and len(tasks) > batch.RECEIPT_MAX_TASKS:
            error_line("invalid_arguments", "--receipt-only supports at most eight tasks", "peerhub batch run --help")
            return 2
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
                if summary_only:
                    print(f"{task.task_id} FAILED class={code}")
                    return exit_code
                if args.json:
                    print(json.dumps(dict(status="error", error=dict(code=code, message=message))))
                error_line(code, message, f"peerhub explain {code}")
                return exit_code
        consultation = args.manifest is None
        workspaces = batch.validate_tasks(tasks, kind_of=kinds.get, traits_of=provider_traits, warnings=warnings,
                                          create_workspaces=consultation, chain=chain)
        from peerhub.cli.prompt_roots import outside_root_paths, outside_roots_warning
        action = ("inline the content" if consultation else
                  "set the manifest row's `workspace` field to a directory that holds them, or inline the content")
        # caller-authored role and task text, before the generated tools advice is assembled, against the validator's
        # resolved workspace; printed once validated
        outside_warnings = [f"task {task.task_id}: {warning}" for task in tasks if (warning := outside_roots_warning(
            outside_root_paths("\n".join(filter(None, (task.role, task.prompt))), [workspaces[task.task_id]]),
            scope="its workspace", action=action))]
        profiles: dict[str, str | None] = {}
        identities: dict[str, tuple[str, str]] = {}
        account_slots: dict[str, str | None] = {}
        selected_profiles: set[tuple[str, str, str, Path]] = set()
        eligible_models: set[str] = set()
        model_seats: dict[str, dict[str, str]] = {}
        pools_by_task: dict[str, list[str]] = {}
        if args.dry_run:
            # The packaged CLI matrix supplies the concrete IDs recognized across adapters.
            for name, entry in packaged_profile_layer()["profiles"].items():
                model = entry.get("model")
                if (name.partition(".")[0] in CLI_PEER_ALIASES and entry.get("selection_mode") == "pinned"
                        and isinstance(model, str) and model):
                    eligible_models.add(model)
        for index, task in enumerate(tasks):
            kind = cast(str, kinds[task.peer])
            workspace = task.workspace or Path.cwd()
            try:
                spec = SPECS.get(kind)
                if task.role is not None:
                    tools = spec.brief_tools_for(writable=task.writable) if spec else None
                    task = replace(task, prompt=assemble_brief(task.role, task.prompt, tools, writable=task.writable))
                tasks[index] = replace(task, timeout_policy=batch.task_timeouts(task, kind),
                                       silence_mode=getattr(provider_traits(kind), "silence_mode", None))
                slot = account_slot(task.peer)
                if chain:
                    from peerhub.extensions.adapters.cli_runtime import CliRuntimeTarget

                    workspace = workspace.resolve(strict=True)
                    target = build_ask_target(kind, workspace, profile=task.profile, writable=False,
                                              task_class=task.task_class, web=task.web,
                                              account=AccountRef(slot) if slot is not None else None)
                    if not isinstance(target, CliRuntimeTarget):
                        raise batch.ManifestError("a chain requires a CLI runtime")
                    frozen = target.read_only_chain_binding()
                    prompt = task.prompt.removeprefix("\ufeff").replace("\r\n", "\n").replace("\r", "\n")
                    if not prompt.strip():
                        raise batch.ManifestError("a chain task needs a nonempty prompt")
                    prompt.encode("utf-8")
                    if task.task_class in ("review", "vote"):
                        prompt += batch.CHAIN_REVIEW_FRAME
                    tasks[index] = replace(tasks[index], workspace=workspace, profile=frozen[2], prompt=prompt,
                                           chain_binding=frozen)
                else:
                    target = resolved_runtime(slot, kind, str(workspace), task.profile, task.writable, task.web)
                binding = target.session_binding()
                profile = binding["profile"]
                if args.dry_run:
                    model = binding.get("model")
                    if isinstance(model, str) and model in eligible_models:
                        model_seats.setdefault(model, {})[task.task_id] = kind
                    quota_pools: object = getattr(target, "quota_pools", None)
                    pools: object = quota_pools() if callable(quota_pools) else None
                    pools_by_task[task.task_id] = ([str(pool) for pool in cast(list[object], pools)]
                                                   if isinstance(pools, list) else [])
                else:
                    identities[task.task_id] = (target.binding(), target.fingerprint())
                    account_slots[task.task_id] = slot
                profiles[task.task_id] = profile
                if profile:
                    selected_profiles.add((task.peer, kind, profile, workspace))
            except (OSError, ValueError, PrespawnError) as exc:
                raise batch.ManifestError(f"task {task.task_id}: invalid runtime settings: {exc}") from exc
        if consultation:
            for task in tasks:
                cast(Path, task.workspace).mkdir(parents=True, exist_ok=True)
        if not summary_only:
            warning = stale_pool_warning(db, selected_profiles, open_ask_snapshot)
            if warning:
                print(warning, file=sys.stderr)
        for warning in outside_warnings:
            print(warning, file=sys.stderr)
        if warnings is not None:
            from peerhub.core.load_limits import format_load

            load = _batch_load_sample(db)
            warnings.extend(load_warnings(load))
            if third_party := batch.third_party_parallel_warning(pools_by_task, max_parallel):
                warnings.append(third_party)
            rows: list[dict[str, Any]] = []
            for task in tasks:
                stream, request = batch.derive_ids(args.batch_id, task.task_id, chain=chain)
                profile = profiles[task.task_id]
                display = task.profile or (batch.RESOLVED_DEFAULT_PROFILE_DISPLAY.format(profile=profile)
                                           if profile else batch.DEFAULT_PROFILE_DISPLAY)
                rows.append(dict(task_id=task.task_id, peer=task.peer, stream=stream,
                                 request_id=request, writable=task.writable, web=task.web, profile=task.profile,
                                 profile_display=display,
                                 workspace=workspaces[task.task_id]))
                rows[-1]["timeout_policy"] = timeout_policy_payload(task.timeout_policy, task.silence_mode)
                if task.task_class is not None:
                    rows[-1]["class"] = task.task_class
            replay = (None if chain else read_replay_counts(
                Path(db), ((row["stream"], row["peer"], row["request_id"]) for row in rows)))
            shared_configured_models = [
                {"model": model, "task_ids": list(seats)}
                for model, seats in sorted(model_seats.items())
                if len(set(seats.values())) > 1
            ]
            if args.json:
                dry_report: dict[str, Any] = dict(dry_run=True, batch_id=args.batch_id, max_parallel=max_parallel,
                                                  tasks=rows, load=load, shared_configured_models=shared_configured_models)
                if replay is not None:
                    dry_report["replay"] = replay
                dry_report["warnings"] = warnings
                print(json.dumps(dry_report, indent=2, ensure_ascii=True))
            else:
                print(f"Dry run: {args.batch_id} (max_parallel={max_parallel})")
                print("TASK PEER STREAM REQUEST_ID WRITABLE WEB PROFILE WORKSPACE")
                for row in rows:
                    print(f"{row['task_id']} {row['peer']} {row['stream']} {row['request_id']} {row['writable']} {row['web']} "
                          f"{row['profile_display']} {row['workspace']}")
                    print(f"    {format_timeout_policy(row['timeout_policy'])}")
                for match in shared_configured_models:
                    print(f"shared configured model: {match['model']} ({', '.join(match['task_ids'])})")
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
                if args.receipt_only:
                    print(batch.format_receipt([], batch_id=args.batch_id))
                return 5
        # Workers race to create workspace.generation on first use of a new workspace (WinError 32): create it once here.
        from peerhub.core.workspace import Workspace
        from peerhub.extensions.bridge_ledger import reap_dead_asks
        if not chain:
            Workspace(Path(db).parent)
            reap_dead_asks(db)
        cancel = threading.Event()

        def request_cancel(signum: int, frame: object) -> None:
            cancel.set()

        def recover(task: Any, stream: str, request: str) -> dict[str, Any] | None:
            if account_slot(task.peer) != account_slots[task.task_id]:
                return None
            return read_batch_terminal(Path(db), task.peer, stream, request, task.prompt, task.task_class,
                                       *identities[task.task_id], writable=task.writable, web=task.web,
                                       **({"session_selector": "fresh", "chain_attempt": task.chain_attempt} if chain else {}))

        signals = [signal.SIGINT, signal.SIGTERM]
        if sys.platform == "win32":
            signals.append(signal.SIGBREAK)
        previous: dict[int, Any] = {}
        try:
            for signum in signals:
                previous[signum] = signal.signal(signum, request_cancel)
            if chain:
                raw = batch.run_chain(tasks, batch_id=args.batch_id, db=db, cancel=cancel,
                                      read_terminal=recover, raw_db=getattr(args, "chain_store_input", None))
                if hasattr(sys.stdout, "buffer"):
                    sys.stdout.buffer.write(raw)
                    sys.stdout.buffer.flush()
                else:
                    sys.stdout.write(raw.decode("ascii"))
                final = json.loads(raw)
                completed = final["status"] == "completed"
                rows = final["rows"]
                emit_terminal_marker(completed=completed, reason=rows[-1].get("reason") if rows else None)
                return 0 if completed else 1
            report = batch.run_batch(tasks, batch_id=args.batch_id, max_parallel=max_parallel,
                                     db=db, cancel=cancel, argv_builder=batch.default_argv_builder,
                                     responses=args.responses, receipt_only=args.receipt_only, summary_only=summary_only,
                                     read_terminal=recover)
        finally:
            for signum, handler in previous.items():
                signal.signal(signum, handler)
        if args.receipt_only:
            print(batch.format_receipt(report["tasks"], batch_id=args.batch_id))
        elif summary_only:
            print(batch.render_summary(report))
        else:
            print(json.dumps(report, indent=2, ensure_ascii=True) if args.json else batch.render_text(report))
        return batch.exit_code(report)
    except batch.ChainAlreadyUsed as exc:
        print(str(exc), file=sys.stderr)
        return 4
    except OSError as exc:
        if not chain or isinstance(exc, BrokenPipeError):
            raise
        error_line("storage_corrupt", f"cannot commit chain evidence ({type(exc).__name__})", "inspect saved evidence")
        return 4
    except batch.ManifestError as exc:
        if args.receipt_only and not chain:
            print(batch.format_receipt([], batch_id=args.batch_id))
        elif args.json and not chain:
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
        return 2 if chain else 1
