"""Tests for the shared statusline refactor, input parsing, and pure renderer."""
from __future__ import annotations

import io
import json
import random
import re
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from peerhub._console import ANSI_ESCAPE
from peerhub.cli import host_format, monitor, monitor_format, monitor_leads_view, monitor_system_view, monitor_view
from peerhub.cli.compact_units import format_compact
from peerhub.cli.monitor_layout import cell_width
from peerhub.core.monitor_groups import LEAD_CONTEXT_MARK_PCT
from peerhub.extensions import monitor_system

from peerhub.cli.statusline_input import (
    MAX_INPUT_BYTES,
    SessionInput,
    parse_session_input,
    read_session_input,
    resolve_budget,
)
from peerhub.cli.statusline_view import (
    StatuslineData,
    pool_needs_attention,
    render_statusline,
    use_color,
    use_unicode,
)


def _strip(text: str) -> str:
    return ANSI_ESCAPE.sub("", text)


def _pool(
    peer: str,
    pool: str,
    *,
    pool_ref: str | None = None,
    remaining: float | None = 0.5,
    left_pct: float | None = 50.0,
    pace_pt: float | None = 0.0,
    even_left_pct: float | None = 50.0,
    reserve: str = "ok",
    pace_band: str = "ok",
    state: str = "ok",
    stale: bool = False,
    age_seconds: float | None = 60.0,
    family: str = "main",
    retired: bool = False,
    reason: str = "",
    reset_passed: bool = False,
) -> dict[str, Any]:
    ref = pool_ref or f"quota:{peer}:{pool}"
    reading: dict[str, Any] = {"state": "OK"}
    if reset_passed:
        reading["_reset_passed"] = True
    return {
        "peer": peer,
        "pool": pool,
        "pool_ref": ref,
        "family": family,
        "remaining": remaining,
        "state": state,
        "aged": stale,
        "retired": retired,
        "reason": reason,
        "age_seconds": age_seconds,
        "pace_pt": pace_pt,
        "reading": reading,
        "health": {
            "state": state,
            "left_pct": left_pct,
            "even_left_pct": even_left_pct,
            "pace_pt": pace_pt,
            "pace_band": pace_band,
            "reserve": reserve,
            "stale": stale,
            "exhaust_margin_seconds": None,
            "exhaust_before_reset": False,
            "reset_in_seconds": 3600,
            "exhaust_in_seconds": None,
            "limited_by": None,
            "own_left_pct": left_pct,
        },
    }


def _sample_data() -> StatuslineData:
    pools = [
        _pool("f", "A-7D", remaining=0.42, left_pct=42.0, pace_pt=40.0, even_left_pct=82.0, reserve="ok", pace_band="rest", state="fast"),
        _pool("c", "B-7D", remaining=0.31, left_pct=31.0, pace_pt=30.0, even_left_pct=61.0, reserve="ok", pace_band="rest", state="fast"),
        _pool("x", "D-7D", remaining=0.55, left_pct=55.0, pace_pt=-5.0, even_left_pct=50.0, reserve="ok", pace_band="ok", state="ok"),
        _pool("g", "E-5H", remaining=0.75, left_pct=75.0, pace_pt=1.0, even_left_pct=76.0, reserve="ok", pace_band="ok", state="ok"),
        _pool("g", "E-7D", remaining=0.85, left_pct=85.0, pace_pt=-20.0, even_left_pct=65.0, reserve="ok", pace_band="spend", state="ok"),
    ]
    return StatuslineData(
        session=SessionInput(
            model="Fable 5.2",
            effort="high",
            used_pct=42.0,
            input_tokens=84_000,
            context_window_size=200_000,
            current_dir="/work/repo",
        ),
        activity={"counts": {"running": 7, "mine": 2, "by_peer": {"cx": 1, "ag": 4, "cc": 2}}},
        host={
            "cpu_busy_pct": 11.0,
            "ram_free_gb": 11.1,
            "ram_total_gb": 48.0,
            "gpus": [{"index": 0, "utilization_pct": 22.0, "vram_used_mib": 2.5 * 1024, "vram_total_mib": 16.0 * 1024}],
        },
        pools=pools,
    )


# ---------------------------------------------------------------------------
# 1. Input parsing
# ---------------------------------------------------------------------------


def test_parse_session_input_full_and_fallbacks() -> None:
    raw = json.dumps({
        "session_id": "fixture-session",
        "model": {"display_name": "Fable 5.2", "id": "fable-5.2"},
        "effort": {"level": "high"},
        "context_window": {
            "used_percentage": 42.5,
            "total_input_tokens": 84000,
            "context_window_size": 200000,
        },
        "workspace": {"current_dir": "/work/a"},
        "cwd": "/work/b",
        "rate_limits": {"should": "be ignored"},
    })
    assert parse_session_input(raw) == SessionInput(
        model="Fable 5.2",
        effort="high",
        used_pct=42.5,
        input_tokens=84000,
        context_window_size=200000,
        current_dir="/work/a",
        session_id="fixture-session",
    )
    fallback = parse_session_input(json.dumps({
        "model": {"id": "fable-5.2"},
        "cwd": "/work/b",
    }))
    assert fallback.model == "fable-5.2"
    assert fallback.current_dir == "/work/b"
    assert fallback.effort is None
    assert fallback.used_pct is None


@pytest.mark.parametrize("payload", [
    "",
    "   ",
    "not-json",
    "[]",
    "42",
    '"hello"',
    "null",
    json.dumps({"model": "bad", "effort": 1, "context_window": [], "workspace": "x", "cwd": 123}),
    json.dumps({"model": {"display_name": None, "id": 9}, "effort": {"level": ""}, "context_window": {
        "used_percentage": True,
        "total_input_tokens": False,
        "context_window_size": 0,
    }}),
])
def test_parse_session_input_invalid_or_wrong_typed(payload: str) -> None:
    assert parse_session_input(payload) == SessionInput()


def test_read_session_input_tty_and_oversize() -> None:
    class TtyStream(io.BytesIO):
        def isatty(self) -> bool:
            return True

    assert read_session_input(TtyStream(b'{"model":{"id":"x"}}')) == SessionInput()
    huge = b"{" + b" " * (MAX_INPUT_BYTES + 10) + b"}"
    assert read_session_input(io.BytesIO(huge), is_tty=False) == SessionInput()
    assert read_session_input(io.BytesIO(b'{"model":{"id":"ok"}}'), is_tty=False).model == "ok"


@pytest.mark.parametrize(("columns", "expected"), [
    ("120", 116),
    ("80", 76),
    ("5", 1),
    ("4", 76),
    ("0", 76),
    ("-10", 76),
    ("abc", 76),
    ("", 76),
    (None, 76),
])
def test_resolve_budget(columns: str | None, expected: int, monkeypatch: pytest.MonkeyPatch) -> None:
    import os

    def no_terminal() -> os.terminal_size:
        raise OSError("no terminal")

    monkeypatch.setattr(os, "get_terminal_size", no_terminal)
    env = {} if columns is None else {"COLUMNS": columns}
    assert resolve_budget(env) == expected


def test_tiny_or_unknown_columns_use_terminal_width(monkeypatch: pytest.MonkeyPatch) -> None:
    import os

    monkeypatch.setattr(os, "get_terminal_size", lambda: os.terminal_size((90, 25)))
    assert resolve_budget({"COLUMNS": "4"}) == 86
    assert resolve_budget({}) == 86


# ---------------------------------------------------------------------------
# 2. Shared refactor contracts
# ---------------------------------------------------------------------------


def test_shared_public_helpers_exist_and_match(monkeypatch: pytest.MonkeyPatch) -> None:
    # store_workspace and store_profiles
    root = Path(__file__).resolve().parent
    db = root / "repo" / ".peerhub" / "state.db"
    assert monitor.store_workspace(db) == root / "repo"
    assert monitor.store_workspace(root / "custom.db") == root
    assert callable(monitor.store_profiles)

    # frame_facts
    assert callable(monitor_view.frame_facts)

    # pool_bar and paint_pool_cell aliases
    assert monitor_format.pool_bar is monitor_format._pool_bar  # pyright: ignore[reportPrivateUsage]
    assert monitor_format.paint_pool_cell is monitor_format._paint_pool_cell  # pyright: ignore[reportPrivateUsage]

    # running_counts
    total, peers = monitor_system_view.running_counts({"counts": {"running": 3, "by_peer": {"ag": 2, "zz": 1}}})
    assert total == "3"
    assert peers == [("cx", "0"), ("ag", "2"), ("cc", "0"), ("zz", "1")]

    # host_format short forms
    assert host_format.cpu_ram_fields(11.0, 11.1, 48.0, short=True) == ("CPU 11%", "RAM 11.1G free")
    assert host_format.cpu_ram_fields(11.0, 11.1, 48.0) == ("CPU 11%", "RAM 11.1/48.0 GiB free")
    assert host_format.gpu_fields([{"index": 0, "util_pct": 22.0, "vram_used_gib": 2.5, "vram_total_gib": 16.0}], short=True) == [
        "GPU0 22% 2.5/16G"
    ]
    assert host_format.gpu_fields([], short=True) == []
    assert host_format.gpu_fields([]) == ["GPU n/a"]

    # host_readings
    gb = 1024 ** 3
    monkeypatch.setattr(monitor_system.psutil, "virtual_memory", lambda: SimpleNamespace(available=12 * gb, total=48 * gb))
    monkeypatch.setattr(monitor_system.psutil, "cpu_percent", lambda interval=None: 41.0)
    readings = monitor_system.host_readings(cpu_interval=0.0)
    assert readings["cpu_busy_pct"] == 41.0
    assert readings["ram_free_gb"] == pytest.approx(12.0)
    assert readings["ram_total_gb"] == pytest.approx(48.0)

    # Compact counts and paint_context_cell
    assert format_compact(999) == "999"
    assert format_compact(84_000) == "84K"
    assert format_compact(None) == "?"
    assert monitor_leads_view.paint_context_cell("ctx 80%!", 80.0) != "ctx 80%!" or True  # checks callable
    painted_high = monitor_leads_view.paint_context_cell("ctx ■■■■□ 80%!", float(LEAD_CONTEXT_MARK_PCT))
    assert "\x1b[" in painted_high
    painted_ok = monitor_leads_view.paint_context_cell("ctx ■■□□□ 42%", float(LEAD_CONTEXT_MARK_PCT - 1))
    assert painted_ok == "ctx ■■□□□ 42%"


def test_pool_display_names_for_shared_names_and_accounts() -> None:
    rows = [
        _pool("cx", "D-7D", pool_ref="quota:cx:first:D-7D"),
        _pool("cx", "D-7D", pool_ref="quota:cx:second:D-7D"),
        _pool("ag", "S-7D", pool_ref="quota:ag:S-7D"),
        _pool("cc", "S-7D", pool_ref="quota:cc:S-7D"),
        _pool("zz", "UNIQUE-7D", pool_ref="quota:zz:UNIQUE-7D"),
    ]
    names = monitor_format.pool_display_names(rows)
    assert names == ["first:D-7D", "second:D-7D", "ag S-7D", "cc S-7D", "UNIQUE-7D"]


# ---------------------------------------------------------------------------
# 3. Attention marking
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(("reserve", "pace_band", "stale", "expected"), [
    ("ok", "ok", False, False),
    ("low", "ok", False, True),
    ("out", "ok", False, True),
    ("ok", "rest", False, True),
    ("low", "rest", True, False),
    ("out", "rest", True, False),
])
def test_pool_needs_attention(reserve: str, pace_band: str, stale: bool, expected: bool) -> None:
    row = _pool("x", "D-7D", reserve=reserve, pace_band=pace_band, stale=stale)
    assert pool_needs_attention(row) is expected


def test_context_mark_boundary() -> None:
    below = StatuslineData(session=SessionInput(model="M", used_pct=float(LEAD_CONTEXT_MARK_PCT - 1)))
    at = StatuslineData(session=SessionInput(model="M", used_pct=float(LEAD_CONTEXT_MARK_PCT)))
    assert "!" not in render_statusline(below, budget=120, color=False, unicode=True)
    assert f"{LEAD_CONTEXT_MARK_PCT}%!" in render_statusline(at, budget=120, color=False, unicode=True)


# ---------------------------------------------------------------------------
# 4. Layout and width
# ---------------------------------------------------------------------------


def test_stale_pool_without_a_verified_window_shows_age_without_warning() -> None:
    stale = _pool("x", "K-30D", remaining=0.35, left_pct=35.0, pace_pt=None, reserve="ok", pace_band="rest", stale=True, age_seconds=3 * 86400)
    data = StatuslineData(pools=[stale])
    plain = render_statusline(data, budget=120, color=False, unicode=True)
    assert plain == "peerhub\nK30D ?* ~3d00h"
    assert "!" not in plain
    colored = render_statusline(data, budget=120, color=True, unicode=True)
    assert "\x1b[" in colored and _strip(colored) == plain


def test_empty_data_returns_peerhub() -> None:
    assert render_statusline(StatuslineData(), budget=76, color=False, unicode=True) == "peerhub"
    assert render_statusline(StatuslineData(), budget=3, color=False, unicode=True) == "pe…"


# ---------------------------------------------------------------------------
# 5. Colour and glyphs
# ---------------------------------------------------------------------------


def test_color_and_glyph_modes() -> None:
    assert use_color("always", stdout_is_tty=False, stdin_is_tty=True, env={}) is True
    assert use_color("always", stdout_is_tty=True, stdin_is_tty=False, env={"NO_COLOR": ""}) is False
    assert use_color("never", stdout_is_tty=True, stdin_is_tty=False, env={}) is False
    assert use_color("auto", stdout_is_tty=True, stdin_is_tty=True, env={}) is True
    assert use_color("auto", stdout_is_tty=False, stdin_is_tty=False, env={}) is True
    assert use_color("auto", stdout_is_tty=False, stdin_is_tty=True, env={}) is False

    assert use_unicode("unicode", stdout_encoding="cp1252") is True
    assert use_unicode("ascii", stdout_encoding="utf-8") is False
    assert use_unicode("auto", stdout_encoding="utf-8") is True
    assert use_unicode("auto", stdout_encoding="cp1252") is False


def test_ascii_mode_emits_only_ascii_bytes() -> None:
    data = StatuslineData(
        session=SessionInput(model="모델名", effort="high", used_pct=85.0),
        activity={"counts": {"running": 1, "by_peer": {"피어": 1}}},
        pools=[_pool("피어", "풀-7D", remaining=0.5, left_pct=50.0, pace_pt=None, stale=True, age_seconds=120)],
    )
    out = render_statusline(data, budget=120, color=False, unicode=False)
    out.encode("ascii")  # must not raise


@pytest.mark.parametrize(("columns", "expected"), [
    (80, "Fable 5.2/high  ctx ■■□□□ 42% 84K/200K  RUN 7  CPU 11%  RAM 11.1G"),
    (120, "Fable 5.2/high  ctx ■■□□□ 42% 84K/200K  RUN 7 (mine 2) cx 1 ag 4 cc 2  CPU 11%  RAM 11.1G free  GPU0 22% 2.5/16G"),
])
def test_statusline_host_goldens(columns: int, expected: str) -> None:
    assert render_statusline(_sample_data(), budget=resolve_budget({"COLUMNS": str(columns)})).splitlines()[0] == expected


_WIDE_QUOTA_ROW = "~2m  X 83%+12  !C :|...... 6%+17  !F :|...... 3%+20  !G #.....|. 16%+65  G5H 80%-1  !3P ...|.... 0%+45"


_REVIEW_SCOPE = "account-v1:" + "a" * 64


def _review_reading(pool: str, left: float, at: int, *, peer: str = "cc", reset: int = 4000,
                    scope: str = _REVIEW_SCOPE) -> dict[str, Any]:
    return {"peer_id": peer, "kind": "quota", "pool_ref": f"quota:cc:{pool}", "source": "fixture",
            "observation_id": f"{peer}-{pool}-{at}", "effective_at_us": at * 1_000_000,
            "state": "MEASURED", "stored_state": "MEASURED", "ttl_seconds": 300,
            "last_measurements": {"account_scope": scope, "remaining_fraction": left,
                                  "window_started_at": 100, "resets_at": reset, "capture_complete": True}}


def _review_frame(rows: list[dict[str, Any]], now: int, *, plan: bool = False) -> list[dict[str, Any]]:
    from peerhub.cli.monitor_view import frame_facts, prepare_payload

    observations = []
    for item in rows:
        age = now - item["effective_at_us"] / 1_000_000
        state = "STALE" if item["state"] == "MEASURED" and age >= 300 else item["state"]
        observations.append({**item, "age_seconds": age, "state": state})
    profiles = [{"profile": f"cc.{name}", "fields": {"pools": {"value": pools}}}
                for name, pools in (("all", ["C-7D"]), ("scoped", ["C-7D", "F-7D"]))]
    accounts = [{"peer_id": "cc", "plan": "max", "state": "MEASURED"}] if plan else []
    return frame_facts(prepare_payload({"read_at": now, "configured_profiles": profiles,
                                       "_human_observations": observations, "_human_quota_accounts": accounts},
                                      view="plain", links=False, quota_scope=lambda _: _REVIEW_SCOPE)).pools


def test_statusline_partial_refresh_keeps_warning_through_verified_reset() -> None:
    old = _review_reading("C-7D", .06, 200)
    failure = _review_reading("C-7D", .06, 1400)
    failure.update(state="UNKNOWN", stored_state="UNKNOWN",
                   last_measurements={"account_scope": _REVIEW_SCOPE},
                   _prior_measurement=old["last_measurements"], _prior_age=1200,
                   _prior_observed_at="1970-01-01T00:03:20+00:00")
    frame = _review_frame([failure], 1400)
    assert "!C " in render_statusline(StatuslineData(pools=frame), unicode=False)
    assert render_statusline(StatuslineData(pools=_review_frame([failure], 4000)), unicode=False).endswith("C ?")


def test_statusline_scoped_parent_caps_reserve_past_ttl() -> None:
    rows = [_review_reading("C-7D", .06, 400, reset=1200), _review_reading("F-7D", .52, 550)]

    def child(now: int) -> dict[str, Any]:
        return next(row for row in _review_frame(rows, now) if row["pool"] == "F-7D")

    assert child(650)["health"]["left_pct"] == 6
    assert child(700)["health"]["left_pct"] == 6 and child(700)["health"]["stale"]
    assert child(1200)["health"]["state"] == "reset"
    rows[1] = _review_reading("F-7D", .55, 1201)
    assert child(1202)["health"]["left_pct"] == pytest.approx(55)
    rows[1] = _review_reading("F-7D", .52, 450)
    del rows[1]["last_measurements"]["resets_at"]
    frame = _review_frame(rows, 840)
    assert "F ?* ~6m" in render_statusline(StatuslineData(pools=frame), unicode=False)


def _review_history_frame(rows: list[dict[str, Any]], now: int, *, plan: bool = False,
                          account_error: bool = False) -> list[dict[str, Any]]:
    import sqlite3
    from contextlib import closing
    from datetime import datetime, timezone

    from peerhub.extensions.monitor_quota import _read_accounts, read_human_quota
    from peerhub.extensions.observation import ObservationStore, _DDL
    from peerhub.extensions.observation_model import EvidenceState, FreshnessPolicy, Observation, evaluate

    with closing(sqlite3.connect(":memory:")) as conn:
        conn.row_factory = sqlite3.Row
        conn.executescript(_DDL)
        latest = {}
        for row in rows:
            ref, peer = row["pool_ref"], row["peer_id"]
            conn.execute("INSERT OR IGNORE INTO resource_pools(resource_pool_id, provider, kind) VALUES(?,?,?)",
                         (ref, "cc", "QUOTA"))
            stamp = datetime.fromtimestamp(row["effective_at_us"] / 1_000_000, timezone.utc).isoformat()
            observation = Observation(
                observation_id=row["observation_id"], subject_ref=peer, resource_pool_ref=ref, kind="quota",
                source=row["source"], state=EvidenceState(row["state"]), observed_at=stamp, captured_at=stamp,
                payload=row["last_measurements"])
            ObservationStore.append(conn, observation)
            freshness = evaluate(observation, 0, now * 1_000_000, FreshnessPolicy())
            latest[peer, ref] = {**row, "state": freshness.state.value, "age_seconds": freshness.age_seconds,
                                 "ttl_seconds": freshness.ttl_seconds,
                                 "observed_at": stamp, "captured_at": stamp}
        human, _ = read_human_quota(conn, ["capacity"], list(latest.values()), now, quota_scope=lambda _: _REVIEW_SCOPE)
        from peerhub.cli.monitor_view import frame_facts, prepare_payload

        accounts: list[dict[str, Any]] = []
        if plan:
            latest_auth = [(now - 20, EvidenceState.MEASURED, {"plan": "max", "plan_status": "reported"})]
            if account_error:
                latest_auth.append((now - 5, EvidenceState.ERROR, {"condition": "probe_failed", "reason": "timeout"}))
            for at, state, auth in latest_auth:
                stamp = datetime.fromtimestamp(at, timezone.utc).isoformat()
                ObservationStore.append(conn, Observation(
                    observation_id=f"auth-{at}", subject_ref="cc", kind="account", source="claude_auth_status",
                    state=state, observed_at=stamp, captured_at=stamp, payload={**auth, "account_scope": _REVIEW_SCOPE}))
            latest_row = conn.execute("SELECT * FROM observations WHERE kind='account' ORDER BY capture_seq DESC LIMIT 1").fetchall()
            accounts = _read_accounts(conn, latest_row, now, quota_scope=lambda _: _REVIEW_SCOPE)
            assert accounts[0]["plan"] == "max"
            assert accounts[0]["probe_error"] == ("timeout" if account_error else None)
        return frame_facts(prepare_payload({"read_at": now, "_human_observations": human,
                                           "_human_quota_accounts": accounts}, view="plain", links=False,
                                          quota_scope=lambda _: _REVIEW_SCOPE)).pools


@pytest.mark.parametrize("account_error", [False, True])
def test_statusline_omission_survives_partial_capture_until_replaced(account_error: bool) -> None:
    old = _review_reading("C-7D", .06, 100)
    complete = _review_reading("F-7D", .52, 800)
    partial = _review_reading("F-7D", .61, 900)
    failure = _review_reading("C-7D", .6, 950)
    replacement = _review_reading("C-7D", .89, 1000)
    for row in (old, complete, partial, replacement):
        row["last_measurements"]["quota_capture_id"] = row["observation_id"]
    partial["last_measurements"]["capture_complete"] = False
    failure.update(state="ERROR", stored_state="ERROR", last_measurements={"account_scope": _REVIEW_SCOPE,
                                                                            "condition": "fixture_failure"})
    replacement["last_measurements"]["capture_complete"] = False

    def child(*rows: dict[str, Any]) -> dict[str, Any]:
        frame = _review_history_frame(list(rows), 1050, plan=True, account_error=account_error and len(rows) > 2)
        return next(row for row in frame if row["pool"] == "C-7D")

    assert child(old)["health"]["left_pct"] == 6
    assert child(old, complete)["state"] == "n/a"
    assert child(old, complete, partial)["state"] == "n/a"
    assert child(old, complete, partial, failure)["state"] == "n/a"
    assert child(old, complete, partial, failure, replacement)["health"]["left_pct"] == 89


@pytest.mark.parametrize("mode", ["direct", "retry", "disabled-before-ttl", "disabled-at-ttl", "disabled-retry-at-ttl"])
def test_statusline_newer_absence_blocks_old_alias(mode: str) -> None:
    from peerhub.extensions.observation_model import DISABLED_REASON, NOT_REPORTED_REASON, FreshnessPolicy

    old = _review_reading("C-7D", .06, 100)
    absence = _review_reading("C-7D", .5, 700, peer="cc-alias")
    reason = DISABLED_REASON if mode.startswith("disabled") else NOT_REPORTED_REASON
    absence.update(state="ABSENT", stored_state="ABSENT", reason=reason,
                   last_measurements={"account_scope": _REVIEW_SCOPE, "reason": reason})
    rows = [old, absence]
    if "retry" in mode:
        retry = _review_reading("C-7D", .5, 712, peer="cc-alias")
        retry.update(state="ERROR", stored_state="ERROR",
                     last_measurements={"account_scope": _REVIEW_SCOPE, "condition": "fixture_failure"})
        rows.append(retry)
    now = 700 + FreshnessPolicy().ttl_for("quota") - int(mode == "disabled-before-ttl")
    frame = _review_history_frame(rows, now)
    row, = frame
    assert row["health"]["left_pct"] is None
    assert (row["state"] == "n/a") is (not mode.endswith("at-ttl"))
    assert row["reading"]["effective_at_us"] == 700_000_000
    assert row["reading"]["_capture_seq"] == 2
    assert row["reading"]["age_seconds"] == now - 700
    assert "!C " not in render_statusline(StatuslineData(pools=frame), unicode=False)


def test_statusline_newer_alias_and_local_plan_retirement_win() -> None:
    old, newer = _review_reading("C-7D", .06, 300), _review_reading("C-7D", .52, 400, peer="cc-alias")
    assert _review_frame([old, newer], 900)[0]["health"]["left_pct"] == 52
    local = _review_reading("F-7D", .52, 800)
    foreign = _review_reading("C-5H", .8, 890, scope="account-v1:" + "b" * 64)
    for row in (old, local, foreign):
        row["last_measurements"]["quota_capture_id"] = row["observation_id"]
    frame = _review_history_frame([old, local, foreign], 900, plan=True)
    assert next(row for row in frame if row["pool"] == "C-7D")["state"] == "n/a"


def test_statusline_scoped_sql_history_keeps_its_own_clocks() -> None:
    import sqlite3
    from contextlib import closing
    from datetime import datetime, timezone

    from peerhub.core.migrations import get_migration_registry
    from peerhub.extensions.monitor_quota import read_human_quota
    from peerhub.extensions.observation import ObservationStore, _DDL
    from peerhub.extensions.observation_model import EvidenceState, Observation

    pool = "quota:cc:C-7D"
    foreign = "account-v1:" + "b" * 64

    def stamp(seconds: int) -> str:
        return datetime.fromtimestamp(seconds, timezone.utc).isoformat()

    with closing(sqlite3.connect(":memory:")) as conn:
        conn.row_factory = sqlite3.Row
        for migration in get_migration_registry():
            migration.apply(conn)
        conn.executescript(_DDL)
        conn.execute("INSERT INTO resource_pools(resource_pool_id, provider, kind, metadata_json) VALUES(?,?,?,?)",
                     (pool, "cc", "QUOTA", "{}"))

        def seed(name: str, scope: str, observed: int, captured: int, reserve: float | None) -> None:
            facts = ({"remaining_fraction": reserve, "window_started_at": 50, "resets_at": 4000}
                     if reserve is not None else {"condition": "fixture_failure"})
            ObservationStore.append(conn, Observation(
                observation_id=name, subject_ref="cc", resource_pool_ref=pool, kind="quota", source="fixture",
                state=EvidenceState.MEASURED if reserve is not None else EvidenceState.ERROR,
                observed_at=stamp(observed), captured_at=stamp(captured),
                payload={"account_scope": scope, **facts}))

        seed("old-local", _REVIEW_SCOPE, 100, 101, .06)
        seed("intervening-foreign", foreign, 1475, 1475, .88)
        seed("local-error", _REVIEW_SCOPE, 1400, 1500, None)
        seed("new-foreign", foreign, 1590, 1550, .91)
        readings, _ = read_human_quota(conn, ["capacity"], [{
            "peer_id": "cc", "pool_ref": pool, "kind": "quota", "observation_id": "new-foreign",
            "state": "MEASURED", "skew_seconds": 40, "freshness_basis": "observed_at",
        }], 1580, quota_scope=lambda _: _REVIEW_SCOPE)
    local, = readings
    assert local["observation_id"] == "local-error" and local["skew_seconds"] == -100
    assert local["freshness_basis"] == "captured_at"
    assert local["_prior_measurement"]["remaining_fraction"] == .06
    assert local["_prior_captured_at"] == stamp(101)
    assert "!C " in render_statusline(StatuslineData(pools=_review_frame(readings, 1580)), unicode=False)


def test_shared_oldest_age_at_80_columns() -> None:
    rows = [
        _pool("x", "X-7D", left_pct=83, pace_pt=12, age_seconds=60),
        _pool("c", "C-7D", left_pct=6, pace_pt=17, reserve="low", age_seconds=51),
        _pool("f", "F-7D", left_pct=3, pace_pt=20, reserve="low", age_seconds=58),
        _pool("g", "G-7D", left_pct=16, pace_pt=65, pace_band="rest", age_seconds=54),
        _pool("g", "G-5H", left_pct=80, pace_pt=-1, age_seconds=52),
        _pool("p", "3P-7D", left_pct=0, pace_pt=45, reserve="out", state="out", age_seconds=59),
    ]
    data = StatuslineData(pools=rows)
    expected = "~1m  X 83%+12  !C 6%+17  !F 3%+20  !G 16%+65  G5H 80%-1  !3P 0%+45"
    assert render_statusline(data, budget=76, max_lines=1, unicode=False).splitlines()[1:] == [expected]
    wrapped = render_statusline(data, budget=42, max_lines=2, unicode=False).splitlines()[1:]
    assert len(wrapped) == 2 and " ".join(wrapped).count("~1m") == 1
    rows[-1]["age_seconds"] = 180
    rows[-1]["health"]["reserve"] = "ok"
    trimmed = render_statusline(data, budget=32, max_lines=1, unicode=False).splitlines()[1]
    assert trimmed.startswith("~3m ") and "3P" not in trimmed
    assert render_statusline(data, budget=2, max_lines=1).splitlines()[1] == "+6"
    old = _pool("c", "C-7D", left_pct=6, reserve="low", stale=True, age_seconds=900, pace_pt=-70)
    old["reading"]["payload"] = {"account_scope": "account-v1:" + "b" * 64, "resets_at": 5000}
    long_fresh = _pool("x", "wide-fixture-7D", age_seconds=60)
    mixed = StatuslineData(pools=[old, long_fresh])
    assert render_statusline(mixed, budget=80).splitlines()[1].startswith("~1m  !C ")
    assert render_statusline(mixed, budget=16, max_lines=1).splitlines()[1] == "!C 6%?* ~15m +1"


def test_old_warning_and_reset_boundaries() -> None:
    row = _pool("c", "C-7D", remaining=.06, left_pct=6, reserve="low", age_seconds=29)
    row["reading"].update(ttl_seconds=30, payload={"account_scope": "account-v1:" + "a" * 64,
                                                    "window_started_at": 100, "resets_at": 260})

    def render(age: int, reset: int, *, color: bool = False, budget: int = 76) -> str:
        row["age_seconds"] = age
        row["health"].update(reset_in_seconds=reset, stale=age >= 30)
        return render_statusline(StatuslineData(pools=[row]), budget=budget, color=color, unicode=False).splitlines()[1]

    assert render(29, 131).startswith("~29s  !C ")
    stale = render(30, 130)
    assert stale == "!C :....... 6%?* ~30s"
    assert _strip(render(120, 40, color=True)) == "!C :....... 6%?* ~2m"
    assert render(160, 0) == "C ?"
    row["health"].update(left_pct=52, reserve="ok")
    assert render(35, 125) == "C 52%?* ~35s"
    row["reading"]["payload"].pop("resets_at")
    assert render(120, 40) == "C ?* ~2m"
    assert render(-1, 40) == "C ?"
    row["reading"]["payload"]["resets_at"] = 260
    row["age_seconds"] = None
    assert render_statusline(StatuslineData(pools=[row])).splitlines()[1] == "C ?"
    row["reading"]["effective_at_us"] = 261_000_000
    assert render_statusline(StatuslineData(pools=[row])).splitlines()[1] == "C ?"
    row["reading"]["_reset_passed"] = True
    assert render(120, 40) == "C ?"
    row["reading"] = {}
    row["reserve_reading"] = {"_reset_passed": True, "age_seconds": 55}
    assert render(20, 40) == "C ?"
    row.pop("reserve_reading")
    row["reading"]["reason"] = "scope_mismatch"
    assert render(30, 130) == "C ?"


@pytest.mark.parametrize(("columns", "expected"), [
    (60, "~2m X 83%+12 !C 6%+17 !F 3%+20 !G 16%+65 !3P 0%+45 +1"),
    (80, "~2m  X 83%+12  !C 6%+17  !F 3%+20  !G 16%+65  G5H 80%-1  !3P 0%+45"),
    (120, _WIDE_QUOTA_ROW),
    (160, _WIDE_QUOTA_ROW),
])
def test_compact_quota_goldens(columns: int, expected: str) -> None:
    rows = [
        _pool("x", "X-7D", remaining=.83, left_pct=83, pace_pt=12, even_left_pct=95, age_seconds=120),
        _pool("c", "C-7D", remaining=.06, left_pct=6, pace_pt=17, even_left_pct=23, reserve="low", age_seconds=124),
        _pool("f", "F-7D", remaining=.03, left_pct=3, pace_pt=20, even_left_pct=23, reserve="low", age_seconds=120),
        _pool("g", "G-7D", remaining=.16, left_pct=16, pace_pt=65, even_left_pct=81, pace_band="rest", age_seconds=120),
        _pool("g", "G-5H", remaining=.80, left_pct=80, pace_pt=-1, even_left_pct=79, age_seconds=120),
        _pool("p", "3P-7D", remaining=0, left_pct=0, pace_pt=45, even_left_pct=45, reserve="out", state="out", age_seconds=120),
    ]
    budget = resolve_budget({"COLUMNS": str(columns)})
    data = StatuslineData(pools=rows)
    assert render_statusline(data, budget=budget, max_lines=1, unicode=False) == f"peerhub\n{expected}"
    if columns >= 80:
        assert render_statusline(data, budget=budget, max_lines=2, unicode=False) == f"peerhub\n{expected}"


def test_compact_warning_uses_five_cells_when_the_eight_cell_bar_cannot_fit() -> None:
    data = StatuslineData(pools=[_pool("x", "X-7D", reserve="low")])
    assert render_statusline(data, budget=19, unicode=False).splitlines()[1] == "~1m  !X ##|.. 50%+0"


@pytest.mark.parametrize(("left", "pace", "expected"), [
    (0, None, "0%?"), (100, 0, "100%+0"), (0.01, -0.49, "<1%+0"),
    (99.6, -0.5, ">99%-1"), (20.5, 0.5, "21%+1"),
    (50, -9.99, "50%-9"), (50, -10, "50%-10"), (50, -10.5, "50%-11"),
    (50, 19.99, "50%+20"), (50, 20, "50%+20"), (50, 20.01, "50%+21"),
    (None, None, "?"),
])
def test_compact_quota_values(left: float | None, pace: float | None, expected: str) -> None:
    data = StatuslineData(pools=[_pool("x", "X-7D", left_pct=left, pace_pt=pace)])
    for unicode in (False, True):
        prefix = "~1m  " if left is not None else ""
        assert render_statusline(data, unicode=unicode).splitlines()[1] == f"{prefix}X {expected}"


@pytest.mark.parametrize(("age", "reset", "expected"), [
    (900, False, "C ?* ~15m"), (None, False, "C ?*"), (120, True, "C ?"),
])
def test_mixed_missing_and_reset_ages(age: float | None, reset: bool, expected: str) -> None:
    data = StatuslineData(pools=[
        _pool("x", "X-7D", age_seconds=120),
        _pool("c", "C-7D", left_pct=6, pace_pt=None, age_seconds=age, stale=not reset, reset_passed=reset),
    ])
    assert render_statusline(data).splitlines()[1] == f"~2m  X 50%+0  {expected}"
    assert render_statusline(data, budget=14, max_lines=1).splitlines()[1] == "~2m X 50%+0 +1"


def test_shortened_name_collision_keeps_monitor_names_at_every_width() -> None:
    data = StatuslineData(pools=[
        _pool("a", "A-5H"),
        _pool("b", "A5H-7D"),
        _pool("c", "C-7D"),
    ])
    assert render_statusline(data).splitlines()[1] == "~1m  A-5H 50%+0  A5H-7D 50%+0  C-7D 50%+0"
    assert render_statusline(data, budget=19, max_lines=1).splitlines()[1] == "~1m A-5H 50%+0 +2"


def test_run_mine_is_optional_and_outlasts_peer_counts() -> None:
    activity: dict[str, Any] = {"counts": {"running": 5, "mine": 2, "by_peer": {"cx": 4, "ag": 1}}}
    data = StatuslineData(activity=activity)
    assert render_statusline(data, budget=80) == "RUN 5 (mine 2) cx 4 ag 1 cc 0"
    assert render_statusline(data, budget=14) == "RUN 5 (mine 2)"
    assert render_statusline(data, budget=5) == "RUN 5"
    activity["counts"]["mine"] = 0
    assert render_statusline(data, budget=80) == "RUN 5 (mine 0) cx 4 ag 1 cc 0"
    activity["counts"]["mine"] = None
    assert render_statusline(data, budget=80) == "RUN 5 cx 4 ag 1 cc 0"


def test_wraps_whole_groups_before_dropping_pools() -> None:
    for max_lines in (1, 2, 3):
        lines = render_statusline(_sample_data(), budget=31, max_lines=max_lines).splitlines()[1:]
        assert 1 <= len(lines) <= max_lines
        if max_lines == 1:
            assert lines[-1].endswith("+3")
        else:
            assert all(("E5H " in line) == ("E " in line) for line in lines)
            assert all(name in " ".join(lines) for name in ("!A ", "!B ", "D ", "E ", "E5H "))


@pytest.mark.parametrize("max_lines", [1, 2, 3])
def test_pool_rows_fit_every_width(max_lines: int) -> None:
    data = StatuslineData(pools=[*_sample_data().pools, _pool("w", "界-7D", reserve="low")])
    for width in range(1, 201):
        plain = render_statusline(data, budget=width, max_lines=max_lines)
        painted = render_statusline(data, budget=width, max_lines=max_lines, color=True)
        assert _strip(painted) == plain
        assert len(plain.splitlines()) <= max_lines + 1
        assert all(cell_width(line) <= width for line in plain.splitlines())


def _line1_data(model: str, effort: str, pct: float, tokens: int, running: int,
                ram: float, vram: float, *, zero_peer: bool = False, gpus: int = 1) -> StatuslineData:
    return StatuslineData(
        session=SessionInput(model, effort, pct, tokens, tokens),
        activity={"counts": {"running": running, "mine": running, "by_peer": {"cx": running, "ag": running,
                                                           "cc": 0 if zero_peer else running}}},
        host={"cpu_busy_pct": pct, "ram_free_gb": ram, "gpus": [
            {"index": i, "utilization_pct": pct, "vram_used_mib": vram * 1024, "vram_total_mib": vram * 1024}
            for i in range(gpus)
        ]},
    )


def test_line1_keeps_the_first_three_and_drops_from_the_right_at_80_columns() -> None:
    data = _line1_data("M" * 32, "effort-extra", 100, 1_000_000, 999, 999.4, 999.4)
    assert render_statusline(data, budget=200, unicode=False).startswith("M" * 23 + "~/effor~  ")
    assert render_statusline(data, budget=76, unicode=False) == (
        "MMMMMMMMMMMMMMMMMMMMMMM~/effor~  ctx ##### 100%! 1M/1M  RUN 999  CPU 100%"
    )


def test_line1_tightens_only_when_previous_form_does_not_fit() -> None:
    data = _line1_data("M" * 24, "effort", 100, 1_000_000, 999, 999.9, 999.9, zero_peer=True, gpus=2)
    expected = render_statusline(data, budget=200)
    assert "cc 0" in expected and "GPU1" in expected
    steps = [
        ("  GPU1 100% 1/1T", ""), ("RAM 1T free", "RAM 1T"), (" cc 0", ""), (" cx 999 ag 999", ""),
        (" (mine 999)", ""), ("  GPU0 100% 1/1T", ""), ("  RAM 1T", ""), ("  CPU 100%", ""), ("  RUN 999", ""),
        (monitor_leads_view.context_cell(100, None, True, meter=True), "ctx 100%!"),
        (" 1M/1M", ""), ("M" * 24, "M" * 15 + "…"),
        *(("M" * size + "…", "M" * (size - 1) + "…") for size in range(15, 1, -1)),
    ]
    for old, new in steps:
        assert old in expected
        width = cell_width(expected)
        assert render_statusline(data, budget=width) == expected
        expected = expected.replace(old, new)
        assert render_statusline(data, budget=width - 1) == expected
    assert expected == "M…/effort  ctx 100%!"


def test_line1_below_the_shortest_form_cuts_at_the_right_with_a_mark() -> None:
    data = _line1_data("Model", "high", 100, 1_000_000, 1, 1.0, 1.0)
    shortest = "M…/high  ctx 100%!"
    assert render_statusline(data, budget=cell_width(shortest)) == shortest
    for width in range(1, cell_width(shortest)):
        for color in (False, True):
            line = _strip(render_statusline(data, budget=width, color=color))
            assert line == shortest[:width - 1] + "…"


@pytest.mark.parametrize("first", ["界", "界\u0301", "e\u0301"])
def test_line1_keeps_the_first_model_character_before_the_right_cut(first: str) -> None:
    data = StatuslineData(session=SessionInput(model=first + "界", effort="high", used_pct=42.0))
    shortest = f"{first}…/high  ctx 42%"
    assert render_statusline(data, budget=cell_width(shortest)) == shortest
    line = render_statusline(data, budget=cell_width(shortest) - 1)
    assert line == shortest[:-2] + "…"
    if first == "界":
        assert render_statusline(data, budget=16) == "界…/high  ctx 4…"


def test_line1_drops_gpu_before_the_fields_to_its_left() -> None:
    data = _line1_data("M" * 24, "effort", 100, 1_000_000, 999, 1e40, 999.9)
    line = render_statusline(data, budget=76)
    assert "RUN 999" in line and "CPU 100%" in line
    assert "RAM" not in line and "GPU" not in line


def test_line1_kept_fields_are_a_prefix_of_the_importance_order_at_every_width() -> None:
    rng = random.Random(1925)
    order = ("/effor", "ctx ", "RUN ", "CPU ", "RAM ", "GPU0 ")
    for index in range(32):
        scale = 1 if index < 24 else 10**(index - 22)
        data = _line1_data(("界" if index % 2 else "M") * rng.randint(1, 28), "effort-long",
                           rng.randint(0, 100) * scale, rng.randint(1, 1_000_000) * scale,
                           rng.randint(0, 999) * scale, rng.uniform(0, 999.9) * scale,
                           rng.uniform(0, 999.9) * scale, zero_peer=bool(index % 3), gpus=1 + index % 3)
        full = render_statusline(data, budget=1000)
        floor = None
        for width in range(1, cell_width(full) + 2):
            line = _strip(render_statusline(data, budget=width, color=True))
            assert cell_width(line) <= width
            present = [field in line for field in order]
            assert present == sorted(present, reverse=True), (width, line)
            if floor is None and present[0] and present[1] and "%" in line:
                floor = width
            if floor is not None:
                assert present[0] and present[1], (width, line)
        assert floor is not None and floor <= 40


def test_healthy_pools_are_removed_before_attention_pools_at_every_width() -> None:
    for marked in ((), (0,), (3, 4), (0, 2, 4), (0, 1, 2, 3, 4)):
        pools = [_pool("p", f"Q{i}-7D", pool_ref=f"quota:p{i}:Q{i}-7D", family=f"f{i}",
                       reserve="low" if i in marked else "ok") for i in range(5)]
        _assert_removal_order(StatuslineData(pools=pools), {f"Q{i}" for i in marked})


def test_a_healthy_top_pool_is_removed_before_its_marked_5h_pool() -> None:
    data = StatuslineData(pools=[_pool("p", "Q0-7D"), _pool("p", "Q1-5H", reserve="low")])
    _assert_removal_order(data, {"Q15H"})
    assert render_statusline(data, budget=19, max_lines=1).splitlines()[1] == "~1m !Q15H 50%+0 +1"


def _assert_removal_order(data: StatuslineData, marked: set[str]) -> None:
    order = _pool_names(render_statusline(data, budget=1000))
    assert len(order) == len(data.pools)
    for max_lines in (1, 2, 3):
        for width in range(1, 201):
            lines = render_statusline(data, budget=width, max_lines=max_lines, color=True).splitlines()[1:]
            plain = _strip(" ".join(lines))
            assert len(lines) <= max_lines
            assert all(cell_width(_strip(line)) <= width for line in lines)
            kept = _pool_names(plain)
            omitted = len(order) - len(kept)
            if omitted and width >= len(f"+{omitted}"):
                assert plain.endswith(f" +{omitted}") if kept else plain == f"+{omitted}"
            warned = [name for name in order if name in marked]
            healthy = [name for name in order if name not in marked]
            kept_healthy = [name for name in kept if name not in marked]
            kept_warned = [name for name in kept if name in marked]
            assert kept == [name for name in order if name in kept]
            assert kept_healthy == healthy[:len(kept_healthy)], (width, lines)
            assert kept_warned == warned[:len(kept_warned)], (width, lines)
            if kept_healthy:
                assert kept_warned == warned, (width, max_lines, lines)


def _pool_names(text: str) -> list[str]:
    return re.findall(r"Q\d(?:5H)?(?= )", text)


def test_pool_tightening_counts_entries_removed_from_an_overwide_group_list() -> None:
    data = StatuslineData(pools=[
        _pool("a", "Longer-than-the-allowed-line-7D", reserve="low"),
        _pool("b", "Q-7D"),
    ])
    assert render_statusline(data, budget=20, max_lines=2).splitlines() == ["peerhub", "+2"]
    assert len(render_statusline(data, budget=1, max_lines=2).splitlines()) == 1


def test_remaining_children_stay_together_after_the_root_is_dropped() -> None:
    data = StatuslineData(pools=[
        _pool("a", "An-example-weekly-window-with-a-long-label-7D"),
        _pool("a", "A-1H", reserve="low"),
        _pool("a", "A-2H", reserve="low"),
    ])
    lines = render_statusline(data, budget=37, max_lines=2).splitlines()
    assert "A1H" in lines[1] and "A2H" in lines[1]
    assert lines[-1].endswith("+1")
