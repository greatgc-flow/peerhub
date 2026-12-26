"""Pool table layout and notes for the grouped monitor."""
from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import Any, NamedTuple

from peerhub._console import ANSI_ESCAPE
from peerhub.core.text import clean_text
from peerhub.core.scalars import finite_converted_number as finite_number
from peerhub.cli.monitor_layout import (
    RICH_GLYPHS,
    RULE_PREFIX_WIDTH,
    cell_text,
    claim_widths,
    compact_age,
    wrap_text,
    fit_text,
    paint_role,
    pad_cell,
    cell_width,
)
from peerhub.cli.monitor_legend import NO_VALUE_STATES, POOLS_HEADING, POOL_MARGIN_COLUMN, QUOTA_NA
from peerhub.cli.monitor_links import link_profiles, link_pool_state
from peerhub.cli.quota_format import (
    BAR_CELLS,
    account_qualifiers,
    format_exhaust_reset,
    format_left_percent,
    format_pool_left,
    format_pool_pace,
    EIGHTHS,
    missing_pool_fact,
    pool_duration,
    quota_bar as _bar_quota,
)
from peerhub.extensions.observation_model import DISABLED_REASON
from peerhub.extensions.pool_health import PACE_GAP_BASELINE, PoolHealth, pace_gaps, parent_strictness
from peerhub.extensions.quota_windows import (
    EXPIRED_WINDOW_REASON, UNKNOWN_WINDOW_SECONDS, WEEK_SECONDS, parse_window, pool_family, scoped_weekly_parents,
)


BAR_MIDDLE_CELLS = 24
BAR_MAX_CELLS = 40
POOL_NOTES = "NOTES"  # the POOLS legend and `gap vs` lines: no width, shown only while their claim fits
FAMILY_NAMES = "FAMILY+"  # FAMILY growing past its label to profile names and dependency notes

# POOLS width priorities, highest first (maintainer, 2026-11-30: the bar first, and the
# more static a fact, the earlier it goes). A claim takes width only while every claim before it fits, so a narrowing
# terminal gives up FAMILY's profile names, FAMILY, AGE, the legend and gap lines, MARGIN, EXH/RESET, PACE, STATE and
# LEFT in that order, until the pool name and the bar remain. ("BAR", n) grows the bar to n cells; the bar reaches its
# middle stage before FAMILY claims any width.
POOL_WIDTH_PRIORITY: tuple[tuple[str, int], ...] = (
    ("BAR", BAR_CELLS),
    ("LEFT", 0), ("STATE", 0), ("PACE(pp)", 0), ("EXH/RESET", 0), (POOL_MARGIN_COLUMN, 0),
    (POOL_NOTES, 0),
    ("BAR", BAR_MIDDLE_CELLS),
    ("AGE", 0),
    ("FAMILY", 0),
    (FAMILY_NAMES, 0),
    ("BAR", BAR_MAX_CELLS),
)


def pool_order(peer: str, pool: str) -> tuple[str, str, int, str]:
    """Identity order for the underlying pool rows: peer, family, window length, name."""
    return (peer, pool_family(pool), parse_window(pool)[0], pool)


def _quota_parents(rows: list[dict[str, Any]]) -> dict[int, int]:
    """Find the unambiguous consumer-based parents within one account."""
    by_name = {str(row["pool"]): row for row in rows}
    if len(by_name) != len(rows):
        return {}
    windows = {name: parse_window(name)[0] for name in by_name}
    members = {name: set(row["profiles"]) for name, row in by_name.items()}
    if any(a & b and not (a <= b or b <= a) for a in members.values() for b in members.values()):
        return {}
    parents: dict[int, int] = {}
    for child, profiles in members.items():
        if not profiles:
            continue
        window = windows[child]
        eligible = [name for name in by_name if name != child and profiles <= members[name]
                    and window <= windows[name] < UNKNOWN_WINDOW_SECONDS
                    and {pool_family(child), pool_family(name)} != {"G", "3P"}
                    and (profiles < members[name] or window < windows[name])]
        minimal = [name for name in eligible if not any(members[other] < members[name] for other in eligible)]
        if not minimal:
            continue
        shortest = min(windows[name] for name in minimal)
        candidates = [name for name in minimal if windows[name] == shortest]
        if len(candidates) > 1:
            return {}
        parents[id(by_name[child])] = id(by_name[candidates[0]])
    return parents


def quota_layout(rows: list[dict[str, Any]], unicode: bool, *,
                 order: dict[tuple[str, str], int] | None = None) -> list[dict[str, Any]]:
    """Derive a forest from each account's configured consumers, sorted by POOLS rank."""
    result: list[dict[str, Any]] = []
    order = order or {}

    def rank(row: dict[str, Any]) -> int:
        return order.get((str(row["peer"]), str(row["pool_ref"])), len(order))

    by_peer: dict[str, list[dict[str, Any]]] = {}
    for row in rows:
        if not row.get("retired") and row["state"] != QUOTA_NA:
            by_peer.setdefault(str(row["peer"]), []).append(row)
    every = [row for active in by_peer.values() for row in active]
    qualifiers = dict(zip(map(id, every), account_qualifiers(  # two accounts of one peer and pool show the legend's name
        (str(row["peer"]), str(row["pool"]), str(row.get("pool_ref") or "")) for row in every)))
    for peer, active in sorted(by_peer.items(), key=lambda entry: (min(map(rank, entry[1])), entry[0])):
        by_account: dict[str, list[dict[str, Any]]] = {}
        for row in active:
            by_account.setdefault(str(row["pool_ref"]).rpartition(":")[0], []).append(row)
        parents = {child: parent for account in by_account.values() for child, parent in _quota_parents(account).items()}
        children: dict[int, list[dict[str, Any]]] = {}
        for row in active:
            if (parent := parents.get(id(row))) is not None:
                children.setdefault(parent, []).append(row)
        for siblings in children.values():
            siblings.sort(key=lambda row: (-parse_window(str(row["pool"]))[0], str(row["pool"])))

        roots = [row for row in active if id(row) not in parents]
        trees = [pool_tree(root, children) for root in roots]
        trees.sort(key=lambda tree: (min(rank(row) for row, _ in tree), *pool_order(peer, str(tree[0][0]["pool"]))[1:]))
        ordered = [entry for tree in trees for entry in tree]
        for i, (row, depth) in enumerate(ordered):
            label = qualifiers[id(row)] or str(row["pool"])
            result.append({**row, "display_pool": pool_tree_prefix(ordered, i, unicode) + label,
                           "display_child": bool(depth), "display_peer": peer if i == 0 else ""})
    return result


def pool_tree(row: dict[str, Any], children: dict[int, list[dict[str, Any]]], depth: int = 0
              ) -> list[tuple[dict[str, Any], int]]:
    return [(row, depth), *(entry for child in children.get(id(row), ()) for entry in pool_tree(child, children, depth + 1))]


def pool_tree_prefix(rows: list[tuple[dict[str, Any], int]], index: int, unicode: bool) -> str:
    depth = rows[index][1]
    prefix: list[str] = []
    for level in range(1, depth + 1):
        sibling = next((d == level for _, d in rows[index + 1:] if d <= level), False)
        if level == depth:
            prefix.append(("├─ " if sibling else "└─ ") if unicode else ("|- " if sibling else "`- "))
        else:
            prefix.append(("│  " if unicode else "|  ") if sibling else "   ")
    return "".join(prefix)


def _placeholder_line(line: str, suffix: str, width: int, role: str | None) -> list[str]:
    """Keep the reset placeholder note when columns are dropped."""
    if cell_width(line + " " + suffix) <= width:
        return [line + " " + paint_role(suffix, role)]
    return [line, *(paint_role(part, role) for part in wrap_text(suffix, width))]


def na_plan(item: dict[str, Any], reason: str) -> str:
    """The plan named in a not-applicable pool note: the account-supplied `display_plan` when present, else the stored reason's `plan=`."""
    shown = item.get("display_plan")
    if isinstance(shown, str) and shown:
        return clean_text(shown)
    return clean_text(reason.split("plan=", 1)[1]) if "plan=" in reason else "unknown"


def na_reason(row: dict[str, Any], reason: str) -> str:
    return reason if reason.startswith(DISABLED_REASON) else f"not reported (plan {na_plan(row, reason)})"


POOLS_USE_FIRST_ASCENDING = True


def has_pool_value(row: dict[str, Any]) -> bool:
    return row["state"] not in NO_VALUE_STATES and finite_number(row["remaining"]) is not None


def display_min_quota(rows: list[dict[str, Any]]) -> dict[str, Any] | None:
    """The POOLS `min quota` note (P9): the lowest 7-day pool that has a percent at the time of
    this redraw, with the state the table shows. The rule is monitor_quota.min_quota's."""
    # Two accounts of one peer and pool carry the same qualifier as their POOLS rows (`cx first:X-7D`).
    qualifiers = account_qualifiers((str(row["peer"]), str(row["pool"]), str(row.get("pool_ref") or "")) for row in rows)
    weekly = [(float(row["remaining"]) * 100, f"{row['peer']} {qualifier or row['pool']}", row)
              for row, qualifier in zip(rows, qualifiers, strict=True)
              if str(row["pool"]).rpartition("-")[1:] == ("-", "7D") and has_pool_value(row)]
    if not weekly:
        return None
    left, name, row = min(weekly, key=lambda item: item[:2])
    return {"pool": name, "left_pct": left, "state": row["state"], "aged": bool(row["aged"])}


def is_reset_pending(row: dict[str, Any]) -> bool:
    """A short window whose reading expired at its reset: POOLS keeps a placeholder until the next quota reading (#495)."""
    return (row["state"] == QUOTA_NA and row["retired"] and row["reason"] == EXPIRED_WINDOW_REASON
            and row["reading"].get("_reset_passed") and row["family"] != "?" and parse_window(str(row["pool"]))[0] < WEEK_SECONDS)


def pool_key(row: dict[str, Any]) -> tuple[str, str]:
    return str(row["peer"]), str(row["pool_ref"])


def ordered_pools(rows: list[dict[str, Any]], *, pending: bool = False) -> list[tuple[dict[str, Any], int]]:
    """Sort POOLS by each family's weekly parent, retaining all reported windows."""
    placeholders = [row for row in rows if pending and is_reset_pending(row)]
    # An old disabled short window still appears as aged evidence in expanded QUOTA.
    rows = [row for row in rows if row["state"] != QUOTA_NA
            and not (row["aged"] and row["reason"].startswith(DISABLED_REASON)
                     and parse_window(str(row["pool"]))[0] < WEEK_SECONDS)]
    scoped = scoped_weekly_parents(rows, strictness=lambda row: parent_strictness(row["health"]))

    def family_key(row: dict[str, Any]) -> tuple[str, str, str]:
        account = str(row["pool_ref"]).rpartition(":")[0]
        return str(row["peer"]), str(row["family"]), account

    weekly: dict[tuple[str, str, str], dict[str, Any]] = {}
    for row in rows:
        if row["family"] != "?" and parse_window(str(row["pool"]))[0] == WEEK_SECONDS:
            weekly.setdefault(family_key(row), row)
    tops: list[dict[str, Any]] = []
    listed: dict[int, list[dict[str, Any]]] = {}
    for row in rows:
        window = parse_window(str(row["pool"]))[0]
        parent = scoped.get(id(row)) if window >= WEEK_SECONDS else weekly.get(family_key(row))
        if parent is None:
            tops.append(row)
        else:
            listed.setdefault(id(parent), []).append(row)
    for row in placeholders:
        if (parent := weekly.get(family_key(row))) is not None:
            listed.setdefault(id(parent), []).append(row)
    for children_rows in listed.values():
        children_rows.sort(key=lambda row: (id(row) in scoped,
                                            -parse_window(str(row["pool"]))[0], str(row["pool"])))

    def use_first(row: dict[str, Any]) -> tuple[int, float, str, str]:
        peer, name = str(row["peer"]), str(row["pool"])
        if row["state"] == "out" or any(child["state"] == "out" and id(child) not in scoped
                                         for child in listed.get(id(row), ())):
            return 2, 0, peer, name
        pace = finite_number(row.get("pace_pt"))  # a top row (weekly, monthly or a lone short window) sorts by its own PACE
        if pace is None:
            return 1, 0, peer, name
        return 0, pace if POOLS_USE_FIRST_ASCENDING else -pace, peer, name

    tops.sort(key=use_first)
    return [entry for top in tops for entry in pool_tree(top, listed)]


def pool_family_ranges(ordered: list[tuple[dict[str, Any], int]]) -> list[tuple[int, int]]:
    """Return the row range of each root and all of its descendants."""
    starts = [index for index, (_, depth) in enumerate(ordered) if depth == 0]
    return list(zip(starts, [*starts[1:], len(ordered)])) if starts else []


def limit_pool_families(ordered: list[tuple[dict[str, Any], int]], cap: int) -> list[tuple[dict[str, Any], int]]:
    """Take a prefix of intact families, even when the first family exceeds the cap."""
    end = 0
    for start, stop in pool_family_ranges(ordered):
        if start and stop > cap:
            break
        end = stop
    return ordered[:end]


def omitted_pool_label(pool_count: int, family_count: int) -> str:
    pool = "pool" if pool_count == 1 else "pools"
    family = "family" if family_count == 1 else "families"
    return f"{pool} ({family_count} {family})"


_POOL_MARGIN_WIDTH = 8
_POOL_COLUMN_GAP = "  "
POOL_NOTE_INDENT = "       "  # under the pool name of a child row ("    └─ ")
_STATE_COLOURS = {"ok": "ok", "low": "warn", "fast": "warn", "out": "out", "blocked": "out"}
_PACE_COLOURS = {"spend": "spend", "ok": "ok", "rest": "warn"}


def format_exhaust_margin(margin: float | None, *, unicode: bool = True) -> str:
    if margin is None:
        return missing_pool_fact(unicode)
    if margin == 0:
        return "0"
    sign = "-" if margin < 0 else "+"
    return fit_text(sign + pool_duration(abs(margin)), _POOL_MARGIN_WIDTH, unicode)


def pool_display_names(rows: list[dict[str, Any]]) -> list[str]:
    """Return a flat display name for each pool row: qualifier if set, else `peer pool` on collisions, else `pool`."""
    qualifiers = account_qualifiers((str(row["peer"]), str(row["pool"]), str(row.get("pool_ref") or "")) for row in rows)
    peers_by_pool: dict[str, set[str]] = {}
    for row in rows:
        peers_by_pool.setdefault(str(row["pool"]), set()).add(str(row["peer"]))
    return [
        qualifier or (f"{row['peer']} {row['pool']}" if len(peers_by_pool[str(row["pool"])]) > 1 else str(row["pool"]))
        for row, qualifier in zip(rows, qualifiers, strict=True)
    ]


def pool_bar(row: dict[str, Any], cells: int, unicode: bool, child: bool = False) -> str:
    facts: PoolHealth = row["health"]
    even_left = facts["even_left_pct"]
    remaining = row["remaining"] if has_pool_value(row) else None
    return _bar_quota(remaining, cells, unicode, None if even_left is None else even_left / 100, child=child, fine=True)[1:-1]


_pool_bar = pool_bar


def _pool_family_cell(row: dict[str, Any], width: int | None, unicode: bool, keep: str | None) -> str:
    label = cell_text(row["meaning"], unicode, keep=keep)
    profiles = [cell_text(profile, unicode, keep=keep) for profile in row["profiles"]]
    for count in range(len(profiles), -1, -1):
        names = ",".join(profiles[:count])
        extra = f"+{len(profiles) - count}" if count < len(profiles) else ""
        cell = label + (": " + " ".join(filter(None, (names, extra))) if profiles else "")
        if width is None or cell_width(cell) <= width:
            return cell
    return label


def _family_with_note(row: dict[str, Any], width: int, unicode: bool, keep: str | None) -> str:
    """The FAMILY cell as rendered at `width`: the dependency note joins it when both fit."""
    family = _pool_family_cell(row, width, unicode, keep)
    dependency = _pool_dependency(row)
    return f"{family}; {dependency}" if dependency and cell_width(f"{family}; {dependency}") <= width else family


def _pool_dependency(row: dict[str, Any]) -> str:
    parent = row.get("depends_on")
    if not parent:
        return ""
    facts: PoolHealth = row["health"]
    if not facts["limited_by"]:
        return f"needs {parent}"
    note = f"{parent} out" if row["state"] == "blocked" else f"limited by {parent}"
    own = facts["own_left_pct"]
    return note if own is None else f"{note} (own {format_left_percent(own / 100)})"


def _pool_left_value_width(cell: str) -> int:
    return cell_width(cell.partition(" ")[0].removesuffix("!"))


@dataclass(frozen=True)
class PoolCells:
    health: PoolHealth
    age: float | None
    unicode: bool
    glyph: bool
    guide_url: str | None


def _pool_state(cell: PoolCells) -> str:
    state = cell.health["state"]
    glyphs = RICH_GLYPHS[cell.unicode]
    label = link_pool_state(cell.guide_url, state) if cell.guide_url else state
    return f"{glyphs.get(state, glyphs['aged'])} {label}" if cell.glyph else label


@dataclass(frozen=True)
class PoolColumn:
    name: str
    formatter: Callable[[PoolCells], str] | None = None
    width: int | None = None
    right: bool = False


_POOL_SPECS = (
    PoolColumn("STATE", _pool_state),
    PoolColumn("BAR"),
    PoolColumn("LEFT", lambda c: format_pool_left(c.health, c.age, unicode=c.unicode)),
    PoolColumn("PACE(pp)", lambda c: format_pool_pace(c.health["pace_pt"], unicode=c.unicode)
               + ("!" if c.health["pace_band"] == "rest" else "")),
    PoolColumn(POOL_MARGIN_COLUMN, lambda c: format_exhaust_margin(c.health["exhaust_margin_seconds"], unicode=c.unicode),
               width=_POOL_MARGIN_WIDTH),
    PoolColumn("EXH/RESET", lambda c: format_exhaust_reset(c.health, unicode=c.unicode)),
    PoolColumn("FAMILY"),
    PoolColumn("AGE", lambda c: missing_pool_fact(c.unicode) if c.age is None else compact_age(c.age), right=True),
)


def _pool_cells(row: dict[str, Any], unicode: bool, glyph: bool, guide_url: str | None = None) -> dict[str, str]:
    values = PoolCells(row["health"], finite_number(row["age_seconds"]), unicode, glyph, guide_url)
    return {spec.name: spec.formatter(values) if spec.formatter else "" for spec in _POOL_SPECS}


_BAR_FILL = set("█▬#=") | set(EIGHTHS) | {"▏", ":"}


def _paint_bar(text: str, colour: str) -> str:
    """Colour a bar by spans: the fill in the pace or reserve colour, the even-burn tick bright, the empty track dim."""
    track = "out" if colour == "out" else "dim"  # an exhausted pool keeps its bold red, though nothing is filled
    roles = [colour if char in _BAR_FILL else "title" if char == "|" else track for char in text]
    out: list[str] = []
    start = 0
    for index in range(1, len(text) + 1):
        if index == len(text) or roles[index] != roles[start]:
            out.append(paint_role(text[start:index], roles[start]))
            start = index
    return "".join(out)


def paint_pool_cell(column: str, text: str, row: dict[str, Any], *, highlight_left: bool = False) -> str:
    facts: PoolHealth = row["health"]
    reserve = facts["reserve"]
    if column == "LEFT" and highlight_left and "%" in text:
        amount, gap, age = text.partition(" ")
        colour = "dim" if facts["stale"] else {"out": "out", "low": "warn"}.get(reserve or "", "title")
        return paint_role(amount, colour) + gap + paint_role(age, "dim" if gap else None)
    if column == "STATE":
        colour = "bad" if row["reading"].get("state") == "ERROR" else _STATE_COLOURS.get(facts["state"], "dim")
    elif column == "BAR":
        return _paint_bar(text, "out" if reserve == "out" else _PACE_COLOURS.get(facts["pace_band"] or "", "dim"))
    elif column == "PACE(pp)":
        colour = "out" if reserve == "out" else _PACE_COLOURS.get(facts["pace_band"] or "", "dim")
    elif column in {POOL_MARGIN_COLUMN, "EXH/RESET"} and facts["exhaust_before_reset"]:
        colour = "warn"
    elif column == "LEFT" and reserve == "low":
        return text.replace("!", paint_role("!", "warn"), 1)
    elif column == "LEFT" and reserve == "out":
        colour = "out"
    elif column == "FAMILY":
        colour = "dim"
    else:
        return text
    return paint_role(text, colour)


_paint_pool_cell = paint_pool_cell


def pool_heading(pool_count: int) -> str:
    return f"{POOLS_HEADING} {pool_count}"


PoolEntry = tuple[str, dict[str, Any], bool, str]


class PoolTable(NamedTuple):
    headers: list[str]
    rows: list[list[str]]
    notes: bool  # the legend and gap lines keep their width claim
    family: bool  # FAMILY is shown (its `use first` heading hint goes with it)


def pool_table(entries: list[PoolEntry], ordered: list[tuple[dict[str, Any], int]], width: int, unicode: bool,
                keep: str | None, *, rich: bool, paint: bool,
                head: str = "PEER POOL", guide_url: str | None = None,
                profile_urls: Mapping[str, Any] | None = None) -> PoolTable:
    """Render the POOLS columns at one width for all layouts."""
    width = max(1, width)
    active = [row for row, _ in ordered if row["state"] != QUOTA_NA]
    common = [_pool_cells(row, unicode, rich) for row in active]
    sizes = {spec.name: spec.width or max([cell_width(spec.name), *(cell_width(cells[spec.name]) for cells in common)])
             for spec in _POOL_SPECS}
    left_cells = [cells["LEFT"] for cells in common]
    left_width = max([cell_width("LEFT"), *map(_pool_left_value_width, left_cells)])
    sizes["LEFT"] = left_width + max((cell_width(cell) - _pool_left_value_width(cell) for cell in left_cells), default=0)
    family_labels = sizes["FAMILY"]
    family_min = family_labels
    for row in active:
        label, profiles = cell_text(row["meaning"], unicode, keep=keep), row["profiles"]
        family_labels = max(family_labels, cell_width(label))
        family_min = max(family_min, cell_width(label + (f": +{len(profiles)}" if profiles else "")))
    compact_names = [cell_width(f" {row['peer']} {row['pool']}") + 3 * depth for row, depth in ordered]
    name_width = max([cell_width("PEER POOL"), *compact_names,
                      *(cell_width(name) for name, *_ in entries)])  # a placeholder row (#495) has no active row
    prefix = RULE_PREFIX_WIDTH if rich else 0
    name_width = max(name_width, cell_width(pool_heading(len(ordered))) + prefix)
    # the bar is the last column to go: a long pool name is cut before the bar's first stage is
    name_width = min(name_width, max(1, width - len(_POOL_COLUMN_GAP) - BAR_CELLS))
    family_full = family_min
    for row in active:
        family = _pool_family_cell(row, None, unicode, keep)
        dependency = _pool_dependency(row)
        family_full = max(family_full, cell_width(f"{family}; {dependency}" if dependency else family))
    sizes["FAMILY"] = family_labels  # the label alone; FAMILY_NAMES grows it
    shown, notes = _claim_pool_widths(sizes, width - name_width, family_full)
    specs = [spec for spec in _POOL_SPECS if spec.name in shown and spec.name != "AGE"]
    columns = [spec.name for spec in specs]
    family_shown = "FAMILY" in columns
    if "FAMILY" in shown and "BAR" in shown:  # FAMILY's elastic names may fit fewer cells than it claimed: the bar takes them
        fitted = max([cell_width("FAMILY"), *(cell_width(_family_with_note(row, sizes["FAMILY"], unicode, keep))
                                              for row in active)])
        sizes["BAR"] = min(BAR_MAX_CELLS, sizes["BAR"] + sizes["FAMILY"] - fitted)
        sizes["FAMILY"] = min(sizes["FAMILY"], fitted)

    def line(name: str, cells: dict[str, str], row: dict[str, Any] | None = None) -> str:
        name = fit_text(name, name_width, unicode, indent=True)
        fields = [pad_cell(name, name_width)]
        for spec in specs:
            column = spec.name
            value = cells.get(column, "")
            ink = paint_pool_cell(column, value, row, highlight_left=True) if paint and row and value else value
            leading = max(0, left_width - _pool_left_value_width(value)) if column == "LEFT" else None
            fields.append(pad_cell(value, sizes[column], right=spec.right, leading=leading, ink=ink))
        return _POOL_COLUMN_GAP.join(fields).rstrip()

    header = line(head, {name: name if name != "BAR" else "" for name in columns})
    headers = [header] if cell_width(header) <= width else wrap_text(header, width)
    dim = "dim" if paint else None
    rendered: list[list[str]] = []
    for name, row, child, marker in entries:
        cells = _pool_cells(row, unicode, rich, guide_url) if row else {}
        dependency = _pool_dependency(row)
        if row and "BAR" in columns:
            cells["BAR"] = pool_bar(row, sizes["BAR"], unicode, child)
        if row and "FAMILY" in columns:
            cells["FAMILY"] = _pool_family_cell(row, sizes["FAMILY"], unicode, keep)
            if profile_urls:
                cells["FAMILY"] = link_profiles(cells["FAMILY"], profile_urls)
            if dependency:
                family = f"{cells['FAMILY']}; {dependency}"
                if sizes["BAR"] >= BAR_MIDDLE_CELLS and cell_width(family) <= sizes["FAMILY"]:
                    cells["FAMILY"] = family
                    dependency = ""
        text = line(name, cells, row)
        if cell_width(text) > width:
            text, *continuations = wrap_text(ANSI_ESCAPE.sub("", text), width)
        else:
            continuations = []
        lines = [text, *continuations]
        # A note that does not fit the row goes below it, indented like a child row so it reads as that pool's note.
        if dependency:
            lines.extend(paint_role(POOL_NOTE_INDENT + part, dim)
                         for part in wrap_text(dependency, max(1, width - len(POOL_NOTE_INDENT))))
        if marker:
            lines[-1:] = _placeholder_line(lines[-1], marker, width, dim)
        rendered.append(lines)
    return PoolTable(headers, rendered, notes, family_shown)


def _claim_pool_widths(sizes: dict[str, int], room: int, family_full: int) -> tuple[set[str], bool]:
    """Walk POOL_WIDTH_PRIORITY over `room` (the width after the pool name). Sets the BAR and FAMILY sizes; returns the
    shown columns and whether the legend and gap lines keep their claim. A claim that does not fit stops the walk, and
    the width it leaves goes to the bar (the highest priority) up to its largest stage."""
    gap = len(_POOL_COLUMN_GAP)
    claims: list[int] = []
    stage = 0
    for name, cells in POOL_WIDTH_PRIORITY:
        if name == "BAR":
            claims.append(cells - stage)
            stage = cells
        elif name == POOL_NOTES:
            claims.append(0)
        elif name == FAMILY_NAMES:
            claims.append(family_full - sizes["FAMILY"])
        else:
            claims.append(sizes[name] + gap)
    funded, free = claim_widths(room - gap, claims)  # reserve BAR's column separator
    shown = {name for name, _ in POOL_WIDTH_PRIORITY[:funded]}
    bar = max((cells for name, cells in POOL_WIDTH_PRIORITY[:funded] if name == "BAR"), default=0)
    if FAMILY_NAMES in shown:
        sizes["FAMILY"] = family_full
    elif funded < len(claims) and POOL_WIDTH_PRIORITY[funded][0] == FAMILY_NAMES:
        added = max(0, free)
        sizes["FAMILY"] += added
        free -= added
    bar += max(0, min(BAR_MAX_CELLS - bar, free))
    if bar:
        shown.add("BAR")
        sizes["BAR"] = bar
    return shown - {POOL_NOTES, FAMILY_NAMES}, POOL_NOTES in shown


def pool_gap(rows: list[dict[str, Any]], width: int, unicode: bool) -> list[str]:
    visible = [row for row in rows if not row["retired"] and row["state"] != QUOTA_NA
               and row["reading"].get("stored_state", row["reading"].get("state")) != "ABSENT"]
    healths: dict[str, PoolHealth | None] = {}
    for row in visible:
        pool = str(row["pool"])
        healths[pool] = None if pool in healths else row["health"]
    gaps = pace_gaps({pool: facts for pool, facts in healths.items() if facts is not None})["pools"]
    gaps = {name: pace for name, pace in gaps.items() if name in healths}
    if not gaps:
        return []
    values = ", ".join(f"{name} {format_pool_pace(pace, unicode=unicode)}" for name, pace in gaps.items())
    return wrap_text(f"gap vs {PACE_GAP_BASELINE} (pp): {values}", width)
