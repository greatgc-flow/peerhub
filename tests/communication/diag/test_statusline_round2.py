"""Statusline publishing and CLI failure handling."""
from __future__ import annotations

import json
import os
import stat
import sys
from datetime import datetime
from pathlib import Path
from typing import Any

import pytest

from peerhub.cli import app, main
from peerhub.cli.statusline_install import _write_with_backup, install_statusline  # pyright: ignore[reportPrivateUsage]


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
    rc, msg = install_statusline(settings, which_fn=lambda _: str(tmp_path / "peerhub"))
    assert rc == 2 and "refused" in msg.lower()


def test_statusline_json_refused_exit_2(capsys: pytest.CaptureFixture[str]) -> None:
    for argv in (
        ["statusline", "--json"],
        ["statusline", "status", "--json"],
        ["statusline", "install", "--json"],
        ["statusline", "uninstall", "--json"],
    ):
        rc = app.main(argv)
        assert rc == 2, argv
        err = capsys.readouterr().err
        assert "json" in err.lower()


@pytest.mark.parametrize("action", [[], ["install"]])
def test_statusline_max_lines_must_be_positive(action: list[str], capsys: pytest.CaptureFixture[str]) -> None:
    with pytest.raises(SystemExit) as exc:
        main(["statusline", *action, "--max-lines", "0"])
    assert exc.value.code == 2
    assert "at least 1" in capsys.readouterr().err
