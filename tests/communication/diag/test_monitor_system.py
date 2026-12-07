"""Pin D11's resource samples and the SYSTEM band's height behavior."""
from __future__ import annotations

import json
import sqlite3
from collections import OrderedDict
from types import SimpleNamespace

import pytest

from peerhub.cli import app, monitor, store_select
from peerhub.cli.monitor_view import render_grouped_frame
from peerhub.core.migrations import get_migration_registry
from peerhub.extensions import lead_sessions, monitor_read_model, monitor_system, profile_stats
from tests.communication.diag.test_monitor_expand_rich import heads
from tests.communication.diag.test_monitor_section_order import _all_sections_payload


@pytest.fixture
def samples(monkeypatch: pytest.MonkeyPatch) -> list[float | None]:
    gb = 1024 ** 3
    intervals: list[float | None] = []

    def cpu_percent(*, interval: float | None) -> float:
        intervals.append(interval)
        return 33.0

    def disk_usage(_path: object) -> SimpleNamespace:
        return SimpleNamespace(free=260 * gb, total=1900 * gb)

    monkeypatch.setattr(monitor_system, "__version__", "0.31.0")
    monkeypatch.setattr(monitor_read_model, "__version__", "0.31.0")
    monkeypatch.setattr(monitor_system.psutil, "cpu_percent", cpu_percent)
    monkeypatch.setattr(monitor_system.psutil, "virtual_memory",
                        lambda: SimpleNamespace(available=round(6.6 * gb), total=32 * gb))
    monkeypatch.setattr(monitor_system.shutil, "disk_usage", disk_usage)
    return intervals


@pytest.fixture
def monitor_cli(monkeypatch, capsys):
    connect = sqlite3.connect

    def memory_store(*args, **kwargs):
        conn = connect(":memory:", isolation_level=None)
        for migration in get_migration_registry():
            migration.apply(conn)
        return conn

    monkeypatch.setattr(monitor_read_model.sqlite3, "connect", memory_store)
    monkeypatch.setattr(store_select, "report_missing_store", lambda *a, **kw: False)
    monkeypatch.setattr(monitor, "_lead_reader", lambda **kw: ([], {}))
    monkeypatch.setattr(monitor, "sleep", lambda _: None)
    monkeypatch.setattr(monitor, "_render_human_frame",
                        lambda payload, **kw: render_grouped_frame(payload, view="plain", width=100))

    def run(*options):
        code = app.main(["--db", "fixture.db", "monitor", *options])
        captured = capsys.readouterr()
        assert captured.out, captured.err
        return code, captured.out

    return run


def test_system_band_bars_and_floor_tick(samples):
    payload = {"groups": {"system": monitor_system.system_group("fixture.db")}}
    lines = render_grouped_frame(payload, width=100).splitlines()
    assert lines[0].endswith("PeerHub 0.31.0")
    assert "RAM 6.6/32G free [####|.................] ok" in lines[2]
    assert "CPU 33% [#####......|..] warn 80%" in lines[2]
    assert "DISK 260/1900G free [###...................]" in lines[3]
    short = render_grouped_frame(payload, width=100, height=4).splitlines()
    assert "RAM ok" in short[0] and short[0].endswith("PeerHub 0.31.0")
    assert all("SYSTEM" not in line for line in short)


@pytest.mark.parametrize("width", [38, 39, 40, 41, 42])
def test_rich_ram_fallback_keeps_priority_over_clock(width: int):
    payload = {
        "read_at": 1234567890,
        "alert_sources": dict.fromkeys(("activity", "capacity", "accounts", "facts"), "read"),
        "groups": {"system": {"data": {"version": "0.32.0", "ram_free_gb": 0.1, "ram_total_gb": 32}}},
    }
    screen = render_grouped_frame(payload, width=width, height=4, view="rich")
    verdict = screen.splitlines()[0]
    assert "SYSTEM" not in heads(screen)
    assert "RAM ! low" in verdict and "PeerHub 0.32.0" in verdict
    assert ("23:31Z" in verdict) == (width == 42)


def test_live_cpu_sample_never_blocks(samples, monitor_cli):
    code, output = monitor_cli("--group", "system", "--no-probe", "--cycles", "2")
    assert code == 0
    assert [line.split("CPU ", 1)[1].split()[0] for line in output.splitlines() if line.startswith("SYSTEM")] == ["?", "33%"]
    assert samples == [None, None]


def test_one_shot_and_json_take_the_short_sample(samples, monitor_cli):
    code, text = monitor_cli("--snapshot", "--group", "system")
    assert code == 0 and "CPU 33%" in text
    assert samples == [0.25]
    code, raw = monitor_cli("--snapshot", "--group", "system", "--json")
    assert code == 0 and json.loads(raw)["groups"]["system"]["data"]["cpu_busy_pct"] == 33
    assert samples == [0.25, 0.25]


def test_default_groups_include_system(samples, monitor_cli):
    _, output = monitor_cli("--json", "--no-probe")
    frames = [json.loads(line)["snapshot"] for line in output.splitlines()]
    assert len(frames) == 2
    assert all(frame["schema_version"] == "2.0" and "system" in frame["groups"] for frame in frames)
    assert samples == [0.25, 0.25]


def test_psutil_error_renders_unknown(samples, monkeypatch):
    payload = _all_sections_payload()
    groups = payload["groups"]
    groups["system"] = monitor_system.system_group("fixture.db")
    before = render_grouped_frame(payload, view="rich", width=100, expand=True).splitlines()

    def unavailable(*a, **kw):
        raise monitor_system.psutil.AccessDenied()

    monkeypatch.setattr(monitor_system.psutil, "virtual_memory", unavailable)
    monkeypatch.setattr(monitor_system.psutil, "cpu_percent", unavailable)
    groups["system"] = monitor_system.system_group("fixture.db")
    after = render_grouped_frame(payload, view="rich", width=100, expand=True).splitlines()
    assert next(line for line in after if line.startswith("SYSTEM")) == "SYSTEM RAM ?   CPU ?"
    assert [line for line in before if not line.startswith("SYSTEM")] == [line for line in after if not line.startswith("SYSTEM")]


@pytest.mark.parametrize("adaptive", [False, True])
def test_system_fits_after_alerts_and_pools(samples, adaptive):
    payload = _all_sections_payload()
    payload["groups"]["system"] = monitor_system.system_group("fixture.db")
    payload["selected_groups"].append("system")
    screen = render_grouped_frame(payload, width=100, height=24, adaptive=adaptive)
    assert heads(screen)[:4] == ["ALERTS", "POOLS", "SYSTEM", "RUNNING"]


def test_json_all_includes_system(samples, monitor_cli):
    _, output = monitor_cli("--snapshot", "--group", "all", "--json")
    frame = json.loads(output)
    assert frame["groups"]["system"]["data"] == {
        "version": "0.31.0", "ram_free_gb": pytest.approx(6.6), "ram_total_gb": 32, "cpu_busy_pct": 33,
        "disk_free_gb": 260, "disk_total_gb": 1900,
    }


def _assistant_turn(**usage):
    return json.dumps({"type": "assistant", "message": {"model": "opus-5.5", "usage": usage}}).encode() + b"\n"


def _lead_screen(facts):
    item = {"sessionId": "session-d11", "pid": 1, "startedAt": 0}
    row = lead_sessions._row(item, True, None, facts, {}, False, [])  # pyright: ignore[reportPrivateUsage]
    payload = _all_sections_payload()
    payload["groups"]["activity"]["data"]["leads"][0]["session"] = row
    return row, render_grouped_frame(payload, width=100, expand=True)


def test_lead_cache_and_output_kept_apart():
    older = _assistant_turn(input_tokens=1000, cache_read_input_tokens=90, output_tokens=10)
    latest = _assistant_turn(input_tokens=2000, cache_read_input_tokens=2100000,
                             cache_creation_input_tokens=90000, output_tokens=41000)
    facts = lead_sessions._tail_facts(older + latest, 0, False)  # pyright: ignore[reportPrivateUsage]
    row, screen = _lead_screen(facts)
    assert row["context_tokens"] == 2192000
    assert (row["cache_read_tokens"], row["cache_write_tokens"], row["output_tokens"]) == (2100000, 90000, 41000)
    assert "cache r/w 2.1M/90k" in screen and "out 41k" in screen


def test_lead_session_start_from_bounded_head(monkeypatch):
    first = _assistant_turn(input_tokens=36000, output_tokens=2000)
    latest = _assistant_turn(input_tokens=99000, output_tokens=1000)
    filler = b"\n" * (lead_sessions.LEAD_TAIL_BYTES + 1)
    transcripts = {"early.jsonl": first + filler + latest, "late.jsonl": filler + latest}
    reads = []

    def read(_base, parts, limit, *, head):
        reads.append((parts[-1], limit, head))
        return transcripts[parts[-1]][:limit], 0, 0.0

    monkeypatch.setattr(lead_sessions, "_read", read)
    monkeypatch.setattr(lead_sessions, "_start_cache", OrderedDict())
    for _ in range(2):
        for name, data in transcripts.items():
            offset = len(data) - lead_sessions.LEAD_TAIL_BYTES
            tail = data[offset:], offset, 0.0
            start = lead_sessions._session_start("fixture", ("projects", "p", name), tail)  # pyright: ignore[reportPrivateUsage]
            _, screen = _lead_screen({"session_start_tokens": start})
            assert ("start 38k" if name == "early.jsonl" else "start ?") in screen
    assert reads == [(name, 65_536, True) for name in transcripts]


@pytest.fixture
def token_rows(monkeypatch):
    rows = []
    for peer, model in (("cc", "opus-5.5"), ("cx", "gpt-6.2-sol"), ("ag", "gemini-neon"), ("ga", "gemini-api")):
        for i in range(1 if peer == "ga" else 10):
            prompt = (i + 1) * 1_000 if i < 3 else 5_000
            cache_read = None if peer == "ga" else (prompt if i else 0)
            rows.append(dict(profile=f"{peer}.effort", model=model, mode="fresh" if i < 3 else "resumed",
                             reply="usable", outcome="unknown", input_tokens=prompt, output_tokens=1000,
                             prompt_tokens=prompt, cache_read_tokens=cache_read,
                             cache_read_pct=profile_stats.cache_share(cache_read, prompt),
                             cache_write_tokens=None if peer == "ga" else 1_000))

    calls = []

    def ask_measurements(db, *, since):
        calls.append((db, since))
        return iter(rows)

    monkeypatch.setattr(profile_stats, "ask_measurements", ask_measurements)
    cached = monitor._usable_rows_cached  # pyright: ignore[reportPrivateUsage]
    cached.cache_clear()
    try:
        result = cached("fixture.db", 1)
        assert cached("fixture.db", 1) is result and len(calls) == 1
        yield list(result)
    finally:
        cached.cache_clear()


def test_tokens_strip_from_ask_measurements(token_rows):
    payload = _all_sections_payload()
    payload["_usable_rows"] = token_rows
    screen = render_grouped_frame(payload, width=100, expand=True)
    head, *rows = screen.split("TOKENS 24h", 1)[1].splitlines()
    assert head.split() == ["model", "in", "out", "cache", "read", "wr", "hit", "uses", "fresh-in"]
    for peer, model in (("cc", "opus-5.5"), ("cx", "gpt-6.2-sol"), ("ag", "gemini-neon")):
        line = next(row for row in rows if row.lstrip().startswith(f"{peer}.effort"))
        assert line.split() == [f"{peer}.effort", model, "41k", "10k", "[##########]", "98%", "10k", "9/10", "u3", "2k"]
    ga = next(row for row in rows if row.lstrip().startswith("ga.effort"))
    assert ga.split() == ["ga.effort", "gemini-api", "1k", "1k", "?", "?", "?", "u1", "1k"]


@pytest.mark.parametrize("adaptive", [False, True])
def test_sections_cut_by_priority(samples, token_rows, adaptive):
    payload = _all_sections_payload()
    payload["groups"]["system"] = monitor_system.system_group("fixture.db")
    payload["_usable_rows"] = token_rows
    full = render_grouped_frame(payload, width=100, expand=True)
    assert heads(full)[:7] == ["ALERTS", "POOLS", "SYSTEM", "RUNNING", "RECENT", "LEADS", "TOKENS"]
    short = render_grouped_frame(payload, width=100, height=24, adaptive=adaptive)
    assert heads(short)[:4] == ["ALERTS", "POOLS", "SYSTEM", "RUNNING"]
    assert "TOKENS" not in heads(short)
    assert "PeerHub 0.31.0" in short.splitlines()[0]
    heights = {section: min(height for height in range(1, 60) if section in heads(
        render_grouped_frame(payload, width=100, height=height, expand=not adaptive, adaptive=adaptive)))
               for section in ("LEADS", "TOKENS")}
    assert heights["LEADS"] < heights["TOKENS"]
