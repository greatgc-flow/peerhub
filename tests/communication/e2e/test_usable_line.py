"""Usable-reply line (0.29.2): per profile over a named window, for the monitor and diag --plan."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from pathlib import Path

from peerhub.cli.profile_stats import usable_line
from peerhub.extensions.ask import ask
from peerhub.extensions.profile_stats import RELIABILITY_WINDOW_HOURS, usable_by_profile
from tests.communication.e2e.test_usable_signal import ScriptedCodex


def test_usable_by_profile_reads_only_the_window(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setenv("PEERHUB_CONFIG_HOME", str(tmp_path / "no-global"))
    db = tmp_path / "core.db"
    ask(db, "cx", "a", runtime=ScriptedCodex().script_deliver(("started", "a"), ("terminal", {"response": "ok"})))
    ask(db, "cx", "b", stream_id="s2", runtime=ScriptedCodex().script_deliver(("started", "b"), ("terminal", {"response": ""})))
    [row] = usable_by_profile(str(db))
    assert (row["profile"], row["n"], row["usable"], row["failed"], row["open"]) == ("cx.standard", 2, 1, 1, 0)
    assert row["usable_pct"] == 50
    later = datetime.now(timezone.utc) + timedelta(hours=RELIABILITY_WINDOW_HOURS + 1)
    assert usable_by_profile(str(db), now=later) == []  # both asks fall outside the window


def test_usable_line_cuts_at_a_profile_boundary_and_names_failures() -> None:
    rows = [dict(profile="cx.effort", n=52, usable=51, failed=1, open=0, usable_pct=51 / 52 * 100, input_per_usable=1_900_000),
            dict(profile="ag.argon", n=30, usable=28, failed=2, open=1, usable_pct=28 / 30 * 100, input_per_usable=25_400),
            dict(profile="ag.neon", n=1, usable=0, failed=0, open=1, usable_pct=None, input_per_usable=None)]
    line = usable_line(rows, width=200, unicode=False, hours=24)
    assert line == "usable 24h (failed/asks, in/ok): cx.effort 98% 1/52 1.9M | ag.argon 93% 2/30 25k"
    short = usable_line(rows, width=64, unicode=True, hours=24)
    assert short == "usable 24h (failed/asks, in/ok): cx.effort 98% 1/52 1.9M · +1" and len(short) <= 64
    assert usable_line(rows[2:], width=80, unicode=True, hours=24) is None  # only an open ask: nothing finished


def test_cost_counts_every_finished_ask_and_never_treats_missing_telemetry_as_zero(monkeypatch) -> None:
    from peerhub.extensions import profile_stats

    rows = [dict(profile="p", reply="usable", outcome="unknown", input_tokens=20_000, pool_delta_pp=None),
            dict(profile="p", reply="usable", outcome="unknown", input_tokens=None, pool_delta_pp=None),
            dict(profile="p", reply="failed", outcome="unknown", input_tokens=10_000, pool_delta_pp=None),
            dict(profile="p", reply="open", outcome="unknown", input_tokens=99_999, pool_delta_pp=None)]
    monkeypatch.setattr(profile_stats, "ask_measurements", lambda db, **_: iter(rows))
    [row] = usable_by_profile("unused.db")
    assert row["n"] == 3 and (row["usable"], row["failed"], row["open"]) == (2, 1, 1)  # n counts finished asks
    assert row["input_per_usable"] == 15_000 * 3 / 2  # measured mean x finished / usable; the open ask is not cost yet


def test_usable_line_fits_or_steps_aside_and_expand_wraps_every_profile() -> None:
    from peerhub.cli.profile_stats import usable_lines

    rows = [dict(profile=f"seat{i}", n=10, usable=9, failed=1, open=0, usable_pct=90, input_per_usable=1000.0) for i in range(4)]
    assert usable_line(rows, width=20, unicode=False, hours=24) is None  # not even the count fits: no overflow
    assert usable_line(rows, width=40, unicode=False, hours=24) == "usable 24h (failed/asks, in/ok): +4"
    wrapped = usable_lines(rows, width=60, unicode=False, hours=24)
    assert len(wrapped) > 1 and all(len(line) <= 60 for line in wrapped)
    assert all(any(f"seat{i} 90% 1/10 1k" in line for line in wrapped) for i in range(4))


def test_diag_plan_spends_one_line_within_the_byte_budget() -> None:
    from peerhub.cli.profile_stats import USABLE_LINE_BYTES

    rows = [dict(profile=f"profile-{i}", n=10, usable=9, failed=1, open=0, usable_pct=90, input_per_usable=1.5e6) for i in range(12)]
    for width in (80, 100, 300):
        line = usable_line(rows, width=min(width, USABLE_LINE_BYTES), unicode=False, hours=24)
        assert line is not None and len(line.encode()) <= min(width, USABLE_LINE_BYTES) and "\n" not in line
