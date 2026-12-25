"""Display a read-only inventory of temp names."""
from __future__ import annotations

import textwrap
from pathlib import Path
from typing import TYPE_CHECKING, cast

from peerhub._console import ellipsize, visible_len
from peerhub.cli.output import emit
from peerhub.cli.store_select import escape_controls
from peerhub.core.temp_listing import Entry, Root, TempReport, Total, list_temp

if TYPE_CHECKING:
    import argparse

    from peerhub.cli.arguments import Subparsers


OWNERSHIP = "Listed by name only: a name does not prove PeerHub made it or that it is unused. Nothing was removed."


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
    return f"{'' if complete else '>='}{size} B"


def _render(report: TempReport) -> str:
    lines = ["Temp roots"]
    for root in cast(list[Root], report["roots"]):
        prefix = f"  {root['state']}  "
        lines.append(prefix + _name(root["path"], 80 - len(prefix)))
    lines.append("Entries")
    for entry in cast(list[Entry], report["entries"]):
        size = _bytes(entry["bytes"], entry["state"] == "ok")
        age = entry["age_seconds"]
        age_text = "?" if age is None else f"{age}s"
        suffix = f"  {entry['label']}  {entry['kind']}  {size}  {age_text}  {entry['state']}"
        lines.append("  " + _name(Path(entry["path"]).name, 78 - len(suffix)) + suffix)
    lines.append("Totals by label")
    for label, total in cast(dict[str, Total], report["totals"]).items():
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
