"""Local profile inspection commands."""
from __future__ import annotations

import argparse
import json
import re
import sqlite3
import textwrap
from datetime import datetime, timedelta, timezone
from tomllib import TOMLDecodeError
from pathlib import Path
from typing import TYPE_CHECKING, Any, cast

from peerhub._exit_codes import INVALID_ARGUMENTS_EXIT
from peerhub.cli.arguments import WORKSPACE_OPTIONS
from peerhub.core.peer_kinds import TASK_CLASSES
from peerhub.cli.output import emit
from peerhub.cli.profile_cost_view import RATE_NOTE, cost_details, cost_fields
from peerhub.cli.support import error_line
from peerhub.core.schema_version import SchemaVersionError

if TYPE_CHECKING:
    from peerhub.cli.arguments import Subparsers


BENCH_PERIOD_LEGEND = "BENCH and STALE also read the latest benchmark, which --since does not filter."


def _parse_stats_since(value: str) -> tuple[str, str]:
    if not re.fullmatch(r"[0-9]+[mhd]", value) or not (digits := value[:-1].lstrip("0")):
        raise argparse.ArgumentTypeError("expected a positive whole number followed by m, h or d (for example, 90m)")
    unit = value[-1]
    now = datetime.now(timezone.utc)
    reach = (now - datetime.min.replace(tzinfo=timezone.utc)).total_seconds()  # no cutoff lies before year 1
    seconds = int(digits) * {"m": 60, "h": 3600, "d": 86400}[unit] if len(digits) <= 12 else None
    if seconds is None or seconds > reach:
        raise argparse.ArgumentTypeError("duration is too large")
    cutoff = now - timedelta(seconds=seconds)
    return digits + unit, cutoff.isoformat()  # Match records.created_at (utc_now_iso).


def register_profile_parser(subparsers: Subparsers) -> None:
    profile_parser = subparsers.add_parser("profile", help="Inspect effective local model profiles (read-only)")
    profile_sub = profile_parser.add_subparsers(dest="action", required=True, metavar="{list,show,stats,check}")
    profile_list = profile_sub.add_parser("list", help="List configured profiles")
    profile_list.add_argument("--format", choices=["auto", "table", "json"], default="auto", help=argparse.SUPPRESS)
    profile_show = profile_sub.add_parser("show", help="Show effective profile values and source layers")
    profile_show.add_argument("profile", help="Profile ID to inspect (for example, cx.standard)")
    profile_show.add_argument("--format", choices=["auto", "table", "json"], default="auto", help=argparse.SUPPRESS)
    profile_stats = profile_sub.add_parser("stats", help="Aggregate stored ask measurements by profile")
    profile_stats.description = (
        "OK% denominator is usable + failed + unverified finished asks; refused and open asks are excluded. "
        "Otherwise usable replies from asks older than reply proof show as UNV."
    )
    profile_stats.add_argument("--class", dest="task_class", choices=TASK_CLASSES, default=None,
                               help="Count only asks recorded with this task class (ask --class)")
    profile_stats.add_argument("--since", metavar="DURATION", type=_parse_stats_since,
                               help="Count asks recorded within this period (e.g. 90m, 24h, 7d)")
    profile_check = profile_sub.add_parser(
        "check",
        help="Check profile bindings, CLI versions and measurement age",
        description="Check effective profile bindings, installed catalogs and CLI versions, fallback seats and measurement age.",
    )
    profile_check.add_argument("--offline", action="store_true", help="Skip installed CLI catalog and version probes")
    for profile_action in (profile_list, profile_show, profile_stats, profile_check):
        profile_action.add_argument(*WORKSPACE_OPTIONS, type=Path, default=None,
                                    help="Workspace whose profile files apply (default: current directory)")


def _use_for_cell(card: dict[str, Any] | None) -> str:
    return str(card["use_for"]["value"]) if card and "use_for" in card else "-"


def _card_value(value: object) -> str:
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, list):
        return "; ".join(str(item) for item in cast("list[object]", value)) or "(unset)"
    return str(value or "(unset)")


def _profile_notes(fields: dict[str, Any], excluded: bool) -> str:
    """`profile list` NOTES: profile policy, aliases and packaged model measurements."""
    notes = ["excluded (workspace policy)"] if excluded else []
    alias = fields["alias_of"]["value"]
    if alias:
        override = fields["effort_override"]["value"]
        notes.append(f"same model as {alias}, effort override {override}" if override else f"same model as {alias}")
    if fields["measurement"]["value"] == "unmeasured":
        notes.append("no model measurement")
    return "; ".join(notes) or "-"


def run_profile(args: argparse.Namespace) -> int:
    from peerhub.extensions.adapters.profiles import (
        DispatchConfigError, dispatch_exclusions, inspect_profile, known_model_pools, list_profiles,
    )

    workspace = getattr(args, "workspace", None) or Path.cwd()
    use_json = args.json or getattr(args, "format", None) == "json"
    try:
        if args.action == "show":
            profile = inspect_profile(args.profile, workspace, include_meta=True, include_cost=True)
            profile.update(cost_fields(profile))
            payload: dict[str, Any] = {"schema_version": "1.0", "workspace": str(workspace), **profile}
        else:
            from peerhub.cli.profile_stats import render_profile_stats
            from peerhub.extensions.profile_stats import ProfileStatsReadIssues, check_profiles, read_profile_stats
            task_class = getattr(args, "task_class", None)
            period, cutoff = getattr(args, "since", None) or (None, None)
            profiles = list_profiles(workspace, include_meta=True, include_pool_source=args.action == "check",
                                     include_cost=args.action in ("list", "check"))
            read_issues = ProfileStatsReadIssues()
            try:
                stats = read_profile_stats(args.db, workspace, profiles, task_class=task_class, since=cutoff,
                                           include_launch_options=args.action == "stats" and use_json,
                                           read_issues=read_issues if args.action == "stats" else None)
            except (sqlite3.Error, SchemaVersionError, OSError, ValueError):
                if args.action != "list":
                    raise
                stats = [{"n": None, "stale": None} for _ in profiles]
            if args.action == "stats":
                payload = {"schema_version": "1.0", "workspace": str(workspace), "profiles": stats}
                has_read_issues = read_issues.omitted_asks or read_issues.partial_asks
                if task_class is not None:
                    payload["class"] = task_class
                if period is not None:
                    payload["since"] = period
                if use_json:
                    if has_read_issues:
                        payload.update(omitted_asks=read_issues.omitted_asks, partial_asks=read_issues.partial_asks)
                    emit(payload, True)
                else:
                    if task_class:
                        print(f"class: {task_class}")
                    if period is not None:
                        print(f"since: {period}")
                    print(render_profile_stats(stats))
                    if period is not None and any(row["last_benchmark_run"] for row in stats):
                        print(BENCH_PERIOD_LEGEND)
                    if has_read_issues:
                        print(f"Stored asks: {read_issues.omitted_asks} omitted (invalid attribution data), "
                              f"{read_issues.partial_asks} read partly (invalid stored data).")
                return 0
            if args.action == "check":
                findings = check_profiles(profiles, stats, workspace, offline=args.offline)
                if use_json:
                    emit({**findings, "workspace": str(workspace)}, True)
                else:
                    missing = ", ".join(f"{name} ({model})" for name, model in findings["missing_models"].items())
                    overdue = ", ".join(findings["measurement_overdue"])
                    print("Missing from installed model lists | " + (missing or "-"))
                    print("No current measurement in 30 days | " + (overdue or "-"))
                    print("Catalog evidence | " + "; ".join(f"{peer} {state}" for peer, state in findings["catalog_status"].items()))
                    versions = findings["installed_versions"]
                    revision = findings["packaged_revision"]
                    for peer, expected in findings["observed_versions"].items():
                        receipts = [
                            f"{name} {local['revision'][:12]} ({local['version']}, {local['status']})"
                            for name, local in findings["local_verifications"].items() if name.startswith(peer + ".")]
                        for receipt in receipts or ["-"]:
                            print(f"{peer} | installed {versions[peer] or 'UNKNOWN'} | "
                                  f"local {receipt} | packaged {revision} ({expected})")
                    for state in findings.get("sandbox_bypass_checks", {}).values():
                        print(state["text"])  # #1147: a fact for the reader; it never changes the status
                    for peer, why in findings["version_failures"].items():
                        print(f"PARTIAL: {peer} CLI version unavailable ({why})")
                    for peer, version in findings["version_drift"].items():
                        unverified = [name for name in findings["unverified_version_drift"] if name.startswith(peer + ".")]
                        detail = ": " + ", ".join(unverified) if unverified else ""
                        print(f"WARN: {peer}: version_drift ({version['installed']} != {version['expected']}){detail}")
                    for name, detail in findings["unsupported_efforts"].items():
                        print(f"FAIL: {name}: unsupported_effort ({detail})")
                    if findings["unknown_efforts"]:
                        print("PARTIAL: model effort support unavailable for " + ", ".join(findings["unknown_efforts"]))
                    for name, detail in findings["invalid_fallbacks"].items():
                        print(f"FAIL: {name}: {detail}")
                    for name, detail in findings["fallback_warnings"].items():
                        print(f"WARN: {name}: {detail}")
                    unknown = [peer for peer, state in findings["catalog_status"].items() if state == "UNKNOWN"]
                    if unknown:
                        why = findings.get("catalog_failures", {})
                        print("PARTIAL: model catalog unavailable for "
                              + ", ".join(peer + (f" ({why[peer]})" if peer in why else "") for peer in unknown))
                    if findings["status"] == "OK":
                        print(f"OK: {len(profiles)} profiles checked; no binding, version or measurement findings.")
                if findings["status"] == "FAIL":
                    error_line("profile_check_failed", "Profile check found a binding mismatch",
                               "peerhub explain profile_check_failed")
                    return 1
                return 0
            excluded = dispatch_exclusions(workspace)
            for profile, stat in zip(profiles, stats):
                profile.update(cost_fields(profile))
                profile["excluded"] = profile["profile"].partition(".")[0] in excluded
                profile["stats"] = {key: stat[key] for key in ("n", "stale")}
            payload = {"schema_version": "1.0", "workspace": str(workspace), "profiles": profiles,
                       "known_models": known_model_pools(workspace)}
    except (OSError, ValueError) as exc:
        error = {"schema_version": "1.0", "status": "ERROR", "error": f"{type(exc).__name__}: {exc}"}
        if use_json:
            print(json.dumps(error, ensure_ascii=True, indent=2))
        if isinstance(exc, (DispatchConfigError, TOMLDecodeError, UnicodeDecodeError)):
            error_line("profile_config_error", str(exc), "peerhub explain profile_config_error")
            return 1
        error_line("invalid_arguments", str(exc))  # the message only: no Python class name (#401)
        return INVALID_ARGUMENTS_EXIT
    if use_json:
        print(json.dumps(payload, ensure_ascii=True, indent=2))
        return 0
    if args.action == "list":
        rows = [[profile["profile"], str(profile["fields"]["model"]["value"] or "CLI default"),
                 str(profile["fields"]["effort"]["value"] or "provider default"),
                 _profile_notes(profile["fields"], profile["excluded"]),
                 "unavailable" if profile["stats"]["n"] is None else
                 str(profile["stats"]["n"]) + (" stale" if profile["stats"]["stale"] else ""),
                 _use_for_cell(profile.get("card"))] for profile in payload["profiles"]]
        columns = ["PROFILE", "MODEL", "EFFORT", "NOTES", "STATS (asks)", "USE FOR"]
    else:
        card: dict[str, Any] = payload.get("card") or {}
        items = list(payload["fields"].items()) + list(card.items())
        rows = [[key, _card_value(field["value"]), str(field["source"])] for key, field in items]
        columns = ["FIELD", "VALUE", "SOURCE"]
    if not rows:
        print("(no profiles)")
        return 0
    widths = [max(len(col), *(len(row[index]) for row in rows)) for index, col in enumerate(columns)]
    if args.action == "list":
        from peerhub._console import FrameOutput

        terminal_width = FrameOutput.width()
        wrapper = textwrap.TextWrapper(width=terminal_width, subsequent_indent="    " if terminal_width > 4 else "",
                                       break_on_hyphens=False)
        print(wrapper.fill("Profile details: peerhub profile show ID"))
    else:
        wrapper = None
    if wrapper is not None and sum(widths) + 2 * (len(columns) - 1) > wrapper.width:
        for profile, *values in rows:
            print(wrapper.fill(profile))
            for label, value in zip(columns[1:], values):
                print(_hanging_fill(wrapper, f"  {label}: ", value))
            print()
    else:
        print("  ".join(col.ljust(widths[i]) for i, col in enumerate(columns)).rstrip())
        print("  ".join("-" * width for width in widths))
        for row in rows:
            print("  ".join(value.ljust(widths[i]) for i, value in enumerate(row)).rstrip())
    if args.action == "list":
        assert wrapper is not None
        costs = [profile for profile in payload["profiles"] if "rate" in profile]
        if costs:
            print("\n" + wrapper.fill(RATE_NOTE))
            for profile in costs:
                print(wrapper.fill(profile["profile"]))
                for line in cost_details(profile):
                    print(_hanging_fill(wrapper, "  ", line))
        print("\n" + wrapper.fill("Known models (pool):"))
        for model, entry in payload["known_models"].items():
            print(_hanging_fill(wrapper, f"  {model}: ",
                                f"{', '.join(entry['pools'])} ({entry.get('pools_source') or 'unverified'})"))
    elif "rate" in payload:
        print("\n" + RATE_NOTE)
        print("\n".join(cost_details(payload)))
    return 0


def _hanging_fill(wrapper: textwrap.TextWrapper, prefix: str, value: str) -> str:
    """`  LABEL: value`, continuation lines aligned under the value (4 spaces when the label is too wide)."""
    indent = " " * (len(prefix) if len(prefix) <= wrapper.width // 2 else min(4, wrapper.width - 1))
    hanging = textwrap.TextWrapper(width=wrapper.width, subsequent_indent=indent, break_on_hyphens=False)
    return hanging.fill(prefix + value)


_SESSION_CONTEXT_FIELDS = ("ctx_est_pct", "ctx_est_tokens", "ctx_age_seconds")
