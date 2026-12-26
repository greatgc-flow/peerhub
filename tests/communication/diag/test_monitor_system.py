"""Pin D11's resource samples and the SYSTEM band's height behavior."""
from __future__ import annotations

import json
import sqlite3
from collections import OrderedDict
from contextlib import closing
from pathlib import Path
from types import SimpleNamespace

import pytest

from peerhub.cli import app, monitor
from peerhub.cli.monitor_layout import cell_width
from peerhub.cli.monitor_view import document_rows, render_grouped_frame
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
    monkeypatch.setattr(monitor_system, "_load_nvml", lambda: None)
    monkeypatch.setattr(monitor_system, "resolve_nvidia_smi", lambda: None)
    return intervals


@pytest.fixture
def monitor_cli(monkeypatch, capsys, tmp_path: Path):
    db_path = tmp_path / "fixture.db"
    with closing(sqlite3.connect(db_path, isolation_level=None)) as conn:
        for migration in get_migration_registry():
            migration.apply(conn)

    monkeypatch.setattr(monitor, "_lead_reader", lambda **kw: ([], {}))
    monkeypatch.setattr(monitor, "sleep", lambda _: None)
    monkeypatch.setattr(monitor, "_render_human_frame",
                        lambda payload, **kw: render_grouped_frame(payload, view="plain", width=100))

    def run(*options):
        code = app.main(["--db", str(db_path), "monitor", *options])
        captured = capsys.readouterr()
        assert captured.out, captured.err
        return code, captured.out

    return run


@pytest.mark.parametrize("view", ["plain", "rich"])
@pytest.mark.parametrize("adaptive", [False, True])
def test_basic_system_line_uses_activity_counts(samples, view, adaptive):
    payload = _all_sections_payload()
    payload["groups"]["system"] = monitor_system.system_group("fixture.db")
    payload["groups"]["activity"]["data"]["counts"] = {"running": 5, "by_peer": {"cx": 5}}
    lines = render_grouped_frame(payload, width=100, view=view, adaptive=adaptive).splitlines()
    index = next(i for i, line in enumerate(lines) if line.startswith("SYSTEM"))
    assert lines[index] == "SYSTEM CPU 33% RAM 6.6/32.0 GiB free RUN 5 cx 5 ag 0 cc 0 GPU n/a"
    assert lines[index + 1].lstrip("─ ").startswith("POOLS")
    assert not any(line.lstrip().startswith("DISK") for line in lines)


@pytest.mark.parametrize(("running", "expected"), [(False, "RUN ? cx ? ag ? cc ?"), (0, "RUN 0 cx 0 ag 0 cc 0")])
def test_system_running_zero_ignores_boolean_counts(samples, running, expected):
    payload = _all_sections_payload()
    payload["groups"]["system"] = monitor_system.system_group("fixture.db")
    payload["groups"]["activity"]["data"]["counts"] = {"running": running}
    screen = render_grouped_frame(payload, width=100)
    assert expected in next(line for line in screen.splitlines() if line.startswith("SYSTEM"))


def test_expanded_system_adds_only_the_store_disk_line(samples):
    payload = {"groups": {"system": monitor_system.system_group("fixture.db")}}
    lines = render_grouped_frame(payload, width=100, expand=True).splitlines()
    assert lines[0].startswith("PeerHub 0.31.0") and lines[1] == "DB unknown unknown"
    system = [line for line in lines if line.startswith(("SYSTEM", "       DISK"))]
    assert system == [
        "SYSTEM CPU 33% RAM 6.6/32.0 GiB free RUN ? cx ? ag ? cc ? GPU n/a",
        "       DISK 260.0/1900.0 GiB free",
    ]
    opened = document_rows(payload, width=100, folds={"system": True})
    assert [row.text for row in opened if row.group == "system"] == system
    short = render_grouped_frame(payload, width=100, height=3).splitlines()
    assert short == lines[:2]


@pytest.mark.parametrize("width", [38, 39, 40, 41, 42, 80])
def test_rich_header_keeps_ram_in_system(width: int):
    payload = {
        "read_at": 1234567890,
        "alert_sources": dict.fromkeys(("activity", "capacity", "accounts", "facts"), "read"),
        "groups": {"system": {"data": {"version": "0.32.0", "ram_free_gb": 0.1, "ram_total_gb": 31.9138}}},
    }
    screen = render_grouped_frame(payload, width=width, height=3, view="rich")
    header = screen.splitlines()
    assert len(header) == 2 and header[0].startswith("PeerHub")
    assert ("0.32.0" in header[0]) == (width >= 40)
    assert header[0].endswith(" …") == (width < 80)
    assert ("23:31Z" in header[0]) == (width == 80)
    assert header[1] == "DB unknown unknown"
    assert "RAM" not in screen
    host = render_grouped_frame(payload, width=width, view="rich", expand=True)
    assert "RAM 0.1/31.9 GiB free" in host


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

    def disk_unavailable(_path):
        raise OSError

    monkeypatch.setattr(monitor_system.psutil, "virtual_memory", unavailable)
    monkeypatch.setattr(monitor_system.psutil, "cpu_percent", unavailable)
    monkeypatch.setattr(monitor_system.shutil, "disk_usage", disk_unavailable)
    groups["system"] = monitor_system.system_group("fixture.db")
    after = render_grouped_frame(payload, view="rich", width=100, expand=True).splitlines()
    assert next(line for line in after if line.startswith("SYSTEM")).startswith("SYSTEM CPU ? RAM ?/? GiB free")
    assert "       DISK ?/? GiB free" in after
    assert before[:2] == after[:2]
    assert heads("\n".join(before)) == heads("\n".join(after))


@pytest.mark.parametrize("adaptive", [False, True])
def test_system_fits_above_pools(samples, adaptive):
    payload = _all_sections_payload()
    payload["groups"]["system"] = monitor_system.system_group("fixture.db")
    payload["selected_groups"].append("system")
    screen = render_grouped_frame(payload, width=100, height=24, adaptive=adaptive)
    assert heads(screen)[:4] == ["SYSTEM", "POOLS", "RUNNING", "RECENT"]
    assert "1 running" in screen.splitlines()[0]


@pytest.mark.parametrize("width", [16, 30])
@pytest.mark.parametrize("unicode", [False, True])
def test_system_lines_truncate_without_wrapping(samples, width, unicode):
    payload = {"groups": {"system": monitor_system.system_group("fixture.db")}}
    rows = document_rows(payload, width=width, expand=True, unicode=unicode)
    system = [row.text for row in rows if row.group == "system"]
    assert len(system) == 2
    assert all(cell_width(line) < width and line.endswith("…" if unicode else "~") for line in system)


def test_json_all_includes_system(samples, monitor_cli):
    _, output = monitor_cli("--snapshot", "--group", "all", "--json")
    frame = json.loads(output)
    assert frame["groups"]["system"]["data"] == {
        "version": "0.31.0", "ram_free_gb": pytest.approx(6.6), "ram_total_gb": 32, "cpu_busy_pct": 33,
        "disk_free_gb": 260, "disk_total_gb": 1900,
        "gpu_status": "unavailable", "gpu_observed_at": None, "gpu_reason": "utility_unavailable", "gpus": [],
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
    assert "cache r/w 2.1M/90K" in screen and "out 41K" in screen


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
            assert ("start 38K" if name == "early.jsonl" else "start ?") in screen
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
        assert line.split() == [f"{peer}.effort", model, "41K", "10K", "[##########]", "98%", "10K", "9/10", "u3", "2K"]
    ga = next(row for row in rows if row.lstrip().startswith("ga.effort"))
    assert ga.split() == ["ga.effort", "gemini-api", "1K", "1K", "?", "?", "?", "u1", "1K"]


@pytest.mark.parametrize("adaptive", [False, True])
def test_sections_cut_by_priority(samples, token_rows, adaptive):
    payload = _all_sections_payload()
    payload["groups"]["system"] = monitor_system.system_group("fixture.db")
    payload["_usable_rows"] = token_rows
    full = render_grouped_frame(payload, width=100, expand=True)
    assert heads(full)[:6] == ["SYSTEM", "POOLS", "RUNNING", "RECENT", "LEADS", "TOKENS"]
    short = render_grouped_frame(payload, width=100, height=24, adaptive=adaptive)
    assert heads(short)[:4] == ["SYSTEM", "POOLS", "RUNNING", "RECENT"]
    assert "gemini-api" not in short
    assert "PeerHub 0.31.0" in short.splitlines()[0]

    folded = [row for row in document_rows(payload, width=100, adaptive=adaptive) if row.group == "tokens"]
    assert [(row.id, row.fold) for row in folded] == [("head:tokens", "closed")]
    opened = document_rows(payload, width=100, adaptive=adaptive, folds={"tokens": True})
    assert any(row.group == "tokens" and row.fold == "open" for row in opened)
    assert any(row.group == "tokens" and "ga.effort" in row.text and "gemini-api" in row.text for row in opened)



def test_gpu_two_cards_reordered_and_zero_load(samples, monitor_cli, monkeypatch):
    import subprocess
    seen_calls: list[tuple[list[str], int]] = []

    class FakeProc:
        returncode = 0

        def communicate(self, timeout: float | None = None) -> tuple[bytes, bytes]:
            return (
                b"1, NVIDIA RTX\x07 4090, 0, 2048, 16384\n0, NVIDIA RTX 3080, 72, 8192, 12288\n",
                b"",
            )

        def kill(self) -> None:
            pass

    def fake_popen(argv: list[str], **kwargs: object) -> FakeProc:
        seen_calls.append((argv, int(kwargs.get("creationflags", 0))))  # type: ignore[arg-type]
        return FakeProc()

    monkeypatch.setattr(monitor_system, "resolve_nvidia_smi", lambda: r"C:\Windows\System32\nvidia-smi.exe")
    monkeypatch.setattr(monitor_system.subprocess, "Popen", fake_popen)
    monkeypatch.setattr(monitor_system.time, "time", lambda: 1700000000.0)
    code, raw = monitor_cli("--snapshot", "--group", "system", "--json")
    assert code == 0
    assert seen_calls == [(
        [r"C:\Windows\System32\nvidia-smi.exe",
         "--query-gpu=index,name,utilization.gpu,memory.used,memory.total",
         "--format=csv,noheader,nounits"],
        int(getattr(subprocess, "CREATE_NO_WINDOW", 0)),
    )]
    data = json.loads(raw)["groups"]["system"]["data"]
    assert data["gpu_status"] == "ok"
    assert data["gpu_observed_at"] == 1700000000.0
    assert data["gpu_reason"] is None
    assert data["gpus"] == [
        {"index": 0, "name": "NVIDIA RTX 3080", "utilization_pct": 72, "vram_used_mib": 8192, "vram_total_mib": 12288},
        {"index": 1, "name": "NVIDIA RTX\ufffd 4090", "utilization_pct": 0, "vram_used_mib": 2048, "vram_total_mib": 16384},
    ]
    payload = {"groups": {"system": {"status": "OK", "data": data}}}
    wide = render_grouped_frame(payload, width=120, adaptive=True).splitlines()
    assert [line for line in wide if "GPU" in line] == [
        "SYSTEM CPU 33% RAM 6.6/32.0 GiB free RUN ? cx ? ag ? cc ? GPU0 72% 8.0/12.0 GiB GPU1 0% 2.0/16.0 GiB",
    ]


def test_gpu_partial_wddm_and_malformed_rows(samples, monkeypatch):
    class FakeProc:
        returncode = 0

        def communicate(self, timeout: float | None = None) -> tuple[bytes, bytes]:
            return (
                b"bad,row\n0, RTX WDDM, [N/A], 4096, [N/A]\n1, RTX BadPct, 150, -5, 8192\n",
                b"",
            )

        def kill(self) -> None:
            pass

    monkeypatch.setattr(monitor_system, "resolve_nvidia_smi", lambda: r"C:\Windows\System32\nvidia-smi.exe")
    monkeypatch.setattr(monitor_system.subprocess, "Popen", lambda *a, **kw: FakeProc())
    monkeypatch.setattr(monitor_system.time, "time", lambda: 1700000001.0)
    group = monitor_system.system_group("fixture.db")
    data = group["data"]
    assert data["ram_free_gb"] == pytest.approx(6.6)
    assert data["cpu_busy_pct"] == 33
    assert data["gpu_status"] == "partial"
    assert data["gpu_reason"] == "partial_fields"
    assert data["gpus"] == [
        {"index": 0, "name": "RTX WDDM", "utilization_pct": None, "vram_used_mib": 4096, "vram_total_mib": None},
        {"index": 1, "name": "RTX BadPct", "utilization_pct": None, "vram_used_mib": None, "vram_total_mib": 8192},
    ]
    rendered = render_grouped_frame({"groups": {"system": group}}, width=100)
    assert "GPU0 ? 4.0/? GiB" in rendered


def test_gpu_vram_stays_on_the_summary_line_with_unavailable_utilization():
    from peerhub.cli.monitor_system_view import system_lines

    cards = [{"index": 0, "utilization_pct": 100}, {"index": 1, "utilization_pct": None}]
    summary, detail = system_lines({"gpus": cards}, {})
    assert summary.endswith("GPU0 100% ?/? GiB GPU1 ? ?/? GiB")
    assert "GPU" not in detail


def test_gpu_missing_utility_access_denial_and_timeout_reap(samples, monkeypatch):
    import subprocess
    group_missing = monitor_system.system_group("fixture.db")
    assert group_missing["data"]["gpu_status"] == "unavailable"
    assert group_missing["data"]["gpu_reason"] == "utility_unavailable"
    assert group_missing["data"]["ram_free_gb"] == pytest.approx(6.6)
    assert " GPU n/a" in render_grouped_frame({"groups": {"system": group_missing}}, width=100)

    monkeypatch.setattr(monitor_system, "resolve_nvidia_smi", lambda: r"C:\Windows\System32\nvidia-smi.exe")

    def deny(*_a: object, **_kw: object) -> object:
        raise PermissionError("access denied")

    monkeypatch.setattr(monitor_system.subprocess, "Popen", deny)
    assert monitor_system.system_group("fixture.db")["data"]["gpu_reason"] == "permission_denied"

    killed: list[bool] = []
    drained: list[bool] = []

    class HangingProc:
        returncode = -9

        def communicate(self, timeout: float | None = None) -> tuple[bytes, bytes]:
            if not killed:
                assert timeout is not None and 0 < timeout <= monitor_system.GPU_PROBE_TIMEOUT_SECONDS
                raise subprocess.TimeoutExpired("nvidia-smi", timeout)
            drained.append(True)
            return b"", b""

        def kill(self) -> None:
            killed.append(True)

    monkeypatch.setattr(monitor_system.subprocess, "Popen", lambda *a, **kw: HangingProc())
    group_timeout = monitor_system.system_group("fixture.db")
    assert killed == [True] and drained == [True]
    assert group_timeout["data"]["gpu_status"] == "unavailable"
    assert group_timeout["data"]["gpu_reason"] == "timeout"

    class BadCsvProc:
        returncode = 0

        def communicate(self, timeout: float | None = None) -> tuple[bytes, bytes]:
            return b"not-csv-fields\n", b""

    monkeypatch.setattr(monitor_system.subprocess, "Popen", lambda *a, **kw: BadCsvProc())
    assert monitor_system.system_group("fixture.db")["data"]["gpu_reason"] == "invalid_output"

    class EmptyProc:
        returncode = 0

        def communicate(self, timeout: float | None = None) -> tuple[bytes, bytes]:
            return b"", b""

    monkeypatch.setattr(monitor_system.subprocess, "Popen", lambda *a, **kw: EmptyProc())
    assert monitor_system.system_group("fixture.db")["data"]["gpu_reason"] == "no_devices"


def test_gpu_watch_cache_refresh_and_retry():
    import threading
    now_mono = 100.0
    calls = 0
    gate = threading.Event()
    gate.set()
    responses: list[dict[str, object]] = [
        {
            "gpu_status": "ok",
            "gpu_observed_at": 1000.0,
            "gpu_reason": None,
            "gpus": [{"index": 0, "name": "GPU0", "utilization_pct": 50, "vram_used_mib": 4096, "vram_total_mib": 8192}],
        },
        {"gpu_status": "unavailable", "gpu_observed_at": None, "gpu_reason": "timeout", "gpus": []},
        {
            "gpu_status": "ok",
            "gpu_observed_at": 1040.0,
            "gpu_reason": None,
            "gpus": [{"index": 0, "name": "GPU0", "utilization_pct": 10, "vram_used_mib": 1024, "vram_total_mib": 8192}],
        },
    ]

    def probe() -> dict[str, object]:
        nonlocal calls
        gate.wait(timeout=2.0)
        idx = min(calls, len(responses) - 1)
        calls += 1
        return dict(responses[idx])

    sampler = monitor_system.GpuWatchSampler(probe_fn=probe, monotonic_fn=lambda: now_mono)
    first = sampler.sample()
    assert first["gpu_refreshing"] is True and first["gpus"] == []
    while sampler._in_flight is not None:  # pyright: ignore[reportPrivateUsage]
        pass
    cached = sampler.sample()
    assert cached["gpu_status"] == "ok" and cached["gpu_observed_at"] == 1000.0 and calls == 1

    now_mono = 104.0
    assert sampler.sample()["gpu_observed_at"] == 1000.0 and calls == 1

    gate.clear()
    now_mono = 106.0
    refreshing = sampler.sample()
    assert refreshing["gpu_refreshing"] is True
    assert refreshing["gpu_age_seconds"] == pytest.approx(6.0)
    assert refreshing["gpus"] == responses[0]["gpus"]
    rendered = render_grouped_frame({"groups": {"system": {"status": "OK", "data": refreshing}}}, width=100)
    assert "(age 6s)" in rendered

    gate.set()
    while sampler._in_flight is not None:  # pyright: ignore[reportPrivateUsage]
        pass
    failed = sampler.sample()
    assert failed["gpu_status"] == "unavailable"
    assert failed["gpu_reason"] == "timeout"
    assert failed["gpus"] == []
    assert failed["gpu_observed_at"] == 1000.0

    now_mono = 120.0
    assert sampler.sample()["gpu_status"] == "unavailable" and calls == 2

    now_mono = 136.1
    sampler.sample()
    while sampler._in_flight is not None:  # pyright: ignore[reportPrivateUsage]
        pass
    recovered = sampler.sample()
    assert recovered["gpu_status"] == "ok" and recovered["gpu_observed_at"] == 1040.0 and calls == 3


def test_gpu_probe_skipped_when_system_not_selected(samples, monitor_cli, monkeypatch):
    called = False

    def fail_if_called() -> str | None:
        nonlocal called
        called = True
        return None

    monkeypatch.setattr(monitor_system, "resolve_nvidia_smi", fail_if_called)
    code, _ = monitor_cli("--snapshot", "--group", "activity", "--json")
    assert code == 0 and not called
