"""Regression tests for round-2 review fixes on `peerhub statusline`."""
from __future__ import annotations

import io
import json
import os
import stat
import sys
import threading
import time
from datetime import datetime
from pathlib import Path
from typing import Any

import pytest

from peerhub.cli import app, statusline_cmd, statusline_host
from peerhub.cli.statusline_cmd import DRAW_DEADLINE_SECONDS, run_statusline
from peerhub.cli.statusline_install import _write_with_backup, install_statusline  # pyright: ignore[reportPrivateUsage]


@pytest.fixture(autouse=True)
def _no_real_host_or_refresher(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(statusline_host, "spawn_host_refresher", lambda *a, **kw: True)
    monkeypatch.setattr(statusline_host, "refresh_host_cache", lambda *a, **kw: True)
    monkeypatch.setattr("peerhub.extensions.monitor_system.host_readings", lambda *a, **kw: {})
    monkeypatch.setattr("peerhub.extensions.monitor_system.probe_gpus", lambda *a, **kw: {"gpu_status": "unavailable", "gpus": []})


def test_utf8_stdin_ensure_ascii_false_under_cp1252(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    raw = json.dumps(
        {"model": {"display_name": "모델-5"}, "workspace": {"current_dir": "/tmp/폴더"}},
        ensure_ascii=False,
    ).encode("utf-8")
    monkeypatch.setattr("sys.stdin", io.TextIOWrapper(io.BytesIO(raw), encoding="cp1252"))
    out = io.StringIO()
    monkeypatch.setattr("sys.stdout", out)
    monkeypatch.setenv("PEERHUB_CONFIG_HOME", str(tmp_path / "cfg"))
    monkeypatch.setenv("COLUMNS", "120")
    monkeypatch.delenv("PEERHUB_DB", raising=False)
    args = app.build_parser().parse_args(["statusline", "--color", "never", "--glyphs", "unicode"])
    assert run_statusline(args) == 0
    assert "모델-5" in out.getvalue()


def test_backup_uses_exclusive_0o600_open_and_preserves_mode(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    target = tmp_path / "settings.json"
    target.write_bytes(b'{"a": 1}\n')
    seen_open: list[tuple[int, int]] = []
    seen_chmod: list[tuple[Path, int]] = []
    real_open = os.open
    real_chmod = os.chmod

    def track_open(path: Any, flags: int, mode: int = 0o777, *args: Any, **kwargs: Any) -> int:
        if "bak-" in str(path):
            seen_open.append((flags, mode))
        return real_open(path, flags, mode, *args, **kwargs)

    def track_chmod(path: Any, mode: int) -> None:
        seen_chmod.append((Path(path), mode))
        real_chmod(path, mode)

    monkeypatch.setattr("peerhub.cli.statusline_install.os.open", track_open)
    monkeypatch.setattr("peerhub.cli.statusline_install.os.chmod", track_chmod)
    ok, _ = _write_with_backup(target, b'{"a": 1}\n', b'{"a": 2}\n', lambda: datetime(2026, 12, 25, 1, 2, 3, 0))
    assert ok
    assert seen_open and (seen_open[0][0] & os.O_EXCL) and seen_open[0][1] == 0o600
    orig_mode = stat.S_IMODE(target.stat().st_mode)
    assert any(mode == orig_mode for _, mode in seen_chmod)


def test_new_settings_published_via_atomic_rename_without_overwrite(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    target = tmp_path / "new-settings.json"
    called: list[str] = []
    if sys.platform == "win32":
        real_rename = os.rename

        def track_rename(src: Any, dst: Any) -> None:
            called.append("rename")
            real_rename(src, dst)

        monkeypatch.setattr("peerhub.cli.statusline_install.os.rename", track_rename)
    else:
        real_link = os.link

        def track_link(src: Any, dst: Any) -> None:
            called.append("link")
            real_link(src, dst)

        monkeypatch.setattr("peerhub.cli.statusline_install.os.link", track_link)
    ok, _ = _write_with_backup(target, None, b'{"statusLine": {}}\n', lambda: datetime(2026, 12, 25, 1, 2, 3, 0))
    assert ok
    assert called == (["rename"] if sys.platform == "win32" else ["link"])
    assert json.loads(target.read_text(encoding="utf-8")) == {"statusLine": {}}


def test_staging_mkdir_error_returns_exit_2(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    settings = tmp_path / "locked" / "settings.json"

    def deny_mkdir(self: Path, *args: Any, **kwargs: Any) -> None:
        raise PermissionError("denied")

    monkeypatch.setattr(Path, "mkdir", deny_mkdir)
    rc, msg = install_statusline(settings, which_fn=lambda _: "peerhub")
    assert rc == 2 and "refused" in msg.lower()


def test_closed_stdout_pipe_calls_os_exit_zero(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    exited: list[int] = []

    class BrokenStdout:
        encoding = "utf-8"

        def isatty(self) -> bool:
            return False

        def write(self, _s: str) -> int:
            raise BrokenPipeError("pipe closed")

        def flush(self) -> None:
            pass

    monkeypatch.setattr("sys.stdout", BrokenStdout())
    monkeypatch.setattr("sys.stdin", io.TextIOWrapper(io.BytesIO(b'{"model":{"display_name":"Hi"}}'), encoding="utf-8"))
    monkeypatch.setattr("os._exit", lambda code: exited.append(code))
    monkeypatch.setenv("PEERHUB_CONFIG_HOME", str(tmp_path / "cfg"))
    args = app.build_parser().parse_args(["statusline", "--color", "never", "--glyphs", "ascii"])
    run_statusline(args)
    assert exited == [0]


def test_statusline_json_refused_exit_2(capsys: pytest.CaptureFixture[str]) -> None:
    for argv in (
        ["statusline", "--json"],
        ["statusline", "status", "--json"],
        ["statusline", "install", "--json"],
        ["statusline", "uninstall", "--json"],
        ["statusline", "refresh-host", "--json"],
    ):
        rc = app.main(argv)
        assert rc == 2, argv
        err = capsys.readouterr().err
        assert "json" in err.lower()


def test_statusline_explicit_db_passed_to_store_selector(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    explicit_db = tmp_path / "explicit.db"
    seen: list[Path | None] = []
    monkeypatch.setattr(statusline_cmd, "_default_frame_reader", lambda p: (seen.append(Path(p)) or {}, []))
    monkeypatch.setattr("sys.stdin", io.TextIOWrapper(io.BytesIO(b'{"model":{"display_name":"DB"}}'), encoding="utf-8"))
    monkeypatch.setenv("PEERHUB_CONFIG_HOME", str(tmp_path / "cfg"))
    explicit_db.write_bytes(b"")
    rc = app.main(["--db", str(explicit_db), "statusline", "--color", "never", "--glyphs", "ascii"])
    assert rc == 0
    assert seen == [explicit_db]
