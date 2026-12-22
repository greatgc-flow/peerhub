"""#374 H2: one budget function owns the size of the compact monitor frame (width, height, 24 lines, 8,192 bytes)."""
from __future__ import annotations

import hashlib
from collections import Counter
from typing import Any

import pytest

from peerhub.cli.monitor_compact import COMPACT_MAX_LINES
from peerhub.cli.monitor_layout import FRAME_TRAILING_ROWS, cell_width
from peerhub.cli.monitor_legend import FRAME_HEADS, FRAME_SECTION_HEADS
from peerhub.cli.monitor_view import render_grouped_frame
from tests.communication.diag.test_monitor_activity_view import NOW, activity_data, ask, pool, frame  # noqa: F401


def compact_payload(*, pools: int = 10, running: int = 9, ended: int = 2, groups: list[str] | None = None,
                    **ask_over: Any) -> dict[str, Any]:
    """A read with single-window pools (`P<n>-7D`), running asks (`task-<n>`) and ended asks (`done-<n>`)."""
    from tests.communication.diag.test_monitor_plain_golden import _payload
    asks = ([ask(**{"name": f"task-{i}", "elapsed": 60.0 * (i + 1), **ask_over}) for i in range(running)]
            + [ask("ok", name=f"done-{i}", age=60.0 * (i + 1), exact=True, reply_line="fine") for i in range(ended)])
    payload = _payload(asks, [pool("cc", f"P{i}-7D", .5) for i in range(pools)])
    if groups is not None:
        payload["selected_groups"] = groups
        payload["groups"] = {key: value for key, value in payload["groups"].items() if key in groups}
    return payload


def fitted(height: int | None, width: int = 100, *, unicode: bool = True, **over: Any) -> list[str]:
    """The compact document's lines on a terminal of `width` x `height` (`None`: a pipe)."""
    return [row.text for row in document(compact_payload(**over), width=width, height=height, unicode=unicode)]


def test_unbounded_frame_keeps_every_section_within_24_lines():
    lines = fitted(None)
    assert len(lines) <= COMPACT_MAX_LINES
    # POOLS is open (owner 2026-12-12): all ten rows, no pool fold; the blocks below give the rows back
    assert sum(line.startswith(" cc P") for line in lines) == 10 and not any(line.startswith("+") and " pools" in line
                                                                          for line in lines)
    assert [line.split()[0] for line in lines[2:] if line.startswith(FRAME_HEADS)][:2] == ["POOLS", "RUNNING"]
    assert not any("done-" in line for line in lines)


@pytest.mark.parametrize("height", range(9))
def test_small_heights_keep_the_header_and_pools_last(height):
    lines = fitted(height)
    assert len(lines) <= max(0, height - FRAME_TRAILING_ROWS)
    if height >= 2 + FRAME_TRAILING_ROWS:
        assert lines[0].startswith("PeerHub") and "9 running" in lines[0]
        assert lines[1] == "DB env ok"
    if len(lines) > 2:  # past the floors a block keeps its heading with its count; POOLS goes last
        assert lines[2].startswith("POOLS")
    assert not any("done-" in line for line in lines)


@pytest.mark.parametrize("height", range(2 + FRAME_TRAILING_ROWS))
def test_zero_budget_prints_nothing(height):
    assert fitted(height) == []
    assert render_grouped_frame(compact_payload(), view="plain", width=100, height=height) == ""


def test_each_step_removes_in_the_single_order():
    previous = None
    seen: list[tuple[int, int, int, bool, bool, bool, int]] = []
    for height in range(25, 1, -1):
        lines = fitted(height)
        assert len(lines) <= height - 1
        running = sum("task-" in line for line in lines)
        recent = sum("done-" in line for line in lines)
        pools = sum(line.startswith(" cc P") for line in lines)
        state = (recent, running, pools, any(l.startswith("RECENT") for l in lines),
                 any(l.startswith("POOLS") for l in lines), any(l.startswith("RUNNING") for l in lines), len(lines))
        seen.append(state)
        if previous is not None:
            assert all(now <= before for now, before in zip(state, previous)), (height, lines)
        previous = state
    assert any(state[0] == 0 and state[1] == 5 for state in seen)
    assert all(state[1] == 5 for state in seen if state[0])


def test_first_removal_that_creates_an_overflow_line_removes_two_rows():
    base: dict[str, Any] = dict(pools=0, running=5, ended=0, groups=["activity"], lead=None)
    full = fitted(None, **base)
    assert len(full) == 8 and not full[-1].startswith("+")
    lines = fitted(len(full), **base)  # one line over: the fold line costs one more
    assert lines[-1] == "+2 more (--expand)" and "task-2" in lines[-2]
    assert len(lines) == len(full) - 1


@pytest.mark.parametrize("key,total", [("running", 4), ("pools", 5)])
def test_first_cut_above_the_floor_keeps_the_overflow_count(key, total):
    # K5: one row over the budget once the hints are gone. The first cut takes two rows to leave room for the fold.
    base: dict[str, Any] = (dict(pools=0, running=total, ended=0, groups=["activity"], lead=None) if key == "running"
                            else dict(pools=total, running=0, ended=0, groups=["capacity"]))
    full = fitted(None, **base)
    notes = sum(line.startswith(("next: ", "oldest quota age ", "min quota ")) for line in full)
    lines = fitted(len(full) - notes, **base)
    noun = "more" if key == "running" else "pools (2 families)"
    rows = sum(("task-" if key == "running" else " cc P") in line for line in lines)
    assert f"+2 {noun} (--expand)" in lines and rows == total - 2
    assert len(lines) == len(full) - notes - 1


def test_an_updated_overflow_line_is_refitted_to_the_width():
    base: dict[str, Any] = dict(pools=0, running=12, ended=0, groups=["activity"], lead=None)
    for width in (19, 17, 9, 4):
        for height in range(3, 12):
            lines = fitted(height, width + 1, unicode=False, **base)  # the frame keeps the autowrap column free
            assert all(cell_width(line) <= width for line in lines), (width, height, lines)
            shown = sum(line.startswith(" -") for line in lines)
            overflow = [line for line in lines if line.startswith("+")]
            hidden = 12 - shown
            if shown:  # the fold line names exactly the rows that are not shown, as long as rows remain
                assert overflow == [next(text for text in (f"+{hidden} more (--expand)", f"+{hidden} more", f"+{hidden}")
                                         if cell_width(text) <= width)], (width, height, lines)
            else:
                assert overflow == []
    # "+11 more (--expand)" needs 19 columns; at 18 the hint gives way, the number never does
    lines = fitted(6, 19, unicode=False, **base)
    assert lines[-1] == "+11 more"
    assert all(cell_width(line) <= 18 for line in lines)


def test_wide_and_zero_width_characters_fit_the_width():
    wide = "가" * 70
    zero = "e" + "\u0301" * 40
    lines = fitted(None, width=80, running=2, groups=["activity"], name=wide, ask_line=f"{wide} {zero * 3}",
                   lead=(wide, "cc", "1a2b3c4d"))
    assert all(cell_width(line) <= 79 for line in lines)
    assert any(line.startswith(" 가") and "…" in line for line in lines)  # the activity-only frame still fits the lead label


def test_byte_ceiling_closes_rows_in_the_shrink_order():
    heavy = "a" + "\u0301" * 300  # one column, 601 bytes
    lines = fitted(None, pools=2, running=1, ended=0, name=heavy * 20)
    assert len("\n".join(lines).encode("utf-8")) + 1 <= 8192
    assert lines[0].startswith("PeerHub") and lines[2].startswith("POOLS") and "RUNNING 1 | cc 1" in lines
    assert not any(heavy in line for line in lines)  # the heavy RUNNING row closed; its heading stays


@pytest.mark.parametrize("height", range(0, 7))
def test_rendered_frame_with_10_pools_and_9_running_asks_at_small_heights(frame, height):  # noqa: F811
    frame["groups"]["activity"]["data"] = activity_data(
        [ask(name=f"t-{i}", elapsed=60.0 * (i + 1), ask_line="요청 " * 30) for i in range(9)]
        + [ask("ok", name="done", age=60, exact=True, reply_line="fine")])
    screen = render_grouped_frame(frame, view="plain", unicode=True, width=100, height=height)
    lines = screen.splitlines()
    assert len(lines) <= max(0, height - FRAME_TRAILING_ROWS)
    if height >= 3:
        assert lines[0].startswith("PeerHub") and "9 running" in lines[0]
        assert lines[1].startswith("DB ")
    assert not any(line.startswith("RECENT") for line in lines)


@pytest.mark.parametrize("width", [80, 100])
def test_worst_case_frame_stays_within_the_bounds(frame, width):  # noqa: F811
    observations = frame["groups"]["capacity"]["data"]["observations"]
    for o in observations:
        o["last_measurements"] = {"remaining_fraction": .05}
    frame["groups"]["activity"]["data"] = activity_data(
        [ask(name="이름" * 20, elapsed=60.0 * (i + 1), ask_line="요청" * 60, lead=("리드" * 20, "cc", f"{i:08x}"))
         for i in range(9)]
        + [ask("ok", name=f"done-{i}", age=60, exact=True, reply_line="答" * 80) for i in range(4)])
    frame["alerts"] = [{"code": "a1", "kind": "empty", "subject": "가" * 120, "age_s": 1.0, "severity": "high"}] * 5
    screen = render_grouped_frame(frame, view="rich", unicode=True, width=width)
    lines = screen.splitlines()
    assert len(lines) <= 24 and len(screen.encode("utf-8")) <= 8192
    assert all(cell_width(line) <= min(100, width) - 1 for line in lines)


def test_ascii_frame_is_at_most_2400_bytes(frame):  # noqa: F811
    frame["groups"]["capacity"]["data"]["observations"].extend(pool("zz", f"F-{i}D", .5) for i in (1, 2))
    frame["groups"]["activity"]["data"] = activity_data(
        [ask(name=f"task-name-{i}", elapsed=60.0 * (i + 1), ask_line="r" * 60) for i in range(9)]
        + [ask("ok", name=f"done-{i}", age=60, exact=True, reply_line="v" * 60) for i in range(3)])
    screen = render_grouped_frame(frame, view="plain", unicode=False, width=100)
    assert screen.isascii() and len(screen.splitlines()) <= 24
    assert len(screen.encode("utf-8")) <= 2400


# Design 08 D1: the document model (`build_document`) owns the block order, the caps and the height order.
FAMILY_SPECS = (("cc", "C", -20.0), ("cc", "F", -10.0), ("cx", "X", 0.0), ("ag", "G", 10.0), ("ag", "A", 20.0))
SHRINK_ORDER = ("retained", "recent", "system", "sessions", "running")  # POOLS stays open (owner 2026-12-12)
DOC_SYSTEM = {"version": "0.0.1.dev0", "ram_free_gb": 6.6, "ram_total_gb": 32, "cpu_busy_pct": 33,
              "disk_free_gb": 260, "disk_total_gb": 1900, "gpu_status": "ok",
              "gpus": [{"index": 0, "name": "Mock GPU", "utilization_pct": 72, "vram_used_mib": 8192,
                        "vram_total_mib": 12288}]}


def family_pools(*sizes: int) -> list[dict[str, Any]]:
    """One family per size, in PACE order: a weekly parent and `size - 1` shorter child windows."""
    return [pool(peer, f"{family}-{window}", .5, pace=pace if window == "7D" else None)
            for (peer, family, pace), size in zip(FAMILY_SPECS, sizes) for window in ("7D", "5H", "2H", "1D")[:size]]


def actor(label: str, liveness: str = "idle", *, role: str = "peer", key: str | None = None,
          state: str | None = None) -> dict[str, Any]:
    unregistered = role == "lead" and liveness == "unknown"
    return {"role": role, "id": key or hashlib.sha256(label.encode()).hexdigest()[:16], "label": label,
            "state": state or ("unregistered" if unregistered else "LOST" if liveness == "lost" else "ACTIVE"),
            "used_tokens": 1000, "limit_tokens": 200_000, "binding": {"model": "mock"},
            "reason": "no_registered_session" if unregistered else None,
            "activity": {"last_seen": NOW - 30}, "liveness": liveness,
            "liveness_basis": "none" if liveness in {"retained", "unknown"} else "last_seen"}


def doc_payload(*, pools: tuple[int, ...] = (2, 2), running: int = 0, ended: int = 0,
                actors: list[dict[str, Any]] | None = None, system: bool = True) -> dict[str, Any]:
    from tests.communication.diag.test_monitor_plain_golden import _payload
    asks = ([ask(name=f"run-{i}", elapsed=60.0 + i) for i in range(running)]
            + [ask("ok", name=f"done-{i}", age=60.0 + i, exact=True, reply_line="done") for i in range(ended)])
    for index, row in enumerate(asks):
        row["_ask_id"] = f"{index:012x}"
    payload = _payload(asks, family_pools(*pools))
    payload["selected_groups"] = [*payload["selected_groups"], "context", "system"]
    if actors is not None:
        payload["groups"]["context"] = {"status": "OK", "data": {
            "actors": actors, "lead_coverage": {"state": "read", "unreadable": 0, "not_read": 0}}}
    if system:
        payload["groups"]["system"] = {"status": "OK", "data": DOC_SYSTEM}
    return payload


def document(payload: dict[str, Any], *, layout: str = "compact", width: int = 120, **kw: Any) -> list[Any]:
    from peerhub.cli.monitor_compact import FrameFacts
    from peerhub.cli.monitor_document import build_document
    return build_document(payload, FrameFacts.read(payload), layout=layout, width=width, **kw)


def with_id(rows: list[Any], prefix: str) -> list[Any]:
    return [row for row in rows if row.id.startswith(prefix) and "#" not in row.id]


def body_groups(rows: list[Any]) -> list[str]:
    return list(dict.fromkeys(row.group for row in rows if row.group != "header"))


def test_blocks_claim_height_in_owner_order():
    rows = document(doc_payload(running=2, ended=2, actors=[actor("one", "active"), actor("two")]), height=30)
    assert body_groups(rows) == ["system", "pools", "running", "sessions", "recent"]


@pytest.mark.parametrize("layout", ["compact", "adaptive", "expand"])
def test_short_system_yields_to_pool_rows(layout):
    def screen(system, height=None):
        return render_grouped_frame(doc_payload(pools=(2,), system=system), width=100, height=height,
                                    adaptive=layout == "adaptive", expand=layout == "expand").splitlines()

    def pools(lines):
        return [line for line in lines if line.lstrip().startswith(("cc C-7D ", "└─ C-5H "))]

    full = screen(True)
    assert len(wanted := pools(full)) == 2
    # Use the smallest frame that holds both pool rows without SYSTEM.
    height = next(height for height in range(4, len(full) + 3) if pools(screen(False, height)) == wanted)
    short = screen(True, height)
    assert pools(short) == wanted
    assert not any(line.lstrip().startswith("DISK") for line in short)


def pool_system_payload() -> dict[str, Any]:
    payload = doc_payload(pools=(2, 2))
    payload["selected_groups"] = ["capacity", "system"]
    payload["groups"] = {group: payload["groups"][group] for group in payload["selected_groups"]}
    return payload


@pytest.mark.parametrize(("layout", "width", "pool_gap_rows"), [
    ("compact", 45, 0), ("adaptive", 45, 0), ("expand", 45, 0), ("expand", 69, 1),
])
@pytest.mark.parametrize("offset", [-1, 0, 1], ids=["pools-only", "exact-with-system", "one-spare-row"])
def test_system_at_exact_pool_fit(layout: str, width: int, pool_gap_rows: int, offset: int) -> None:
    payload = pool_system_payload()
    if layout == "adaptive":
        # A lower section also competes for space in the bounded adaptive frame.
        payload = doc_payload(running=1, ended=2)
    exact = 2 + 1 + 4 + pool_gap_rows + 1 + FRAME_TRAILING_ROWS  # header, POOLS, families, gap, SYSTEM, newline
    height = exact + offset
    lines = render_grouped_frame(payload, view="plain", width=width, height=height,
                                 adaptive=layout == "adaptive", expand=layout == "expand").splitlines()
    assert len(lines) <= height - FRAME_TRAILING_ROWS
    assert [line.split()[1] for line in lines if line.lstrip().startswith(("cc ", "└─ "))] == [
        "C-7D", "C-5H", "F-7D", "F-5H",
    ]
    assert len(lines) == height - FRAME_TRAILING_ROWS
    assert lines[-1].strip()
    assert sum(line.startswith("SYSTEM ") for line in lines) == int(offset >= 0)


def test_expanded_pool_rows_fit_without_the_gap() -> None:
    # The four pool rows fit exactly after SYSTEM and the optional gap give way.
    height = 2 + 1 + 4 + FRAME_TRAILING_ROWS
    lines = render_grouped_frame(pool_system_payload(), view="plain", expand=True, width=69, height=height).splitlines()
    assert len(lines) == height - FRAME_TRAILING_ROWS
    assert [line.split()[1] for line in lines if line.lstrip().startswith(("cc ", "└─ "))] == [
        "C-7D", "C-5H", "F-7D", "F-5H",
    ]
    assert not any(line.startswith(("SYSTEM ", "gap vs ")) for line in lines)


def test_adaptive_system_hint_yields_to_an_exact_pool_fit():
    # Two header rows, one POOLS heading and four pool rows leave no room for a hint.
    rows = document(pool_system_payload(), layout="adaptive", width=69, bounded=True,
                    height=7 + FRAME_TRAILING_ROWS)
    assert len(with_id(rows, "pool:")) == 4
    assert body_groups(rows) == ["pools"]


@pytest.mark.parametrize(("limit", "pool_count"), [(6, 2), (8, 4)])
def test_expanded_folded_system_yields_to_whole_pool_families(limit, pool_count):
    # The last available row belongs to the pool gap, even when SYSTEM is folded.
    rows = document(pool_system_payload(), layout="expand", width=69, bounded=True,
                    height=limit + FRAME_TRAILING_ROWS, folds={"system": False})
    assert len(with_id(rows, "pool:")) == pool_count
    assert len(rows) == limit
    assert rows[-1].id == "line:pools:gap0"
    assert body_groups(rows) == ["pools"]


def test_expanded_system_and_pools_keep_the_full_hint_when_it_fits():
    # The two-line hint fits after the SYSTEM details and all pool families.
    rows = document(pool_system_payload(), layout="expand", width=69, bounded=True,
                    height=12 + FRAME_TRAILING_ROWS, folds={"system": True})
    assert len(with_id(rows, "pool:")) == 4
    assert body_groups(rows) == ["system", "pools", "hidden"]
    assert [row.text for row in rows if row.group == "hidden"] == [
        "+21 rows hidden; all rows:",
        "peerhub monitor --snapshot --group all --expand | more",
    ]


def ask_entries(rows: list[Any]) -> list[list[Any]]:
    """The rows of each ask of the plain `--expand` RUNNING block."""
    entries: list[list[Any]] = []
    for row in rows:
        if row.group == "running" and row.id.removeprefix("line:running:").isdigit():
            if row.text.lstrip().startswith("- ID "):
                entries.append([])
            if entries:
                entries[-1].append(row)
    return entries


def test_bounded_expand_cuts_only_the_first_running_ask_and_keeps_its_mark():
    """The first ask may be cut at its end, after its state mark; every further ask is whole or not shown."""
    payload = doc_payload(running=3)
    entries = [[row.id for row in entry] for entry in ask_entries(document(payload, layout="expand"))]
    assert [len(entry) for entry in entries] == [4, 4, 4]

    for height in range(8, 40):
        rows = document(payload, layout="expand", height=height, bounded=True)
        shown = {row.id for row in rows}
        first, *further = [[row_id for row_id in entry if row_id in shown] for entry in entries]
        assert first == entries[0][:len(first)], (height, first)
        assert not first or any("flag " in row.text for row in rows if row.id in first), (height, first)
        assert all(part in ([], entry) for part, entry in zip(further, entries[1:])), (height, further)


@pytest.mark.parametrize("width", [40, 60, 80, 100])
def test_bounded_expand_never_shows_lower_priority_without_the_running_heading(width: int):
    payload = doc_payload(running=3, ended=3)
    for height in range(8, 60):
        rows = document(payload, layout="expand", width=width, height=height, bounded=True)
        ids = [row.id for row in rows]
        below = [row for row in rows if row.group in {"running", "recent", "leads"}]
        assert not below or "head:running" in ids, (height, ids)
        if "line:running:hint0" in ids:
            assert len(ask_entries(rows)) == 3, (height, ids)


def test_one_hint_line_does_not_remove_a_running_ask():
    """Width 80, one running ask: the heights that hold the ask and the hidden line but not the hint keep the ask."""
    payload = doc_payload(running=1, ended=3)
    full = document(payload, layout="expand", width=80)
    (entry,) = ask_entries(full)
    assert "line:running:hint0" in [row.id for row in full]

    without_hint = []
    for height in range(8, 60):
        rows = document(payload, layout="expand", width=80, height=height, bounded=True)
        ids = {row.id for row in rows}
        if {row.id for row in entry} <= ids and "line:running:hint0" not in ids:
            without_hint.append(height)

    assert without_hint, f"the {len(entry)}-line ask is shown only together with its hint"


def test_a_tall_first_ask_keeps_the_running_heading_and_its_mark():
    """60 columns, 24 rows, POOLS above: the ask is cut at its end, the heading and the overdue mark stay."""
    payload = doc_payload(pools=(4, 4), running=1, ended=3, system=False)
    (running,) = [row for row in payload["groups"]["activity"]["data"]["asks"] if row["state"] == "run"]
    running.update(state="overdue", ask_line_long="review the monitor cut rules " * 16)
    (entry,) = ask_entries(document(payload, layout="expand", width=60))

    rows = document(payload, layout="expand", width=60, height=24, bounded=True)

    ids = [row.id for row in rows]
    assert "head:running" in ids, ids
    shown = [row for row in entry if row.id in ids]
    assert 0 < len(shown) < len(entry), (len(shown), len(entry), ids)
    assert any("flag !overdue" in row.text for row in shown)
    assert len(rows) == 23 and ids[-1].startswith("line:hidden:")


def test_bounded_expand_drops_the_coverage_line_before_any_detail_row():
    payload = doc_payload(running=1)
    full = [row.id for row in document(payload, layout="expand")]
    assert full[-1] == "line:coverage"
    wanted = full[:-1]

    rows = document(payload, layout="expand", height=len(wanted) + FRAME_TRAILING_ROWS, bounded=True)

    assert [row.id for row in rows] == wanted


def test_bounded_expand_keeps_recent_folded_when_the_user_folded_it():
    """API only: no CLI path passes both `folds` and `bounded=True` today."""
    payload = doc_payload(running=1, ended=4)
    top = len(document(payload, layout="expand")) + FRAME_TRAILING_ROWS

    opened = []
    for height in range(8, top):
        rows = document(payload, layout="expand", height=height, bounded=True, folds={"recent": False})
        if any(row.group == "recent" and row.kind == "row" for row in rows):
            opened.append(height)

    assert opened == [], f"RECENT asks shown despite its fold at heights {opened}"


def test_compact_link_stripping_keeps_row_details():
    """API only: the printed compact frame reads `Row.text` alone."""
    from peerhub.cli.monitor_document import Row, _fit_compact  # pyright: ignore[reportPrivateUsage]
    linked = "\x1b]8;;file:///" + "a" * 9000 + "\x1b\\name\x1b]8;;\x1b\\"
    header = [Row("head:attn", "header", "heading", linked, details=("alert detail",), page_pending=True)]

    (row,) = _fit_compact([], header, 24, unicode=True)

    assert row.text == "name"
    assert (row.details, row.page_pending) == (("alert detail",), True)


def test_recent_and_retained_shrink_first():
    """Dense history starts folded before the adaptive layout shrinks sessions and runs."""
    payload = doc_payload(pools=(2, 2, 2), running=5, ended=5,
                          actors=[actor(f"s{i}", "active" if i < 2 else "idle") for i in range(6)])

    def counts(rows: list[Any]) -> Counter[str]:
        return Counter(row.group for row in rows if row.kind == "row")

    # the adaptive layout: the compact one also caps the frame at COMPACT_MAX_LINES rows
    full = counts(document(payload, layout="adaptive"))
    first_loss: list[str] = []
    for height in range(30, 7, -1):
        rows = document(payload, layout="adaptive", height=height)
        if height >= 24:
            assert len(rows) <= height - FRAME_TRAILING_ROWS - 1
        lost = counts(rows)
        first_loss.extend(group for group in SHRINK_ORDER if lost[group] < full[group] and group not in first_loss)
    assert first_loss == sorted(first_loss, key=SHRINK_ORDER.index)
    assert full["recent"] == full["system"] == 0
    assert first_loss[:2] == ["sessions", "running"]
    assert all(counts(document(payload, layout="adaptive", height=height))["pools"] == full["pools"]
               for height in range(30, 7, -1))


def test_pools_open_by_default_and_close_only_by_the_users_fold():
    """Owner 2026-12-12: POOLS is open by default in every layout; height fitting never folds it, a user fold does."""
    payload = doc_payload(pools=(2, 2, 2, 4, 4), running=5, ended=5,
                          actors=[actor(f"s{i}", "active") for i in range(4)])
    # the printed compact frame cannot outgrow its rows: at 24 rows every other block gives way before POOLS does
    for layout, height in (("adaptive", 12), ("expand", 12), ("compact", 24)):
        rows = document(payload, layout=layout, height=height)
        assert len(with_id(rows, "pool:")) == 14, layout
        assert not with_id(rows, "fold:pools"), layout
        head = next(row for row in rows if row.id == "head:pools")
        assert head.fold == "open"  # Left and `e` in the viewport close it like any open block
        closed = document(payload, layout=layout, height=height, folds={"pools": False})
        assert not with_id(closed, "pool:"), layout
        assert next(row for row in closed if row.id == "head:pools").fold == "closed"


def test_pools_survive_150_recent_asks():
    rows = document(doc_payload(pools=(2, 2, 2), ended=150, actors=[]), height=30)
    assert len(with_id(rows, "pool:")) == 6
    assert not with_id(rows, "fold:pools")


def test_families_past_the_old_cap_stay_open():
    # the eight-row POOLS cap no longer folds families by default (owner 2026-12-12)
    rows = document(doc_payload(pools=(2, 2, 2, 4, 4)), height=40)
    assert len(with_id(rows, "pool:")) == 14 and not with_id(rows, "fold:pools")
    adaptive = document(doc_payload(pools=(2, 2, 2, 4, 4)), layout="adaptive", height=40)
    assert len(with_id(adaptive, "pool:")) == 14 and not with_id(adaptive, "fold:pools")
