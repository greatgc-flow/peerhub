"""CLI command registration and deadline-bounded execution for `peerhub statusline`."""
from __future__ import annotations

import argparse
import os
import sys
import threading
import time
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Any, BinaryIO, TextIO, cast

VALID_FORMATS = ("two-line", "bars", "compact")
DRAW_DEADLINE_SECONDS = 1.5
OUTPUT_RESERVE_SECONDS = 0.15
refresh_host_cache: Callable[..., bool] | None = None


def register_statusline_parser(subparsers: Any) -> argparse.ArgumentParser:
    parser = subparsers.add_parser(
        "statusline",
        help="Print a compact status line for Claude Code or manage its install",
    )
    parser.add_argument(
        "--format",
        dest="statusline_format",
        choices=VALID_FORMATS,
        default="two-line",
        help="Status line layout (default: two-line)",
    )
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
    actions = parser.add_subparsers(dest="statusline_action", required=False, metavar="{install,uninstall,status,refresh-host}")
    install = actions.add_parser("install", help="Add statusLine to the user-level Claude settings.json")
    install.add_argument("--format", dest="install_format", choices=VALID_FORMATS, default=None, help="Layout flag to record in the installed command (omitted when unset)")
    install.add_argument("--force", action="store_true", help="Replace a foreign statusLine entry")
    install.add_argument("--dry-run", action="store_true", help="Print changes without writing or backing up")

    uninstall = actions.add_parser("uninstall", help="Remove peerhub statusLine from user-level Claude settings.json")
    uninstall.add_argument("--dry-run", action="store_true", help="Print changes without writing or backing up")

    actions.add_parser("status", help="Show user-level statusLine state and any project overrides")
    actions.add_parser("refresh-host", help="Refresh cached host CPU/RAM/GPU metrics")
    return parser


def _default_store_selector(cwd: str | None) -> Path | None:
    from peerhub.cli.store_select import DEFAULT_DB_PATH, select_store

    try:
        base = Path(cwd) if cwd else None
        selection = select_store(DEFAULT_DB_PATH, cwd=base, allow_process=False)
        path = Path(selection.path)
        return path if path.is_file() else None
    except Exception:
        return None


def _default_frame_reader(db_path: str) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    from peerhub.cli.monitor import store_profiles
    from peerhub.cli.monitor_format import ordered_pools
    from peerhub.cli.monitor_layout import as_dict
    from peerhub.cli.monitor_view import frame_facts, prepare_payload
    from peerhub.extensions.monitor_read_model import render_monitor_frame

    payload = render_monitor_frame(db_path, ["capacity", "activity"], human=True, sample_system=False)
    try:
        profiles, _, _ = store_profiles(db_path)
    except Exception:
        profiles = []
    payload = {
        **payload,
        "store_selection": {"path": db_path, "source": "statusline"},
        "configured_profiles": profiles,
    }
    prepared = prepare_payload(payload, view="plain", links=False)
    facts = frame_facts(prepared)
    activity = as_dict(as_dict(as_dict(prepared.get("groups")).get("activity")).get("data"))
    pools = [row for row, _ in ordered_pools(facts.pools, pending=True)]
    return activity, pools


def _draw_with_status(
    args: argparse.Namespace,
    *,
    stdin: BinaryIO | TextIO | None = None,
    stdin_is_tty: bool | None = None,
    stdout_is_tty: bool | None = None,
    stdout_encoding: str | None = None,
    env: Mapping[str, str] | None = None,
    deadline: float = DRAW_DEADLINE_SECONDS,
    now_fn: Callable[[], float] = time.time,
    store_selector: Callable[[str | None], Path | None] | None = None,
    frame_reader: Callable[[str], tuple[dict[str, Any], list[dict[str, Any]]]] | None = None,
    refresher_spawner: Callable[[Path], bool] | None = None,
) -> tuple[str, bool]:
    from peerhub.cli.statusline_host import (
        host_cache_path,
        host_due,
        project_host_for_draw,
        read_host_cache,
        spawn_host_refresher,
    )
    from peerhub.cli.statusline_input import (
        SessionInput,
        read_session_input,
        resolve_budget,
    )
    from peerhub.cli.statusline_view import (
        StatuslineData,
        render_statusline,
        use_color,
        use_unicode,
    )

    spawner = spawn_host_refresher if refresher_spawner is None else refresher_spawner
    explicit_db = getattr(args, "_explicit_db", None)
    selector: Callable[[str | None], Path | None]
    if explicit_db:
        explicit_path = Path(str(explicit_db))

        def _explicit_selector(_cwd: str | None) -> Path | None:
            return explicit_path if explicit_path.is_file() else None

        selector = _explicit_selector
    else:
        selector = _default_store_selector if store_selector is None else store_selector
    reader = _default_frame_reader if frame_reader is None else frame_reader
    source_env = os.environ if env is None else env
    raw_stdin = sys.stdin if stdin is None else stdin
    in_stream: BinaryIO | TextIO | None = (
        cast(BinaryIO, getattr(raw_stdin, "buffer", raw_stdin)) if stdin is None else stdin
    )
    in_tty = stdin_is_tty if stdin_is_tty is not None else bool(getattr(raw_stdin, "isatty", lambda: True)())
    out_tty = stdout_is_tty if stdout_is_tty is not None else bool(getattr(sys.stdout, "isatty", lambda: False)())
    out_enc = stdout_encoding if stdout_encoding is not None else getattr(sys.stdout, "encoding", None)

    fmt = str(getattr(args, "statusline_format", "two-line") or "two-line")
    color_mode = str(getattr(args, "color", "auto") or "auto")
    glyph_mode = str(getattr(args, "glyphs", "auto") or "auto")
    color = use_color(color_mode, stdout_is_tty=out_tty, stdin_is_tty=in_tty, env=source_env)
    unicode_ok = use_unicode(glyph_mode, stdout_encoding=out_enc)
    budget = resolve_budget(source_env)

    deadline_at = time.monotonic() + max(0.0, deadline)
    lock = threading.Lock()
    session_done = threading.Event()
    parts: dict[str, Any] = {
        "session": SessionInput(),
        "activity": {},
        "pools": [],
        "host": {},
    }

    def publish(key: str, value: Any) -> None:
        with lock:
            parts[key] = value

    def session_worker() -> None:
        try:
            session = read_session_input(in_stream, is_tty=in_tty)
            publish("session", session)
        except Exception:
            pass
        finally:
            session_done.set()

    def host_worker() -> None:
        try:
            cache_path = host_cache_path(env=source_env)
            cache = read_host_cache(cache_path)
            now = now_fn()
            publish("host", project_host_for_draw(cache, now))
            cpu_due, gpu_due = host_due(cache, now)
            if cpu_due or gpu_due:
                spawner(cache_path)
        except Exception:
            pass

    def store_worker() -> None:
        try:
            session_done.wait(timeout=max(0.0, deadline_at - time.monotonic()))
            with lock:
                current_dir = cast(SessionInput, parts["session"]).current_dir
            db_path = selector(current_dir)
            if db_path is not None and db_path.is_file():
                activity, pools = reader(str(db_path))
                publish("activity", activity)
                publish("pools", pools)
        except Exception:
            pass

    threads = [
        threading.Thread(target=session_worker, daemon=True),
        threading.Thread(target=host_worker, daemon=True),
        threading.Thread(target=store_worker, daemon=True),
    ]
    for thread in threads:
        thread.start()
    stalled = False
    for thread in threads:
        remaining = max(0.0, deadline_at - time.monotonic())
        thread.join(timeout=remaining)
        if thread.is_alive():
            stalled = True

    with lock:
        data = StatuslineData(
            session=cast(SessionInput, parts["session"]),
            activity=cast(dict[str, Any], parts["activity"]),
            host=cast(dict[str, Any], parts["host"]),
            pools=cast(list[dict[str, Any]], parts["pools"]),
        )
    try:
        rendered = render_statusline(data, fmt=fmt, budget=budget, color=color, unicode=unicode_ok)
    except Exception:
        rendered = "peerhub"
    return rendered, stalled


def draw_statusline(
    args: argparse.Namespace,
    *,
    stdin: BinaryIO | TextIO | None = None,
    stdin_is_tty: bool | None = None,
    stdout_is_tty: bool | None = None,
    stdout_encoding: str | None = None,
    env: Mapping[str, str] | None = None,
    deadline: float = DRAW_DEADLINE_SECONDS,
    now_fn: Callable[[], float] = time.time,
    store_selector: Callable[[str | None], Path | None] = _default_store_selector,
    frame_reader: Callable[[str], tuple[dict[str, Any], list[dict[str, Any]]]] = _default_frame_reader,
    refresher_spawner: Callable[[Path], bool] | None = None,
) -> str:
    """Draw the statusline once within `deadline` seconds; never raises."""
    rendered, _ = _draw_with_status(
        args,
        stdin=stdin,
        stdin_is_tty=stdin_is_tty,
        stdout_is_tty=stdout_is_tty,
        stdout_encoding=stdout_encoding,
        env=env,
        deadline=deadline,
        now_fn=now_fn,
        store_selector=store_selector,
        frame_reader=frame_reader,
        refresher_spawner=refresher_spawner,
    )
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
                fmt=getattr(args, "install_format", None),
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
    if action == "refresh-host":
        from peerhub.cli.statusline_host import (
            host_cache_path,
            refresh_host_cache as default_refresh,
        )

        fn = default_refresh if refresh_host_cache is None else refresh_host_cache
        fn(host_cache_path())
        return 0

    deadline_at = time.monotonic() + DRAW_DEADLINE_SECONDS
    if getattr(args, "glyphs", "auto") == "unicode":
        reconfigure = getattr(sys.stdout, "reconfigure", None)
        if callable(reconfigure):
            try:
                reconfigure(encoding="utf-8")
            except (OSError, ValueError):
                pass
    collect_budget = max(0.0, deadline_at - time.monotonic() - OUTPUT_RESERVE_SECONDS)
    try:
        rendered, stalled = _draw_with_status(args, deadline=collect_budget)
    except Exception:
        rendered, stalled = "peerhub", False

    out_stream = sys.stdout
    pipe_failed = False

    def write_output() -> None:
        nonlocal pipe_failed
        try:
            out_stream.write(rendered + "\n")
            out_stream.flush()
        except OSError:
            pipe_failed = True

    writer = threading.Thread(target=write_output, daemon=True)
    writer.start()
    writer.join(timeout=max(0.0, deadline_at - time.monotonic()))
    if writer.is_alive() or pipe_failed:
        stalled = True
    if stalled:
        os._exit(0)
    return 0
