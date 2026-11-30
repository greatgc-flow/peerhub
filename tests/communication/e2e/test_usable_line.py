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
    assert line == "usable 24h: cx.effort 98% (1/52 failed) 1.9M in/ok | ag.argon 93% (2/30 failed) 25k in/ok"
    short = usable_line(rows, width=60, unicode=True, hours=24)
    assert short == "usable 24h: cx.effort 98% (1/52 failed) 1.9M in/ok · +1" and len(short) <= 60
    assert usable_line(rows[2:], width=80, unicode=True, hours=24) is None  # only an open ask: nothing finished
