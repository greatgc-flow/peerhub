"""The LEADS block of the compact monitor frame, its fit order, the --expand rows and JSON (#376 design v5 3.4; tests 14-17)."""
from __future__ import annotations

import json
import os
import re
from copy import deepcopy
from pathlib import Path
from typing import Any

import pytest

from peerhub.cli import monitor_document
from peerhub.cli.monitor_layout import cell_width
from peerhub.cli.monitor_legend import MONITOR_LEGEND
from peerhub.cli.monitor_compact import COMPACT_MAX_LINES
from peerhub.cli.monitor_legend import FRAME_HEADS, FRAME_SECTIONS
from peerhub.cli.monitor_view import document_rows, render_grouped_frame
from peerhub.extensions.monitor_activity import LEAD_CONTEXT_MARK_PCT
from tests.communication.diag.test_monitor_activity import db  # noqa: F401  (a fixture: a store with the Bridge tables)
from tests.communication.diag.test_monitor_activity_view import NOW, activity_data, ask, frame, section  # noqa: F401

READ = {"state": "read", "unreadable": 0, "not_read": 0}
TITLE = "Release notes for the spring update"
_LEADS_HEAD = re.compile(rf"\b{re.escape(FRAME_SECTIONS['leads'])}\b")


def sess(**over: Any) -> dict[str, Any]:
    item: dict[str, Any] = {
        "id": "1a2b3c4d", "tool": "cc", "pid": 4242, "alive": True, "entry": "cli", "name": "docs-site-5a",
        "folder": "docs-site", "cwd": "D:/work/docs-site", "state": "busy", "state_since": NOW - 1811,
        "started_at": NOW - 51_400, "version": "2.1.323", "active_at": NOW - 12, "model": "claude-fable-5-2",
        "context_tokens": 106_137, "context_window": 1_000_000, "context_pct": 10, "context_at": NOW - 92,
        "title": TITLE, "prompt_line": "Add the section about the importer",
        "said_line": "The importer section is drafted; running the link check now."}
    item.update(over)
    return item


def lead(label: str, *, tool: str = "cc", lead_id: str = "1a2b3c4d", running: int = 0, asks: int = 0,
         last: float | None = None, session: dict[str, Any] | None = None) -> dict[str, Any]:
    return {"label": label, "tool": tool, "id": lead_id, "running": running, "asks_24h": asks, "last_ask_at": last,
            "session": session}


def with_leads(payload: dict[str, Any], leads: list[dict[str, Any]], read: dict[str, Any] | None = READ) -> dict[str, Any]:
    data = payload["groups"]["activity"]["data"]
    data["leads"] = leads
    data["leads_read"] = read
    return payload


def screen(payload: dict[str, Any], width: int = 100, unicode: bool = False, **kw: Any) -> list[str]:
    # M9/G8 give quota its own notes. Test LEADS formatting in its activity group.
    payload = {**payload, "selected_groups": [g for g in payload["selected_groups"] if g == "activity"]}
    return render_grouped_frame(payload, view="plain", unicode=unicode, width=width, **kw).splitlines()


def leads_block(lines: list[str]) -> list[str]:
    return section(lines, FRAME_SECTIONS["leads"])


def test_short_viewport_keeps_the_leads_heading():
    """The viewport scrolls, so a block that does not fit keeps its heading; without it nothing can reopen it."""
    def heads(height: int) -> list[str]:
        rows = document_rows(leads_payload(2), view="plain", unicode=False, width=100, height=height)
        return [row.id for row in rows if row.kind == "heading"]

    assert "head:leads" in heads(60)
    assert "head:leads" in heads(16)


# 14. the compact LEADS block ----------------------------------------------------------------------------------------
def test_leads_come_after_recent_and_running_with_the_column_order(frame):
    with_leads(frame, [lead("docs-site", session=sess())])
    lines = screen(frame)
    heads = [line.split()[0] for line in lines if line.startswith(FRAME_HEADS)]
    assert heads == ["RUNNING", "RECENT", "LEADS"]
    block = leads_block(lines)
    assert block[0] == "LEADS 1 entry | 1 session found"
    assert block[1].split() == ["docs-site", "busy", "12s", "ctx", "#....", "10%", "0", "run", "fable-5-2", *TITLE.split()]


@pytest.mark.parametrize(("over", "cell"), [
    ({"context_pct": 11}, "ctx #.... 11%"), ({"context_pct": 83}, "ctx ####. 83%!"),
    ({"context_pct": None, "context_window": None}, "ctx 106K"),
    ({"context_pct": None, "context_window": None, "context_tokens": None}, "ctx ?"),
])
def test_the_four_ctx_forms(frame, over, cell):
    with_leads(frame, [lead("docs-site", session=sess(**over))])
    row = leads_block(screen(frame))[1]
    assert f"  {cell}  " in row


@pytest.mark.parametrize(("over", "state"), [({"alive": None}, "?busy"), ({"state": None}, "?"),
                                             ({"state": None, "alive": None}, "?")])
def test_the_state_flag(frame, over, state):
    with_leads(frame, [lead("docs-site", session=sess(**over))])
    assert leads_block(screen(frame))[1].split()[1] == state


def test_a_lead_with_a_running_ask_and_no_session_shows_dashes(frame):
    with_leads(frame, [lead("ci-box", tool="?", running=2)])
    row = leads_block(screen(frame))[1]
    assert row.split() == ["ci-box", "-", "-", "-", "2", "run", "-"]


def test_an_unknown_activity_time_is_a_dash(frame):
    with_leads(frame, [lead("docs-site", session=sess(active_at=None))])
    assert leads_block(screen(frame))[1].split()[2] == "-"


def test_three_rows_then_the_overflow_line_in_read_model_order(frame):
    leads = [lead(f"lead-{i}", lead_id=f"0000000{i}", session=sess(active_at=NOW - 60 * i)) for i in range(5)]
    with_leads(frame, leads)
    frame["selected_groups"] = ["activity"]  # the 24-line frame has room for three rows without POOLS
    block = leads_block(screen(frame))
    assert block[0] == "LEADS 5 entries | 5 sessions found" and [row.split()[0] for row in block[1:4]] == ["lead-0", "lead-1", "lead-2"]
    assert block[4] == "+2 leads (--expand)" and len(block) == 5


def test_only_leads_with_a_session_or_a_running_ask_are_rows(frame):
    with_leads(frame, [lead("old", asks=3, last=NOW - 4000), lead("live", session=sess()), lead("busy", running=1)])
    block = leads_block(screen(frame))
    assert block[0] == "LEADS 2 entries | 1 session found" and [row.split()[0] for row in block[1:]] == ["live", "busy"]


@pytest.mark.parametrize(("read", "header"), [
    (READ, "LEADS 1 entry | 1 session found"),
    ({"state": "partial", "unreadable": 1, "not_read": 2}, "LEADS 1 entry | partial (1 unreadable, 2 not read) | 1 session found"),
    ({"state": "partial", "unreadable": 0, "not_read": 2}, "LEADS 1 entry | partial (2 not read) | 1 session found"),
    ({"state": "error", "unreadable": 0, "not_read": 0}, "LEADS 1 entry | read failed | 1 session found"),
])
def test_the_header_forms(frame, read, header):
    with_leads(frame, [lead("live", session=sess())], read)
    assert leads_block(screen(frame))[0] == header


@pytest.mark.parametrize(("read", "header"), [({"state": "error", "unreadable": 0, "not_read": 0}, "LEADS ? | read failed"),
                                              ({"state": "partial", "unreadable": 3, "not_read": 0},
                                               "LEADS ? | partial (3 unreadable)")])
def test_with_no_row_to_show_the_count_is_a_question_mark(frame, read, header):
    with_leads(frame, [lead("old", asks=3, last=NOW - 4000)], read)
    assert leads_block(screen(frame)) == [header]


@pytest.mark.parametrize("read", [READ, None])
def test_the_block_is_omitted_when_there_is_nothing_to_show(frame, read):
    with_leads(frame, [lead("old", asks=3, last=NOW - 4000)], read)
    assert not any(line.startswith("LEADS") for line in screen(frame))


def test_the_block_is_omitted_without_activity(frame):
    with_leads(frame, [lead("live", session=sess())])
    frame["selected_groups"] = ["capacity"]
    assert not any(line.startswith("LEADS") for line in screen(frame))


def test_a_long_label_is_cut_to_sixteen_characters(frame):
    with_leads(frame, [lead("a" * 30, session=sess())])
    assert leads_block(screen(frame))[1].split()[0] == "a" * 15 + "~"


def test_a_long_model_is_cut_and_loses_its_claude_prefix(frame):
    with_leads(frame, [lead("x", session=sess(model="claude-" + "m" * 30))])
    assert leads_block(screen(frame))[1].split()[8] == "m" * 15 + "~"


def test_at_40_columns_ctx_survives_and_run_model_and_title_drop(frame):
    with_leads(frame, [lead("l" * 14, session=sess(alive=None, active_at=NOW - 720, context_pct=100))])
    row = leads_block(screen(frame, width=40))[1]
    assert row.split() == ["l" * 14, "?busy", "12m", "ctx", "100%!"] and cell_width(row) <= 39


@pytest.mark.parametrize("width", [100, 60])
def test_widths_100_and_60(frame, width):
    with_leads(frame, [lead("docs-site", session=sess()), lead("shop-4f", running=2, session=sess(alive=None, context_pct=83))])
    lines = screen(frame, width=width)
    block = leads_block(lines)
    assert len(block) == 3 and all(cell_width(line) <= width - 1 for line in lines)
    assert all("ctx" in row for row in block[1:])


def test_the_title_column_is_absent_with_text_off(frame):
    with_leads(frame, [lead("docs-site", session=sess(title=None, name=None))])
    assert leads_block(screen(frame))[1].split() == ["docs-site", "busy", "12s", "ctx", "#....", "10%", "0", "run", "fable-5-2"]


def test_the_ascii_view(frame):
    with_leads(frame, [lead("리드" * 10, session=sess(title="평가 " * 30))])
    text = "\n".join(screen(frame))
    assert text.isascii() and "~" in leads_block(text.splitlines())[1]
    unicode = leads_block(screen(frame, unicode=True))
    assert "…" in unicode[1]


def test_running_header_and_line_1_are_unchanged_by_sessions(frame):
    before = screen(deepcopy(frame))
    with_leads(frame, [lead("docs-site", session=sess()), *frame["groups"]["activity"]["data"]["leads"]])
    after = screen(frame)
    assert after[0] == before[0] and after[2] == before[2]


# 15. fit order: the compact document ---------------------------------------------------------------------------------
def leads_payload(count: int = 5, **over: Any) -> dict[str, Any]:
    """The budget tests' read (10 pools, 9 running, 2 ended asks) with `count` lead sessions."""
    from tests.communication.diag.test_monitor_budget import compact_payload
    return with_leads(compact_payload(**over), [lead(f"lead-{i}", lead_id=f"{i:08x}", session=sess())
                                                for i in range(count)])


def fitted(payload: dict[str, Any], height: int | None) -> list[str]:
    from tests.communication.diag.test_monitor_budget import document
    return [row.text for row in document(payload, width=100, height=height)]


@pytest.fixture
def tall(monkeypatch: pytest.MonkeyPatch) -> None:
    """Lift the 24-line bound so every step of the height fit shows."""
    monkeypatch.setattr(monitor_document, "COMPACT_MAX_LINES", 40)


def test_the_unbounded_frame_with_leads_keeps_24_lines():
    lines = fitted(leads_payload(), None)
    assert len(lines) <= COMPACT_MAX_LINES
    heads = [line.split()[0] for line in lines[2:] if line.startswith(FRAME_HEADS)]
    # POOLS is open (owner 2026-12-12), so its rows push the tail blocks out of the 24-line pipe first
    assert heads[:2] == ["POOLS", "RUNNING"] and not any(line.startswith("+") and " pools" in line for line in lines)


def test_each_step_removes_in_the_one_order_with_leads(tall):
    previous = None
    seen: list[tuple[int, ...]] = []
    for height in range(30, 1, -1):
        lines = fitted(leads_payload(), height)
        assert len(lines) <= height - 1
        state = (sum("done-" in line for line in lines), sum(line.startswith(" lead-") for line in lines),
                 sum("task-" in line for line in lines), sum(line.startswith(" cc P") for line in lines),
                 int(any(line.startswith("RECENT") for line in lines)), int(any(line.startswith("LEADS") for line in lines)),
                 int(any(line.startswith("POOLS") for line in lines)), int(any(line.startswith("RUNNING") for line in lines)))
        if previous is not None:
            assert all(now <= before for now, before in zip(state, previous)), (height, lines)
        previous = state
        seen.append(state)
    assert any(recent == 0 and running == 5 for recent, _, running, *_ in seen)
    assert all(running == 5 for recent, _, running, *_ in seen if recent)
    assert all(leads == 0 for recent, leads, *_ in seen if recent < 2)  # LEADS goes before RECENT


def test_the_removal_that_creates_the_leads_overflow_line_removes_two_rows():
    payload = leads_payload(3, pools=0, running=0, ended=0, groups=["activity"])
    full = fitted(payload, None)
    assert len(full) == 7 and not any(line.startswith("+") for line in full)
    lines = fitted(payload, len(full))
    assert lines[-2].startswith(" lead-0") and lines[-1] == "+2 leads (--expand)" and len(lines) == len(full) - 1


def test_history_and_lead_rows_stay_folded_at_default_height():
    payload = leads_payload(2)
    lines = fitted(payload, None)
    assert sum("task-" in line for line in lines) == 5
    assert not any("done-" in line or line.startswith(" lead-") for line in lines)
    rows = document_rows(payload, view="plain", unicode=False, width=100,
                                      folds={"recent": True, "leads": True})
    assert sum("done-" in row.text for row in rows) == 2
    assert sum(row.text.startswith(" lead-") for row in rows) == 2


def test_no_lead_rows_appear_under_a_folded_leads_heading(tall):
    for height in range(2, 30):
        lines = fitted(leads_payload(2), height)
        assert not any(line.startswith(" lead-") for line in lines)
        if any(line.startswith("LEADS") for line in lines):
            assert any(line.startswith("RUNNING") for line in lines)


@pytest.mark.parametrize("count", [1, 2, 3, 4, 5])
def test_dense_compact_leads_heading_is_folded(frame, count):
    with_leads(frame, [lead(f"l{i}", session=sess()) for i in range(count)])
    for height in range(2, 30):
        rows = document_rows(deepcopy(frame), view="plain", unicode=False, width=100,
                             height=height, adaptive=False)
        assert all(row.fold == "closed" for row in rows if row.id == "head:leads")
        assert not any(row.group == "leads" and row.kind == "row" for row in rows)


def test_running_steps_are_unchanged_by_the_leads_rule():
    from tests.communication.diag.test_monitor_budget import compact_payload
    base: dict[str, Any] = dict(pools=0, running=4, ended=0, groups=["activity"], lead=None)
    without = fitted(compact_payload(**base), None)
    lines = fitted(leads_payload(2, **base), len(without))  # one line over once LEADS is gone
    assert not any(line.startswith("LEADS") for line in lines)
    assert "+2 more (--expand)" in lines and sum("task-" in line for line in lines) == 2


@pytest.mark.parametrize("width", [80, 100])
@pytest.mark.parametrize("unicode", [True, False])
def test_the_worst_case_frame_with_leads_stays_within_the_bounds(frame, width, unicode):
    for o in frame["groups"]["capacity"]["data"]["observations"]:
        o["last_measurements"] = {"remaining_fraction": .05}
    frame["groups"]["activity"]["data"] = activity_data(
        [ask(name="이름" * 20, elapsed=60.0 * (i + 1), ask_line="요청" * 60, lead=("리드" * 20, "cc", f"{i:08x}"))
         for i in range(9)] + [ask("ok", name=f"done-{i}", age=60, exact=True, reply_line="答" * 80) for i in range(4)])
    sessions = [lead("세션" * 20, lead_id=f"{i:08x}", running=i % 2,
                     session=sess(title="제목" * 60, model="claude-" + "모" * 30, context_pct=95, alive=None))
                for i in range(12)]
    with_leads(frame, sessions, {"state": "partial", "unreadable": 9, "not_read": 99})
    frame["alerts"] = [{"code": "a1", "kind": "empty", "subject": "가" * 120, "age_s": 1.0, "severity": "high"}] * 5
    text = render_grouped_frame(frame, view="rich" if unicode else "plain", unicode=unicode, width=width)
    lines = text.splitlines()
    assert len(lines) <= 24 and len(text.encode("utf-8")) <= 8192
    assert all(cell_width(line) <= min(100, width) - 1 for line in lines)
    head = ("── LEADS 12 entries · partial (9 unreadable, 99 not read)" if unicode else
            "LEADS 12 entries | partial (9 unreadable, 99 not read)")
    assert "ATTN 5" in lines[0] and any("POOLS " in line for line in lines)  # M9/G8 compete for rows.
    if any("LEADS " in line for line in lines):
        assert any(line.startswith(head) for line in lines)


@pytest.mark.parametrize("height", range(2, 9))
def test_small_heights_drop_leads_before_running(frame, height):
    with_leads(frame, [lead(f"l{i}", session=sess()) for i in range(4)])
    lines = render_grouped_frame(frame, view="plain", unicode=False, width=100, height=height).splitlines()
    assert len(lines) <= height - 1  # a header goes with its last row, so one step can take more than the one line over

    def has(head: str) -> int:
        return int(any(line.startswith(head) for line in lines))

    assert has("LEADS") <= has("RUNNING")


# 16. --expand -------------------------------------------------------------------------------------------------------
def expanded(payload: dict[str, Any]) -> list[str]:
    return render_grouped_frame(payload, view="plain", unicode=False, width=200, expand=True).splitlines()


def test_expand_prints_every_field_of_a_lead_session(frame):
    with_leads(frame, [lead("docs-site", running=0, asks=3, last=NOW - 16_238, session=sess(context_pct=11))])
    lines = expanded(frame)
    i = lines.index("LEADS 1 entry | 1 session found")
    assert lines[i + 1] == ("docs-site | cc 1a2b3c4d | busy since 2026-11-14 23:16:29Z | active 12s ago | alive | pid 4242"
                            " | entry cli | claude 2.1.323 | started 2026-11-14 09:30Z")
    assert lines[i + 2] == ("model claude-fable-5-2 | ctx #.... 11% (106,137 / 1,000,000 tokens) at 2026-11-14 23:45:08Z"
                            " | running 0 | asks 24h 3 | last ask 2026-11-14 19:16:02Z")
    assert lines[i + 3] == "name docs-site-5a | cwd D:/work/docs-site"
    assert lines[i + 4:i + 7] == [f"title: {TITLE}", "prompt: Add the section about the importer",
                                  "said: The importer section is drafted; running the link check now."]


def test_expand_alive_unknown_and_an_unknown_window(frame):
    with_leads(frame, [lead("shop", session=sess(alive=None, context_pct=None, context_window=None))])
    flat = " ".join(expanded(frame))
    assert "| alive ? |" in flat and "ctx 106,137 (window unknown) at 2026-11-14 23:45:08Z" in flat


def test_expand_since_and_at_carry_the_date(frame):
    # A-4: a state that began the day before must not read like a time of today
    with_leads(frame, [lead("docs-site", session=sess(state_since=NOW - 13 * 3600 - 86_400, context_at=NOW - 86_400))])
    flat = " ".join(expanded(frame))
    assert "busy since 2026-11-13 10:46:40Z" in flat and "ctx #.... 10% (106,137 / 1,000,000 tokens) at 2026-11-13 23:46:40Z" in flat


def test_expand_unknown_since_and_at_stay_a_question_mark(frame):
    with_leads(frame, [lead("docs-site", session=sess(state_since=None, context_at=None))])
    flat = " ".join(expanded(frame))
    assert "busy since ? |" in flat and "ctx #.... 10% (106,137 / 1,000,000 tokens) at ? |" in flat


def test_expand_with_text_off_has_no_name_title_prompt_or_said(frame):
    with_leads(frame, [lead("docs-site", session=sess(name=None, title=None, prompt_line=None, said_line=None))])
    text = "\n".join(expanded(frame))
    assert "cwd D:/work/docs-site" in text
    for gone in ("name docs-site-5a", "title:", "prompt:", "said:"):
        assert gone not in text


def test_expand_the_two_no_session_wordings_and_the_header_notes(frame):
    with_leads(frame, [lead("old-lead", lead_id="9a41c0de", asks=2, last=NOW - 45_270),
                       lead("ci-box", tool="?", lead_id="51c2a9f0", running=1, asks=4, last=NOW - 60)],
               {"state": "partial", "unreadable": 1, "not_read": 2})
    lines = expanded(frame)
    i = lines.index("LEADS 2 entries | partial (1 unreadable, 2 not read) | 0 sessions found")
    assert lines[i + 1] == ("old-lead | cc 9a41c0de | no session found (ended, or its Claude folder is not in"
                            " PEERHUB_LEAD_DIRS) | running 0 | asks 24h 2 | last ask 2026-11-14 11:12:10Z")
    assert lines[i + 2] == ("ci-box | ? 51c2a9f0 | no session (not a Claude Code lead) | running 1 | asks 24h 4"
                            " | last ask 2026-11-14 23:45:40Z")


def test_expand_header_read_failed_and_question_mark(frame):
    with_leads(frame, [], {"state": "error", "unreadable": 0, "not_read": 0})
    assert "LEADS ? | read failed" in expanded(frame)


def test_an_older_payload_without_session_or_leads_read_still_renders(frame):
    data = frame["groups"]["activity"]["data"]
    data.pop("leads_read", None)
    for item in data["leads"]:
        item.pop("session", None)
    compact = screen(frame)
    assert leads_block(compact)[0] == "LEADS 2 entries"
    assert all(row.split()[1:4] == ["-", "-", "-"] for row in leads_block(compact)[1:])
    lines = expanded(frame)
    assert any(line.startswith("QA | cc 9f9f9f9f | no session found") for line in lines)


@pytest.mark.parametrize("view", ["plain", "rich"])
@pytest.mark.parametrize("alive", [True, None])
def test_entry_count_and_found_sessions_explain_the_open_ask_lead_count_without_changing_it(frame, view, alive):
    frame["groups"]["activity"]["data"] = activity_data([
        ask(name="ongoing-task", lead=("current-found", "cc", "aaaa1111"))])
    frame["selected_groups"] = ["activity"]
    with_leads(frame, [lead("current-found", lead_id="aaaa1111", running=1, asks=1,
                           last=NOW - 41, session=sess(state="idle", alive=alive)),
                       lead("history-only", lead_id="bbbb2222", asks=2, last=NOW - 3600)])
    before = deepcopy(frame)
    for expand, entries in ((False, "1 entry"), (True, "2 entries")):
        output = render_grouped_frame(frame, view=view, expand=expand, unicode=False, width=200)
        lines = output.splitlines()
        assert "1 running" in lines[0] and "leads ?/?" in lines[0]
        header = next(line for line in lines if _LEADS_HEAD.search(line))
        assert f"LEADS {entries} | 1 session found" in header
        assert ("history-only" in output) == expand
        if expand and alive is None:
            assert "alive ?" in output  # found describes the session evidence, not confirmed process liveness
    assert frame == before


@pytest.mark.parametrize("view", ["plain", "rich"])
@pytest.mark.parametrize("read,statistic", [(READ, " | 0 sessions found"), (None, "")])
def test_empty_expanded_leads_only_claim_zero_found_sessions_after_a_known_read(frame, view, read, statistic):
    with_leads(frame, [], read)
    frame["selected_groups"] = ["activity"]
    expanded_text = render_grouped_frame(frame, view=view, expand=True, unicode=False, width=200)
    head = next(line for line in expanded_text.splitlines() if _LEADS_HEAD.search(line))
    assert f"LEADS 0 entries{statistic}" in head
    assert ("sessions found" in head) == (read is not None)
    compact_text = render_grouped_frame(frame, view=view, unicode=False, width=200)
    assert not any(_LEADS_HEAD.search(line) for line in compact_text.splitlines())


@pytest.mark.parametrize("read", [None, READ, {"state": "partial", "unreadable": 1, "not_read": 0},
                                  {"state": "error", "unreadable": 0, "not_read": 0}])
def test_unmatched_caller_session_statistic_respects_read_evidence(frame, read):
    with_leads(frame, [lead("caller-only", running=1)], read)
    header = leads_block(screen(frame))[0]
    assert header.startswith("LEADS 1 entry")
    assert ("0 sessions found" in header) == (read is not None)
    if read and read["state"] != "read":
        warning = "partial" if read["state"] == "partial" else "read failed"
        assert header.index(warning) < header.index("0 sessions found")


def test_the_view_marks_leads_at_the_read_model_threshold(frame):
    threshold = LEAD_CONTEXT_MARK_PCT
    with_leads(frame, [lead("below", session=sess(context_pct=threshold - 1)),
                       lead("at", session=sess(context_pct=threshold))])
    _, below, at = leads_block(screen(frame))
    assert re.search(rf"ctx [#.]+ {threshold - 1}% ", below)
    assert re.search(rf"ctx [#.]+ {threshold}%!", at)


def test_the_legend_names_the_leads_columns():
    legend = " ".join(MONITOR_LEGEND)
    assert "LEADS" in legend and "?busy" in legend and "ctx" in legend and "106K" in legend
    assert f"! {LEAD_CONTEXT_MARK_PCT}% or more" in legend


# 17. JSON and the end-to-end text rule ------------------------------------------------------------------------------
SECRET = "hunter2-very-secret-376"
DIRTY = f"a\x1b[31m\u200bb {SECRET}"


def dirty_folder(root: Path, *, entry: str = "cli", status: str = "busy", model: str = "claude-fable-5-2") -> None:
    sessions = root / "sessions"
    sessions.mkdir(parents=True)
    item = {"pid": 4242, "sessionId": "11111111-2222-3333-4444-555555555555", "cwd": f"D:/work/{DIRTY}",
            "startedAt": (NOW - 3600) * 1000, "version": f"2.1\x07 {SECRET}", "kind": "interactive", "entrypoint": entry,
            "pidDomain": "win32:another-machine", "name": DIRTY, "status": status, "statusUpdatedAt": (NOW - 100) * 1000}
    (sessions / "4242.json").write_text(json.dumps(item), encoding="utf-8")
    project = root / "projects" / "p"
    project.mkdir(parents=True)
    lines = [{"type": "ai-title", "aiTitle": DIRTY}, {"type": "last-prompt", "lastPrompt": DIRTY},
             {"type": "assistant", "isSidechain": False, "timestamp": "2026-11-14T23:45:00Z",
              "message": {"model": model, "usage": {"input_tokens": 10, "cache_read_input_tokens": 90},
                          "content": [{"type": "text", "text": DIRTY}]}}]
    path = project / "11111111-2222-3333-4444-555555555555.jsonl"
    path.write_text("".join(json.dumps(line) + "\n" for line in lines), encoding="utf-8")
    os.utime(path, (NOW - 60, NOW - 60))


def test_json_keys_schema_and_the_text_rule_from_files_to_every_output(tmp_path, monkeypatch, db):  # noqa: F811
    from peerhub.extensions import lead_sessions
    from peerhub.extensions import monitor_read_model as mrm

    monkeypatch.setenv("PEERHUB_TEST_TOKEN", SECRET)
    root = tmp_path / "claude"
    dirty_folder(root)
    db = str(db)

    def reader(**facts: Any) -> Any:
        return lead_sessions.read_leads([str(root)], **facts)

    payload = mrm.render_monitor_frame(db, ["activity"], read_at=NOW, lead_reader=reader, process_probe=lambda pid: None)
    data = payload["groups"]["activity"]["data"]
    assert payload["schema_version"] == "2.0"
    assert data["leads_read"] == {**READ, "folders": 1} and set(data["leads_read"]) == {"state", "unreadable", "not_read", "folders"}
    (only,) = data["leads"]
    assert set(only) == {"label", "tool", "id", "running", "asks_24h", "last_ask_at", "session"}
    assert set(only["session"]) == {"id", "tool", "pid", "alive", "entry", "name", "folder", "cwd", "state", "state_since",
                                    "started_at", "version", "active_at", "model", "context_tokens", "context_window",
                                    "context_pct", "context_at", "cache_read_tokens", "cache_write_tokens",
                                    "output_tokens", "session_start_tokens", "title", "prompt_line", "said_line"}
    payload.update(selected_groups=["activity"], store_selection={"path": db, "source": "explicit"})
    outputs = {"json": json.dumps(payload, ensure_ascii=False),
               "compact": render_grouped_frame(deepcopy(payload), view="rich", unicode=True, width=100),
               "expand": render_grouped_frame(deepcopy(payload), view="rich", unicode=True, width=200, expand=True)}
    for name, text in outputs.items():
        assert SECRET not in text and "\x1b" not in text and "\u200b" not in text and "\x07" not in text, name
        assert "\\u001b" not in text and "\\u0007" not in text and "\\u200b" not in text, name
    assert "[REDACTED]" in outputs["compact"] and "[REDACTED]" in outputs["expand"]


def test_a_secret_matching_the_entry_state_and_model_patterns_reaches_no_output(tmp_path, monkeypatch, db):  # noqa: F811
    from peerhub.extensions import lead_sessions
    from peerhub.extensions import monitor_read_model as mrm

    state_secret = "sekret_state_x"  # the state pattern allows lower-case letters and `_` only
    monkeypatch.setenv("PEERHUB_TEST_TOKEN", SECRET)  # matches the entry and the safe-model patterns
    monkeypatch.setenv("PEERHUB_STATE_SECRET", state_secret)
    root = tmp_path / "claude"
    dirty_folder(root, entry=SECRET, status=state_secret, model=SECRET)

    def reader(**facts: Any) -> Any:
        return lead_sessions.read_leads([str(root)], **facts)

    payload = mrm.render_monitor_frame(str(db), ["activity"], read_at=NOW, lead_reader=reader,
                                       process_probe=lambda pid: None)
    (only,) = payload["groups"]["activity"]["data"]["leads"]
    assert (only["session"]["entry"], only["session"]["state"], only["session"]["model"]) == (None, None, None)
    payload.update(selected_groups=["activity"], store_selection={"path": str(db), "source": "explicit"})
    for text in (json.dumps(payload, ensure_ascii=False),
                 render_grouped_frame(deepcopy(payload), view="rich", unicode=True, width=100),
                 render_grouped_frame(deepcopy(payload), view="rich", unicode=True, width=200, expand=True)):
        assert SECRET not in text and state_secret not in text


# Design 08 D2: the frame lists live sessions only and folds the rest into one line each.
def test_frame_lists_only_active_and_idle_sessions():
    from tests.communication.diag.test_monitor_budget import actor, doc_payload, document, with_id
    actors = [actor("live-a", "active"), actor("live-b"), actor("live-c"),
              *(actor(f"old-{i:03d}", "lost" if i < 3 else "retained") for i in range(108))]
    rows = document(doc_payload(actors=actors))
    assert len(with_id(rows, "actor:")) == 3
    assert [row.text for row in with_id(rows, "fold:retained")] == ["+108 retained (3 LOST)"]
    assert not any("old-" in row.text for row in rows)


def test_bounded_expand_folds_retained_sessions_before_cutting_recent():
    """#779: a bounded --expand frame cannot scroll, so 108 retained sessions fold to one line and RECENT stays."""
    from tests.communication.diag.test_monitor_budget import actor, doc_payload, document, with_id
    actors = [actor("live-a", "active"), *(actor(f"old-{i:03d}", "lost" if i < 3 else "retained") for i in range(108)),
              *(actor(f"caller-{i}", "unknown", role="lead") for i in range(8))]
    payload = doc_payload(pools=(3, 3), ended=150, actors=actors)
    rows = document(payload, layout="expand", height=50, bounded=True)
    assert len(rows) <= 50 and len(with_id(rows, "pool:")) == 6
    assert [row.text for row in rows if row.id.startswith("fold:")] == ["+108 retained (3 LOST)", "+8 unregistered leads"]
    assert not any("old-" in row.text or "caller-" in row.text for row in rows)
    assert any(row.group == "recent" and row.kind == "row" for row in rows)
    opened = document(payload, layout="expand", height=50, bounded=True, folds={"retained": True})
    assert any("old-000" in row.text for row in opened)
    unbounded = document(payload, layout="expand")
    assert sum("old-" in row.text for row in unbounded) == 108


def test_unregistered_leads_collapse_to_one_line():
    from tests.communication.diag.test_monitor_budget import actor, doc_payload, document, with_id
    actors = [actor("live-a", "active"), *(actor(f"caller-{i}", "unknown", role="lead") for i in range(8))]
    rows = document(doc_payload(actors=actors))
    assert [row.text for row in with_id(rows, "fold:unregistered")] == ["+8 unregistered leads"]
    assert len(with_id(rows, "actor:")) == 1
    assert not any("caller-" in row.text for row in rows)


def test_duplicate_labels_get_unique_id_suffix():
    from tests.communication.diag.test_monitor_budget import actor, doc_payload, document, with_id
    keys = ["3fa2c1aa00000000", "3fa2d9bb00000000", "9c1e000000000000"]
    actors = [actor("review", "active", key=keys[0]), actor("review", key=keys[1]), actor("build", key=keys[2])]
    rows = with_id(document(doc_payload(actors=actors)), "actor:")
    suffixes = [match[1] for row in rows if (match := re.search(r"review#([0-9a-f]+)", row.text))]
    assert len(suffixes) == 2 and len(set(suffixes)) == 2
    assert all(len(suffix) >= 4 and key.startswith(suffix) for suffix, key in zip(suffixes, keys))
    assert not any("build#" in row.text for row in rows)


@pytest.mark.parametrize("label", ["out", "out-with-a-long-directory-name"])
def test_live_and_unregistered_leads_share_the_short_id_rule(label):
    from tests.communication.diag.test_monitor_budget import actor, doc_payload, document, with_id

    actors = [actor(label, "active", role="lead", key="abcd1111"),
              actor(label, "unknown", role="lead", key="abcd2222")]
    payload = doc_payload(actors=actors)
    live, = with_id(document(payload), "actor:")
    assert re.search(r"lead out\S*#abcd1\b", live.text)
    live, unregistered = with_id(document(payload, layout="expand"), "actor:")
    assert re.search(r"lead out\S*#abcd1\b", live.text) and re.search(r"lead out\S*#abcd2\b", unregistered.text)


@pytest.mark.parametrize(("count", "suffix"), [(6, "+6?"), (0, "+?")])
@pytest.mark.parametrize("group", ["activity", "context"])
def test_expanded_frame_explains_title_lead_suffixes(frame, group, count, suffix):
    frame["selected_groups"] = [group]
    if group == "context":
        frame["groups"].pop("activity")
        frame["groups"]["context"] = {"status": "OK", "data": {"actors": [], "lead_coverage": READ}}
    frame["groups"][group]["data"]["_lead_tally"] = {
        "verified_busy": 1, "verified_live": 1, "coverage": "partial", "unregistered": count}
    output = render_grouped_frame(frame, view="plain", width=120, expand=True)
    assert f"leads 1/1{suffix}" in output.splitlines()[0]
    assert "+N? = N unregistered leads" in output and "+? = incomplete lead coverage" in output


def test_header_shows_leads_busy_over_total():
    from tests.communication.diag.test_monitor_budget import actor, doc_payload, document
    actors = [*(actor(f"lead-{i}", "active" if i < 2 else "idle", role="lead") for i in range(5)),
              *(actor(f"caller-{i}", "unknown", role="lead") for i in range(8))]
    payload = doc_payload(actors=actors)
    assert "leads 2/5" in " ".join(row.text for row in document(payload) if row.group == "header")
    screen = render_grouped_frame(payload, view="plain", width=120)
    assert "leads 2/5" in "\n".join(screen.splitlines()[:2])


def test_retained_heading_reports_the_rows_the_live_view_loaded():
    """#799: the live loop's `retained_page` turns the retained heading into `retained N/M loaded`; static output
    without it keeps `N retained`."""
    from peerhub.cli.monitor_leads_view import session_block

    actors = [{"role": "peer", "id": f"r{n}", "label": f"cc s{n}", "state": "ACTIVE", "liveness": "lost" if n == 0
               else "retained"} for n in range(3)]
    static = session_block({"actors": actors, "truncated": True}, NOW, 100, False, None)
    assert static is not None and (static.retained_heading(), static.retained_fold()) == (
        "3 retained (1 LOST)", "+3 retained (1 LOST)")
    unknown = session_block({"actors": actors, "truncated": True, "retained_page": {"total": None, "lost": None}},
                            NOW, 100, False, None)
    assert unknown is not None and unknown.retained_heading() == "retained 3/? loaded (1 LOST)"
    paged = session_block({"actors": actors, "truncated": True, "retained_page": {"total": 108, "lost": 3}},
                          NOW, 100, False, None)
    assert paged is not None and (paged.retained_heading(), paged.retained_fold()) == (
        "retained 3/108 loaded (3 LOST)", "+108 retained (3 LOST)")
    whole = session_block({"actors": actors, "truncated": False, "retained_page": {"total": None, "lost": None}},
                          NOW, 100, False, None)
    assert whole is not None and whole.retained_heading() == "3 retained (1 LOST)"


@pytest.mark.parametrize("width", [60, 100])
def test_peer_session_rows_name_their_lead(width):
    """#950: `@lead` follows the model when wide and the pair when narrow; a shared label gains the lead's `#id`;
    a narrow row drops the suffix before it would cut its own label."""
    from peerhub.cli.monitor_leads_view import session_block

    def peer(key: str, label: str, owner: dict[str, Any] | None) -> dict[str, Any]:
        return {"role": "peer", "id": key, "label": label, "state": "ACTIVE", "liveness": "active", "used_tokens": 12_000,
                "limit_tokens": 200_000, "binding": {"model": "m1"}, "lead": owner}

    leads = [{"role": "lead", "id": key, "label": "ops", "liveness": "idle"} for key in ("aaaa1111", "bbbb2222")]
    owner = {"id": "aaaa1111", "label": "ops"}
    actors = [*leads, peer("p1", "cx s1", owner), peer("p2", "cx " + "x" * 40, owner),
              peer("p3", "ag s3", None), peer("p4", "cc s4", {"id": "cccc3333", "label": "solo"})]
    block = session_block({"actors": actors}, NOW, width, False, None)
    assert block is not None
    rows = dict(block.shown)
    assert rows["actor:p1"].endswith(("m1" if width == 100 else "12K/200K") + " @ops#aaaa")
    assert rows["actor:p4"].endswith(" @solo") and "@" not in rows["actor:p3"]
    assert rows["actor:p2"].endswith(" @ops#aaaa") is (width == 100)
    assert all(cell_width(text) <= width for text in rows.values() if width == 60)


@pytest.mark.parametrize("view", ["plain", "rich"])
@pytest.mark.parametrize("width", [200, 40])
def test_a_full_read_with_no_lead_names_the_claude_folders_read(frame, view, width):
    # Each workspace may set its own CLAUDE_CONFIG_DIR: an empty full read of one folder must not look like `0/0` for
    # the whole machine, so the compact frame names the folder count and the setting that adds the others.
    with_leads(frame, [], {**READ, "folders": 1})
    frame["selected_groups"] = ["activity"]
    compact = render_grouped_frame(frame, view=view, unicode=False, width=width).splitlines()
    assert all(cell_width(line) <= width for line in compact)
    if width == 200:
        assert any("LEADS none in 1 Claude folder | others: PEERHUB_LEAD_DIRS" in line for line in compact)
    expanded = render_grouped_frame(frame, view=view, expand=True, unicode=False, width=200)
    head = next(line for line in expanded.splitlines() if _LEADS_HEAD.search(line))
    assert "LEADS 0 entries | 0 sessions found in 1 Claude folder" in head
    with_leads(frame, [], {**READ, "folders": 3})
    assert "none in 3 Claude folders" in render_grouped_frame(frame, view=view, unicode=False, width=200)


@pytest.mark.parametrize("state", ["partial", "error"])
def test_partial_or_error_leads_header_labels_folders_as_attempted(frame, state):
    with_leads(frame, [lead("alpha", session=sess())],
               {"state": state, "unreadable": 0, "not_read": 1 if state == "partial" else 0, "folders": 2})
    expanded = render_grouped_frame(frame, view="plain", expand=True, unicode=False, width=200)
    head = next(line for line in expanded.splitlines() if _LEADS_HEAD.search(line))
    assert "1 session found in 2 attempted Claude folders" in head
