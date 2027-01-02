"""Read-only diagnostics commands."""
from __future__ import annotations

import argparse
import json
import os
import sqlite3
import sys
import textwrap
from collections.abc import Sequence
from copy import copy
from datetime import datetime, timezone
from functools import partial
from pathlib import Path, PureWindowsPath
from typing import TYPE_CHECKING, Any, NoReturn, cast
from unicodedata import category

from peerhub._exit_codes import DIAG_EXIT_BY_STATUS
from peerhub.cli.output import emit
from peerhub.cli.profile_cost_view import DEFAULT_MIN_SCORE
from peerhub.cli.decision_options import PaceCeiling, add_pace_options, parse_pace_ceiling
from peerhub.cli.store_select import escape_controls, hidden_store, select_store
from peerhub.cli.support import error_line, not_found, store_busy_line
from peerhub.core.store import is_storage_busy
from peerhub.core.schema_version import SchemaVersionError
from peerhub.core.peer_kinds import TASK_CLASSES
from peerhub.core.quota_policy import PLAN_MIN_CLASS_SAMPLES, format_left_percent
from peerhub.core.monitor_groups import GROUP_IDS
from peerhub.core.models import is_rfc3339
from peerhub.core.text import clean_text, format_duration

if TYPE_CHECKING:
    from peerhub.cli.arguments import ArgumentParser, Subparsers
    from peerhub.extensions.diag import DiagnosticReport


MONITOR_VIEWS = ("summary", "all", *GROUP_IDS)
BRIEF_PLAN_BYTES = 6000
BRIEF_DASHBOARD_BYTES = 4000


class _DiagRunningHelpFormatter(argparse.HelpFormatter):
    def add_argument(self, action: argparse.Action) -> None:
        if "--limit" in action.option_strings:
            # Resolve the fallback when rendering help so core commands need no extension import.
            try:
                from peerhub.extensions.diag_running import MAX_ROWS
            except ImportError:
                pass
            else:
                action = copy(action)
                action.help = f"{action.help} By default, read up to {MAX_ROWS} rows."
        super().add_argument(action)


class _LineHelpFormatter(argparse.HelpFormatter):
    """Wrap each description or epilog line separately so example commands keep their own lines."""

    def _fill_text(self, text: str, width: int, indent: str) -> str:
        return "\n".join(textwrap.fill(line, width, initial_indent=indent, subsequent_indent=indent)
                         for line in text.splitlines())


def _touch_paths(value: str) -> list[str]:
    paths: list[str] = []
    for component in value.split(","):
        path = component.strip().replace("\\", "/")
        if (path.startswith("/") or PureWindowsPath(path).drive
                or any(part in ("", ".", "..") for part in path.split("/"))
                or any(char in "*?[]" for char in path)
                or any(category(char) == "Cc" for char in component)):
            raise argparse.ArgumentTypeError("--touches requires literal relative file paths")
        paths.append(path)
    return paths


def validate_health_args(args: argparse.Namespace, parser: argparse.ArgumentParser) -> None:
    if args.action == "health" and args.touches is not None and not args.stream_id:
        parser.error("--touches requires --stream")


def register_diag_parser(subparsers: Subparsers) -> None:
    diag_parser = subparsers.add_parser("diag", help="Read-only, low-token diagnostics for AI agents (humans use `peerhub monitor`)")
    diag_parser.description = ("Read-only, one-shot diagnostics for AI agents. Run `diag --plan` once per turn to size "
                               "parallel work. Refresh and reread if a launch depends on stale quota. "
                               "Humans use `peerhub monitor`.")
    diag_parser.add_argument("--json", action="store_true")
    diag_parser.add_argument("--instructions", action="store_true", help="Show only startup instruction files, without a store")
    diag_parser.add_argument("--workspace", type=Path, metavar="PATH",
                             help="Working directory for instruction files or current root for --stale-roots. "
                                  "The default is the caller's working directory. With --stale-roots and a "
                                  ".peerhub store, it is the directory containing .peerhub.")
    diag_parser.add_argument("--stale-roots", action="store_true",
                             help="Report stored paths under missing workspace roots (read-only)")
    diag_parser.add_argument("--cc-account", metavar="PEER", help="Use this account-bound Claude peer for instruction files")
    diag_parser.add_argument("--cx-account", metavar="PEER", help="Use this account-bound Codex peer for instruction files")
    diag_parser.add_argument("--plan", action="store_true",
                             help="Decision facts from stored observations, in pool group, then profile id order. "
                                  "PACE(pp) follows the weekly parent for child pools. JSON calls it pace_pp in the "
                                  "decision summary and routing_pace_pt in detailed pool rows. "
                                  "The target to reset (%%/h) appears only in JSON as target_pct_per_hour. "
                                  "When nothing is pickable, next gives the earliest time PICK would choose a "
                                  "profile if nothing more is used (JSON next.not_before). "
                                  "Scripts read --plan --json; the text table is for people and may change.")
    diag_parser.add_argument("--monitor", nargs="?", const="all", choices=MONITOR_VIEWS, metavar="VIEW",
                             help="With --plan --json, include the read-only monitor snapshot (VIEW all, the bare flag), "
                                  "one monitor group, or print only the decision summary (VIEW summary)")
    diag_parser.add_argument("--pick", action="store_true",
                             help="With --plan, print one eligible canonical profile, pool and reason. "
                                  "For Codex deepthink, use --profile cx.effort --effort high")
    add_pace_options(diag_parser)
    diag_parser.add_argument("--by", dest="pick_by", choices=("pace", "value"),
                             help="With --plan --pick, use pure pace order or require a measured score for value "
                                  "(without it: the plan's value recommendation)")
    diag_parser.add_argument("--min-score", type=float, metavar="PCT",
                             help=f"With --by value, require this benchmark percentage (default: {DEFAULT_MIN_SCORE:g})")
    diag_parser.add_argument("--tier", choices=("top",), help="With --plan, also consider top-tier profiles for PICK")
    diag_parser.add_argument("--all", dest="show_all", action="store_true",
                             help="With --json, include the full stream list. With --plan text, include n/a pools in the pool summary")
    diag_parser.add_argument("--brief", action="store_true", help="With --plan, print only usable and blocked pools")
    diag_parser.add_argument("--class", dest="plan_class", choices=TASK_CLASSES,
                             help=f"With --plan, show usable reply rates for this class at {PLAN_MIN_CLASS_SAMPLES} or more finished asks")
    diag_parser.add_argument("--peer", dest="plan_peers", action="append", metavar="PEER",
                             help="With --plan, show only these subjects (exact match, repeatable)")
    diag_parser.add_argument("--observation-db", dest="plan_obs_db", metavar="PATH",
                             help="With --plan, read observations from this other workspace database (read-only, never created). "
                                  "Load still comes from the selected store.")
    diag_parser.epilog = ("Examples: peerhub diag --plan | peerhub diag --json | peerhub monitor. "
                          "Refresh a pool with peerhub observation refresh --peers <peer>.")
    diag_sub = diag_parser.add_subparsers(dest="action", required=False, metavar="[ACTION]")

    d_health = diag_sub.add_parser("health", help="Inspect stream or store health (read-only)")
    d_health.add_argument("--stream", default=None, dest="stream_id",
                          help="Optional stream ID to inspect (default: inspects the store and a bounded stream sample)")
    d_health.add_argument("--peer", dest="health_peer", default=None, metavar="PEER",
                          help="With --stream: the peer whose session health to judge; unset: the stream's latest peer")
    d_health.add_argument("--touches", action="extend", type=_touch_paths, metavar="PATHS",
                          help="Show which listed files are dirty in the active ask workspace (comma-separated, repeatable).")
    d_health.add_argument("--observation-db", dest="obs_db", default=None, metavar="PATH",
                          help="Read the observations summary from this OTHER PeerHub workspace database (opened read-only, never created); "
                               "default: the --db database. The stream part always comes from --db.")
    d_health.epilog = "examples: peerhub diag health | peerhub diag health --stream s1"

    d_quota = diag_sub.add_parser("quota", help="Show current quota/rate-limit evidence (read-only, never refreshes)",
                                  formatter_class=_LineHelpFormatter,
                                  description="Latest quota/rate_limit observation per peer/pool as Diag evaluates it "
                                              "(MEASURED/STALE/ABSENT/ERROR/UNKNOWN/UNAVAILABLE). Missing evidence is UNKNOWN, never unlimited. "
                                              "Exit: 0 ok, 4 storage fault/corrupt evidence, 5 database or observation tables unavailable, "
                                              "6 unsupported store schema version.")
    d_quota.add_argument("--observation-db", dest="obs_db", default=None, metavar="PATH",
                         help="Read observations from this OTHER PeerHub workspace database (opened read-only, never created); default: the --db database")
    d_quota.add_argument("--peer", default=None, help="Only this peer (exact match, e.g. ag, cc, cx)")
    d_quota.add_argument("--pool", default=None, help="Only this pool (exact match, e.g. quota:cx:X-7D)")
    d_quota.add_argument("--max-age-seconds", type=_nonnegative_seconds, metavar="N",
                         help="Show quota and rate-limit observations at most N seconds old (default: any age)")
    d_quota.add_argument("--json", action="store_true", default=argparse.SUPPRESS)
    d_quota.epilog = ("examples:\n  peerhub --db ws.db diag quota --json\n"
                      "  peerhub --db ws.db diag quota --pool P --observation-db other_ws.db")
    d_readiness = diag_sub.add_parser(
        "readiness",
        help="Cached profile readiness (read-only; never probes)",
        description=(
            "Read-only check of cached profile readiness (never probes providers; delivery certainty only). "
            "UNKNOWN and UNVERIFIED mean a check is uncached or stale, not that the profile is broken. "
            "STATE: READY (cached criteria satisfied), UNVERIFIED (no cached terminal ask), "
            "UNKNOWN (unverified pool mapping, missing/stale quota or unresolved stream), EXHAUSTED (0% quota left before reset). "
            "NEXT remediation: ok (ready to ask), facts (run `peerhub observation refresh`), "
            "mapping (run `peerhub profile show PROFILE`), delivery (see `peerhub explain ask-basics`), "
            "health (run `peerhub diag health --stream STREAM` using the stream shown), "
            "refusal (inspect `peerhub diag quota`), consent (inspect execution policy), wait (wait for pool reset)."
        ),
    )
    d_readiness.add_argument("--json", action="store_true", default=argparse.SUPPRESS)
    d_readiness.epilog = "examples: peerhub diag readiness | peerhub --db ws.db diag readiness --json"

    d_permissions = diag_sub.add_parser(
        "permissions",
        help="Peer tool permissions (static read of each CLI's settings; never runs a provider)",
        description=(
            "Static check of the tool rules each peer CLI reads: agy command rules that can chain a second command or "
            "read any path, a writable Codex sandbox with network, broad Claude allow rules that write or publish, and "
            "whether this workspace is under agy trustedWorkspaces. It also states whether the after-ask agy "
            "BypassSandbox check reads a measured agy version (cached --version only). Never runs a provider or edits a file. "
            "Exit: 0 OK, 4 WARN (permission findings). "
            "See `peerhub explain cc-allow-rules` and `peerhub explain ag-recipe` for per-ask grants."
        ),
    )
    d_permissions.add_argument("--json", action="store_true", default=argparse.SUPPRESS)
    d_permissions.epilog = "examples: peerhub diag permissions | peerhub diag permissions --json"

    d_running = diag_sub.add_parser("running", help="Lease-active asks (read-only; a lease is not proof a process is alive)",
                                    formatter_class=_DiagRunningHelpFormatter,
                                    description="Read-only. Deliveries whose claim lease has not expired and that are not acknowledged "
                                                "(certainty NOT_STARTED or STARTED), read from the store only: no provider is contacted "
                                                "and nothing is written or refreshed. A lease is not proof a process is alive; "
                                                "elapsed time comes from recorded start evidence and is null without it. "
                                                "Claims are matched to the workspace.generation file beside the database; without that file all generations match. "
                                                "Rows are oldest first. The JSON `claims` list (and the text CLAIMS section) also shows lease-active claim holders "
                                                "whose delivery already settled, so a slow wrapper that still holds the stream is visible. "
                                                "`claims_error` is null, or the error when the claim read failed (holders unknown, not none). "
                                                "The `reapers` list (text REAPERS) shows live orphan-deadline observers of this store, read from the process table, which are not providers "
                                                "and exit on their own, and names an ask whose job a reaper keeps non-empty; `reapers_error` is null or the scan error. "
                                                "Exit: 0 ok, 4 storage fault, 5 database unavailable, "
                                                "6 unsupported store schema version.")
    d_running.add_argument("--json", action="store_true", default=argparse.SUPPRESS)
    d_running.add_argument("--peer", help="Only this peer (exact match, e.g. cx)")
    d_running.add_argument("--limit", type=int, default=None, help="Maximum rows to read, 1 or more.")
    d_running.epilog = "examples: peerhub diag running | peerhub --db ws.db diag running --json"

    d_integrity = diag_sub.add_parser("integrity", help="Run the explicit full SQLite integrity check (read-only; may take time)")
    d_integrity.epilog = "example: peerhub diag integrity"


def _last_record_line(stamp: object) -> str:
    if stamp is None:
        return "last record appended: -"
    text = str(stamp)
    line = f"last record appended: {escape_controls(text)}"
    if is_rfc3339(text):  # an age only for a valid time with a zone that is not in the future
        age = (datetime.now(timezone.utc) - datetime.fromisoformat(text.replace("z", "Z"))).total_seconds()
        if age >= 0:
            line += f" ({format_duration(age)} ago)"
    return line


def _format_health_text(result: dict[str, Any], *, db: str, db_source: str, obs_db: str | None) -> str:
    lines = [f"status: {result.get('status')}", f"store: {db} ({db_source})"]
    selection = cast(dict[str, Any], result.get("store_selection") or {})
    if hidden := selection.get("hidden_store"):
        lines.append(f"hidden_store: {escape_controls(hidden)} (hint: found without PEERHUB_DB)")
    if obs_db and obs_db != db:
        lines.append(f"observation_store: {obs_db}")
    if "stream_id" in result:
        lines.append(f"stream_id: {result['stream_id']}")
        if result.get("status") in ("OK", "PARTIAL"):
            for key in ("title", "state", "revision", "head_position", "record_count"):
                val = result.get(key)
                lines.append(f"{key}: {'-' if val is None else val}")
            members = cast(list[Any], result.get("members") or [])
            lines.append(f"members: {', '.join(str(m) for m in members) if members else '-'}")
            offsets = cast(dict[str, Any], result.get("offsets") or {})
            lines.append("offsets: " + (", ".join(f"{k}={v}" for k, v in offsets.items()) if offsets else "-"))
            if isinstance(result.get("health"), dict):
                from peerhub.extensions.stream_health import health_line
                health = cast(dict[str, Any], result["health"])
                lines.append(health_line(health))
                if overlap := health.get("overlap"):
                    dirty = overlap["dirty"]
                    detail = (f"unknown ({overlap['reason']})" if dirty is None
                              else ", ".join(clean_text(path) for path in dirty) or "none")
                    lines.append(f"dirty overlap: {detail}")
            if isinstance(result.get("followups"), dict):
                from peerhub.cli.followup_cmd import queue_health_line
                lines.append(queue_health_line(cast(dict[str, Any], result["followups"])))
            if ref := cast("dict[str, Any] | None", result.get("last_refusal")):
                reset = f" reset={ref['reset_time']}" if ref.get("reset_time") else ""
                lines.append(f"last_refusal: {ref.get('reason') or '-'} ({ref.get('task_outcome') or '-'}){reset}")
    elif result.get("status") in ("OK", "PARTIAL"):
        snap = cast(dict[str, Any], result.get("snapshot") or {})
        lines.extend([
            f"total_peers: {result.get('total_peers', 0)}",
            f"total_streams: {result.get('total_streams', 0)}",
            f"records_total: {'-' if snap.get('records_total') is None else snap.get('records_total')}",
            _last_record_line(snap.get("last_record_at")),
            f"observations_total: {'-' if snap.get('observations_total') is None else snap.get('observations_total')}",
        ])
        sample = cast(list[Any], result.get("stream_sample") or [])
        lines.append(f"stream_sample: {', '.join(str(s) for s in sample) if sample else '-'}")
    if result.get("error"):
        lines.append(f"error: {result['error']}")
    obs = cast(dict[str, Any], result.get("observations") or {})
    by_state = cast(dict[str, Any], obs.get("by_state") or {})
    states = " (" + ", ".join(f"{k}={v}" for k, v in by_state.items()) + ")" if by_state else ""
    obs_err = f" error: {obs['error']}" if obs.get("error") else ""
    lines.append(f"observations: {obs.get('status', 'UNKNOWN')} latest={obs.get('latest_total', 0)}{states}{obs_err}")
    return "\n".join(lines)


def _nonnegative_seconds(value: str) -> int:
    message = "seconds must be a non-negative integer"
    try:
        seconds = int(value)
    except ValueError as exc:
        raise argparse.ArgumentTypeError(message) from exc
    if seconds < 0:
        raise argparse.ArgumentTypeError(message)
    return seconds


def _diagnostic_profiles(
    catalog: list[dict[str, Any]] | None = None, *, cost_read_at: float | None = None, strict_cost: bool = False,
) -> tuple[dict[str, list[str]], dict[str, list[str]] | None]:
    from peerhub.extensions.adapters.profiles import CostConfigError, known_model_pools, list_profiles, profile_route
    from peerhub.cli.profile_cost_view import cost_fields

    pools_of_profile: dict[str, list[str]] = {}
    profiles_by_pool: dict[str, list[str]] = {}
    try:
        try:
            profiles = list_profiles(Path.cwd(), include_pool_source=True, include_meta=True, include_cost=cost_read_at is not None)
        except CostConfigError as exc:
            if strict_cost:
                raise
            print(f"Warning: profile costs unavailable ({clean_text(exc)})", file=sys.stderr, flush=True)
            profiles = list_profiles(Path.cwd(), include_pool_source=True, include_meta=True)
        registry = known_model_pools(Path.cwd())
    except CostConfigError:
        raise
    except Exception as exc:  # any broken profile config must not hide a healthy diagnostic report
        print(f"Warning: profiles unavailable ({type(exc).__name__}); run peerhub profile check.", file=sys.stderr, flush=True)
        return pools_of_profile, None  # #498: no profile map, so the scoped weekly cap follows pool refs
    for profile in profiles:
        name = str(profile["profile"])
        route = profile_route(profile, registry)
        pools = route["pools"]
        if catalog is not None:
            catalog.append({**profile, **cost_fields(profile, cost_read_at), "mapped_pools": pools,
                            "mapping": route["mapping"], "tier": route["tier"]})
        pools_of_profile[name] = pools
        for pool in pools:
            profiles_by_pool.setdefault(pool, []).append(name)
    for names in profiles_by_pool.values():
        names.sort()
    return pools_of_profile, profiles_by_pool


def render_plan_pick(data: dict[str, object], *, deferred_kinds: frozenset[str] = frozenset(),
                     include_top: bool = False, ceiling: PaceCeiling | None = None, by_pace: bool = False,
                     json_output: bool = False, pact_reasons: Sequence[str] = ()) -> str:
    from peerhub.cli.diag_plan_view import no_pick_reason, plan_pick_scan, plan_value_decision

    if by_pace:
        candidates, skipped = plan_pick_scan(data, deferred_kinds=deferred_kinds, include_top=include_top, ceiling=ceiling)
        best = next(iter(candidates), None)
    else:
        value = plan_value_decision(data, deferred_kinds=deferred_kinds, include_top=include_top, ceiling=ceiling)
        best, skipped = value.recommendation, value.skipped
    reason = no_pick_reason(skipped) if best is None else best.get("reason", "eligible")
    if json_output:
        result = {"by": "pace" if by_pace else "default", "pick": best, "reason": reason, "skipped": skipped}
        if pact_reasons:
            result["pact_reasons"] = list(map(clean_text, pact_reasons))
        return json.dumps(result, separators=(",", ":"), ensure_ascii=True)
    if best is None:
        details = "; " + ", ".join(map(clean_text, pact_reasons)) if pact_reasons else ""
        return f"PICK profile=- pool=- reason={reason}{details}"
    rate = best["usable_pct"]
    evidence = (f" usable={rate:g}%" if rate else "") + (" evidence=aged" if best["aged"] else "")
    return (f"PICK profile={clean_text(best['profile'])} pool={clean_text(best['pool'])} "
            f"reason={reason} left={format_left_percent(best['left_pct'] / 100)}{evidence}")


def render_plan_brief(data: dict[str, object]) -> str:
    from peerhub.cli.diag_plan_view import refill_note

    lines: list[str] = []
    blocked: list[str] = []
    omitted: set[str] = set()
    for row in cast(list[dict[str, Any]], data["pools"]):
        label = f"{clean_text(row['peer'])} {clean_text(row['pool'])}"
        if row["group"] == "eligible":
            left = format_left_percent(row["effective_left_pct"] / 100)
            baseline = row.get("pace_since")
            note = f" | {refill_note(baseline)}" if baseline else ""
            lines.append(f"{label} LEFT {left} {row['action']}{note}")
        elif row["group"] == "blocked":
            blocked.append(label)
        else:
            omitted.add("missing quota evidence" if row.get("quota_reason") == "no_observation"
                        and row["group"] == "unknown" else str(row["group"]))
    if not lines and not blocked:
        reason = ", ".join(sorted(omitted)) or "no pool rows in scope"
        lines.append(f"no eligible or blocked pools: {reason} (see peerhub diag --plan)")
    return "\n".join([*lines[:4], "blocked: " + (", ".join(blocked) or "-")])


def _instruction_section(args: argparse.Namespace) -> tuple[dict[str, object], str]:
    from peerhub.extensions.diag_instructions import collect_instruction_report, format_instructions

    report = collect_instruction_report(args.workspace or Path.cwd(), db=args.db,
                                        cc_account=args.cc_account, cx_account=args.cx_account)
    return {"instruction_files": report}, format_instructions(report) if not args.json else ""


def _venv_section(workspace: str | Path) -> dict[str, Any] | None:
    from peerhub.extensions.venv_base import base_interpreter_issue

    issue = base_interpreter_issue(workspace)
    return {**issue, "remediation": "grant read+execute to the sandbox identity and Users on the interpreter directory, "
            "or recreate the venv from a readable interpreter"} if issue else None


def _plan_frame(db: str, groups: list[str], *, read_at: float, observation_db: str | None,
                load: dict[str, Any] | None, store: dict[str, str]) -> dict[str, Any]:
    from peerhub.cli.monitor import _lead_reader, monitor_json_payload  # pyright: ignore[reportPrivateUsage]
    from peerhub.extensions.monitor_read_model import render_monitor_frame

    try:
        frame = render_monitor_frame(db, groups, read_at=read_at, observation_db=observation_db,
                                     load=load, lead_reader=_lead_reader, decision_evidence=True)
        return monitor_json_payload({
            **frame, "store_selection": {"path": db, **store}, "selected_groups": groups,
            **({"observation_store": {"path": observation_db}} if observation_db is not None else {}),
        })
    except (sqlite3.Error, OSError, SchemaVersionError) as exc:
        return {"schema_version": "2.0", "status": "FAILED", "errors": {"store": type(exc).__name__}}


def _plan_monitor(args: argparse.Namespace, store: dict[str, str], *, read_at: float,
                  observation_db: str | None, load: dict[str, Any] | None) -> dict[str, Any]:
    from peerhub.core.monitor_groups import DEFAULT_GROUPS

    view = getattr(args, "monitor", None)
    groups = list(DEFAULT_GROUPS) if view in (None, "all") else [view]
    monitor = _plan_frame(args.db, groups, read_at=read_at, observation_db=observation_db, load=load, store=store)
    return {**monitor, "selected_groups": groups, "available_groups": list(GROUP_IDS),
            "preference": {"status": "OK", "source": "packaged", "reason": None},
            "store_selection": store,
            **({"observation_store": {"path": observation_db}} if observation_db is not None else {})}


def _stream_summary(rep: DiagnosticReport) -> dict[str, object]:
    """Stream totals by state and the first five IDs in report order."""
    from peerhub.extensions.diag_read_model import object_items, section_data

    streams = object_items(section_data(rep, "streams").get("streams"))
    by_state: dict[str, int] = {}
    for stream in streams:
        state = str(stream.get("state"))
        by_state[state] = by_state.get(state, 0) + 1
    return {"total": len(streams), "by_state": dict(sorted(by_state.items())),
            "sample": [stream.get("stream_id") for stream in streams[:5]]}


def _brief_json(fields: dict[str, Any], limit: int) -> str:
    """Keep complete fields and identify any omitted to meet the wire budget, including the final newline."""
    def encode(value: object) -> str:
        return json.dumps(value, separators=(",", ":"), ensure_ascii=True)

    output = encode(fields)
    if len(output) + 2 <= limit:
        return output
    omitted: list[str] = []
    bounded = {**fields, "omitted_fields": omitted}
    for key in sorted(fields, key=lambda key: len(encode(fields[key])), reverse=True):
        del bounded[key]
        omitted.append(key)
        output = encode(bounded)
        if len(output) + 2 <= limit:
            break
    return output


def _sandbox_bypass_check_state(peer: str) -> dict[str, Any] | None:
    """The after-ask sandbox-bypass check state from the cached CLI version only: no probe, no provider (#1147)."""
    from peerhub.extensions.adapters.common import read_cached_cli_version
    from peerhub.extensions.adapters.registry import SPECS
    from peerhub.extensions.quota_probes.common import real_command, resolve_sys_dir

    spec = SPECS.get(peer)
    if spec is None:
        return None
    try:
        command = real_command(peer, resolve_sys_dir())
        cached = read_cached_cli_version(command, os.environ) if command else None
    except Exception:  # an unreadable cache is an unknown version, never a diag failure
        cached = None
    return spec.sandbox_bypass_check_state(cached.version if cached is not None and cached.failure is None else None)


def _ag_self_update_alerts() -> list[dict[str, Any]]:
    """#1201: ALERT rows for an agy `.new` staging file and an unmeasured agy. Display only: no process is launched.

    The ask path (PATH lookup) and the quota path (`PEERHUB_AG_BINARY` or PATH) resolve agy separately, so both are
    inspected; a resolver failure becomes an unchecked row, and a version-cache failure affects only the version row."""
    from peerhub.extensions.adapters.ag_self_update import self_update_alerts
    from peerhub.extensions.adapters.common import read_cached_cli_version
    from peerhub.extensions.adapters.registry import AG_SPEC, resolve_binary
    from peerhub.extensions.quota_probes.common import real_command, resolve_sys_dir

    commands: list[list[str]] = []
    unchecked: list[str] = []
    for label, resolve in (("ask", lambda: resolve_binary(AG_SPEC)), ("quota", lambda: real_command("ag", resolve_sys_dir()))):
        try:
            command = resolve()
        except Exception as exc:  # a broken override or wrapper refusal: say so, never fail diag
            unchecked.append(f"the {label} path could not resolve agy ({type(exc).__name__})")
            continue
        if command:
            commands.append(list(command))
    versions: list[tuple[str, str | None]] = []
    for command in commands:  # each executable's own cached evidence; one never stands in for another
        try:
            cached = read_cached_cli_version(command, os.environ)
        except Exception:  # unknown version evidence; the staging rows stand
            cached = None
        versions.append((command[0], cached.version if cached is not None and cached.failure is None else None))
    return self_update_alerts([command[0] for command in commands], versions, unchecked)


def _read_only_checks() -> dict[str, dict[str, Any]]:
    """Use the ask's executable lookup and saved check without preparing a launch environment."""
    from peerhub.extensions.adapters.common import ReadOnlyCheck
    from peerhub.extensions.adapters.profiles import read_launch_probe_results
    from peerhub.extensions.adapters.registry import SPECS, resolve_binary

    results = read_launch_probe_results()
    checks: dict[str, dict[str, Any]] = {}
    for peer, spec in SPECS.items():
        base = None
        try:
            base = resolve_binary(spec)
            check = spec.read_only_check(base, os.environ, results)
        except Exception as exc:  # display an unreadable check without changing the diagnostic exit code
            check = ReadOnlyCheck("refused", f"Could not determine the read-only check ({type(exc).__name__}).")
        if check is not None:
            fact: dict[str, Any] = {"status": check.status, "reason": clean_text(check.reason)}
            if check.command is not None:
                fact["command"] = check.command
            if check.file is not None:
                fact["file"] = clean_text(str(check.file))
            if base:
                fact["path"] = clean_text(base[0])
            checks[peer] = fact
    return checks


def _read_only_check_alerts() -> list[dict[str, Any]]:
    alerts: list[dict[str, Any]] = []
    for peer, check in _read_only_checks().items():
        status = check["status"]
        if status == "passed":
            continue
        state = "read-only asks run unconfirmed" if status == "unconfirmed" else "read-only asks refused"
        command = check.get("command")
        file = check.get("file")
        path = file or check.get("path")
        prefix = f"ALERT {peer}: {state}: "
        limit = 200 - len(prefix) - bool(path)
        detail = check["reason"].replace(file, "", 1) if file else check["reason"]
        reason = textwrap.shorten(detail, width=limit, placeholder="...")
        alert = {"code": f"read_only_{status}", "subject": peer, "kind": f"{state}: " + (f"{path} " if path else "") + reason,
                 "severity": "high" if status == "refused" else "warn", "action": command}
        if path:
            alert["path"] = path
        alerts.append(alert)
    return alerts


def _refuse_option(parser: argparse.ArgumentParser, message: str) -> NoReturn:
    """A check of `diag`'s own options: it names `diag --help`, also when a subcommand was chosen."""
    cast("ArgumentParser", parser).error(message, f"{parser.prog} diag --help")


def run_diag(args: argparse.Namespace, parser: argparse.ArgumentParser) -> int:
    brief_json = args.brief and args.json
    brief_text = args.brief and not args.json
    by_value = args.pick_by == "value"
    ceiling = parse_pace_ceiling(parser, args)
    if ceiling is not None and (not args.plan or args.show_all or brief_text):
        _refuse_option(parser, "--max-pace-pp requires --plan with a PICK or decision view")
    if args.pick_by is not None and not (args.plan and args.pick):
        _refuse_option(parser, "diag --by requires --plan --pick")
    if args.min_score is not None and (not by_value or not 0 <= args.min_score <= 100):
        _refuse_option(parser, "diag --min-score requires --by value and a percentage from 0 to 100")
    if args.stale_roots:
        if (args.action or args.instructions or args.cc_account or args.cx_account or args.plan or args.monitor
                or args.pick or args.tier or args.show_all or args.brief or args.plan_class or args.plan_peers
                or args.plan_obs_db):
            _refuse_option(parser, "--stale-roots can be combined with --workspace and --json")
        from peerhub.cli.diag_roots import run_stale_roots

        return run_stale_roots(args.db, args.workspace, source=args.db_source, json_output=args.json)
    if (args.instructions or args.workspace is not None or args.cc_account or args.cx_account) and (args.action is not None or args.plan):
        _refuse_option(parser, "instruction report options apply to the dashboard or diag --instructions")
    if args.plan and args.action is not None:
        _refuse_option(parser, "--plan applies to diag without a subcommand")
    if not args.plan and (args.plan_peers is not None or args.plan_obs_db is not None):
        _refuse_option(parser, "diag --peer and --observation-db require --plan")
    if args.plan_class and not args.plan:
        _refuse_option(parser, "diag --class requires --plan")
    if args.monitor and (not args.plan or not args.json):
        _refuse_option(parser, "diag --monitor requires --plan --json")
    if args.pick and not args.plan:
        _refuse_option(parser, "diag --pick requires --plan")
    if args.pick and args.monitor:
        _refuse_option(parser, "diag --pick cannot be combined with --monitor")
    if args.brief and (args.action or args.pick or args.monitor or args.show_all or args.instructions
                       or args.workspace or args.cx_account or args.cc_account or not (args.plan or args.json)):
        _refuse_option(parser, "diag --brief requires --plan or --json without a subcommand or another report selector")
    if args.tier and (not args.plan or brief_text):
        _refuse_option(parser, "diag --tier requires --plan without text --brief")
    if args.show_all and (args.action is not None or args.plan and (args.json or args.pick or args.brief)):
        _refuse_option(parser, "diag --all applies to diag --plan text or to diag without a subcommand")
    if args.instructions:
        instructions, formatted = _instruction_section(args)
        emit(instructions, True) if args.json else print(formatted)
        return 0
    venv_issue = _venv_section(args.workspace or Path.cwd()) if args.action is None and not args.plan else None
    if venv_issue is not None and not args.json:
        print(f"WARNING {venv_issue['class']}: {venv_issue['path']}; {venv_issue['remediation']}", file=sys.stderr)
    from peerhub.core.helper_python import format_site_forced_issue, site_forced_issue
    helper_issue = site_forced_issue() if args.action is None else None  # #1188: static, also for --plan
    if helper_issue is not None and not args.json:
        print(format_site_forced_issue(helper_issue), file=sys.stderr)
    from peerhub.cli.store_select import env_override_note, report_missing_store
    db_source = getattr(args, "db_source", None)
    is_explicit = db_source in ("explicit", "env")
    obs_db = select_store(args.plan_obs_db, use_env=False, discover=False).path if args.plan_obs_db else None
    if args.action is None and report_missing_store(
        obs_db or args.db, json_output=args.json and not brief_json, selected=is_explicit or obs_db is not None,
        source="explicit" if obs_db is not None else db_source,
    ):
        if brief_json:
            print(json.dumps({"status": "UNAVAILABLE", "error": "database not found"}))
        return 5
    try:
        from peerhub.extensions.diag import ReadonlyDiag
        from peerhub.extensions import diag_quota
    except ImportError as e:
        error_line("diag_unavailable", f"The diagnostics extension is unavailable ({e})", "peerhub guide")
        return 5
    store = {"path": str(Path(args.db).resolve()), "source": getattr(args, "db_source", "unknown")}  # #338: resolved
    store_note = env_override_note(store["path"], store["source"])
    if args.plan:  # #339: read-only, stored observations only (no refresh, no provider call)
        from peerhub._console import FrameOutput
        from peerhub.cli.ask_cmd import resolve_peer_kind
        from peerhub.cli.view import render_plan
        from peerhub.core.peer_kinds import BUILTIN_PEER_KINDS
        from peerhub.extensions.diag_read_model import plan_data, plan_reading_windows, plan_report_after
        from peerhub.extensions.diag_running import sample_load
        from peerhub.extensions.dispatch_policy import WorkspacePact

        rep = diag_quota.read_quota_snapshot(obs_db or args.db, include_quota_samples=True)
        peers = frozenset(args.plan_peers or ())
        kinds = {peer: resolve_peer_kind(args.db, peer, offline=True) for peer in peers}
        profile_kinds = frozenset(kind for kind in kinds.values() if kind)
        from peerhub.extensions.adapters.profiles import DispatchConfigError, dispatch_exclusions, profile_config_paths
        from peerhub.extensions.diag_read_model import plan_profile_facts
        from peerhub.extensions.profile_stats import read_profile_stats

        config_files = [
            {"layer": layer, "path": str(path.absolute()), "exists": path.exists()}
            for layer, path in profile_config_paths(Path.cwd())
        ] if args.json else []
        catalog: list[dict[str, Any]] = []
        try:
            exclusions = dispatch_exclusions()
            pools_of_profile, profiles_by_pool = _diagnostic_profiles(
                catalog, cost_read_at=None if args.show_all or args.pick_by == "pace" else rep.read_at, strict_cost=by_value)
        except DispatchConfigError as exc:
            if brief_json:
                print(_brief_json({"status": "ERROR", "error": exc.code, "message": str(exc)}, BRIEF_PLAN_BYTES))
            elif args.json:
                emit({"status": "ERROR", "error": {"code": exc.code, "message": str(exc)},
                      "config_files": config_files}, True)
            error_line(exc.code, str(exc), "peerhub explain profile_config_error")
            return exc.exit_code
        stats: list[dict[str, Any]] = []
        if args.plan_class:
            try:
                stats = read_profile_stats(args.db, Path.cwd(), catalog, task_class=args.plan_class)
            except (OSError, ValueError, sqlite3.Error, SchemaVersionError):
                pass
        profile_facts = plan_profile_facts(catalog, stats)
        subjects = {peer: kind or peer for peer, kind in kinds.items()} if peers else {
            kind: kind for kind in BUILTIN_PEER_KINDS}
        pact = WorkspacePact.configured()
        admission = pact.preview(subjects.values()) if pact is not None else {}
        by_peer = {peer: admission[kind] for peer, kind in sorted(subjects.items()) if kind in admission}
        admission_lines = [f"START {clean_text(peer)} {'allowed' if decision.allowed else 'deferred'}: "
                           f"{clean_text(decision.reason)}" for peer, decision in by_peer.items()]
        deferred = frozenset(kind for kind, decision in admission.items() if not decision.allowed)
        pact_reasons = sorted({admission[kind].reason for kind in deferred})
        load = None
        if not (args.pick or brief_text):
            load = (sample_load(args.db, pools_of_profile=pools_of_profile, read_at=rep.read_at) if args.monitor or args.brief
                    else sample_load(args.db, pools_of_profile=pools_of_profile))
        if not args.show_all:
            monitor = (_plan_monitor(args, store, read_at=rep.read_at, observation_db=obs_db, load=load)
                       if args.monitor not in (None, "summary") else None)
            build = partial(plan_data, store_selection=store, load=load, profiles_by_pool=profiles_by_pool,
                            peers=peers, profile_kinds=profile_kinds, profile_facts=profile_facts,
                            exclusions={kind: list(map(str, paths)) for kind, paths in exclusions.items()},
                            task_class=args.plan_class)
            data = build(rep, monitor=monitor)
            if by_value:
                from peerhub.cli.diag_plan_view import render_value_pick, value_pick

                min_score = DEFAULT_MIN_SCORE if args.min_score is None else args.min_score
                choice = value_pick(data, min_score=min_score, deferred_kinds=deferred,
                                    include_top=args.tier == "top", ceiling=ceiling)
                if pact_reasons:
                    choice["pact_reasons"] = list(map(clean_text, pact_reasons))
                plan_output = json.dumps(choice, separators=(",", ":"), ensure_ascii=True) if args.json else render_value_pick(choice)
            elif args.pick:
                plan_output = render_plan_pick(data, deferred_kinds=deferred, include_top=args.tier == "top",
                                               ceiling=ceiling, by_pace=args.pick_by == "pace",
                                               json_output=args.json, pact_reasons=pact_reasons)
            elif brief_text:
                plan_output = render_plan_brief(data)
            else:
                from peerhub._version import __version__
                from peerhub.cli.diag_plan_view import (
                    DECISION_GROUPS, compact_plan_pool_inputs, plan_decision, plan_json_fields, plan_summary, render_plan_text,
                )

                # One monitor read gives HOST (SYSTEM), the alerts and the leads; --monitor all already holds it.
                frame = monitor if monitor is not None and set(DECISION_GROUPS) <= set(monitor["selected_groups"]) else (
                    _plan_frame(args.db, list(DECISION_GROUPS), read_at=rep.read_at, observation_db=obs_db,
                                load=load, store=store))
                from peerhub.cli.diag_plan_view import plan_alerts

                obs_section = rep.sections.get("observations")
                obs_items = cast(list[dict[str, Any]], (obs_section.data if obs_section is not None else {}).get("items") or [])
                decision = plan_decision(data, frame=frame, admission=by_peer, deferred_kinds=deferred, version=__version__,
                                         include_top=args.tier == "top", caps=pact.caps() if pact is not None else None,
                                         pool_filter=bool(peers), ceiling=ceiling,
                                         later=lambda at: build(plan_report_after(rep, at)),
                                         windows=partial(plan_reading_windows, rep),
                                         plan_alert_rows=[*plan_alerts(obs_items, diag_quota.plan_history(obs_db or args.db),
                                                                       rep.read_at), *_ag_self_update_alerts(),
                                                          *_read_only_check_alerts()])
                if not args.json:
                    plan_output = render_plan_text(decision, admission_lines=admission_lines)
                elif args.monitor == "summary":
                    fields = plan_summary(decision)
                    if helper_issue is not None:  # the compact form, as in --brief
                        fields["helper_python"] = {"class": helper_issue["class"], "path": helper_issue["path"]}
                    plan_output = json.dumps(fields, separators=(",", ":"), ensure_ascii=True)
                elif args.brief:
                    fields = plan_summary(decision)
                    host = decision["host"]
                    fields.update(status=rep.status, host={**host, "latest": host["latest"] or "unknown"})
                    if helper_issue is not None:
                        fields["helper_python"] = {"class": helper_issue["class"], "path": helper_issue["path"]}
                    plan_output = _brief_json(fields, BRIEF_PLAN_BYTES)
                else:
                    data["config_files"] = config_files
                    data.update(plan_json_fields(decision))
                    compact_plan_pool_inputs(cast(list[dict[str, Any]], data["pools"]))
                    if helper_issue is not None:
                        data["helper_python"] = helper_issue
                    plan_output = json.dumps(data, separators=(",", ":"), ensure_ascii=True)
        else:
            plan_output = render_plan(rep, width=FrameOutput.width(), store_path=store["path"], store_source=store["source"],
                                      store_note=store_note, load=load, profiles_by_pool=profiles_by_pool,
                                      peers=peers, profile_kinds=profile_kinds,
                                      separate_observation_store=obs_db is not None and obs_db != args.db,
                                      unicode=(sys.stdout.encoding or "").lower().startswith("utf"),
                                      profile_facts=profile_facts, excluded=frozenset(exclusions), task_class=args.plan_class)
        if admission_lines and (brief_text or args.show_all):
            plan_output = "\n".join([plan_output, *admission_lines])
        print(plan_output, flush=True)
        return 6 if rep.error and rep.error.startswith("SchemaVersionError") else 0 if rep.status == "OK" else 4
    if args.action is None:
        from peerhub._console import FrameOutput
        from peerhub.cli.view import render_view
        from peerhub.extensions.diag_read_model import dashboard_data

        from peerhub.extensions.diag_quota import probe_quota_scope

        rep = ReadonlyDiag(args.db, quota_scope=probe_quota_scope).render(
            ["peers", "streams", "resource_pools", "observations"], include_quota_samples=True)
        _, profiles_by_pool = _diagnostic_profiles()
        self_update = _ag_self_update_alerts()  # #1201: display only; the status and exit code are unchanged
        read_only_alerts = _read_only_check_alerts()
        if args.json:
            data = dashboard_data(rep, profiles_by_pool=profiles_by_pool, include_streams=args.show_all)
            data["streams"] = _stream_summary(rep)
            if self_update:
                data["agy_self_update"] = self_update
            if read_only_alerts:
                data["read_only_checks"] = read_only_alerts
            if venv_issue is not None:
                data["venv"] = venv_issue
            if helper_issue is not None:
                data["helper_python"] = helper_issue
            if brief_json:
                fields = {key: data[key] for key in ("schema_version", "status", "read_at", "snapshot", "error", "streams")}
                if venv_issue is not None:
                    fields["venv"] = {"class": venv_issue["class"], "path": venv_issue["path"]}
                if helper_issue is not None:
                    fields["helper_python"] = {"class": helper_issue["class"], "path": helper_issue["path"]}
                fields["sections"] = {name: section.status for name, section in rep.sections.items()}
                if self_update:
                    fields["agy_self_update"] = [alert["code"] for alert in self_update]
                if read_only_alerts:
                    fields["read_only_checks"] = [alert["code"] for alert in read_only_alerts]
                print(_brief_json(fields, BRIEF_DASHBOARD_BYTES), flush=True)
            else:
                data["store_selection"] = store
                data.update(_instruction_section(args)[0])
                print(json.dumps(data, indent=2, ensure_ascii=True), flush=True)
        else:
            print(render_view(rep, width=FrameOutput.width(), store_path=store["path"],
                              store_source=store["source"], store_note=store_note, profiles_by_pool=profiles_by_pool), flush=True)
            for alert in self_update:
                print(f"ALERT ag: {clean_text(alert['kind'])} -> {alert['action']}", flush=True)
            for alert in read_only_alerts:
                action = f" -> {alert['action']}" if alert["action"] else ""
                print(f"ALERT {alert['subject']}: {alert['kind']}{action}", flush=True)
            if venv_issue is not None:
                print(f"WARNING {venv_issue['class']}: {venv_issue['path']}; {venv_issue['remediation']}", file=sys.stderr)
            print(_instruction_section(args)[1], flush=True)
        return (5 if not Path(args.db).is_file() else 6 if rep.error and rep.error.startswith("SchemaVersionError")
                else 0 if rep.status == "OK" else 4)
    if args.action == "permissions":  # static: reads the CLIs' settings files, no store, no provider
        from peerhub.extensions.diag_permissions import format_permissions, permissions_report
        rep = permissions_report()
        checks = _read_only_checks()
        for peer in rep["peers"]:
            if (state := _sandbox_bypass_check_state(str(peer["peer"]))) is not None:
                peer["sandbox_bypass_check"] = state  # #1147: a fact; it never changes the status or exit code
            if (check := checks.get(peer["peer"])) is not None:
                peer["read_only_check"] = check
        print(json.dumps(rep, separators=(",", ":"), ensure_ascii=True) if args.json else format_permissions(rep))
        return 0 if rep["status"] == "OK" else 4
    if args.action == "readiness":
        from peerhub.extensions.diag_readiness import format_readiness, readiness_report
        from peerhub.cli.recovery_render import get_guidance
        rep = readiness_report(args.db)
        for profile in rep["profiles"]:
            action = profile.pop("action")
            stream = profile.pop("stream_id")
            if action == "inspect_facts":
                profile["next"] = {"code": action, "argv": ["peerhub", "--db", args.db, "observation", "refresh"]}
            elif action == "inspect_mapping":
                profile["next"] = {"code": action, "argv": ["peerhub", "profile", "show", profile["id"]]}
            elif action == "verify_delivery":
                profile["next"] = {"code": action, "argv": ["peerhub", "explain", "ask-basics"]}
            elif action:
                entry = get_guidance("ask_refusal" if action == "wait_reset" else action,
                                     db_path=args.db, stream_id=stream)
                if entry is not None:
                    profile["next"] = {"code": action, "argv": entry.recover[0]["argv"]}
        print(json.dumps(rep, separators=(",", ":"), ensure_ascii=True) if args.json else format_readiness(rep))
        return DIAG_EXIT_BY_STATUS[rep["status"]]
    if args.action == "running":  # pure reader: no CoreStore, no provider, no refresh
        from peerhub._console import FrameOutput
        from peerhub.extensions.diag_running import format_running, running_report
        if not Path(args.db).is_file():
            report_missing_store(args.db, json_output=args.json, selected=is_explicit, source=db_source)
            return 5
        rep = running_report(args.db, peer=args.peer, limit=args.limit, include_progress=True, include_reapers=True)
        print(json.dumps(rep, indent=2, ensure_ascii=True) if args.json else format_running(rep, width=FrameOutput.width()))
        code = DIAG_EXIT_BY_STATUS[rep["status"]]
        if code and not args.json:
            error_line("diag_unavailable", str(rep["error"] or rep["status"]), "peerhub diag health")
        return code
    if args.action == "quota":  # pure reader: no CoreStore (it would create/migrate the database)
        report_missing_store(args.obs_db or args.db, selected=is_explicit or bool(args.obs_db), source="explicit" if args.obs_db else db_source)
        rep = diag_quota.quota_report(args.obs_db or args.db, peer=args.peer, pool=args.pool,
                                     max_age_seconds=args.max_age_seconds)
        code = {**DIAG_EXIT_BY_STATUS, "PARTIAL": 4}[rep["status"]]
        print(json.dumps(rep, indent=2, ensure_ascii=True) if args.json else
              diag_quota.format_quota_table(rep, max_age_seconds=args.max_age_seconds))
        if code and Path(args.obs_db or args.db).is_file():
            error_line("diag_unavailable", str(rep.get("error") or rep["status"]), "peerhub observation refresh")
        return code
    if args.action == "integrity":
        if not Path(args.db).is_file():
            report_missing_store(args.db, selected=is_explicit, source=db_source)
            result = {"status": "UNAVAILABLE", "error": f"database not found: {args.db}"}
            if args.json:
                emit(result, True)
            return 5
        try:
            from peerhub.extensions.diag import integrity_check
            result = integrity_check(args.db)
        except SchemaVersionError as exc:
            result = {"status": "SCHEMA_VERSION_ERROR", "error": str(exc)}
            emit(result, args.json)
            error_line("schema_version_error", str(exc), "peerhub guide")
            return 6
        except sqlite3.Error as exc:
            result = {"status": "ERROR", "error": f"{type(exc).__name__}: {exc}"}
            emit(result, args.json)
            if is_storage_busy(exc):
                error_line("storage_busy", store_busy_line(exc, args.db, explicit_db=db_source == "explicit"))
            else:
                error_line("storage_corrupt", str(result["error"]), "peerhub diag health")
            return 4
        emit(result, args.json)
        return 0 if result["status"] == "OK" else 4
    if args.action == "health":  # pure reader as well: never CoreStore (no create, no migration of a missing/old --db)
        if not Path(args.db).is_file():
            report_missing_store(args.db, selected=is_explicit, source=db_source)
            result: dict[str, object] = {"status": "UNAVAILABLE", "stream_id": args.stream_id, "error": f"database not found: {args.db}"}
            if args.json:
                emit(result, True)
            return 5
        diag = ReadonlyDiag(args.db)
        if args.stream_id:
            result = diag.inspect_stream_health(args.stream_id)
            if result.get("status") == "OK":  # #522: verdict, reasons, action and the facts of the stream's session
                from peerhub.extensions.stream_health import stream_health
                touches = list(dict.fromkeys(args.touches)) if args.touches is not None else None
                result["health"] = stream_health(args.db, args.stream_id, peer=args.health_peer, touches=touches)
                from peerhub.cli.followup_cmd import queue_health
                if (queue := queue_health(args.db, args.stream_id)) is not None:
                    result["followups"] = queue
        else:
            rep = diag.render(["peers", "streams", "resource_pools", "observations"], include_last_record=True)
            if rep.status == "FAILED":
                result = {"status": "ERROR", "error": rep.error}
            else:
                streams_sec = rep.sections.get("streams")
                streams_data: list[dict[str, Any]] = streams_sec.data.get("streams", []) if streams_sec and streams_sec.status == "OK" else []
                peers_sec = rep.sections.get("peers")
                peers_data: list[dict[str, Any]] = peers_sec.data.get("peers", []) if peers_sec and peers_sec.status == "OK" else []
                result = {
                    "schema_version": "2.0",
                    "status": rep.status,
                    "store": args.db,
                    "store_selection": {"path": args.db, "source": getattr(args, "db_source", "unknown"),
                                        "hidden_store": hidden_store(args.db, getattr(args, "db_source", None))},
                    "snapshot": rep.snapshot,
                    "total_peers": len(peers_data),
                    "total_streams": len(streams_data),
                    "stream_sample": [s["stream_id"] for s in streams_data[:5]],
                }
        result["observations"] = diag_quota.observations_summary(args.obs_db or args.db)
        if args.obs_db is not None and result["observations"]["status"] != "OK" and result.get("status") == "OK":
            result["status"] = "PARTIAL"
        result["schema_version"] = "2.0"
        unknown_stream = result.get("status") == "NOT_FOUND"
        if args.json:
            emit(result, True)
        elif not unknown_stream:  # a refused lookup writes nothing to stdout
            print(_format_health_text(result, db=args.db, db_source=getattr(args, "db_source", "unknown"), obs_db=args.obs_db))
        if str(result.get("error", "")).startswith("SchemaVersionError"):
            error_line("schema_version_error", f"SCHEMA VERSION ERROR: {result['error']}", "peerhub guide")
            return 6
        if unknown_stream:
            return not_found("stream", args.stream_id, args.db, explicit_db=db_source == "explicit", json_output=False)
        if result.get("status") in ("ERROR", "PARTIAL"):
            error_line("diag_unavailable", str(result.get("error") or result["status"]), "peerhub diag quota")
            return 4
        return 0
    return 0
