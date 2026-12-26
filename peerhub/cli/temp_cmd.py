"""Display a read-only inventory of temp names."""
from __future__ import annotations

import textwrap
from collections import defaultdict
from pathlib import Path
from typing import TYPE_CHECKING, cast

from peerhub._console import ellipsize, visible_len
from peerhub.cli.compact_units import format_compact
from peerhub.cli.output import emit
from peerhub.cli.store_select import escape_controls
from peerhub.core.temp_listing import Entry, Root, SkippedRoot, TempReport, Total, list_temp
from peerhub.core.text import human_duration

if TYPE_CHECKING:
    import argparse

    from peerhub.cli.arguments import Subparsers


OWNERSHIP = "Listed by name only: a name does not prove PeerHub made it or that it is unused. Nothing was removed."
_SKIP_REASONS = {"linked": "link or junction", "network": "network location", "unreadable": "cannot be read",
                 "not_read": "not reached before the limit"}


def register_temp_parser(subparsers: Subparsers) -> None:
    subparsers.add_parser(
        "temp", help="List names used by PeerHub in system temp folders",
        description=(
            "List matching temp names, sizes and ages without selecting a store. "
            "Searches the current temp settings and standard temp folders. Earlier settings, relative settings "
            "used from another working directory, the implicit working-directory fallback, ag's config-home "
            "fallback, exclusive writable roots and custom scratch parents are outside the search. "
            "On POSIX, network mounts and linked parent directories are not detected. On any platform a listing "
            "can block on an unresponsive mount. The 30-second limit is checked between records. Ctrl+C is safe. "
            "Skipped roots are reported with reasons. Entries there, if any, are not listed or counted. "
            "Totals cover the searched roots; a limit that leaves a root unfinished makes every total a lower bound. "
            "Exit 4 means candidates were found but none opened for enumeration. " + OWNERSHIP
        ),
    )


def _name(text: str, width: int) -> str:
    text = escape_controls(text)
    if visible_len(text) <= width:
        return text
    if width <= 3:
        return ellipsize(text, width, unicode=False)
    left = (width - 3) // 2
    head = ellipsize(text, left + 3, unicode=False)
    tail = ellipsize(text[::-1], width - left, unicode=False)[:-3][::-1]
    return head + tail


def _bytes(size: int | None, complete: bool) -> str:
    if size is None:
        return "?"
    return f"{'' if complete else '>='}{format_compact(size, unit='B')}"


def _render(report: TempReport) -> str:
    lines = ["Temp roots"]
    by_root: dict[str, list[Entry]] = defaultdict(list)
    for entry in cast(list[Entry], report["entries"]):
        by_root[str(Path(entry["path"]).parent)].append(entry)
    for root in cast(list[Root], report["roots"]):
        if root["state"] in _SKIP_REASONS:
            continue
        prefix = f"  {root['state']}  "
        lines.append(prefix + _name(root["path"], 80 - len(prefix)))
        for entry in by_root[root["path"]]:
            size = _bytes(entry["bytes"], entry["state"] == "ok")
            age = human_duration(entry["age_seconds"])
            suffix = f"  {entry['label']}  {entry['kind']}  {size}  {age}  {entry['state']}"
            lines.append("    " + _name(Path(entry["path"]).name, 76 - len(suffix)) + suffix)
    skipped = cast(list[SkippedRoot], report["roots_skipped"])
    if skipped:
        lines.append(f"Not searched: {len(skipped)} root(s)")
        for row in skipped:
            prefix = f"  {_SKIP_REASONS[row['reason']]}  "
            lines.append(prefix + _name(row["path"], 80 - len(prefix)))
        lines.extend(textwrap.wrap("Entries there, if any, are not listed or counted; totals cover the searched roots.", 80))
    lines.append("Totals by label")
    totals = cast(dict[str, Total], report["totals"])
    if any(not total["complete"] for total in totals.values()):
        lines.append("Totals marked >= are lower bounds, not the whole.")
    for label, total in totals.items():
        lines.append(f"  {label}  {total['count']}  {_bytes(total['bytes'], total['complete'])}")
    if report["incomplete"]:
        lines.extend(textwrap.wrap("May be incomplete: the limit was reached; entries and bytes may be missing.", 80))
    lines.extend(textwrap.wrap(OWNERSHIP, 80))
    return "\n".join(lines)


def run_temp(args: argparse.Namespace) -> int:
    report = list_temp()
    if args.json:
        emit(report, True)
    else:
        print(_render(report))
    return 4 if report["roots"] and not report.opened else 0
