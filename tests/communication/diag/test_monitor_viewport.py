"""Design 08 tests 20-27, 43, 44 and 46: the viewport over the document, by row id."""
from __future__ import annotations

from peerhub.cli.monitor_document import Row
from peerhub.cli.monitor_viewport import ViewState
from tests.communication.diag.test_monitor_budget import actor, doc_payload, document


def _doc(count: int = 212) -> list[Row]:
    rows = [Row("head:attn", "header", "heading", "ATTN ok"),
            Row("head:status", "header", "heading", "PeerHub Monitor [DB:env] [?]"),
            Row("head:pools", "pools", "heading", "POOLS 1/1 [?]")]
    rows += [Row(f"pool:cc:q{n}", "pools", "row", f"cc q{n}") for n in range(count - 3)]
    return rows


def _walk(view: ViewState, count: int) -> list[str]:
    seen = [view.focus_id]
    for _ in range(count):
        view.handle("down")
        seen.append(view.focus_id)
    return seen


def test_down_visits_every_row_of_every_group():
    rows = _doc()
    view = ViewState(rows, height=10)
    assert _walk(view, 211) == [row.id for row in rows]


def test_page_and_home_end_clamp():
    rows = _doc()
    view = ViewState(rows, height=10)
    for _ in range(40):
        view.handle("pgdn")
    assert view.focus_id == rows[-1].id
    view.handle("home")
    assert view.focus_id == rows[0].id
    view.handle("pgup")
    assert view.focus_id == rows[0].id
    view.handle("end")
    assert view.focus_id == rows[-1].id
    view.handle("down")
    assert view.focus_id == rows[-1].id


def test_focus_survives_tick_among_lookalike_rows():
    rows = [Row("head:pools", "pools", "heading", "POOLS"), Row("pool:cc:a1", "pools", "row", "cc 1 left 10%"),
            Row("pool:cc:a2", "pools", "row", "cc 2 left 20%")]
    view = ViewState(rows, height=10)
    view.handle("down"), view.handle("down")
    assert view.focus_id == "pool:cc:a2"
    view.update(list(rows), height=10)
    assert view.focus_id == "pool:cc:a2"


def test_expand_fits_terminal_height():
    view = ViewState(_doc(), height=30)
    painted = view.paint()
    assert len(painted.splitlines()) == 30
    assert "/212" in painted.splitlines()[-1]


def _retained(open_: bool) -> list[Row]:
    rows = _doc(6)
    if not open_:
        return [*rows, Row("fold:retained", "retained", "fold", "+3 retained sessions", "closed")]
    return [*rows, Row("head:retained", "retained", "heading", "RETAINED 3", "open"),
            *(Row(f"actor:r{n}", "retained", "row", f"r{n}") for n in range(3))]


def test_fold_toggles_by_key_and_keeps_rows_reachable():
    view = ViewState(_retained(False), height=10, build=lambda folds: _retained(folds.get("retained", False)))
    view.handle("end")
    assert view.focus_id == "fold:retained"
    view.handle("enter")
    assert [row.id for row in view.rows][-3:] == ["actor:r0", "actor:r1", "actor:r2"]
    assert _walk(view, 3)[-1] == "actor:r2"
    view.handle("left")
    assert not any(row.id.startswith("actor:r") for row in view.rows)
    assert view.focus_id in {"fold:retained", "head:retained"}


def test_click_on_fold_line_equals_enter():
    build = lambda folds: _retained(folds.get("retained", False))  # noqa: E731
    keyed = ViewState(_retained(False), height=20, build=build)
    keyed.handle("end"), keyed.handle("enter")
    clicked = ViewState(_retained(False), height=20, build=build)
    clicked.handle(f"click:{len(clicked.rows) - clicked.top}:3")
    assert [row.id for row in clicked.rows] == [row.id for row in keyed.rows]


def test_help_pane_shows_pool_legend_and_returns():
    view = ViewState(_doc(), height=30)
    for _ in range(25):
        view.handle("down")
    focus, top = view.focus_id, view.top
    view.handle("?")
    assert "PACE(pp)" in view.paint()
    view.handle("esc")
    assert (view.focus_id, view.top) == (focus, top)
    assert view.pane is None


def test_removed_focus_row_moves_to_next_neighbor():
    rows = _doc(8)
    view = ViewState(rows, height=10)
    for _ in range(5):
        view.handle("down")
    gone = view.focus_id
    view.update([row for row in rows if row.id != gone], height=10)
    assert view.focus_id == rows[6].id


def test_db_detail_shows_path_source_and_schema():
    view = ViewState(_doc(8), height=10, details={"db": lambda: ["path C:/x/store.db", "source env", "schema 12"]})
    view.handle("tab")
    assert view.focus_id == "head:status"
    focus, top = view.focus_id, view.top
    view.handle("enter")
    assert all(text in view.paint() for text in ("C:/x/store.db", "source env", "schema 12"))
    view.handle("esc")
    assert (view.focus_id, view.top) == (focus, top)


def test_tokens_detail_opens_from_sessions_heading():
    rows = [*_doc(4), Row("head:sessions", "sessions", "heading", "SESSIONS 2 [Tokens]")]
    lines = [f"TOKENS p{n} 10" for n in range(30)]
    view = ViewState(rows, height=10, details={"tokens": lambda: lines})
    view.handle("end")
    view.handle("enter")
    assert "TOKENS p0" in view.paint()
    view.handle("pgdn")
    assert "TOKENS p10" in view.paint()
    view.handle("esc")
    assert view.focus_id == "head:sessions"


def test_down_across_loaded_boundary_loads_one_page():
    def doc(loaded: int) -> list[Row]:
        return [Row("head:retained", "retained", "heading", f"RETAINED {loaded}/108 loaded", "open",
                    page_pending=loaded < 108),
                *(Row(f"actor:r{n}", "retained", "row", f"r{n}") for n in range(loaded))]

    asked: list[str] = []

    def load_more(group: str) -> None:
        asked.append(group)
        view.update(doc(108))

    view = ViewState(doc(100), height=10, load_more=load_more)
    seen = _walk(view, 100)
    assert asked == [] and seen[-1] == "actor:r99"
    view.handle("down")
    assert view.focus_id == "actor:r100" and asked == ["retained"]
    seen += _walk(view, 20)
    assert len({*seen}) == 109 and asked == ["retained"]


def test_repeat_at_unavailable_retained_boundary_does_not_fetch_again():
    def doc(loaded: int, total: str) -> list[Row]:
        head = f"retained {loaded}/{total} loaded" if total != str(loaded) else f"{loaded} retained"
        return [Row("head:retained", "retained", "heading", head, "open", page_pending=total != str(loaded)),
                *(Row(f"actor:r{n}", "retained", "row", f"r{n}") for n in range(loaded))]

    asked: list[str] = []

    def load_more(group: str) -> None:
        asked.append(group)
        view.update(doc(3, "5"))

    view = ViewState(doc(3, "?"), height=10, load_more=load_more)
    _walk(view, 3)
    assert asked == []
    _walk(view, 5)
    assert view.focus_id == "actor:r2" and asked == ["retained"]


def test_pane_returns_to_the_surviving_focus_after_resize():
    rows = _doc(50)
    view = ViewState(rows, height=10)
    _walk(view, 30)
    view.handle("?")
    view.update([row for row in rows if row.id != rows[30].id], height=40)
    view.handle("esc")
    assert view.focus_id == rows[31].id
    assert view.top <= len(view.rows) - view.body
    assert rows[31] in view.window()


def test_expand_view_can_collapse_and_reopen_default_folds():
    """A2 compact/expanded SESSIONS and POOLS, design 08 tests 8, 14, 24 and RT26."""
    actors = [actor(f"old-{i:03}", "lost" if i < 3 else "retained") for i in range(108)]
    payload = doc_payload(pools=(3, 3), ended=150, actors=actors)

    def build(folds):
        return document(payload, layout="expand", height=50, folds=folds)

    view = ViewState(build({}), height=50, build=build)
    pool_ids = [row.id for row in view.rows if row.group == "pools" and row.kind == "row"]
    assert len(pool_ids) == 6
    for layout in ("compact", "adaptive"):
        rows = document(payload, layout=layout, height=50)
        assert [row.id for row in rows if row.group == "pools" and row.kind == "row"] == pool_ids
        assert [row.text for row in rows if row.id == "fold:retained"] == ["+108 retained (3 LOST)"]
    assert len(view.paint().splitlines()) == 50
    view.handle(f"click:{next(i for i, row in enumerate(view.rows, 1) if row.id == 'head:retained')}:1")
    view.handle("esc")
    view.handle("down")
    view.handle("left")
    assert view.focus_id == "fold:retained"
    assert next(row.text for row in view.rows if row.id == "fold:retained") == "+108 retained (3 LOST)"
    view.handle("right")
    assert sum(row.group == "retained" and row.kind == "row" for row in view.rows) == 108
    view.handle("e")
    assert view.focus_id == "fold:retained" and len(view.paint().splitlines()) == 50
    assert not any(row.group == "retained" and row.kind == "row" for row in view.rows)


def test_footer_names_a_detail_block_by_its_section_with_a_count():
    # #877 A2:monitor-scroll e326: focus in `detail:usage` read `DETAIL:USAGE 0/5`.
    rows = [*_doc(5), Row("head:system", "system", "heading", "SYSTEM RAM ?   CPU ?"),
            Row("head:detail:usage", "detail:usage", "heading", "USAGE"),
            Row("line:detail:usage:0", "detail:usage", "row", "cx.effort 3/3"),
            Row("head:detail:pools", "detail:pools", "heading", "POOLS detail")]
    view = ViewState(rows, height=6)
    view.handle("end")
    view.handle("up")
    assert view.footer().startswith("USAGE 4/4 · rows ")
    view.handle("end")
    assert view.footer().startswith("POOLS 2/4 · rows ")  # a detail block counts as the section it details
    view.handle("home")
    assert view.footer().startswith("HEADER 1/4 · rows ")
