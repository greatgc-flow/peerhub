"""PeerHub CLI monitor command.

Composition root for the combined quota refresh and read-only diagnostic dashboard.
"""

from __future__ import annotations

import argparse
from contextlib import closing
from functools import lru_cache
from importlib import resources
import json
import math
import os
import re
import sqlite3
import sys
import textwrap
from time import monotonic, sleep
from pathlib import Path
from typing import Any, TYPE_CHECKING, cast

from peerhub._exit_codes import INVALID_ARGUMENTS_EXIT
from peerhub.cli.decision_options import add_pace_options, parse_pace_ceiling
from peerhub.cli.monitor_legend import MONITOR_LEGEND, POOL_LEGEND
from peerhub.cli.monitor_refresh import (
    MONITOR_TICK_SECONDS, agy_token_command, agy_token_stop_message, monitor_auto_probe,
)
from peerhub.cli.support import error_line, print_warnings, store_busy_line
from peerhub.core.store import is_storage_busy
from peerhub.core.peer_kinds import QUOTA_CAPABLE_PEERS
from peerhub.core.quota_policy import QUOTA_PROBE_TIMEOUT_HELP
from peerhub.core.monitor_groups import DEFAULT_GROUPS, GROUP_DESCRIPTIONS, GROUP_IDS

if TYPE_CHECKING:
    from peerhub._console import KeyReader, KeyTrace, TraceView
    from peerhub.cli.diag_plan_view import ValueDecision
    from peerhub.cli.monitor_document import Row
    from peerhub.cli.monitor_viewport import ViewState

RUNNING_REFRESH_SECONDS = 5
AGY_STOP_ROW = "AGY STOP"
_GROUP_METAVAR = "GROUP"
_OPEN_NEXT = "peerhub monitor --snapshot"


class _MonitorHelpFormatter(argparse.HelpFormatter):
    def _fill_text(self, text: str, width: int, indent: str) -> str:
        return "\n".join(textwrap.fill(line, width, initial_indent=indent, subsequent_indent=indent)
                         for line in text.splitlines())


def _lead_reader(**facts: Any) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """The lead sessions of the registered Claude Code folders (#376 A-1); looked up at call time, so tests isolate it."""
    from peerhub.extensions import lead_registry, lead_sessions
    dirs = lead_sessions.lead_dirs(os.environ, lead_registry.read(os.environ))
    return lead_sessions.read_leads(dirs, include_headless=True, **facts)


def register_monitor_parser(subparsers: Any) -> None:
    groups = [f"  {group}: {meaning}" for group, meaning in GROUP_DESCRIPTIONS.items()]
    p = subparsers.add_parser("monitor", help="Watch committed quota evidence and diagnostics",
                             epilog="\n".join(("Group meanings (--group):", *groups, "", POOL_LEGEND, *MONITOR_LEGEND)),
                             formatter_class=_MonitorHelpFormatter)
    p.add_argument("--interval-seconds", dest="interval", type=float, default=60.0,
                   help="Run watch cycles every N s (positive seconds, default %(default)s). "
                        "On supported TTYs, the countdown redraws at most 1 Hz.")
    p.add_argument("--cycles", type=int, default=None,
                   help="Number of cycles (default: 1 when stdout is not a TTY, until interrupted on a TTY; "
                        "0 = until interrupted everywhere). A single cycle reads committed evidence. "
                        "Use peerhub observation refresh for explicit collection.")
    p.add_argument("--peers", nargs="+", default=list(QUOTA_CAPABLE_PEERS),
                   help=f"Peers to refresh during multi-cycle terminal watch (default: {' '.join(QUOTA_CAPABLE_PEERS)})")
    p.add_argument("--no-probe", action="store_true",
                       help="Disable automatic quota refresh on a TTY (also PEERHUB_MONITOR_PROBE=off)")
    p.add_argument("--timeout-seconds", dest="timeout", type=float,
                   help=f"{QUOTA_PROBE_TIMEOUT_HELP}. Applies to automatic refresh during multi-cycle terminal watch.")
    p.add_argument("--json", action="store_true", help="Emit schema 2.0 JSON for a snapshot or NDJSON for watch")
    p.add_argument("--allow-agy-token-use", action="store_true",
                   help="During multi-cycle terminal watch, keep collecting after agy /usage or /credits consumes model tokens")
    p.add_argument("--view", choices=["auto", "rich", "plain"],
                   default=os.environ.get("PEERHUB_MONITOR_VIEW") or "auto",
                   help="Dashboard style: auto (rich on a TTY), rich (colour), plain (ASCII override for ambiguous-width box, arrow and block glyphs in Korean/East-Asian locales). Set PEERHUB_MONITOR_VIEW=plain for a lasting ASCII fix (auto|rich|plain; explicit --view wins). Both show PACE; VT TTY redraws at most 1 Hz; non-TTY appends completed frames; TTY without VT appends without escapes")
    p.add_argument("--system-dir", dest="sys_dir", type=Path,
                   help="Portable provider installation directory for version checks and automatic refresh")
    p.add_argument("--group", action="append", choices=tuple(GROUP_DESCRIPTIONS), default=None, metavar=_GROUP_METAVAR,
                   help="Select groups for a snapshot or watch (repeatable, see group meanings below). "
                        "Use --expand for detailed sections. JSON also has a top-level `alerts` list (id, ask) "
                        "whatever the groups; ask alerts need the activity group.")
    p.add_argument("--snapshot", action="store_true", help="Render one read-only grouped snapshot without refreshing providers")
    paging = p.add_mutually_exclusive_group()
    paging.add_argument("--session-after", metavar="CURSOR",
                        help="Continue the session evidence page from a JSON snapshot with activity and context selected")
    paging.add_argument("--session-before", metavar="CURSOR",
                        help="With --snapshot --json, continue from groups.context.data.session_page.next_before")
    layout = p.add_mutually_exclusive_group()
    layout.add_argument("--compact", action="store_true", help="Show fewer details (default for pipes)")
    layout.add_argument("--expand", action="store_true", help="Show ATTN and DB details, quota notes and detailed groups. Use peerhub guide for pool help")
    add_pace_options(p)
    actions = p.add_subparsers(dest="monitor_action", metavar="[ACTION]")
    inspect = actions.add_parser("open", help="Read the stored prompt for a RUNNING ask ID")
    inspect.add_argument("id", help="Ask ID shown in the RUNNING row, or an alert id (CODE:ASK) from the JSON alerts list")
    inspect.add_argument("--json", action="store_true", default=argparse.SUPPRESS)
    efficiency = actions.add_parser("inspect-efficiency", help="Read context evidence for an actor listed by `monitor --expand`")
    efficiency.add_argument("actor_ref", help="Opaque actor reference from `peerhub monitor --expand`: "
                                           "the value after `inspect` on an actor row")
    efficiency.add_argument("--json", action="store_true", default=argparse.SUPPRESS)
    repair = actions.add_parser("repair", help="Release dead asks and rebuild monitor projections from durable evidence")
    repair.add_argument("--chunk-size", type=int, default=500, help="Bounded delivery read chunk (1-5000)")
    repair.add_argument("--json", action="store_true")
    abandon = actions.add_parser("abandon", help="Inspect or close a stranded STARTED ask", allow_abbrev=False)
    abandon.add_argument("--stream", required=True, metavar="STREAM_ID", help="Stream containing the stranded ask")
    abandon.add_argument("--ask", required=True, metavar="RECORD_ID", help="Prompt record ID from diag health")
    abandon.add_argument("--apply", action="store_true", help="Record the closure. Without this flag, show a read-only preview.")
    abandon.add_argument("--cause", metavar="TEXT", help="Cause to record with --apply")
    abandon.add_argument("--queue", choices=("keep", "cancel"), help="With --apply, for the listed queued prompts. keep: an ask prompt waits for a retry of its own request ID; an ask with another ID closes it unrun. cancel: cancel them.")
    abandon.add_argument("--json", action="store_true", default=argparse.SUPPRESS)
    override = actions.add_parser("orphan-override", help="Preview or release a fenced orphan hold", allow_abbrev=False)
    override.add_argument("--delivery", required=True, metavar="DELIVERY", help="Delivery holding the stream")
    override.add_argument("--invocation", type=int, required=True, metavar="INVOCATION", help="Held invocation number")
    override.add_argument("--apply", action="store_true", help="Release the hold after inspecting the preview")
    override.add_argument("--expect-fence", metavar="DIGEST", help="Fence digest returned by the preview")
    override.add_argument("--reason", metavar="TEXT", help="Reason for releasing the hold with --apply")


def validate_monitor_args(parser: argparse.ArgumentParser, args: argparse.Namespace) -> None:
    args.pace_ceiling = parse_pace_ceiling(parser, args)
    if args.pace_ceiling is not None and args.json:
        parser.error("--max-pace-pp applies to the human decision board")
    if args.view not in {"auto", "rich", "plain"}:
        parser.error("PEERHUB_MONITOR_VIEW must be auto, rich or plain")
    if not math.isfinite(args.interval) or not args.interval > 0:
        parser.error("--interval-seconds must be a finite positive number")
    if args.cycles is not None and args.cycles < 0:
        parser.error("--cycles must be >= 0")
    if args.timeout is not None and (not math.isfinite(args.timeout) or not args.timeout > 0):
        parser.error("--timeout-seconds must be a finite positive number")
    if (getattr(args, "expand", False) or getattr(args, "compact", False)) and args.json:
        option = "--expand" if getattr(args, "expand", False) else "--compact"
        parser.error(f"{option} applies to human dashboard output and cannot be combined with --json")


@lru_cache(maxsize=32)
def _cached_profiles(workspace: str, fingerprints: tuple[tuple[str, str, int, int], ...], *,
                     include_cost: bool = True) -> list[dict[str, Any]]:
    from peerhub.extensions.adapters.profiles import META_KEYS, known_model_pools, list_profiles, profile_route

    profiles = list_profiles(Path(workspace), include_meta=True, include_pool_source=True, include_cost=include_cost)
    registry = known_model_pools(workspace) if any("rate" in profile for profile in profiles) else None
    for profile in profiles:
        fields: dict[str, dict[str, Any]] = profile["fields"]
        if registry is not None:
            profile["_cost_mapping"] = {**profile_route(profile, registry),
                                        "alias_of": fields.get("alias_of", {}).get("value")}
        fields.pop("pools_source", None)
        card: dict[str, dict[str, Any]] | None = profile["card"]
        sources = {field["source"] for field in (*fields.values(), *(card or {}).values())}
        profile["_definition_layer"] = next((layer for layer, *_ in reversed(fingerprints) if layer in sources), None)
        for key in META_KEYS:
            fields.pop(key)
    return profiles


def _monitor_profiles(workspace: Path, fingerprints: tuple[tuple[str, str, int, int], ...]
                      ) -> tuple[list[dict[str, Any]], str | None]:
    from peerhub.extensions.adapters.profiles import CostConfigError

    try:
        return _cached_profiles(str(workspace), fingerprints), None
    except CostConfigError as exc:
        return _cached_profiles(str(workspace), fingerprints, include_cost=False), str(exc)


@lru_cache(maxsize=4)
def _usable_rows_cached(store: str, minute: int) -> tuple[dict[str, Any], ...]:
    """The usable-reply rows of the window, read at most once a minute per store (the frame redraws every second).
    A failed read raises, so it is not cached and the next frame tries again."""
    from peerhub.extensions.profile_stats import usable_by_profile

    del minute  # part of the cache key only
    return tuple(usable_by_profile(store))


def _usable_rows(store: Path) -> list[dict[str, Any]]:
    from peerhub.core.schema_version import SchemaVersionError

    if not store.is_file():
        return []
    try:
        return list(_usable_rows_cached(str(store), int(monotonic() // 60)))
    except (OSError, ValueError, sqlite3.Error, SchemaVersionError):  # storage errors are sqlite3.Error subclasses
        return []


def _profile_fingerprints(workspace: Path) -> tuple[tuple[str, str, int, int], ...]:
    global_root = Path(os.environ.get("PEERHUB_CONFIG_HOME") or Path.home() / ".peerhub/config")
    paths = [("packaged", Path(str(resources.files("peerhub.config_data").joinpath("model-defaults.toml")))),
             ("global", global_root / "models.toml"), ("workspace", workspace / ".peerhub/config/models.toml")]
    result: list[tuple[str, str, int, int]] = []
    for layer, path in paths:
        try:
            stat = path.stat()
            result.append((layer, str(path), stat.st_mtime_ns, stat.st_size))
        except FileNotFoundError:
            result.append((layer, str(path), 0, 0))
    return tuple(result)


@lru_cache(maxsize=4)
def _monitor_exclusions(fingerprints: tuple[tuple[str, str, int, int], ...]) -> str:
    from peerhub.extensions.adapters.profiles import dispatch_exclusions
    # The caller workspace and both owner files are part of the cache key.
    peers = sorted(dispatch_exclusions())
    return "excluded (workspace policy): " + ", ".join(peers) if peers else ""


def store_workspace(store_path: Path | str) -> Path:
    """Return the workspace folder that owns `store_path`."""
    resolved = Path(store_path).resolve()
    return resolved.parent.parent if resolved.parent.name == ".peerhub" else resolved.parent


def store_profiles(store_path: Path | str) -> tuple[list[dict[str, Any]], tuple[tuple[str, str, int, int], ...], str | None]:
    """Load configured profiles, file fingerprints, and any cost error for `store_path`'s workspace."""
    workspace = store_workspace(store_path)
    fingerprints = _profile_fingerprints(workspace)
    profiles, cost_error = _monitor_profiles(workspace, fingerprints)
    return profiles, fingerprints, cost_error


def monitor_json_payload(payload: dict[str, Any]) -> dict[str, Any]:
    from peerhub.cli.monitor_view import decision_payload

    path = Path(payload["store_selection"]["path"]).resolve()
    workspace = store_workspace(path)
    try:
        profiles, cost_error = _monitor_profiles(workspace, _profile_fingerprints(workspace))
    except (OSError, ValueError):
        profiles, cost_error = [], None
    if cost_error is not None:
        payload = {**payload, "profile_cost_error": cost_error}
    return decision_payload(payload, profiles)


def _schema_rejected(payload: dict[str, Any]) -> bool:
    errors = payload.get("errors")
    return isinstance(errors, dict) and "schema" in errors


def _schema_rejection_report(payload: dict[str, Any]) -> str:
    from peerhub.cli.store_select import env_override_note, escape_controls

    selection = payload["store_selection"]
    path = str(Path(selection["path"]).resolve())
    source = selection["source"]
    lines = ["[schema_version_error] Unsupported database schema; next: peerhub guide",
             f"Selected database ({source}): {path}", payload.get("_schema_failure", ""),
             env_override_note(path, source)]
    # Keep path whitespace verbatim, including repeated spaces, without letting any value send terminal controls.
    return "\n".join(escape_controls(line) for line in lines if line)


def _monitor_value_decision(payload: dict[str, Any], profiles: list[dict[str, Any]], store_path: Path,
                            policy: str) -> tuple[ValueDecision | None, dict[str, Any] | None]:
    from peerhub.cli.diag_plan_view import decision_board, decision_environment, plan_value_decision
    from peerhub.cli.profile_cost_view import cost_fields
    from peerhub.core.peer_kinds import BUILTIN_PEER_KINDS
    from peerhub.core.scalars import finite_number
    from peerhub.core.schema_version import SchemaVersionError
    from peerhub.extensions.diag_quota import read_quota_snapshot
    from peerhub.extensions.diag_read_model import EXCLUDED_LABEL, plan_data
    from peerhub.extensions.dispatch_policy import WorkspacePact

    read_at = finite_number(payload.get("read_at"))
    groups = cast(list[str] | dict[str, Any], payload.get("selected_groups") or payload.get("groups") or {})
    if (read_at is None or not {"capacity", "peers"}.intersection(groups) or policy.startswith("profile_config_error")
            or not any(profile.get("_cost_mapping") for profile in profiles)):
        return None, None
    catalog: dict[str, dict[str, Any]] = {}
    by_pool: dict[str, list[str]] = {}
    for profile in profiles:
        if mapping := profile.get("_cost_mapping"):
            name = str(profile["profile"])
            for pool in mapping["pools"]:
                by_pool.setdefault(pool, []).append(name)
            catalog[name] = {**profile, **mapping, **cost_fields(profile, read_at)}
    exclusions: dict[str, list[str]] = {peer: [] for peer in policy.removeprefix(EXCLUDED_LABEL + ": ").split(", ") if peer}
    observation_store = cast(dict[str, Any], payload.get("observation_store") or {})
    quota_store = observation_store.get("path") or store_path
    try:
        report = read_quota_snapshot(quota_store, read_at=read_at, include_quota_samples=True)
        pact = WorkspacePact.configured()
        admission = pact.preview(BUILTIN_PEER_KINDS) if pact is not None else {}
    except (OSError, ValueError, sqlite3.Error, SchemaVersionError):
        host, lead = decision_environment(payload)
        return None, {"families": [], "host": host, "lead": lead, "next": None, "unavailable": True}
    data = plan_data(report, {}, profiles_by_pool=by_pool, profile_facts=catalog, exclusions=exclusions)
    deferred: frozenset[str] = frozenset(kind for kind, decision in admission.items() if not decision.allowed)
    value = plan_value_decision(data, deferred_kinds=deferred, ceiling=payload.get("_pace_ceiling"))
    return value, decision_board(data, value, payload)


def _human_payload(payload: dict[str, Any], *, view: str, links: bool) -> dict[str, Any]:
    """The snapshot with the workspace facts every human layout reads (profiles, policy, store note, usable rows)."""
    from peerhub.cli.monitor_links import file_link_url, monitor_links_enabled
    from peerhub.cli.store_select import DEFAULT_DB_PATH, env_override_note
    selection = payload.get("store_selection", {})
    store_path = Path(str(selection.get("path") or DEFAULT_DB_PATH)).resolve()
    workspace = store_workspace(store_path)
    caller_workspace = Path.cwd()
    profile_urls: dict[str, str] = {}
    fingerprints = ()
    try:
        fingerprints = _profile_fingerprints(workspace)
        profiles, cost_error = _monitor_profiles(workspace, fingerprints)
        if view == "rich" and links and monitor_links_enabled(os.environ):
            urls = {layer: file_link_url(path) for layer, path, _, _ in fingerprints}
            profile_urls = {profile["profile"]: url for profile in profiles
                            if (url := urls.get(profile.get("_definition_layer") or ""))}
    except (OSError, ValueError):
        profiles, cost_error = [], None
    decision_profiles = profiles
    try:
        caller_fingerprints = fingerprints if caller_workspace == workspace else _profile_fingerprints(caller_workspace)
        policy = _monitor_exclusions(caller_fingerprints)
        if caller_workspace != workspace:
            decision_profiles, cost_error = _monitor_profiles(caller_workspace, caller_fingerprints)
    except (OSError, ValueError) as exc:
        policy = f"profile_config_error: {exc}"
    rejected = _schema_rejected(payload)
    if rejected:
        value, board = None, None
    elif "_value_decision" in payload:
        value, board = payload["_value_decision"], payload["_decision_board"]
    else:
        value, board = _monitor_value_decision(payload, decision_profiles, store_path, policy)
    display = {**payload, "configured_profiles": profiles, "_profile_urls": profile_urls, "_dispatch_policy": policy,
               "_store_note": env_override_note(str(store_path), selection.get("source")),
               "_usable_rows": [] if rejected else _usable_rows(store_path),
               "_profile_cost_error": cost_error,
               "_value_decision": value, "_decision_board": board}
    if rejected:
        for key in ("refresh_state", "refresh_warnings", "_live_refresh", "_refresh_outcomes", "display_elapsed_seconds",
                    "next_refresh_in"):
            display.pop(key, None)
    return display


def _stream_text(view: str) -> tuple[bool, str | None]:
    """Whether this stream takes Unicode decoration, and the encoding text cells keep (A5)."""
    return view != "plain" and (sys.stdout.encoding or "").lower().startswith("utf"), sys.stdout.encoding or None


def _render_human_frame(payload: dict[str, Any], *, view: str, width: int,
                        height: int | None, color: bool, expand: bool = False, adaptive: bool = False,
                        links: bool = False, prepared: bool = False) -> str:
    from peerhub.cli.monitor_layout import FRAME_TRAILING_ROWS
    from peerhub.cli.monitor_view import render_grouped_frame

    unicode_ok, text_encoding = _stream_text(view)
    if not prepared:
        payload = _human_payload(payload, view=view, links=links)
    return render_grouped_frame(payload, view="plain" if view == "plain" else "rich",
                                color=color, unicode=unicode_ok, width=width,
                                height=None if height is None else height + FRAME_TRAILING_ROWS,
                                expand=expand, text_encoding=text_encoding,
                                links=links, adaptive=adaptive)


def _human_rows(payload: dict[str, Any], *, view: str, width: int, height: int, color: bool, expand: bool = False,
                links: bool = False, folds: dict[str, bool] | None = None) -> list[Row]:
    """Build viewport rows from prepared facts, with the footer included in `height`."""
    from peerhub.cli.monitor_layout import FRAME_TRAILING_ROWS
    from peerhub.cli.monitor_view import document_rows

    unicode_ok, text_encoding = _stream_text(view)
    return document_rows(payload, view="plain" if view == "plain" else "rich", color=color, unicode=unicode_ok,
                         width=width, height=height + FRAME_TRAILING_ROWS, expand=expand, text_encoding=text_encoding,
                         links=links, adaptive=not expand, folds=folds)


def _with_retained_pages(payload: dict[str, Any], pages: dict[str, Any]) -> dict[str, Any]:
    """The read with the retained sessions the viewport paged in, and the context group's `retained_page` facts.

    Only a read that carries a retained scope gains them. The pages stay bound to the scope of their first read; a
    read from another store or lineage drops them. A paged actor already in the read keeps the read's row."""
    from peerhub.cli.monitor_layout import as_dict, dict_items

    scope = as_dict(payload.get("_retained_session_scope"))
    groups = as_dict(payload.get("groups"))
    context = as_dict(groups.get("context"))
    data = as_dict(context.get("data"))
    if not scope or not isinstance(data.get("actors"), list):
        return payload
    actors = dict_items(data["actors"])
    page: dict[str, Any] = {"total": None, "lost": None}
    if pages.get("source") == scope.get("source") and "total" in pages:
        known = {item.get("id") for item in actors}
        actors.extend(item for item in dict_items(pages["actors"]) if item.get("id") not in known)
        page = {"total": pages["total"], "lost": pages["lost"]}
    return {**payload, "groups": {**groups, "context": {**context, "data": {**data, "actors": actors,
                                                                          "retained_page": page}}}}


def _read_retained_page(db: str, payload: dict[str, Any], pages: dict[str, Any], group: str) -> bool:
    """Read the next retained page into `pages`; True when rows or totals changed. A failed read ends the paging."""
    from peerhub.core.schema_version import SchemaVersionError
    from peerhub.extensions.monitor_sessions import RetainedSessionScope, SessionPageError, read_retained_page

    from peerhub.cli.monitor_layout import as_dict, dict_items, group_data

    scope = as_dict(payload.get("_retained_session_scope"))
    if group != "retained" or not scope:
        return False
    if pages.get("source") != scope.get("source"):
        handles: dict[str, tuple[str, ...]] = {
            key: tuple(str(handle) for handle in cast(list[object], scope.get(key) or []))
            for key in ("active_handles", "lost_handles")}
        pages.clear()
        pages.update(source=scope.get("source"), cursor=None, done=False, actors=[], scope=RetainedSessionScope(
            db, read_at=float(scope["read_at"]), source=str(scope["source"]),
            active_handles=handles["active_handles"], lost_handles=handles["lost_handles"]))
    if pages["done"]:
        return False
    context = group_data(as_dict(payload.get("groups")), "context")
    shown = frozenset(str(actor["handle"]) for actor in dict_items(context.get("actors"))
                      if actor.get("role") == "peer" and isinstance(actor.get("handle"), str))
    try:
        page = read_retained_page(pages["scope"], pages["cursor"], shown_handles=shown)
    except (SessionPageError, SchemaVersionError, sqlite3.Error, OSError):
        pages["done"] = True
        return False
    pages["actors"].extend(page.actors)
    pages.update(total=page.total, lost=page.lost, cursor=page.next_cursor, done=page.next_cursor is None)
    return True


def _read_failed(payload: dict[str, Any]) -> bool:
    """True when a selected group could not be read (exit code 4). A store that never had a quota refresh is not such
    a case: the read model gives its capacity group as read with no observations, for the human frame and for --json."""
    groups_obj: object = payload.get("groups")
    groups = cast(dict[str, Any], groups_obj) if isinstance(groups_obj, dict) else {}
    return any(isinstance(group, dict) and cast(dict[str, Any], group).get("status") == "ERROR"
               for group in groups.values())


def run_monitor(args: argparse.Namespace, parser: argparse.ArgumentParser) -> int:
    validate_monitor_args(parser, args)
    if args.cycles is None:
        args.cycles = 0 if sys.stdout.isatty() else 1
    requested: list[str] = list(dict.fromkeys(args.group or []))
    if "all" in requested and len(requested) > 1:
        parser.error("--group all cannot be combined with other group IDs")
    selected = list(GROUP_IDS) if "all" in requested else sorted(requested, key=GROUP_IDS.index)
    if not selected:
        selected = list(DEFAULT_GROUPS)
    if getattr(args, "session_after", None) is not None and (
        not args.snapshot or not args.json or not {"activity", "context"} <= set(selected)
    ):
        parser.error("--session-after requires a JSON snapshot with activity and context selected")
    preference = {"status": "OK", "source": "command" if requested else "packaged", "reason": None}
    before = getattr(args, "session_before", None)
    if before is not None and (not args.snapshot or not args.json or "context" not in selected):
        parser.error("--session-before requires --snapshot --json with context selected")
    if args.snapshot:
        provided_options = cast(set[str], getattr(args, "_provided_options", set[str]()))
        conflicts = provided_options & {
            "--interval-seconds", "--cycles", "--peers", "--timeout-seconds",
            "--allow-agy-token-use", "--system-dir",
        }
        if conflicts:
            parser.error("--snapshot cannot be combined with watch or collection options: " + ", ".join(sorted(conflicts)))
        return _run_monitor_snapshot(args, selected, preference)
    return _run_monitor_grouped_watch(args, selected, preference)


def _open_keys(trace: KeyTrace) -> KeyReader | None:
    """Key input for the live watch; None for pipes, dumb terminals and anything but a console. Mouse is opt-in."""
    from peerhub._console import KeyReader
    mouse = os.environ.get("PEERHUB_MONITOR_MOUSE", "").strip().lower() in {"1", "true", "yes", "on"}
    return KeyReader.open(mouse=mouse, trace=trace)


def _run_monitor_grouped_watch(args: argparse.Namespace, selected: list[str], preference: dict[str, Any]) -> int:
    """Emit selected grouped snapshots while retaining quota refresh cadence and safety stops."""
    from peerhub.cli.monitor_refresh import RefreshJob, RefreshSchedule, read_quota_readings, required_quota_pools
    from peerhub.cli.store_select import report_missing_store
    db_source = getattr(args, "db_source", None)
    is_explicit = db_source in ("explicit", "env")
    if report_missing_store(args.db, json_output=args.json, selected=is_explicit, source=db_source):
        return 5
    from peerhub.extensions.monitor_read_model import render_monitor_frame
    from peerhub.extensions.monitor_alerts import merge_activity_frame
    from peerhub.extensions.monitor_system import GpuWatchSampler, system_group
    from peerhub.core.schema_version import SchemaVersionError
    from peerhub.core.store import storage_errors
    from peerhub._console import FrameOutput, KeyTrace, use_color
    output = FrameOutput(interactive=not args.json, anchor_rows=True, alternate=args.cycles == 0)
    watch_system = not args.json and args.cycles != 1 and "system" in selected
    gpu_sampler = GpuWatchSampler() if watch_system else None
    cpu_primed = False
    auto_probe = monitor_auto_probe(args)
    effective_view = ("rich" if output.live else "plain") if args.view == "auto" else args.view
    color = effective_view == "rich" and use_color(output.live, os.environ)
    links = color and output.vt
    expand = bool(getattr(args, "expand", False))
    adaptive = sys.stdout.isatty() and not (expand or getattr(args, "compact", False) or args.json)
    last_payload: dict[str, Any] | None = None
    last_frame_monotonic = 0.0
    focus: ViewState | None = None
    key_enabled = False  # the live loop opened a key reader: frames are windows onto the document
    key_trace: KeyTrace | None = None
    rejection_report = ""
    rejected_stop: str | None = None

    def read_groups(groups: list[str]) -> dict[str, Any]:
        try:
            with storage_errors():
                return render_monitor_frame(args.db, groups, human=not args.json, sys_dir=getattr(args, "sys_dir", None),
                                            lead_reader=_lead_reader,
                                            efficiency=expand and not args.json, sample_system=not watch_system,
                                            decision_evidence=args.json)
        except SchemaVersionError as exc:
            payload = {"schema_version": "2.0", "status": "FAILED", "groups": {},
                       "errors": {"schema": "SchemaVersionError"}}
            if not args.json:
                payload["_schema_failure"] = str(exc)
            return payload

    def read_frame() -> dict[str, Any]:
        nonlocal last_payload, last_frame_monotonic, rejection_report
        payload = dict(read_groups(selected))
        payload.update({"selected_groups": selected, "available_groups": list(GROUP_IDS),
                       "preference": preference,
                       "store_selection": {"path": str(args.db), "source": getattr(args, "db_source", "unknown")}})
        if not args.json and _schema_rejected(payload):
            rejection_report = _schema_rejection_report(payload)
        if not args.json:
            payload["_pace_ceiling"] = getattr(args, "pace_ceiling", None)
        last_payload = payload
        last_frame_monotonic = monotonic()
        return payload

    def read_code(payload: dict[str, Any]) -> int:
        if _read_failed(payload):
            error_line("diag_unavailable", "Monitor evidence could not be read", "peerhub diag health")
            return 4
        if _schema_rejected(payload):
            if args.json:
                error_line("schema_version_error", "Unsupported database schema", "peerhub guide")
            return 6
        return 0

    def write_frame(payload: dict[str, Any]) -> None:
        nonlocal cpu_primed
        rejected = _schema_rejected(payload)
        if watch_system and not rejected:
            group = system_group(args.db, cpu_interval=None, cpu_primed=cpu_primed, gpu_sampler=gpu_sampler)
            cpu_primed = True
            payload = {**payload, "groups": {**payload["groups"], "system": group}}
        if not rejected:  # write_view drops the retained pages first when the schema is rejected
            payload = _human_payload(payload, view=effective_view, links=links)
        if last_payload is not None and not rejected:
            last_payload.update(_value_decision=payload["_value_decision"], _decision_board=payload["_decision_board"])
        if (board := payload.get("_decision_board")) is not None:
            from peerhub.cli.diag_plan_view import decision_environment

            host, lead = decision_environment(payload)
            payload = {**payload, "_decision_board": {**board, "host": host, "lead": lead}}
        bounded = output.live or adaptive or (rejected and sys.stdout.isatty())
        width, height = output.geometry() if bounded else (output.width(), 24)
        terminal_frame = None
        if rejected and bounded and (width <= len(AGY_STOP_ROW) or height < 2):
            terminal_frame = ""
        elif rejected_stop is not None:
            terminal_frame = AGY_STOP_ROW + ("\n" if output.live else "")
        if key_enabled:
            write_view(payload, width, _live_rows(height, alternate=output.alt_screen), terminal_frame)
        elif terminal_frame is None:
            output.write(_render_human_frame(payload, view=effective_view, width=width,
                                             height=_live_rows(height, alternate=output.alt_screen) if bounded else None,
                                             color=color, expand=expand, adaptive=adaptive, links=links, prepared=not rejected))
        elif terminal_frame or output.started:
            output.write(terminal_frame)
        if rejected_stop is not None and terminal_frame and output.live and output.alt_screen:
            # Replay on the restored screen starts in column one even if the original cursor was mid-line.
            output.last_frame = f"\r{AGY_STOP_ROW}\r\n"

    shown: dict[str, Any] = {}  # the read the viewport windows, and the geometry it was built for

    retained: dict[str, Any] = {}  # the retained pages the viewport loaded, bound to the scope of their first read

    def build_rows(folds: Any = None) -> list[Row]:
        return _human_rows(_with_retained_pages(shown["payload"], retained), view=effective_view, width=shown["width"],
                           height=shown["rows"], color=color, expand=expand, links=links, folds=folds)

    def load_more(group: str) -> None:
        """The one store read a key can cause: the next scoped page of retained sessions (design 08 D3)."""
        if focus is None or not _read_retained_page(args.db, shown.get("payload") or {}, retained, group):
            return
        focus.update(build_rows(focus.folds))

    def db_detail() -> list[str]:
        """The DB pane: the resolved path, how it was chosen and the schema version the shown read found."""
        from peerhub.cli.monitor_layout import as_dict

        payload = shown["payload"]
        selection = payload.get("store_selection", {})
        path = Path(str(selection.get("path") or args.db)).resolve()
        version: object = as_dict(payload.get("store")).get("schema_version")
        return ["DB detail", "", f"path    {path}", f"source  {selection.get('source', 'unknown')}",
                f"schema  version {version if type(version) is int else 'unknown'}"]

    def tokens_detail() -> list[str]:
        """The TOKENS pane: one row per profile with token facts, from the usable rows of the shown read."""
        from peerhub.cli.monitor_document import frame_columns
        from peerhub.cli.monitor_tokens_view import monitor_token_lines

        lines = monitor_token_lines(shown["payload"]["_usable_rows"], frame_columns(shown["width"], False),
                                    _stream_text(effective_view)[0])
        return ["TOKENS detail", "", *(lines or ["no token rows in this read"])]

    def write_view(payload: dict[str, Any], width: int, rows: int, terminal_frame: str | None) -> None:
        """Repaint the window onto a new read; focus stays on its row id."""
        assert focus is not None
        before = focus.trace_view() if key_trace is not None and key_trace.enabled else None
        cause = "resize" if shown.get("rows") is not None and (width, rows) != (shown["width"], shown["rows"]) else "tick"
        def scope_source(view: object) -> object:
            if not isinstance(view, dict):
                return None
            scope = cast(dict[str, object], view).get("_retained_session_scope")
            return cast(dict[str, object], scope).get("source") if isinstance(scope, dict) else None

        old_scope = scope_source(shown.get("payload"))
        new_scope = scope_source(payload)
        rejected = _schema_rejected(payload)
        if rejected or old_scope != new_scope:
            retained.clear()
            focus.reset_pages()
        if rejected:
            focus.pane = None
            focus.pane_top = 0
            focus.update([], height=rows)
            shown.clear()
            payload = _human_payload(payload, view=effective_view, links=links)
        if terminal_frame is None:
            shown.update(payload=payload, width=width, rows=rows)
            focus.update(build_rows(focus.folds), height=rows)
            repainted = output.write(focus.paint())
        else:
            repainted = output.write(terminal_frame) if terminal_frame or output.started else False
        if before is not None and key_trace is not None:
            key_trace.view(cause, before, focus.trace_view(), repainted=repainted)

    def emit(cycle: int, phase: str, refresh: dict[str, Any], *,
             refresh_outcomes: dict[str, Any] | None = None) -> int:
        payload = read_frame()
        if refresh_outcomes is not None:
            payload["_refresh_outcomes"] = refresh_outcomes
        if refresh.get("status") == "REFRESHING" or output.live and refresh.get("status") not in (None, "NOT_STARTED"):
            warnings = refresh.get("warnings", [])
            warning_count = len(cast(list[Any], warnings)) if isinstance(warnings, list) else 0
            status = refresh["status"]
            payload["refresh_state"] = (("REFRESHING" if status == "REFRESHING" else f"REFRESH {status}")
                                         + (f" · {warning_count} warnings" if warning_count else ""))
            if warning_count:
                payload["refresh_warnings"] = warnings
        if args.json:
            payload = monitor_json_payload(payload)
            print(json.dumps({"schema_version": "2.0", "cycle": cycle, "phase": phase, "refresh": refresh,
                              "snapshot": payload}, ensure_ascii=True, separators=(",", ":")), flush=True)
        else:
            write_frame(payload)
        return read_code(payload)

    def redraw(state: str | None = None, *, live_refresh: dict[str, Any] | None = None,
               refresh_outcomes: dict[str, Any] | None = None) -> None:
        """Redraw the latest activity and age the quota facts since their full read, consistently in line 1 and POOLS."""
        if last_payload is None:
            return
        display = dict(last_payload)
        if state is not None:
            display["refresh_state"] = state
        display["display_elapsed_seconds"] = max(0.0, monotonic() - last_frame_monotonic)
        if live_refresh is not None:
            display["_live_refresh"] = live_refresh
        if refresh_outcomes is not None:
            display["_refresh_outcomes"] = refresh_outcomes
        write_frame(display)

    shutdown_token: str | None = None

    def report_token_stop(command: str) -> int:
        if output.live and last_payload is not None:
            redraw("STOPPED · AGY TOKEN USE")
        else:
            print(agy_token_stop_message(command), file=sys.stderr, flush=True)
        return 1

    def watch_live() -> int:
        nonlocal last_payload, focus, key_trace, key_enabled, rejected_stop, shutdown_token
        collect = auto_probe
        peers = tuple(cast(list[str], getattr(args, "peers", list(QUOTA_CAPABLE_PEERS))))
        required = required_quota_pools(args.db, peers) if collect else dict.fromkeys(peers, set[str]())
        schedule = RefreshSchedule(required)
        job: RefreshJob | None = None
        job_started = 0.0
        next_read = next_tick = monotonic()
        activity_interval = min(RUNNING_REFRESH_SECONDS, args.interval)
        next_activity = next_tick if "activity" in selected else math.inf
        heartbeat = 0
        warnings: list[str] = []
        trace = key_trace = KeyTrace()
        keys: KeyReader | None = None

        def pause(until: float) -> None:
            """Sleep to the deadline; input repaints the cached frame and never moves the deadline."""
            while (remaining := until - monotonic()) > 0:
                if keys is None or focus is None:
                    sleep(remaining)
                    return
                changes: list[tuple[str, TraceView, TraceView]] = []
                last_change = painted = None
                try:
                    for index, key in enumerate(keys.wait(remaining)):
                        before = focus.trace_view() if trace.enabled else None
                        if focus.handle(key):
                            last_change = index
                        if before is not None:
                            changes.append((key, before, focus.trace_view()))
                    if last_change is not None and output.write(focus.paint()):
                        painted = last_change
                finally:
                    for index, (key, before, after) in enumerate(changes):
                        trace.view(f"key:{key}", before, after, repainted=index == painted)

        try:
            keys = _open_keys(trace)
            if keys is not None:
                from peerhub.cli.monitor_viewport import ViewState
                focus = ViewState([], 24, build=build_rows, load_more=load_more,
                                  details={"db": db_detail, "tokens": tokens_detail})
                key_enabled = True
            while True:
                tick = monotonic()
                redraw_due = tick >= next_tick or (
                    not args.allow_agy_token_use and bool(getattr(job, "token_command", None)))
                completed = job if redraw_due and job is not None and job.done() else None
                payload = None
                if redraw_due and (completed is not None or tick >= next_read):
                    if report_missing_store(args.db, json_output=False, selected=is_explicit, source=db_source):
                        return 5
                    payload = read_frame()
                    if collect and not _schema_rejected(payload):
                        readings = read_quota_readings(args.db, getattr(args, "sys_dir", None))
                        schedule.update(readings, monotonic())
                    if next_activity != math.inf:
                        next_activity = tick + activity_interval
                    if tick >= next_read:
                        next_read = tick + args.interval
                elif tick >= next_activity:
                    activity = read_groups(["activity"])
                    if "schema" in activity.get("errors", {}):
                        return 6
                    if last_payload is not None:
                        last_payload = merge_activity_frame(last_payload, activity)
                    next_activity = tick + activity_interval
                if not redraw_due:
                    pause(min(next_tick, next_activity))
                    continue
                now = monotonic()
                stop = (getattr(job, "token_command", None) if not args.allow_agy_token_use else None)
                if completed is not None:
                    job = None
                    schedule.deferred(completed.backed_off, now, lock=False)  # stored failures say wait (#1245)
                    if completed.result is not None:
                        schedule.completed(completed.peers, completed.result, now)
                        warnings = completed.result.get("warnings", [])
                        if not stop and not args.allow_agy_token_use:
                            stop = agy_token_command(completed.result)
                    elif not completed.cancelled():
                        schedule.deferred(completed.peers, now)
                schema_error = payload is not None and _schema_rejected(payload)
                if collect and job is None and not stop and not schema_error and (due := schedule.due(now)):
                    job = RefreshJob.start(args, due, required=required,
                                           retry=schedule.failures(due))
                    if job is None:
                        schedule.deferred(due, now)
                    job_started = now
                if payload is not None and schema_error and stop is not None:
                    rejected_stop = stop
                    write_frame(payload)
                    return 1
                if last_payload is not None:
                    last_payload["refresh_warnings"] = warnings
                redraw("STOPPED · AGY TOKEN USE" if stop else None, live_refresh={
                    "heartbeat": heartbeat, "selected_pools": required,
                    "next_in": schedule.next_in(now) if collect else None,
                    "peers": job.peers if job is not None else (), "elapsed": now - job_started,
                    "failed_ago": schedule.failed_ago(now), "retry_in": schedule.retry_in(now),
                }, refresh_outcomes=schedule.outcomes(now, active=job.peers if job is not None else (),
                                                       started=job_started) if collect else None)
                if stop:
                    return 1
                if payload is not None and read_code(payload) == 6:
                    return 6
                heartbeat += 1
                next_tick = tick + MONITOR_TICK_SECONDS
                pause(min(next_tick, next_activity))
        finally:
            if keys is not None:
                keys.close()
            if job is not None:
                job.stop()
                if not args.allow_agy_token_use:
                    shutdown_token = getattr(job, "token_command", None)

    if not Path(args.db).exists() and report_missing_store(args.db, json_output=args.json, selected=is_explicit, source=db_source):
        return 5
    scripted_job: RefreshJob | None = None
    scripted_started = 0.0

    def finish_scripted() -> str | None:
        nonlocal scripted_job
        job, scripted_job = scripted_job, None
        if job is not None and not job.done():
            job.stop()
        return None if args.allow_agy_token_use else getattr(job, "token_command", None)

    try:
        if not args.json and args.cycles == 0 and sys.stdout.isatty():
            code = watch_live()
            return report_token_stop(shutdown_token) if shutdown_token and code != 1 else code
        if args.json or sys.stdout.isatty():
            code = emit(0, "initial", {"status": "NOT_STARTED"})
            if code == 6:
                return code
        done = 0
        last_refresh_code = 0
        scripted_schedule: RefreshSchedule | None = None
        next_deadline = monotonic() + args.interval
        while True:
            if report_missing_store(args.db, json_output=args.json, selected=is_explicit, source=db_source):
                return report_token_stop(command) if (command := finish_scripted()) else 5
            result = None
            refresh_outcomes = None
            if not args.allow_agy_token_use and (command := getattr(scripted_job, "token_command", None)):
                return report_token_stop(command)
            if scripted_job is not None and scripted_job.done():
                result, scripted_job = scripted_job.result, None
            if result is not None:
                last_refresh_code = 1 if result["status"] != "OK" else 0
                refresh = {"status": result["status"], "warnings": result.get("warnings", []),
                           "observations": len(result.get("observations", []))}
                if not args.json and not output.live:
                    print(f"refresh: {result['status']}", file=sys.stderr, flush=True)
                    print_warnings(result)
                token_command = agy_token_command(result)
                if token_command and not args.allow_agy_token_use:
                    return report_token_stop(token_command)
                if scripted_schedule is None:
                    scripted_schedule = RefreshSchedule(required_quota_pools(args.db, args.peers))
                readings = read_quota_readings(args.db, getattr(args, "sys_dir", None))
                now = monotonic()
                scripted_schedule.update(readings, now)
                scripted_schedule.completed(args.peers, result, now)
            else:
                refresh = {"skipped": True}
            if auto_probe and scripted_job is None and (args.cycles == 0 or done + 1 < args.cycles):
                if scripted_schedule is None:
                    scripted_schedule = RefreshSchedule(required_quota_pools(args.db, args.peers))
                scripted_job = RefreshJob.start(args, tuple(args.peers), required=scripted_schedule.required, scripted=True)
                scripted_started = monotonic()
            if result is None and scripted_job is not None:
                refresh = {"status": "REFRESHING"}
            if scripted_schedule is not None:
                active = scripted_job.peers if result is None and scripted_job is not None else ()
                refresh_outcomes = {peer: {**row, "retry_in_s": None}
                                    for peer, row in scripted_schedule.outcomes(monotonic(), active=active,
                                                                                started=scripted_started).items()}
            code = emit(done, "complete", refresh, refresh_outcomes=refresh_outcomes)
            done += 1
            if code == 6 or args.cycles > 0 and done >= args.cycles:
                if command := finish_scripted():
                    return report_token_stop(command)
                return code or last_refresh_code
            remaining = next_deadline - monotonic()
            if remaining > 0 and (output.live or scripted_job is not None and not args.allow_agy_token_use):
                wait = sleep
                if scripted_job is not None and not args.allow_agy_token_use and not scripted_job.done():
                    wait = getattr(scripted_job, "wait_for_token", sleep)
                while remaining > 0:
                    wait(min(1.0, remaining) if output.live else remaining)
                    if not args.allow_agy_token_use and (command := getattr(scripted_job, "token_command", None)):
                        return report_token_stop(command)
                    remaining = next_deadline - monotonic()
                    if remaining > 0 and output.live:
                        redraw()
            elif remaining > 0:
                sleep(remaining)
            now = monotonic()
            while next_deadline <= now:
                next_deadline += args.interval
    except KeyboardInterrupt:
        command = finish_scripted() or shutdown_token
        return report_token_stop(command) if command else 0
    except (FileNotFoundError, sqlite3.Error):
        if report_missing_store(args.db, json_output=args.json, selected=is_explicit, source=db_source):
            return report_token_stop(command) if (command := finish_scripted()) else 5
        raise
    finally:
        finish_scripted()
        try:
            try:
                output.close()
            finally:
                if key_trace is not None:
                    key_trace.emit()
        finally:
            if rejection_report:
                if rejected_stop is not None:
                    print(agy_token_stop_message(rejected_stop), file=sys.stderr, flush=True)
                print(rejection_report, file=sys.stderr, flush=True)
                if rejected_stop is not None:
                    print(AGY_STOP_ROW, file=sys.stderr, flush=True)


def _run_monitor_snapshot(args: argparse.Namespace, selected: list[str], preference: dict[str, Any]) -> int:
    from peerhub.cli.store_select import report_missing_store

    db_source = getattr(args, "db_source", None)
    is_explicit = db_source in ("explicit", "env")
    if report_missing_store(args.db, json_output=args.json, selected=is_explicit, source=db_source):
        return 5
    from peerhub.extensions.monitor_read_model import SessionPageError, render_monitor_frame
    from peerhub.core.schema_version import SchemaVersionError
    from peerhub.core.store import storage_errors
    expand = bool(getattr(args, "expand", False))
    adaptive = sys.stdout.isatty() and not (expand or getattr(args, "compact", False) or args.json)
    try:
        with storage_errors():
            before = getattr(args, "session_before", None)
            payload = render_monitor_frame(args.db, selected, human=not args.json, sys_dir=getattr(args, "sys_dir", None),
                                           lead_reader=_lead_reader, efficiency=expand and not args.json,
                                           session_after=getattr(args, "session_after", None), decision_evidence=args.json,
                                           **({"session_before": before} if before is not None else {}))
    except SessionPageError as exc:
        error_line("invalid_session_cursor", str(exc), "peerhub monitor --snapshot --json")
        return 2
    except SchemaVersionError as exc:
        payload = {"schema_version": "2.0", "status": "FAILED", "selected_groups": selected,
                   "errors": {"schema": "SchemaVersionError"}}
        if args.json:
            print(json.dumps(payload, ensure_ascii=True, separators=(",", ":")))
            error_line("schema_version_error", "Unsupported database schema", "peerhub guide")
        else:
            payload["store_selection"] = {"path": args.db, "source": getattr(args, "db_source", "unknown")}
            payload["_schema_failure"] = str(exc)
            report = _schema_rejection_report(payload)
            try:
                _print_grouped_snapshot(payload, args.view, expand=expand, adaptive=adaptive)
            finally:
                print(report, file=sys.stderr, flush=True)
        return 6
    payload["selected_groups"] = selected
    payload["available_groups"] = list(GROUP_IDS)
    payload["preference"] = preference
    payload["store_selection"] = {"path": args.db, "source": getattr(args, "db_source", "unknown")}
    if args.json:
        print(json.dumps(monitor_json_payload(payload), ensure_ascii=True, separators=(",", ":")))
    else:
        payload["_pace_ceiling"] = getattr(args, "pace_ceiling", None)
        _print_grouped_snapshot(payload, args.view, expand=expand, adaptive=adaptive)
    if _read_failed(payload) or payload["status"] == "FAILED":
        error_line("diag_unavailable", "Monitor evidence could not be read", "peerhub diag health")
        return 4
    return 0


LIVE_ROW_MARGIN = 2  # the command line stays on screen above a normal-screen frame


def _live_rows(height: int, *, alternate: bool = False) -> int:
    """Rows the frame may use on the selected screen."""
    return max(0, height if alternate else height - LIVE_ROW_MARGIN)


def _print_grouped_snapshot(payload: dict[str, Any], view: str, expand: bool = False, *, adaptive: bool = False) -> None:
    """Render a human dashboard from one schema 2.0 snapshot."""
    from peerhub._console import FrameOutput, use_color
    tty = sys.stdout.isatty()
    output = FrameOutput(interactive=tty, overwrite=False)
    try:
        effective_view = ("rich" if output.vt else "plain") if view == "auto" else view
        color = effective_view == "rich" and use_color(output.vt, os.environ)
        links = color and output.vt
        bounded = tty and (adaptive or expand or output.vt)
        width, height = output.geometry() if bounded else (output.width(), 24)
        effective_height = _live_rows(height) if bounded else None
        frame = _render_human_frame(payload, view=effective_view, width=width,
                                    height=effective_height, color=color, expand=expand, adaptive=adaptive,
                                    links=links)
        sys.stdout.write(frame)
        sys.stdout.flush()
    finally:
        output.close()


def run_monitor_repair(args: argparse.Namespace) -> int:
    from peerhub.cli.store_select import report_missing_store
    db_source = getattr(args, "db_source", None)
    is_explicit = db_source in ("explicit", "env")
    if report_missing_store(args.db, json_output=args.json, selected=is_explicit, source=db_source):
        return 5
    from peerhub.extensions.bridge_ledger import reap_dead_asks
    from peerhub.extensions.delivery_projection_rebuild import rebuild_delivery_projections
    try:
        released = reap_dead_asks(args.db) if 1 <= args.chunk_size <= 5000 else 0
        result = rebuild_delivery_projections(args.db, chunk_size=args.chunk_size)
        result["released_dead_asks"] = released
    except (OSError, ValueError, sqlite3.Error) as exc:
        result = {"status": "ERROR", "reason": type(exc).__name__}
        if args.json:
            print(json.dumps(result, ensure_ascii=True, separators=(",", ":")))
        if is_storage_busy(exc):
            error_line("storage_busy", store_busy_line(exc, args.db, explicit_db=db_source == "explicit"))
        else:
            error_line("storage_corrupt", str(result["reason"]), "peerhub diag health")
        return 4
    print(json.dumps(result, ensure_ascii=True, separators=(",", ":")) if args.json else "\n".join(f"{key}: {value}" for key, value in result.items()))
    return 0


def _inspect_efficiency(args: argparse.Namespace) -> int:
    from peerhub.cli.monitor_layout import as_dict, timestamp_text
    from peerhub.cli.store_select import report_missing_store
    from peerhub.core.schema_version import SchemaVersionError
    from peerhub.core.store import storage_errors
    from peerhub.extensions.monitor_read_model import EFFICIENCY_REF, render_monitor_frame, resolve_efficiency_ref

    if report_missing_store(args.db, json_output=args.json, selected=args.db_source in ("explicit", "env"), source=args.db_source):
        return 5
    match = EFFICIENCY_REF.fullmatch(args.actor_ref)
    result: dict[str, Any] = {"version": 1, "status": "UNAVAILABLE", "reason": "invalid_ref"}
    code = 1
    if match is not None:
        kind = match[1].lower()
        group = "activity" if kind == "lead" else "context"
        try:
            with storage_errors():
                frame = render_monitor_frame(args.db, [group] if kind == "lead" else ["activity", group],
                                             lead_reader=_lead_reader, efficiency=True,
                                             inspect_ref=args.actor_ref)
        except SchemaVersionError:
            frame = {"_efficiency": {"reason": "unsupported_schema"}}
            code = 6
        evidence: dict[str, Any] = frame["_efficiency"]
        if kind in evidence:
            result = resolve_efficiency_ref(args.actor_ref, evidence[kind])
            code = 0 if result["status"] == "OK" else 1
        else:
            result["reason"] = evidence.get("reason", f"{group}_unavailable")
    if result["status"] != "OK":
        result["outcome"] = "schema_version_error" if code == 6 else "monitor_efficiency_unavailable"
    if args.json:
        print(json.dumps(result, ensure_ascii=True, separators=(",", ":")))
    elif result["status"] == "OK":
        actor = result["actor"]
        context = actor["context"]
        tokens, window, percent = (context.get(key) for key in ("tokens", "window", "percent"))
        token_text = f"{tokens:,}" if type(tokens) is int else "?"
        window_text = f" of {window:,}" if type(window) is int else ""
        print(f"{actor['ref']}  as of {timestamp_text(actor['as_of'])}")
        print(f"CONTEXT  {token_text}{window_text} input tokens")
        if percent is not None and type(tokens) is int and type(window) is int:
            print(f"{int(percent)}% used  {max(window - tokens, 0):,} input headroom")
        basis = str(context.get("basis", "unknown")).replace("_", " ")
        window_source = context.get("window_source")
        limit = f"  {window_source} window" if window_source else ""
        print(f"{basis}  {context.get('source') or 'unknown'}  at {timestamp_text(context.get('at'))}{limit}")
        if context.get("reason"):
            print(str(context["reason"]).replace("_", " "))
        if binding := as_dict(actor.get("binding")):
            print(f"MODEL  configured {binding.get('model') or '?'}  resolved {actor.get('resolved_model') or '?'}")
            print(f"SESSION  generation {actor['generation']}  last seen {timestamp_text(actor['last_seen'])}")
        if actor.get("turns") is not None:
            print(f"TURNS  {actor['turns']:,} retained uses")
        if last_ask := as_dict(actor.get("last_ask")):
            inputs, outputs = last_ask.get("input_tokens"), last_ask.get("output_tokens")
            counts = [f"{value:,}" if type(value) is int else "?" for value in (inputs, outputs)]
            print(f"LAST ASK  {counts[0]} input tokens  {counts[1]} output tokens")
        if actor.get("growth_per_call") is not None:
            print(f"GROWTH  {actor['growth_per_call']:+,g} tokens/call over {actor['growth_intervals']} intervals")
    else:
        error_line(result["outcome"], f"Efficiency inspection unavailable ({result['reason']}).")
    return code


def run_monitor_command(args: argparse.Namespace, parser: argparse.ArgumentParser) -> int:
    from peerhub.cli.store_select import report_missing_store

    if args.monitor_action == "inspect-efficiency":
        return _inspect_efficiency(args)
    if args.monitor_action == "orphan-override":
        from peerhub.extensions.bridge_recovery import orphan_override

        db = Path(args.db)
        try:
            result = orphan_override(db, args.delivery, args.invocation,
                                     apply=args.apply, expect_fence=args.expect_fence, reason=args.reason)
        except (FileNotFoundError, sqlite3.OperationalError):
            if report_missing_store(db, json_output=args.json,
                                    selected=args.db_source in ("explicit", "env"), source=args.db_source):
                return 5
            raise
        print(json.dumps(result, ensure_ascii=True, indent=None if args.json else 2))
        return 0 if result.get("status") in ("preview", "applied") else 2
    if args.monitor_action == "abandon":
        from peerhub.core.schema_version import SUPPORTED_SCHEMA_VERSION, SchemaVersionError, future_schema_message
        from peerhub.extensions.ask import open_ask_snapshot
        from peerhub.extensions.bridge_recovery import apply_abandon, preview, read_abandon_generation

        if args.apply and (not (args.cause or "").strip() or args.queue is None):
            raise ValueError("--apply requires --cause TEXT and --queue keep|cancel")
        db = Path(args.db).resolve()
        if report_missing_store(str(db), json_output=args.json, selected=args.db_source in ("explicit", "env"), source=args.db_source):
            return 5
        generation = read_abandon_generation(db)
        with closing(open_ask_snapshot(db)) as conn:
            conn.execute("BEGIN")
            version = conn.execute("PRAGMA user_version").fetchone()[0]
            if version > SUPPORTED_SCHEMA_VERSION:
                raise SchemaVersionError(future_schema_message(version, SUPPORTED_SCHEMA_VERSION))
            inspection = preview(conn, args.stream, args.ask, generation)
        # On apply, show the exact snapshot before entering the writer transaction. JSON stdout stays one document.
        if not args.apply or inspection["status"] == "preview":
            print(json.dumps(inspection, ensure_ascii=True, indent=None if args.json else 2),
                  file=sys.stderr if args.apply and args.json else sys.stdout, flush=True)
        if args.apply:
            result = apply_abandon(db, inspection, args.cause, args.queue)
            print(json.dumps(result, ensure_ascii=True, indent=None if args.json else 2))
        return 0
    if args.monitor_action == "repair":
        return run_monitor_repair(args)
    if args.monitor_action == "open":
        from peerhub.core.schema_version import SchemaVersionError
        from peerhub.extensions.monitor_queries import read_ask_prompt, read_ask_unknown_event_types

        db_source = getattr(args, "db_source", None)
        is_explicit = db_source in ("explicit", "env")
        if report_missing_store(args.db, json_output=args.json, selected=is_explicit, source=db_source):
            return 5
        ask_id = args.id
        if ":" in ask_id:  # an alert id (`a1:rec-...`, from `monitor --json` alerts[].id): resolve it to its ask (#544)
            from peerhub.extensions.monitor_alerts import alert_ask
            from peerhub.extensions.monitor_read_model import render_monitor_frame
            try:
                # The groups the alerts come from: ask alerts need activity, pool and account alerts need capacity.
                ask, why = alert_ask(render_monitor_frame(args.db, ["activity", "capacity"], sys_dir=getattr(args, "sys_dir", None))["alerts"],
                                     ask_id)
            except SchemaVersionError:
                error_line("schema_version_error", "Unsupported database schema", "peerhub guide")
                return 6
            except (sqlite3.Error, ValueError) as exc:
                if is_storage_busy(exc):
                    error_line("storage_busy", store_busy_line(exc, args.db, explicit_db=db_source == "explicit"))
                    return 4
                error_line("diag_unavailable", f"Could not read the alerts ({type(exc).__name__})", "peerhub diag health")
                return 4
            if ask is None:
                error_line("ask_not_found", why, _OPEN_NEXT)
                return 1
            ask_id = ask
        try:
            found, prompt = read_ask_prompt(args.db, ask_id)
            decoded = json.loads(prompt) if prompt is not None else None  # validate in both output modes
            payload = {"id": args.id, "prompt": decoded} if args.json and prompt is not None else None
            unknown_types = read_ask_unknown_event_types(args.db, ask_id) if prompt is not None else []
            if payload is not None and unknown_types:
                payload["unknown_event_types"] = unknown_types  # why the reply was withheld (#1154)
        except SchemaVersionError:
            error_line("schema_version_error", "Unsupported database schema", "peerhub guide")
            return 6
        except (sqlite3.Error, ValueError) as exc:
            if is_storage_busy(exc):
                error_line("storage_busy", store_busy_line(exc, args.db, explicit_db=db_source == "explicit"))
                return 4
            error_line("diag_unavailable", f"Could not read the stored prompt ({type(exc).__name__})", "peerhub diag health")
            return 4
        if not found:
            hint = (f" ({args.id} is an alert code; open an alert by its id, `alerts[].id` in `peerhub monitor --snapshot --json`)"
                    if re.fullmatch(r"a[0-9]+", args.id) else "")
            error_line("ask_not_found", f"Unknown ask ID {args.id!r}{hint}", _OPEN_NEXT)
            return 1
        if prompt is None:
            error_line("invalid_arguments", "Ask ID has no stored prompt", _OPEN_NEXT)
            return INVALID_ARGUMENTS_EXIT
        print(json.dumps(payload, ensure_ascii=True) if args.json else prompt)
        if unknown_types and not args.json:
            print(f"unknown_event_types: {', '.join(unknown_types)} (peerhub explain unknown-event-types)", file=sys.stderr)
        return 0
    return run_monitor(args, parser)
