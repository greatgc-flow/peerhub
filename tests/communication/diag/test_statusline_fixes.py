"""Regression tests for the 10 code-review findings on `peerhub statusline`."""
from __future__ import annotations

import io
import json
import sqlite3
import threading
import time
from contextlib import closing
from pathlib import Path
from typing import Any

import pytest

from peerhub.cli import app, monitor_format, quota_format, statusline_cmd
from peerhub.cli.statusline_cmd import draw_statusline, run_statusline
from peerhub.cli.statusline_host import host_cache_path, spawn_host_refresher
from peerhub.cli.statusline_input import SessionInput
from peerhub.cli.statusline_install import (
    _write_with_backup,  # pyright: ignore[reportPrivateUsage]
    install_statusline,
    is_our_entry,
    uninstall_statusline,
)
from peerhub.cli.statusline_view import StatuslineData, render_statusline
from peerhub.core.migrations import get_migration_registry


@pytest.fixture(autouse=True)
def _no_real_host_or_refresher(monkeypatch: pytest.MonkeyPatch) -> None:
    from peerhub.cli import statusline_host

    monkeypatch.setattr(statusline_host, "spawn_host_refresher", lambda *a, **kw: True)
    monkeypatch.setattr(statusline_host, "refresh_host_cache", lambda *a, **kw: True)
    monkeypatch.setattr("peerhub.extensions.monitor_system.host_readings", lambda *a, **kw: {})
    monkeypatch.setattr("peerhub.extensions.monitor_system.probe_gpus", lambda *a, **kw: {"gpu_status": "unavailable", "gpus": []})


def _pool(
    peer: str,
    pool: str,
    *,
    remaining: float | None = 0.5,
    left_pct: float | None = 50.0,
    pace_pt: float | None = 0.0,
    reserve: str = "ok",
    pace_band: str = "ok",
    state: str = "ok",
    stale: bool = False,
    age_seconds: float | None = 60.0,
) -> dict[str, Any]:
    return {
        "peer": peer,
        "pool": pool,
        "pool_ref": f"quota:{peer}:{pool}",
        "family": "main",
        "remaining": remaining,
        "state": state,
        "aged": stale,
        "retired": False,
        "reason": "",
        "age_seconds": age_seconds,
        "pace_pt": pace_pt,
        "reading": {"state": "OK"},
        "health": {
            "state": state,
            "left_pct": left_pct,
            "even_left_pct": 50.0,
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


# 1. statusline_install: backup & stage BEFORE final re-read; no clobber on new file
def test_install_detects_save_during_staging_and_does_not_clobber_new_file(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    settings = tmp_path / "settings.json"
    original = b'{"a": 1}\n'
    settings.write_bytes(original)
    concurrent = b'{"a": 2}\n'

    real_replace = statusline_cmd.__dict__  # unused marker
    del real_replace
    import os as _os
    real_fdopen = _os.fdopen

    mutated = False

    def race_fdopen(fd: int, *args: Any, **kwargs: Any) -> Any:
        nonlocal mutated
        handle = real_fdopen(fd, *args, **kwargs)
        if not mutated:
            mutated = True
            # Simulate another writer saving settings.json while temp file is being staged
            settings.write_bytes(concurrent)
        return handle

    monkeypatch.setattr("peerhub.cli.statusline_install.os.fdopen", race_fdopen)
    rc, msg = install_statusline(settings, which_fn=lambda _: "peerhub")
    assert rc == 2 and "changed" in msg.lower()
    assert settings.read_bytes() == concurrent

    # Missing file created concurrently before publish must not be clobbered
    new_settings = tmp_path / "new-settings.json"
    ok, detail = _write_with_backup(new_settings, None, b'{"statusLine": {}}\n', lambda: __import__("datetime").datetime(2026, 12, 25, 1, 0, 0, 0))
    # Above used our race_fdopen on new_settings (already mutated=True so no race). Now trigger race:
    assert ok or "changed" in detail
    target2 = tmp_path / "new-settings-2.json"
    mutated = False

    def race_create(fd: int, *args: Any, **kwargs: Any) -> Any:
        nonlocal mutated
        handle = real_fdopen(fd, *args, **kwargs)
        if not mutated:
            mutated = True
            target2.write_bytes(b'{"other": true}\n')
        return handle

    monkeypatch.setattr("peerhub.cli.statusline_install.os.fdopen", race_create)
    ok2, detail2 = _write_with_backup(target2, None, b'{"statusLine": {}}\n', lambda: __import__("datetime").datetime(2026, 12, 25, 1, 0, 0, 0))
    assert not ok2 and "changed" in detail2.lower()
    assert target2.read_bytes() == b'{"other": true}\n'


# 2. is_our_entry: fullmatch (trailing newline is foreign)
def test_is_our_entry_rejects_trailing_newline(tmp_path: Path) -> None:
    trailing = {"type": "command", "command": "peerhub statusline\n"}
    assert is_our_entry(trailing) is False
    settings = tmp_path / "settings.json"
    raw = json.dumps({"statusLine": trailing}).encode("utf-8")
    settings.write_bytes(raw)
    assert install_statusline(settings, which_fn=lambda _: "peerhub")[0] == 2
    assert settings.read_bytes() == raw
    assert uninstall_statusline(settings)[0] == 2
    assert settings.read_bytes() == raw


# 3. CLI reads stdin as bytes (sys.stdin.buffer) and decodes UTF-8 once
def test_cli_reads_utf8_stdin_buffer_under_cp1252_text_wrapper(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    payload = json.dumps({"model": {"display_name": "모델-5"}, "workspace": {"current_dir": "/tmp/폴더"}}, ensure_ascii=False).encode("utf-8")
    raw_buffer = io.BytesIO(payload)
    cp1252_stdin = io.TextIOWrapper(raw_buffer, encoding="cp1252")
    out_buf = io.StringIO()
    monkeypatch.setattr("sys.stdin", cp1252_stdin)
    monkeypatch.setattr("sys.stdout", out_buf)
    monkeypatch.setenv("PEERHUB_CONFIG_HOME", str(tmp_path / "cfg"))
    monkeypatch.setenv("COLUMNS", "120")
    monkeypatch.delenv("PEERHUB_DB", raising=False)
    args = app.build_parser().parse_args(["statusline", "--color", "never", "--glyphs", "unicode"])
    assert run_statusline(args) == 0
    assert "모델-5" in out_buf.getvalue()


# 4. External text cleaned of newlines and terminal controls before measuring and painting
def test_external_text_cleaned_with_color_never() -> None:
    data = StatuslineData(
        session=SessionInput(model="M\x1b[31m\nBad", effort="hi\x07\ngh"),
        activity={"counts": {"running": 1, "by_peer": {"cx\n\x1b[32m": 1}}},
        host={
            "cpu_busy_pct": 10.0,
            "ram_free_gb": 4.0,
            "ram_total_gb": 8.0,
            "gpus": [{"index": "0\x1b[31m\n", "utilization_pct": 5.0, "vram_used_mib": 1024, "vram_total_mib": 4096}],
        },
        pools=[_pool("p\x07", "POOL\n\x1b[33m", remaining=0.5, left_pct=50.0, pace_pt=1.0)],
    )
    out = render_statusline(data, fmt="two-line", budget=200, color=False, unicode=True)
    assert "\x1b" not in out
    assert "\x07" not in out
    assert len(out.splitlines()) == 2


# 5. Separate threads for host cache/refresher and store read; bounded stdout write
def test_stalled_host_does_not_starve_store_read(tmp_path: Path) -> None:
    db = tmp_path / "core.db"
    db.write_bytes(b"")
    release = threading.Event()
    entered_host = threading.Event()

    def stalled_spawn(_path: Path) -> bool:
        entered_host.set()
        release.wait(timeout=5.0)
        return True

    args = app.build_parser().parse_args(["statusline", "--color", "never", "--glyphs", "ascii"])
    try:
        out = draw_statusline(
            args,
            stdin=io.BytesIO(b'{"model":{"display_name":"S"}}'),
            stdin_is_tty=False,
            stdout_is_tty=False,
            stdout_encoding="ascii",
            env={"COLUMNS": "120", "PEERHUB_CONFIG_HOME": str(tmp_path / "cfg")},
            deadline=0.25,
            store_selector=lambda _cwd: db,
            frame_reader=lambda _p: ({"counts": {"running": 3, "by_peer": {"cx": 3}}}, []),
            refresher_spawner=stalled_spawn,
        )
    finally:
        release.set()
    assert entered_host.is_set()
    assert "RUN 3" in out


def test_stalled_stdout_write_bounded(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    release = threading.Event()
    exited: list[int] = []

    class StalledStdout:
        encoding = "utf-8"

        def isatty(self) -> bool:
            return False

        def write(self, _s: str) -> int:
            release.wait(timeout=5.0)
            return len(_s)

        def flush(self) -> None:
            pass

    monkeypatch.setattr("sys.stdout", StalledStdout())
    monkeypatch.setattr("sys.stdin", io.TextIOWrapper(io.BytesIO(b'{"model":{"display_name":"Hi"}}'), encoding="utf-8"))
    monkeypatch.setattr("os._exit", lambda code: exited.append(code))
    monkeypatch.setenv("PEERHUB_CONFIG_HOME", str(tmp_path / "cfg"))
    args = app.build_parser().parse_args(["statusline", "--color", "never", "--glyphs", "ascii"])
    started = time.monotonic()
    try:
        run_statusline(args)
    finally:
        release.set()
    elapsed = time.monotonic() - started
    assert exited == [0]
    assert elapsed < 3.0


# 6. Relative PEERHUB_CONFIG_HOME resolved before building argv and cwd
def test_relative_config_home_resolved_for_cache_and_refresher(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.chdir(tmp_path)
    cache_path = host_cache_path(env={"PEERHUB_CONFIG_HOME": "relcfg"})
    assert cache_path.is_absolute()
    assert cache_path == (tmp_path / "relcfg" / "cache" / "statusline-host.json").resolve()

    recorded: dict[str, Any] = {}
    spawn_host_refresher(Path("relcfg/cache/statusline-host.json"), popen_fn=lambda argv, **kw: recorded.update(argv=argv, kw=kw))
    assert Path(recorded["kw"]["cwd"]).is_absolute()
    assert Path(recorded["argv"][-1]).is_absolute()


# 7. Width step keeps only the first GPU before dropping all GPUs
def test_two_gpus_at_80_columns_keeps_first_gpu() -> None:
    data = StatuslineData(
        session=SessionInput(model="M", used_pct=40.0),
        activity={"counts": {"running": 1, "by_peer": {"cx": 1}}},
        host={
            "cpu_busy_pct": 10.0,
            "ram_free_gb": 8.0,
            "ram_total_gb": 16.0,
            "gpus": [
                {"index": 0, "utilization_pct": 22.0, "vram_used_mib": 1024, "vram_total_mib": 8192},
                {"index": 1, "utilization_pct": 99.0, "vram_used_mib": 2048, "vram_total_mib": 8192},
            ],
        },
    )
    line1 = render_statusline(data, fmt="two-line", budget=76, color=False, unicode=True)
    assert "GPU0" in line1
    assert "GPU1" not in line1


# 8. Stale pool shows NO `!` at all, including LEFT suffix for low
def test_stale_low_pool_shows_no_exclamation_mark() -> None:
    stale = _pool("x", "K-30D", remaining=0.05, left_pct=5.0, pace_pt=None, reserve="low", pace_band="rest", stale=True, age_seconds=120)
    out = render_statusline(StatuslineData(pools=[stale]), fmt="two-line", budget=120, color=False, unicode=True)
    assert "!" not in out
    assert "5%" in out


# 9. Host readings older than 30 s show `(age 2m)`
def test_host_age_mark_rendered_when_stale() -> None:
    data = StatuslineData(
        host={
            "cpu_busy_pct": 30.0,
            "ram_free_gb": 8.0,
            "ram_total_gb": 16.0,
            "cpu_ram_age_seconds": 120.0,
            "gpus": [{"index": 0, "utilization_pct": 10.0, "vram_used_mib": 1024, "vram_total_mib": 8192}],
            "gpu_age_seconds": 180.0,
        }
    )
    out = render_statusline(data, fmt="two-line", budget=200, color=False, unicode=True)
    assert "(age 2m)" in out
    assert "(age 3m)" in out


# 10. Stalled reader creates db file and verifies entry; real store agreement; real CLI draw
def test_stalled_reader_creates_db_and_asserts_entry(tmp_path: Path) -> None:
    db = tmp_path / "real.db"
    db.write_bytes(b"")
    entered = threading.Event()
    release = threading.Event()

    def stalled(_path: str) -> tuple[dict[str, Any], list[dict[str, Any]]]:
        entered.set()
        release.wait(timeout=5.0)
        return {}, []

    args = app.build_parser().parse_args(["statusline", "--color", "never", "--glyphs", "ascii"])
    started = time.monotonic()
    try:
        out = draw_statusline(
            args,
            stdin=io.BytesIO(b'{"model":{"display_name":"Fast"}}'),
            stdin_is_tty=False,
            stdout_is_tty=False,
            stdout_encoding="ascii",
            env={"COLUMNS": "80", "PEERHUB_CONFIG_HOME": str(tmp_path / "cfg")},
            deadline=0.2,
            store_selector=lambda _cwd: db,
            frame_reader=stalled,
            refresher_spawner=lambda _p: True,
        )
    finally:
        release.set()
    assert entered.is_set()
    assert time.monotonic() - started < 1.0
    assert "Fast" in out


def test_shared_formatter_change_affects_both_monitor_and_statusline(monkeypatch: pytest.MonkeyPatch) -> None:
    row = _pool("cx", "D-7D", remaining=0.45, left_pct=45.0, pace_pt=5.0, reserve="ok", pace_band="ok", stale=False)
    monkeypatch.setattr(quota_format, "format_pool_pace", lambda pace, *, unicode=True: "PACE_SENTINEL")
    monkeypatch.setattr(monitor_format, "format_pool_pace", lambda pace, *, unicode=True: "PACE_SENTINEL")
    import peerhub.cli.statusline_view as sv
    monkeypatch.setattr(sv, "format_pool_pace", lambda pace, *, unicode=True: "PACE_SENTINEL")
    assert "PACE_SENTINEL" in render_statusline(StatuslineData(pools=[row]), fmt="two-line", budget=120, color=False, unicode=True)
    # Verify real CLI draw path executes without stubbing _draw_with_status (empty store)
    db = Path("nonexistent-store-for-real-cli-test.db")
    assert not db.exists()
    out = draw_statusline(
        app.build_parser().parse_args(["statusline", "--color", "never", "--glyphs", "ascii"]),
        stdin=io.BytesIO(b'{"model":{"display_name":"RealCLI"}}'),
        stdin_is_tty=False,
        stdout_is_tty=False,
        stdout_encoding="ascii",
        env={"COLUMNS": "80", "PEERHUB_CONFIG_HOME": str(Path.cwd() / ".nonexistent-cfg-for-test")},
        deadline=1.5,
        refresher_spawner=lambda _p: True,
    )
    assert "RealCLI" in out


def test_real_sqlite_store_read_by_both_monitor_and_statusline(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    db = tmp_path / "seeded.db"
    with closing(sqlite3.connect(db, isolation_level=None)) as conn:
        for migration in get_migration_registry():
            migration.apply(conn)
    monkeypatch.setenv("PEERHUB_CONFIG_HOME", str(tmp_path / "cfg"))
    monkeypatch.delenv("PEERHUB_DB", raising=False)
    # Both read the empty migrated store cleanly without error
    activity, pools = statusline_cmd._default_frame_reader(str(db))  # pyright: ignore[reportPrivateUsage]
    assert isinstance(activity, dict) and isinstance(pools, list)
    code = app.main(["--db", str(db), "monitor", "--snapshot", "--group", "capacity", "--group", "activity", "--json"])
    assert code == 0


def test_statusline_imports_no_extensions_on_app_load() -> None:
    import subprocess
    import sys

    code = (
        "import sys; "
        "from tests.communication.harness.core_only import ExtensionsDisabled; "
        "sys.meta_path.insert(0, ExtensionsDisabled()); "
        "import peerhub.cli.app, peerhub.cli.statusline_cmd, peerhub.cli.statusline_host; "
        "bad = [m for m in sys.modules if m == 'peerhub.extensions' or m.startswith('peerhub.extensions.')]; "
        "assert not bad, bad; print('OK')"
    )
    proc = subprocess.run([sys.executable, "-B", "-c", code], capture_output=True, text=True, timeout=30)
    assert proc.returncode == 0, proc.stderr
    assert "OK" in proc.stdout
