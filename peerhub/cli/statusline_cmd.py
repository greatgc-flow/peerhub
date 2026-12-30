"""CLI command registration and deadline-bounded execution for `peerhub statusline`."""
from __future__ import annotations

import argparse
import os
import sys
import threading
import time
from collections.abc import Callable, Mapping
from functools import lru_cache
from pathlib import Path
from typing import Any, BinaryIO, TextIO, cast

DRAW_DEADLINE_SECONDS = 2.5
OUTPUT_RESERVE_SECONDS = 0.15
GPU_PROBE_SECONDS = 0.5
GPU_WAIT_SECONDS = 0.6


def _positive_int(value: str) -> int:
    number = int(value)
    if number < 1:
        raise argparse.ArgumentTypeError("must be at least 1")
    return number


def register_statusline_parser(subparsers: Any) -> argparse.ArgumentParser:
    parser = subparsers.add_parser(
        "statusline",
        help="Print a compact status line for Claude Code or manage its install",
    )
    parser.add_argument("--max-lines", type=_positive_int, default=2, help="Maximum quota lines (default: 2)")
    parser.add_argument("--peerhub-entry", action="store_true",
                        help="Marks the command that install writes; changes nothing")
    parser.add_argument(
        "--color",
        choices=("auto", "always", "never"),
        default="auto",
        help="ANSI colour mode (default: auto)",
    )
    parser.add_argument(
        "--glyphs",
        choices=("auto", "unicode", "ascii"),
        default="auto",
        help="Glyph mode (default: auto)",
    )
    actions = parser.add_subparsers(dest="statusline_action", required=False, metavar="{install,uninstall,status}")
    install = actions.add_parser("install", help="Add statusLine to the user-level Claude settings.json")
    install.add_argument("--max-lines", dest="install_max_lines", type=_positive_int,
                         help="Maximum quota lines to record in the installed command")
    install.add_argument("--force", action="store_true", help="Replace a foreign statusLine entry")
    install.add_argument("--dry-run", action="store_true", help="Print changes without writing or backing up")

    uninstall = actions.add_parser("uninstall", help="Remove peerhub statusLine from user-level Claude settings.json")
    uninstall.add_argument("--dry-run", action="store_true", help="Print changes without writing or backing up")

    actions.add_parser("status", help="Show user-level statusLine state and any project overrides")
    return parser


def run_statusline_draw(argv: list[str]) -> int:
    """Parse a draw with the same options as the full CLI without loading other commands."""
    from peerhub.cli.arguments import command_parser, configure_command_options

    parser, subparsers = command_parser("peerhub")
    register_statusline_parser(subparsers)
    configure_command_options(parser, parser.prog)
    args = parser.parse_args(argv)
    if any(arg == "--db" or arg.startswith("--db=") for arg in argv):
        args._explicit_db = args.db
    return run_statusline(args)


def _default_store_selector(cwd: str | None, explicit_db: str | None,
                            env: Mapping[str, str]) -> Path:
    from peerhub.cli.store_select import DEFAULT_DB_PATH, select_store

    selection = select_store(explicit_db if explicit_db is not None else DEFAULT_DB_PATH,
                             cwd=Path(cwd) if cwd else None, env=env,
                             discover=explicit_db is None, allow_process=False)
    return Path(selection.path)


def _default_frame_reader(db_path: str, session_id: str | None,
                          current_dir: str | None = None) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    from peerhub.cli.monitor import store_profiles
    from peerhub.cli.monitor_layout import as_dict
    from peerhub.cli.monitor_view import frame_facts, prepare_payload
    from peerhub.core.peer_kinds import ALIASES, quota_config_path
    from peerhub.extensions.caller import session_reader
    from peerhub.extensions.diag_quota import runtime_quota_scope
    from peerhub.extensions.monitor_read_model import render_monitor_frame

    environment = dict(os.environ)
    workspace = Path(current_dir).resolve() if current_dir else Path.cwd()

    @lru_cache(maxsize=None)
    def scope_for(peer: str) -> str | None:
        root = quota_config_path(ALIASES.get(peer, peer), environment, workspace=workspace)
        return runtime_quota_scope(peer, config_root=root, env=environment)

    payload = render_monitor_frame(db_path, ["capacity", "activity"], human=True, sample_system=False,
                                   activity_reader=session_reader(session_id), quota_scope=scope_for)
    try:
        profiles, _, _ = store_profiles(db_path)
    except Exception:
        profiles = []
    payload["configured_profiles"] = profiles
    prepared = prepare_payload(payload, view="plain", links=False, quota_scope=scope_for)
    facts = frame_facts(prepared)
    activity = as_dict(as_dict(facts.groups.get("activity")).get("data"))
    return activity, facts.pools


def _collect(
    args: argparse.Namespace,
    *,
    stdin: BinaryIO | TextIO | None,
    stdout_encoding: str | None,
    env: Mapping[str, str],
    store_selector: Callable[[str | None], Path | None] | None,
    frame_reader: Callable[[str], tuple[dict[str, Any], list[dict[str, Any]]]] | None,
) -> str:
    from peerhub.extensions.monitor_system import host_readings, probe_gpus

    host: dict[str, Any] = {}
    gpus: list[dict[str, Any]] = []
    gpu_limit = time.monotonic() + GPU_WAIT_SECONDS

    def sample_host() -> None:
        try:
            host.update(host_readings())
        except Exception:
            pass

    def sample_gpu() -> None:
        try:
            result = probe_gpus(timeout=GPU_PROBE_SECONDS)
            if time.monotonic() <= gpu_limit:
                gpus.append(result)
        except Exception:
            pass

    cpu_worker = threading.Thread(target=sample_host, daemon=True)
    gpu_worker = threading.Thread(target=sample_gpu, daemon=True)
    cpu_worker.start()
    gpu_worker.start()

    from peerhub.cli.statusline_input import read_session_input, resolve_budget
    from peerhub.cli.statusline_view import StatuslineData, render_statusline, use_color, use_unicode

    raw_stdin = sys.stdin if stdin is None else stdin
    stream = cast(BinaryIO | TextIO | None, getattr(raw_stdin, "buffer", raw_stdin))
    try:
        stdin_tty = raw_stdin is None or raw_stdin.isatty()
    except (OSError, ValueError):
        stdin_tty = True
    session = read_session_input(stream, is_tty=stdin_tty)
    try:
        db = (store_selector(session.current_dir) if store_selector is not None else
              _default_store_selector(session.current_dir, getattr(args, "_explicit_db", None), env))
        activity, pools = {}, []
        if db is not None and db.is_file():
            activity, pools = (frame_reader(str(db)) if frame_reader is not None
                               else _default_frame_reader(str(db), session.session_id, session.current_dir))
    except Exception:
        activity, pools = {}, []

    cpu_worker.join()
    gpu_worker.join(timeout=max(0.0, gpu_limit - time.monotonic()))
    if gpus:
        host.update(gpus[0])
    color = use_color(args.color, stdout_is_tty=sys.stdout.isatty(), stdin_is_tty=stdin_tty, env=env)
    encoding = sys.stdout.encoding if stdout_encoding is None else stdout_encoding
    unicode = use_unicode(args.glyphs, stdout_encoding=encoding)
    return render_statusline(StatuslineData(session, activity, host, pools), budget=resolve_budget(env),
                             max_lines=args.max_lines, color=color, unicode=unicode)


def _busy_cue(args: argparse.Namespace, env: Mapping[str, str] | None = None,
             stdout_encoding: str | None = None) -> str:
    from peerhub.cli.statusline_input import resolve_budget, use_unicode

    budget = resolve_budget(env)
    if budget >= len("peerhub: busy"):
        return "peerhub: busy"
    if budget >= len("busy"):
        return "busy"
    encoding = getattr(sys.stdout, "encoding", None) if stdout_encoding is None else stdout_encoding
    return "busy"[:budget - 1] + ("…" if use_unicode(args.glyphs, stdout_encoding=encoding) else "~")


def _draw_with_status(
    args: argparse.Namespace,
    *,
    deadline_at: float,
    stdin: BinaryIO | TextIO | None = None,
    stdout_encoding: str | None = None,
    env: Mapping[str, str] | None = None,
    store_selector: Callable[[str | None], Path | None] | None = None,
    frame_reader: Callable[[str], tuple[dict[str, Any], list[dict[str, Any]]]] | None = None,
    busy_cue: str | None = None,
) -> tuple[str, bool]:
    cue = busy_cue if busy_cue is not None else _busy_cue(args, env, stdout_encoding)
    if time.monotonic() >= deadline_at:
        return cue, True
    result: list[str] = []

    def collect() -> None:
        try:
            rendered = _collect(args, stdin=stdin, stdout_encoding=stdout_encoding,
                                env=os.environ if env is None else env,
                                store_selector=store_selector, frame_reader=frame_reader)
        except Exception:
            rendered = "peerhub"
        if time.monotonic() <= deadline_at:
            result.append(rendered)

    worker = threading.Thread(target=collect, daemon=True)
    worker.start()
    worker.join(timeout=max(0.0, deadline_at - time.monotonic()))
    return (result[0], False) if result else (cue, True)


def draw_statusline(
    args: argparse.Namespace,
    *,
    stdin: BinaryIO | TextIO | None = None,
    stdout_encoding: str | None = None,
    env: Mapping[str, str] | None = None,
    deadline: float = DRAW_DEADLINE_SECONDS - OUTPUT_RESERVE_SECONDS,
    store_selector: Callable[[str | None], Path | None] | None = None,
    frame_reader: Callable[[str], tuple[dict[str, Any], list[dict[str, Any]]]] | None = None,
) -> str:
    """Draw once, using a fallback if collection or rendering fails or exceeds the deadline."""
    rendered, _ = _draw_with_status(args, deadline_at=time.monotonic() + deadline, stdin=stdin,
                                   stdout_encoding=stdout_encoding, env=env,
                                   store_selector=store_selector, frame_reader=frame_reader)
    return rendered


def run_statusline(args: argparse.Namespace) -> int:
    if getattr(args, "json", False):
        print("[invalid_arguments] statusline does not support --json; next: peerhub statusline --help", file=sys.stderr)
        return 2

    action = getattr(args, "statusline_action", None)
    if action in ("install", "uninstall", "status"):
        from peerhub.cli.statusline_install import (
            install_statusline,
            statusline_status,
            uninstall_statusline,
            user_settings_path,
        )

        if action == "install":
            rc, msg = install_statusline(
                user_settings_path(),
                max_lines=args.install_max_lines,
                force=bool(getattr(args, "force", False)),
                dry_run=bool(getattr(args, "dry_run", False)),
            )
            print(msg, file=sys.stderr if rc != 0 else sys.stdout)
            return rc
        if action == "uninstall":
            rc, msg = uninstall_statusline(
                user_settings_path(),
                dry_run=bool(getattr(args, "dry_run", False)),
            )
            print(msg, file=sys.stderr if rc != 0 else sys.stdout)
            return rc
        rc, msg = statusline_status(user_settings_path())
        print(msg)
        return rc

    deadline_at = time.monotonic() + DRAW_DEADLINE_SECONDS
    try:
        cue = _busy_cue(args)
        rendered, stalled = _draw_with_status(args, deadline_at=deadline_at - OUTPUT_RESERVE_SECONDS, busy_cue=cue)
        output_start = time.monotonic()
        if not stalled and output_start >= deadline_at:
            rendered, stalled = cue, True
        if stalled:
            # A late wake-up can consume the reserve before output even starts.
            deadline_at = max(deadline_at, output_start + OUTPUT_RESERVE_SECONDS)
        written = threading.Event()

        def write_output() -> None:
            try:
                stream = sys.stdout
                if args.glyphs == "unicode" and callable(reconfigure := getattr(stream, "reconfigure", None)):
                    reconfigure(encoding="utf-8")
                if time.monotonic() >= deadline_at:
                    return
                stream.write(rendered + "\n")
                stream.flush()
            except Exception:
                return
            written.set()

        writer = threading.Thread(target=write_output, daemon=True)
        writer.start()
        writer.join(timeout=max(0.0, deadline_at - time.monotonic()))
        if not stalled and written.is_set():
            return 0
    except Exception:
        pass
    os._exit(0)
