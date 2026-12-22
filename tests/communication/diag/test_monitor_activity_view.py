"""#374 lane C: the activity view of the compact monitor frame, line 1 (the verdict) and the activity part of --expand."""
from __future__ import annotations

from copy import deepcopy
from datetime import datetime, timezone
import re
from typing import Any

import pytest

from peerhub.cli.monitor_layout import cell_width
from peerhub.cli.monitor_legend import (
    POOL_LEGEND,
    POOL_MARGIN_COLUMN,
)
from peerhub.cli.monitor_links import GUIDE_TEXT
from peerhub.cli.monitor_legend import FRAME_HEADS, FRAME_SECTIONS
from peerhub.cli.monitor_quota_view import POOLS_USE_FIRST_HINT
from peerhub.cli.monitor_view import document_rows, render_grouped_frame
from peerhub.cli.quota_format import format_left_percent

NOW = 1_794_700_000.0  # 2026-11-14 23:46:40Z
SOURCES_READ = {"activity": "read", "capacity": "read", "accounts": "read", "facts": "read"}


def ask(state: str = "run", *, peer: str = "cc", profile: str | None = "cc.effort", name: str = "rank-374-r1/cc",
        lead: tuple[str, str, str] | None = ("peerhub", "cc", "1a2b3c4d"), elapsed: float | None = 41.0,
        alive: bool | None = True, alive_reason: str | None = None, ask_line: str | None = "IMPORTANCE RANKING, round 1",
        reply_line: str | None = None, note: str | None = None, age: float | None = None, exact: bool | None = None,
        superseded: bool = False, tokens: dict[str, int] | None = None, lease: float | None = 600.0,
        reasons: list[str] | None = None) -> dict[str, Any]:
    open_row = state in ("run", "overdue")
    ended = None if open_row else NOW - (age if age is not None else 120.0)
    return {"state": state, "superseded": superseded, "alive": alive if open_row else None,
            "alive_reason": alive_reason, "peer": peer, "profile": profile, "model": "model-x", "effort": "high",
            "stream": f"peer:{peer}:{name}", "name": name,
            "lead": None if lead is None else {"label": lead[0], "tool": lead[1], "id": lead[2]},
            "started_at": NOW - (elapsed or 0.0), "elapsed_s": elapsed, "ended_at": ended,
            "ended_exact": None if open_row else exact, "age_s": age if exact else None,
            "lease_left_s": lease if open_row else None, "tokens": tokens,
            "ask_line": ask_line, "reply_line": reply_line,
            "ask_line_long": None if ask_line is None else ask_line + " (long)",
            "reply_line_long": None if reply_line is None else reply_line + " (long)",
            "note": note, "reasons": reasons or []}


def pool(peer: str, name: str, remaining: float | None, *, fast: bool = False, pace: float | None = None,
         reset: float = 86400.0) -> dict[str, Any]:
    row = {"observation_id": f"{peer}-{name}", "peer_id": peer, "pool_ref": f"quota:{peer}:{name}", "kind": "quota",
            "state": "MEASURED", "stored_state": "MEASURED", "age_seconds": 10, "ttl_seconds": 300,
            "measurements": {"remaining_fraction": remaining}, "last_measurements": {"remaining_fraction": remaining},
            "resets_at": NOW + reset, "projection_samples": 2 if fast else 0,
            "projection": {"state": "threat" if fast else "insufficient", "pace_pt": pace}}
    if pace is not None:
        anchor_pool(row, NOW, pace)
    return row


def anchor_pool(row: dict[str, Any], read_at: float, pace: float) -> None:
    """C1 fixtures supply measurement anchors to exercise the shared projection."""
    raw = row["last_measurements"]
    measured_at = read_at - row["age_seconds"]
    elapsed_fraction = 1 - raw["remaining_fraction"] - pace / 100
    if 0 <= elapsed_fraction < 1 and row["resets_at"] > measured_at:
        span = (row["resets_at"] - measured_at) / (1 - elapsed_fraction)
        raw["window_started_at"] = measured_at - elapsed_fraction * span
        row["observed_at"] = datetime.fromtimestamp(measured_at, timezone.utc).isoformat()


def activity_data(asks: list[dict[str, Any]]) -> dict[str, Any]:
    running = [a for a in asks if a["state"] in ("run", "overdue") and not a["superseded"]]
    by_peer: dict[str, int] = {}
    for a in running:
        by_peer[a["peer"]] = by_peer.get(a["peer"], 0) + 1
    leads: dict[str, dict[str, Any]] = {}
    for a in asks:
        if a["lead"]:
            entry = leads.setdefault(a["lead"]["id"], {**a["lead"], "running": 0, "asks_24h": 0, "last_ask_at": None,
                                                       "session": None})
            entry["asks_24h"] += 1
            entry["running"] += a in running
            entry["last_ask_at"] = max(entry["last_ask_at"] or 0.0, a["started_at"])
    return {"asks": asks, "leads": list(leads.values()),
            "counts": {"running": len(running), "overdue": sum(a["state"] == "overdue" for a in running),
                       "by_peer": dict(sorted(by_peer.items())),
                       "leads": len({a["lead"]["id"] for a in running if a["lead"]})},
            "sample_size": len(asks), "truncated": False, "scopes_total": len(asks), "superseded_omitted": 0,
            "reason": None, "leads_read": {"state": "read", "unreadable": 0, "not_read": 0}}


@pytest.fixture
def frame() -> dict[str, Any]:
    asks = [ask(name="review-api", peer="cx", profile="cx.deepthink", lead=("QA", "cc", "9f9f9f9f"), elapsed=960,
                ask_line="Review phase four of the interface and every pin it moves"),
            ask(name="activity-374-cc", profile="cc.fable", elapsed=300,
                ask_line="ASSESSMENT (read-only ask in the repository at v0.24.15)"),
            ask(elapsed=41),
            ask("empty", peer="ag", profile="ag.standard", name="denied-postinstall", age=180, exact=True,
                ask_line=None, note="denied: command"),
            ask("ok", peer="ag", profile="ag.effort", name="rank-374-r1/ag", age=120, exact=True,
                reply_line="VERDICT: ALL CLOSED (C1-C5 100)"),
            ask("ok", profile="cc.fable", name="shipped15-cc2", age=1980, exact=True, reply_line="VERDICT: SHIPPED OK")]
    observations = [pool("ag", "3P-5H", .50), pool("ag", "3P-7D", .01, pace=71), pool("ag", "A-7D", .79, pace=14),
                    pool("ag", "G-5H", .40), pool("ag", "G-7D", .97, pace=-4), pool("cc", "C-5H", .90),
                    pool("cc", "C-7D", .63, pace=-20), pool("cc", "F-7D", .57, pace=-14),
                    pool("cx", "X-5H", 0.0, reset=3600), pool("cx", "X-7D", .42, fast=True, pace=31)]
    profiles = [{"profile": name, "fields": {"pools": {"value": pools}}} for name, pools in (
        ("ag.standard", ["G-5H", "G-7D"]), ("ag.probe", ["A-7D"]), ("ag.deepthink", ["3P-5H", "3P-7D"]),
        ("cc.effort", ["C-5H", "C-7D"]), ("cc.fable", ["F-7D"]), ("cx.effort", ["X-5H", "X-7D"]))]
    return {"schema_version": "2.0", "status": "OK", "read_at": NOW,
            "selected_groups": ["activity", "peers", "capacity"],
            "store_selection": {"path": "/w/.peerhub/core.db", "source": "env"},
            "configured_profiles": profiles,
            "groups": {"activity": {"status": "OK", "data": activity_data(asks)},
                       "peers": {"status": "OK", "data": {"peers": [{"peer_id": p} for p in ("ag", "cc", "cx")]}},
                       "capacity": {"status": "OK", "data": {"observations": observations, "accounts": [
                           {"peer_id": "cc", "plan": "max", "plan_status": "reported", "logged_in": True,
                            "state": "MEASURED", "age_seconds": 30}]}}},
            "errors": {}, "alert_sources": dict(SOURCES_READ), "alerts": [],
            "min_quota": {"pool": "ag 3P-7D", "left_pct": 1, "state": "low"}}




def alert_pane(frame, *, view="plain", unicode=False, width=120):
    rows = document_rows(frame, width=width, view=view, unicode=unicode)
    return rows[0].details


def lines_of(screen: str) -> list[str]:
    return screen.splitlines()


def section(lines: list[str], head: str) -> list[str]:
    start = next(i for i, line in enumerate(lines) if line.startswith(head))
    end = next((i for i in range(start + 1, len(lines))
                if lines[i].removeprefix("-- ").startswith((*FRAME_HEADS, f"{GUIDE_TEXT}: "))), len(lines))
    return lines[start:end]


@pytest.mark.parametrize("width", [100, 80])
@pytest.mark.parametrize("unicode_mode", [True, False])
def test_compact_frame_order_and_width_with_korean_text(frame, width, unicode_mode):
    frame["groups"]["activity"]["data"]["asks"][1]["ask_line"] = "평가 요청: 저장소의 활동 화면을 읽기 전용으로 검토해 주세요 그리고 결과를"
    frame["groups"]["activity"]["data"]["asks"][4]["reply_line"] = "결론: 모두 닫힘 (C1-C5 100)"
    screen = render_grouped_frame(frame, view="plain", unicode=unicode_mode, width=width, text_encoding="utf-8")
    lines = lines_of(screen)
    assert all(field in lines[0] for field in ("PeerHub", "3 running", "23:46Z", "0 alerts"))
    assert lines[1] == "DB env ok"
    heads = [line.split()[0] for line in lines if line.startswith(FRAME_HEADS)]
    assert heads == [head for head in FRAME_HEADS if head != FRAME_SECTIONS["decide"]]  # no decision in this payload
    assert any(line.startswith("POOLS 10 ") for line in lines) and "RUNNING 3 | cc 2 cx 1" in lines
    assert all(cell_width(line) <= width - 1 for line in lines), screen
    korean = next(line for line in lines if "activity-374-cc" in line or "평가" in line or "?? ??" in line)
    assert korean.startswith(" ") and "cc.fable" in korean
    # A5: the plain view keeps the Korean text (the output encoding can encode it); its cut mark is `~`
    assert "평가 요청" in korean and ("…" if unicode_mode else "~") in korean
    assert "결론: 모두 닫힘" not in screen  # the RECENT fold is closed
    if not unicode_mode:
        decoration = "".join(line for line in lines if "평가" not in line and "결론" not in line)
        assert decoration.isascii()  # the frame's own decoration stays ASCII
    for gone in ("ok enough", "PACE=", "BAR=", "PEERS", "ACCOUNTS", "facts ", "delivery", "Columns omitted",
                 "Legend:", "[####", "[████", "AGE", "PROFILES"):
        assert gone not in screen, gone


def test_plain_view_without_a_known_encoding_is_ascii(frame):
    frame["groups"]["activity"]["data"]["asks"][1]["ask_line"] = "평가 요청 …"
    screen = render_grouped_frame(frame, view="plain", unicode=False, width=100)
    assert screen.isascii() and "?? ?? ~" in screen  # the read model's cut mark becomes `~`, not `?`


@pytest.mark.parametrize("encoding,text,expected", [
    ("utf-8", "Ω±§ 한글 カナ 漢字 abc", "??? 한글 カナ 漢字 abc"),     # East Asian width Ambiguous becomes `?`
    ("cp949", "요청 😀 끝", "요청 ? 끝"),                             # cp949 cannot encode the emoji
    ("utf-8", "요청 😀 끝", "요청 😀 끝"),                           # a wide emoji that UTF-8 encodes stays
    ("ascii", "요청 abc", "?? abc"),                                 # an ASCII stdout keeps ASCII only
    ("utf-8", "é cafe​!", "e? cafe?!"),                   # combining and zero-width characters
    ("utf-8", "ก่า が", "ก่า が"),  # K2: Thai tone mark, Kana voicing
    ("utf-8", "\U0001f469‍\U0001f4bb ok", "\U0001f469‍\U0001f4bb ok"),  # K2: a ZWJ emoji pair keeps its joiner
])
@pytest.mark.parametrize("width", [100, 80])
def test_plain_view_keeps_encodable_non_ambiguous_text(frame, encoding, text, expected, width):
    frame["groups"]["activity"]["data"]["asks"][0]["ask_line"] = text
    screen = render_grouped_frame(frame, view="plain", unicode=False, width=width, text_encoding=encoding)
    row = next(line for line in lines_of(screen) if "review-api" in line)
    # a kept zero-width character never pushes a line over the width
    assert expected in row and all(cell_width(line) <= width - 1 for line in lines_of(screen))
    screen.encode(encoding)  # the frame can be written to that stream


def test_plain_expand_keeps_korean_and_fits_after_replacement(frame):
    asks = frame["groups"]["activity"]["data"]["asks"]
    asks[0].update(ask_line_long="검토 요청 " * 30 + "​" * 40, name="이름-1")
    frame["alerts"] = [{"code": "a1", "kind": "empty", "subject": "ag.standard 거부됨", "age_s": 60.0, "severity": "high"}]
    lines = lines_of(render_grouped_frame(frame, view="plain", unicode=False, width=80, expand=True,
                                          text_encoding="utf-8"))
    assert "ATTN 1" in lines[0]
    assert any("ask: 검토 요청" in line for line in lines) and any("name 이름-1" in line for line in lines)
    assert "empty: ag.standard 거부됨 | age 1m | high | a1" in lines
    assert all(cell_width(line) <= 79 for line in lines), [line for line in lines if cell_width(line) > 79]


def test_monitor_passes_the_output_encoding_as_the_text_capability(monkeypatch):
    import io
    import sys
    from peerhub.cli import monitor

    seen: dict[str, object] = {}
    monkeypatch.setattr("peerhub.cli.monitor_view.render_grouped_frame",
                        lambda payload, **kw: seen.update(kw) or "")
    monkeypatch.setattr(sys, "stdout", io.TextIOWrapper(io.BytesIO(), encoding="cp949"))
    monitor._render_human_frame({"store_selection": {}, "groups": {}}, view="plain", width=100, height=None, color=False)
    assert seen["unicode"] is False and seen["text_encoding"] == "cp949"


def test_running_rows_order_cells_and_name_last(frame):
    lines = lines_of(render_grouped_frame(frame, view="plain", unicode=False, width=100))
    running = section(lines, "RUNNING")
    assert len(running) == 4  # the header and three rows; no flag column when no row has a flag
    first = running[1].split()
    assert first[:4] == ["-", "16m", "cx.deepthink", "QA"] and first[-1] == "review-api"
    assert "Review phase four" in running[1]
    assert running[3].split()[:3] == ["-", "41s", "cc.effort"] and running[3].endswith("rank-374-r1/cc")


@pytest.mark.parametrize("alive,state,flag", [(False, "run", "!gone"), (None, "run", "?"), (True, "overdue", "!overdue")])
def test_flag_column_appears_only_when_a_row_has_a_flag(frame, alive, state, flag):
    row = frame["groups"]["activity"]["data"]["asks"][2]
    row.update(alive=alive, state=state)
    lines = lines_of(render_grouped_frame(frame, view="plain", unicode=False, width=100))
    running = section(lines, "RUNNING")
    flagged = next(line for line in running if line.endswith("rank-374-r1/cc"))
    assert flagged.split()[0] == flag
    plain = next(line for line in running[1:] if line.endswith("review-api"))  # overdue rows come first (D1)
    assert plain[:1 + len(flag)].strip() == "" and plain.split()[:2] == ["-", "16m"]  # an empty flag cell, not a shifted row
    columns = {line.index("cc.") if "cc." in line else line.index("cx.") for line in running[1:]}
    assert len(columns) == 1  # the flag column aligns every row


def test_running_zero_is_printed_and_recent_is_omitted_without_ended_asks(frame):
    frame["groups"]["activity"]["data"] = activity_data([])
    frame["min_quota"] = None
    lines = lines_of(render_grouped_frame(frame, view="plain", unicode=False, width=100))
    assert "0 running" in lines[0] and "0 alerts" in lines[0]
    assert "RUNNING 0" in lines
    assert not any(line.startswith("RECENT") for line in lines)


def test_running_caps_at_five_rows_with_the_total_before_the_cap(frame):
    asks = [ask(name=f"task-{i}", elapsed=100 - i, peer="cc" if i % 2 else "cx", profile=None) for i in range(7)]
    frame["groups"]["activity"]["data"] = activity_data(asks)
    lines = lines_of(render_grouped_frame(frame, view="plain", unicode=False, width=100))
    running = section(lines, "RUNNING")
    assert running[0] == "RUNNING 7 | cc 3 cx 4"
    assert len(running) == 7 and running[-1] == "+2 more (--expand)"
    assert "cx" in running[1].split()  # the peer stands in for an unknown profile


def test_recent_shows_two_rows_state_age_and_note_without_reply(frame):
    data = frame["groups"]["activity"]["data"]
    data["asks"][3].update(ended_exact=False, age_s=None)
    lines = [row.text for row in document_rows(frame, view="plain", unicode=False, width=100, folds={"recent": True})]
    recent = section(lines, "RECENT")
    assert recent[0] == "RECENT 3 (3 running)"
    assert len(recent) == 4  # #412: newest first, up to five rows
    assert recent[1].split()[:3] == ["ok", "2m", "ag.effort"] and '"VERDICT: ALL CLOSED' in recent[1]
    assert recent[2].split()[:3] == ["empty", "?", "ag.standard"]
    assert recent[2].endswith("(denied: command)") and "denied-postinstall" in recent[2]
    assert recent[3].split()[:3] == ["ok", "33m", "cc.fable"]


def test_an_overdue_row_past_the_alert_window_is_an_ended_row(frame):
    # The read model ends an overdue row 30 minutes after its lease expired (ended_at set): RECENT, not RUNNING.
    asks = frame["groups"]["activity"]["data"]["asks"]
    late = ask("overdue", name="late-one", elapsed=4000.0, lease=-2000.0)
    late.update(ended_at=NOW - 200.0, ended_exact=False)
    frame["groups"]["activity"]["data"] = activity_data([*asks, late])
    frame["groups"]["activity"]["data"]["counts"]["running"] = 3  # what the read model counts
    lines = lines_of(render_grouped_frame(frame, view="plain", unicode=False, width=100))
    assert not any("late-one" in line for line in section(lines, "RUNNING"))
    assert section(lines, "RECENT")[0] == "RECENT 4 (3 running)"


def test_request_line_is_at_most_60_characters(frame):
    frame["groups"]["activity"]["data"]["asks"][0]["ask_line"] = "x" * 200
    lines = lines_of(render_grouped_frame(frame, view="plain", unicode=False, width=100))
    row = next(line for line in lines if "review-api" in line)
    assert max(len(word) for word in row.split()) <= 60


@pytest.mark.parametrize("width", [40, 52, 60])
def test_narrow_activity_rows_drop_columns_from_the_right(frame, width):
    lines = lines_of(render_grouped_frame(frame, view="plain", unicode=False, width=width))
    running = section(lines, "RUNNING")
    assert all(cell_width(line) <= width - 1 for line in running)
    assert all(line.split()[1] in {"16m", "5m", "41s"} for line in running[1:])
    assert "~" not in "".join(line.split()[1] for line in running[1:])


@pytest.mark.parametrize("kind,subject,age,expected", [
    ("store", "activity: OperationalError", None, "store: activity: OperationalError"),
    ("gone", "cc.effort rank-374-r1/cc", 41.0, "gone: cc.effort rank-374-r1/cc 41s"),
    ("overdue", "cx.deepthink review-api", 300.0, "overdue: cx.deepthink review-api 5m"),
    ("empty", "ag.standard denied-postinstall", 180.0, "empty: ag.standard denied-postinstall 3m"),
    ("error", "ag.effort a/b", 60.0, "error: ag.effort a/b 1m"),
    ("unsure", "cx.effort c", None, "unsure: cx.effort c"),
    ("login", "cx", None, "login: cx"),
    ("token_expired", "cc", 7200.0, "token_expired: cc 2h00m"),
    ("pool_out", "cx X-5H", None, "pool_out: cx X-5H"),
    ("token_expiring", "cc", None, "token_expiring: cc"),
    ("facts", "ag: version_drift", None, "facts: ag: version_drift"),
])
def test_every_alert_kind_is_named_in_the_pane(frame, kind, subject, age, expected):
    frame["alerts"] = [{"code": "a1", "kind": kind, "subject": subject, "age_s": age, "severity": "high"}]
    pane = alert_pane(frame)
    label = expected.rsplit(" ", 1)[0] if age is not None else expected
    duration = expected.rsplit(" ", 1)[-1] if age is not None else "-"
    assert pane[1] == f"{label} | age {duration} | high | a1"


def test_attn_count_and_pane_order(frame):
    frame["alerts"] = [{"code": "a2", "kind": "gone", "subject": "cc.effort rank-374-r1/cc", "age_s": 41.0, "severity": "high"},
                       {"code": "a1", "kind": "empty", "subject": "ag.standard denied-postinstall", "age_s": 180.0,
                        "severity": "high"},
                       {"code": "a3", "kind": "pool_out", "subject": "cx X-5H", "age_s": None, "severity": "high"}]
    line = lines_of(render_grouped_frame(frame, view="plain", unicode=False, width=100))[0]
    assert "ATTN 3" in line
    details = alert_pane(frame)
    assert [line.split(":", 1)[0] for line in details[1:]] == ["gone", "empty", "pool_out"]


def test_agy_token_stop_is_one_more_alert_before_the_low_ones(frame):
    frame["refresh_state"] = "STOPPED · AGY TOKEN USE"
    frame["alerts"] = [{"code": "a5", "kind": "token_expiring", "subject": "cc", "age_s": None, "severity": "low"}]
    lines = lines_of(render_grouped_frame(frame, view="plain", unicode=False, width=100))
    assert "ATTN 2" in lines[0]
    assert alert_pane(frame)[1].startswith("agy stop: next: --allow-agy-token-use")
    assert "STOPPED" in lines[1]
    assert sum("--allow-agy-token-use" in line for line in lines[1:]) == 1


@pytest.mark.parametrize("sources", [
    {"activity": "not_selected"},
    {"activity": "error"},
    {"activity": "truncated"},
    {"capacity": "not_selected", "accounts": "not_selected", "facts": "not_selected"},
    {"activity": "not_selected", "accounts": "truncated"},
    {"activity": "not_selected", "capacity": "stale"},
    {"capacity": "unknown"},
    {"activity": "not_selected", "capacity": "unknown"},
    {"capacity": "unknown", "accounts": "truncated"},
])
def test_ok_needs_every_alert_source_read(frame, sources):
    frame["alert_sources"].update(sources)
    frame["groups"].pop("activity")
    frame["selected_groups"] = ["capacity"]
    line = lines_of(render_grouped_frame(frame, view="plain", unicode=False, width=100))[0]
    assert "0 alerts?" in line
    assert sum(row.startswith("source ") for row in alert_pane(frame)) == len(sources)


@pytest.mark.parametrize("sources,head", [({}, "ATTN 1 |"), ({"activity": "not_selected"}, "ATTN 1? |"),
                                          ({"capacity": "stale"}, "ATTN 1? |"), ({"accounts": "error"}, "ATTN 1? |"),
                                          ({"capacity": "unknown"}, "ATTN 1? |")])
def test_attn_carries_a_question_mark_when_a_source_was_not_read(frame, sources, head):
    # The header marks incomplete alert coverage. The pane identifies the affected sources.
    frame["alert_sources"].update(sources)
    frame["alerts"] = [{"code": "a3", "kind": "pool_out", "subject": "cx X-5H", "age_s": None, "severity": "high"}]
    title = lines_of(render_grouped_frame(frame, view="plain", unicode=False, width=100))[0]
    assert title.endswith(f'{head.removesuffix(" |")} (--expand)')
    alerts = alert_pane(frame)[1:]
    reasons = {"not_selected": "not selected", "stale": "stale", "error": "read failed",
               "unknown": "unknown (no 7-day pool has a number)"}
    assert alerts[0].startswith("pool_out: cx X-5H")
    assert alerts[1:] == tuple(f"source {key}: {reasons[value]}" for key, value in sources.items())


def test_expand_lists_unread_sources_without_alerts(frame):
    frame["alert_sources"].update(activity="not_selected")
    expanded = render_grouped_frame(frame, view="plain", unicode=False, width=120, expand=True)
    assert "0 alerts?" in expanded.splitlines()[0]
    assert "ATTN details" not in expanded and "source activity: not selected" in alert_pane(frame)


@pytest.mark.parametrize("view,unicode_mode,sep", [("plain", False, " | "), ("rich", True, " · ")])
def test_unknown_quota_marks_the_alert_count_and_discloses_coverage(frame, view, unicode_mode, sep):
    frame["alert_sources"]["capacity"] = "unknown"
    compact = render_grouped_frame(frame, view=view, unicode=unicode_mode, width=100)
    assert f"3 running{sep}" in compact.splitlines()[0] and "0 alerts?" in compact.splitlines()[0]
    pane = [line.strip() for line in alert_pane(frame, view=view, unicode=unicode_mode)]
    assert "source capacity: unknown (no 7-day pool has a number)" in pane
    assert not any(line.startswith(("source accounts", "source facts", "source activity")) for line in pane)


def test_expand_says_alerts_were_not_read_when_the_frame_has_no_alert_sources(frame):
    # the SchemaVersionError payload of monitor.py carries no alert_sources: line 1 and --expand agree
    frame.pop("alert_sources")
    expanded = render_grouped_frame(frame, view="plain", unicode=False, width=120, expand=True)
    assert "0 alerts?" in expanded.splitlines()[0] and "source alerts: not read" in alert_pane(frame)


@pytest.mark.parametrize("reasons", [{"capacity": "no quota evidence"}, "garbage", None, {"capacity": 7}])
def test_expand_prints_the_read_model_reason_of_a_source_that_was_not_read(frame, reasons):
    # lane B fix 5: a store that never had a quota refresh reports `no_evidence` with a reason for capacity
    frame["alert_sources"] = {"activity": "read", "capacity": "no_evidence", "accounts": "no_evidence",
                              "facts": "no_evidence", **({"reasons": reasons} if reasons is not None else {})}
    lines = alert_pane(frame)
    with_reason = reasons == {"capacity": "no quota evidence"}
    assert ("source capacity: no quota evidence" if with_reason else "source capacity: not read") in lines
    assert "source accounts: not read" in lines and "source facts: not read" in lines


def test_missing_alert_sources_never_claim_ok(frame):
    frame.pop("alert_sources")
    assert "0 alerts?" in lines_of(render_grouped_frame(frame, view="plain", unicode=False, width=100))[0]


def test_pools_cap_keeps_whole_families_and_columns(frame):
    # 0.29.2: FAMILY claims width only after the 24-cell bar (from 110 columns here)
    lines = lines_of(render_grouped_frame(frame, view="plain", unicode=False, width=120))
    pools = section(lines, "POOLS")
    assert pools[0].replace("[?]", "").split() == ["POOLS", "10", "STATE", "LEFT", "PACE(pp)", POOL_MARGIN_COLUMN, "EXH/RESET", "FAMILY", *POOLS_USE_FIRST_HINT.split()]  # G4
    rows = {re.search(r"\b((?:3P|[A-Z])-\d+[HD])\b", line)[1]: line for line in pools[1:] if line.startswith(" ")}
    assert {"low", format_left_percent(0.01) + "!", "+71.00!"} <= set(rows["3P-7D"].split()) and "claude-via-ag" in rows["3P-7D"]
    for parent, child in (("C-7D", "C-5H"), ("G-7D", "G-5H"), ("3P-7D", "3P-5H")):
        assert rows[child].lstrip().startswith(f"`- {child}")
        assert pools.index(rows[child]) == pools.index(rows[parent]) + 1
    assert "X-7D" in rows and "X-5H" in rows  # POOLS is open: no cap folds the last family (owner 2026-12-12)
    assert "" not in pools and not any(line.startswith("+") and " pools" in line for line in pools)
    header = pools[0]
    assert header.index("STATE") < header.index("LEFT") < header.index("PACE(pp)") < header.index("EXH/RESET")


@pytest.mark.parametrize("child,other", [
    (0.05, .03),
    (0.0, 0.0),
])
def test_a_five_hour_child_stays_under_its_weekly_pool_when_low_or_out(frame, child, other):
    frame["groups"]["capacity"]["data"]["observations"] = [
        pool("ag", "G-7D", .50), pool("ag", "G-5H", child), pool("cc", "C-7D", other)]
    pools = section(lines_of(render_grouped_frame(frame, view="plain", unicode=False, width=100)), "POOLS")
    assert [re.search(r"\b((?:3P|[A-Z])-\d+[HD])\b", line)[1] for line in pools[1:] if line.startswith(" ")] == ["G-7D", "G-5H", "C-7D"]


def test_pools_past_eight_rows_stay_open_in_the_pipe(frame):
    # owner 2026-12-12: the eight-row cap no longer folds POOLS; the 24-line pipe gives the other blocks back first
    observations = frame["groups"]["capacity"]["data"]["observations"]
    observations.extend(pool("zz", f"F-{i}D", .5) for i in (1, 2, 3))
    lines = lines_of(render_grouped_frame(frame, view="plain", unicode=False, width=100))
    pools = section(lines, "POOLS")
    assert pools[0].startswith("POOLS 13 ") and sum(row.startswith(" ") for row in pools) == 13
    assert not any(line.startswith("+") and " pools" in line for line in pools) and POOL_LEGEND not in " ".join(pools)


def test_group_capacity_prints_header_and_pools(frame):
    frame["selected_groups"] = ["capacity"]
    frame["groups"].pop("activity")
    frame["alert_sources"]["activity"] = "not_selected"
    lines = lines_of(render_grouped_frame(frame, view="plain", unicode=False, width=100))
    assert "0 alerts?" in lines[0]
    assert lines[1].startswith("DB env")
    assert lines[2].startswith("POOLS 10")
    assert POOL_LEGEND not in " ".join(lines)
    assert not any(line.startswith(("RUNNING", "RECENT")) for line in lines)


def test_activity_read_error_is_disclosed_in_the_running_header(frame):
    frame["groups"]["activity"] = {"status": "ERROR", "data": None}
    frame["alert_sources"]["activity"] = "error"
    frame["alerts"] = [{"code": "a6", "kind": "store", "subject": "activity: OperationalError", "age_s": None,
                        "severity": "high"}]
    lines = lines_of(render_grouped_frame(frame, view="plain", unicode=False, width=100))
    assert "ATTN 1?" in lines[0]  # A7: activity not read
    assert "RUNNING ? | activity read failed" in lines


def test_expand_lists_every_field_of_asks_leads_and_alerts(frame):
    asks = frame["groups"]["activity"]["data"]["asks"]
    asks[0].update(alive=None, alive_reason="other host", tokens={"input": 1200, "output": 300})
    asks[3].update(reasons=["caller unreadable"])
    asks.append(ask("unsure", name="old-one", superseded=True, note="superseded", age=4000, exact=True))
    frame["groups"]["activity"]["data"] = activity_data(asks)
    frame["alerts"] = [{"code": "a1", "kind": "empty", "subject": "ag.standard denied-postinstall", "age_s": 180.0,
                        "severity": "high"},
                       {"code": "a6", "kind": "facts", "subject": "ag: version_drift", "age_s": None, "severity": "low"}]
    screen = render_grouped_frame(frame, view="plain", unicode=False, width=120, expand=True)
    flat = " ".join(screen.split())
    lines = lines_of(screen)
    assert "ATTN 2" in lines[0]
    assert lines[1].startswith("DB env")
    order = [next(i for i, line in enumerate(lines) if line.removeprefix("-- ").startswith(heading))
             for heading in FRAME_HEADS if heading != FRAME_SECTIONS["decide"]]
    assert order == sorted(order) and "ACTIVITY [" not in screen
    for text in ("empty: ag.standard denied-postinstall | age 3m | high | a1", "facts: ag: version_drift | age - | low | a6",
                 "flag ? (other host)", "state run", "elapsed 16m", "started 2026-11-14 23:30:40Z", "lease left 10m",
                 "profile cx.deepthink", "model model-x", "effort high", "lead QA (cc 9f9f9f9f)", "name review-api",
                 "stream peer:cx:review-api", "tokens in 1,200 out 300",
                 "ask: Review phase four of the interface and every pin it moves (long)",
                 # #412: an ended ask is two lines (the note stands in for a missing reply); the superseded ones are counted
                 "(denied: command)", "RECENT 3 (3 running) | superseded 1",
                 "reply \"VERDICT: ALL CLOSED (C1-C5 100) (long)\"",
                 "LEADS 2"):
        assert text in flat, text
    # #376: the lead line is longer than the width and wraps between whole fields, so compare without separators
    assert ("QA cc 9f9f9f9f no session found (ended, or its Claude folder is not in PEERHUB_LEAD_DIRS) running 1"
            " asks 24h 1 last ask 2026-11-14 23:30:40Z") in flat.replace(" | ", " ")
    assert "RUNNING 3 | cc 2 cx 1" in flat and "RECENT 3" in flat
    assert all(cell_width(line) <= 119 for line in lines)


def test_expand_without_alerts_prints_no_alerts_section_and_keeps_existing_groups(frame):
    screen = render_grouped_frame(frame, view="plain", unicode=False, width=120, expand=True)
    assert "0 alerts" in screen.splitlines()[0] and "ATTN details" not in screen
    assert "PEERS [" in screen and "ACCOUNTS" in screen


def test_bounded_expand_keeps_the_verdict_first_and_the_height(frame):
    for height in range(3, 40):
        screen = render_grouped_frame(deepcopy(frame), view="plain", unicode=False, width=100, height=height, expand=True)
        lines = lines_of(screen)
        assert "3 running" in lines[0] and len(lines) < height, (height, screen)
        assert all(cell_width(line) < 100 for line in lines)
