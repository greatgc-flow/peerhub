"""Tests for `peerhub statusline` command, host cache/refresher, and settings install/uninstall/status."""
from __future__ import annotations

import io
import json
import os
import threading
import time
from datetime import datetime
from pathlib import Path
from typing import Any

import pytest

from peerhub.cli import app
from peerhub.cli.statusline_cmd import draw_statusline
from peerhub.cli.statusline_host import (
    HOST_EXPIRE_SECONDS,
    HOST_STALE_SECONDS,
    host_cache_path,
    host_due,
    project_host_for_draw,
    read_host_cache,
    refresh_host_cache,
    spawn_host_refresher,
    write_host_cache,
)
from peerhub.cli.statusline_install import (
    build_statusline_entry,
    install_statusline,
    is_our_entry,
    splice_statusline,
    statusline_status,
    uninstall_statusline,
    user_settings_path,
)
from peerhub.extensions.monitor_system import GPU_WATCH_CACHE_SECONDS, GPU_WATCH_RETRY_SECONDS


@pytest.fixture(autouse=True)
def _no_real_host_or_refresher(monkeypatch: pytest.MonkeyPatch) -> None:
    from peerhub.cli import statusline_host

    monkeypatch.setattr(statusline_host, "spawn_host_refresher", lambda *a, **kw: True)
    monkeypatch.setattr("peerhub.extensions.monitor_system.host_readings", lambda *a, **kw: {})
    monkeypatch.setattr("peerhub.extensions.monitor_system.probe_gpus", lambda *a, **kw: {"gpu_status": "unavailable", "gpus": []})


# ---------------------------------------------------------------------------
# 1. Host cache & refresher
# ---------------------------------------------------------------------------


def test_host_due_and_retry_timing() -> None:
    now = 1000.0
    assert host_due({}, now) == (True, True)
    fresh = {"cpu_ram_at": now - 1.0, "gpu_good_at": now - 1.0, "gpu_attempt_at": now - 1.0, "gpu_last_failed": False}
    assert host_due(fresh, now) == (False, False)

    stale_cpu = {**fresh, "cpu_ram_at": now - GPU_WATCH_CACHE_SECONDS - 0.1}
    assert host_due(stale_cpu, now) == (True, False)

    failed_recent = {
        "cpu_ram_at": now - 1.0,
        "gpu_good_at": now - 60.0,
        "gpu_attempt_at": now - 5.0,
        "gpu_last_failed": True,
    }
    assert host_due(failed_recent, now) == (False, False)

    failed_due = {**failed_recent, "gpu_attempt_at": now - GPU_WATCH_RETRY_SECONDS - 0.1}
    assert host_due(failed_due, now) == (False, True)


def test_refresh_host_cache_samples_only_due_and_preserves_last_good_gpu(tmp_path: Path) -> None:
    cache_file = tmp_path / "cache" / "statusline-host.json"
    calls: list[str] = []
    now = 1000.0

    def fake_host() -> dict[str, Any]:
        calls.append("host")
        return {"cpu_busy_pct": 25.0, "ram_free_gb": 10.0, "ram_total_gb": 48.0}

    def fake_gpu_ok() -> dict[str, Any]:
        calls.append("gpu")
        return {"gpu_status": "ok", "gpus": [{"index": 0, "utilization_pct": 40, "vram_used_mib": 2048, "vram_total_mib": 8192}]}

    assert refresh_host_cache(cache_file, now_fn=lambda: now, host_fn=fake_host, gpu_fn=fake_gpu_ok) is True
    assert calls == ["host", "gpu"]
    saved = read_host_cache(cache_file)
    assert saved["cpu_busy_pct"] == 25.0
    assert saved["gpus"][0]["index"] == 0
    assert saved["gpu_last_failed"] is False

    # 2 seconds later: nothing due
    calls.clear()
    assert refresh_host_cache(cache_file, now_fn=lambda: now + 2.0, host_fn=fake_host, gpu_fn=fake_gpu_ok) is True
    assert calls == []

    # 6 seconds later: both due, GPU fails -> last good GPU preserved, cpu updated
    def fake_gpu_fail() -> dict[str, Any]:
        calls.append("gpu_fail")
        return {"gpu_status": "unavailable", "gpus": []}

    assert refresh_host_cache(cache_file, now_fn=lambda: now + 6.0, host_fn=fake_host, gpu_fn=fake_gpu_fail) is True
    assert calls == ["host", "gpu_fail"]
    saved2 = read_host_cache(cache_file)
    assert saved2["gpu_last_failed"] is True
    assert saved2["gpus"][0]["index"] == 0  # preserved

    # 12 seconds later (6 s since failure): CPU due, GPU NOT due (30 s retry)
    calls.clear()
    assert refresh_host_cache(cache_file, now_fn=lambda: now + 12.0, host_fn=fake_host, gpu_fn=fake_gpu_fail) is True
    assert calls == ["host"]


def test_project_host_for_draw_age_and_expiry() -> None:
    now = 5000.0
    cache = {
        "cpu_ram_at": now - (HOST_STALE_SECONDS + 90),
        "cpu_busy_pct": 30.0,
        "ram_free_gb": 8.0,
        "ram_total_gb": 16.0,
        "gpu_good_at": now - (HOST_EXPIRE_SECONDS + 10),
        "gpus": [{"index": 0, "utilization_pct": 50, "vram_used_mib": 1024, "vram_total_mib": 8192}],
    }
    projected = project_host_for_draw(cache, now)
    assert projected["cpu_busy_pct"] == 30.0
    assert projected["cpu_ram_age_seconds"] == pytest.approx(HOST_STALE_SECONDS + 90)
    assert "gpus" not in projected  # expired > 1 h


def test_spawn_host_refresher_uses_helper_python_and_cache_cwd(tmp_path: Path) -> None:
    cache_file = tmp_path / "cache" / "statusline-host.json"
    recorded: dict[str, Any] = {}

    def fake_popen(argv: list[str], **kwargs: Any) -> object:
        recorded["argv"] = argv
        recorded["kwargs"] = kwargs
        return object()

    assert spawn_host_refresher(cache_file, popen_fn=fake_popen) is True
    argv = recorded["argv"]
    assert "-I" in argv and "-S" in argv and "-B" in argv
    assert recorded["kwargs"]["cwd"] == str(cache_file.parent)
    assert recorded["kwargs"]["close_fds"] is True


def test_host_cache_path_uses_config_home(tmp_path: Path) -> None:
    assert host_cache_path(tmp_path) == tmp_path / "cache" / "statusline-host.json"


# ---------------------------------------------------------------------------
# 2. Byte-keeping settings splice, install, uninstall, status
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(("name", "raw"), [
    ("empty", b"{}"),
    ("empty_crlf", b"{\r\n}\r\n"),
    ("bom_4spaces_single", b'\xef\xbb\xbf{\r\n    "a": 1\r\n}\r\n'),
    ("tabs_multiple", b'{\n\t"a": 1,\n\t"b": 2\n}\n'),
])
def test_splice_add_preserves_other_bytes(name: str, raw: bytes) -> None:
    entry = {"type": "command", "command": "peerhub statusline --glyphs unicode"}
    out = splice_statusline(raw, entry)
    assert out.startswith(b"\xef\xbb\xbf") == raw.startswith(b"\xef\xbb\xbf")
    parsed = json.loads(out.decode("utf-8-sig"))
    old = json.loads(raw.decode("utf-8-sig"))
    assert parsed == {**old, "statusLine": entry}
    if b"\r\n" in raw:
        assert b"\r\n" in out
    if b"\t" in raw:
        assert b'\t"a": 1' in out


@pytest.mark.parametrize("raw", [
    b'{"statusLine": {"type": "command", "command": "old"}}',
    b'{\n  "statusLine": {"type": "command", "command": "old"},\n  "b": 2\n}\n',
    b'{\n  "a": 1,\n  "statusLine": {"type": "command", "command": "old"},\n  "b": 2\n}\n',
    b'{\n  "a": 1,\n  "statusLine": {"type": "command", "command": "old"}\n}\n',
])
def test_splice_remove_first_middle_last_only(raw: bytes) -> None:
    out = splice_statusline(raw, None)
    old = json.loads(raw.decode("utf-8-sig"))
    old.pop("statusLine")
    assert json.loads(out.decode("utf-8-sig")) == old


def test_is_our_entry_and_build() -> None:
    entry = build_statusline_entry("bars", existing={"padding": 1, "type": "command", "command": "old"})
    assert entry == {"padding": 1, "type": "command", "command": "peerhub statusline --glyphs unicode --format bars"}
    assert is_our_entry(entry) is True
    assert is_our_entry({"type": "command", "command": "peerhub statusline"}) is True
    assert is_our_entry({"type": "command", "command": "other-tool"}) is False
    assert is_our_entry({"type": "command", "command": "peerhub statusline --extra"}) is False
    assert is_our_entry({"type": "prompt", "command": "peerhub statusline"}) is False


def test_install_idempotent_foreign_uninstall_and_dry_run(tmp_path: Path) -> None:
    settings = tmp_path / ".claude" / "settings.json"
    now = datetime(2026, 12, 25, 12, 0, 0, 123456)

    # dry-run creates nothing
    rc, msg = install_statusline(settings, dry_run=True, now_fn=lambda: now, which_fn=lambda _: "peerhub")
    assert rc == 0 and not settings.exists() and "statusLine" in msg

    # install creates file
    rc, msg = install_statusline(settings, now_fn=lambda: now, which_fn=lambda _: "peerhub")
    assert rc == 0 and settings.exists()
    first_bytes = settings.read_bytes()

    # idempotent: no write, no backup
    rc, msg = install_statusline(settings, now_fn=lambda: now, which_fn=lambda _: "peerhub")
    assert rc == 0 and "already installed" in msg
    assert list(settings.parent.glob("settings.json.bak-*")) == []

    # change flags -> updates and backs up
    rc, _ = install_statusline(settings, fmt="compact", now_fn=lambda: now, which_fn=lambda _: "peerhub")
    assert rc == 0
    assert len(list(settings.parent.glob("settings.json.bak-*"))) == 1
    assert "--format compact" in settings.read_text(encoding="utf-8")

    # status sees installed
    rc, status_msg = statusline_status(settings, cwd=tmp_path)
    assert rc == 0 and "installed" in status_msg

    # uninstall removes ours
    rc, _ = uninstall_statusline(settings, now_fn=lambda: datetime(2026, 12, 25, 12, 0, 1, 0))
    assert rc == 0
    assert "statusLine" not in json.loads(settings.read_text(encoding="utf-8"))

    # uninstall again -> says not installed, exit 0
    rc, msg = uninstall_statusline(settings)
    assert rc == 0 and "not installed" in msg.lower()

    # foreign entry refused without --force, kept by uninstall
    settings.write_bytes(b'{"statusLine": {"type": "command", "command": "custom"}}\n')
    rc, _ = install_statusline(settings, which_fn=lambda _: "peerhub")
    assert rc == 2
    rc, msg = statusline_status(settings, cwd=tmp_path)
    assert rc == 0 and "foreign entry" in msg
    rc, _ = uninstall_statusline(settings)
    assert rc == 2

    # --force replaces foreign entry
    rc, _ = install_statusline(settings, force=True, now_fn=lambda: datetime(2026, 12, 25, 12, 0, 2, 0), which_fn=lambda _: "peerhub")
    assert rc == 0
    assert is_our_entry(json.loads(settings.read_text(encoding="utf-8"))["statusLine"])


@pytest.mark.parametrize("bad_bytes", [
    b"{not json",
    b"[]",
    b'{"statusLine": 1, "statusLine": 2}',
])
def test_install_refuses_bad_settings_with_exit_2(tmp_path: Path, bad_bytes: bytes) -> None:
    settings = tmp_path / "settings.json"
    settings.write_bytes(bad_bytes)
    rc, _ = install_statusline(settings, which_fn=lambda _: "peerhub")
    assert rc == 2
    assert settings.read_bytes() == bad_bytes


def test_user_settings_path_respects_claude_config_dir(tmp_path: Path) -> None:
    assert user_settings_path({"CLAUDE_CONFIG_DIR": str(tmp_path)}) == tmp_path / "settings.json"


def test_status_names_project_override(tmp_path: Path) -> None:
    user_settings = tmp_path / "user" / "settings.json"
    user_settings.parent.mkdir()
    user_settings.write_bytes(json.dumps({"statusLine": build_statusline_entry()}).encode())
    proj = tmp_path / "repo"
    (proj / ".claude").mkdir(parents=True)
    (proj / ".claude" / "settings.local.json").write_bytes(b'{"statusLine": {"type": "command", "command": "x"}}')
    rc, msg = statusline_status(user_settings, cwd=proj)
    assert rc == 0 and "settings.local.json" in msg


# ---------------------------------------------------------------------------
# 3. Draw command & deadline
# ---------------------------------------------------------------------------


def test_draw_statusline_missing_store_never_creates_and_uses_other_sections(tmp_path: Path) -> None:
    missing_db = tmp_path / "does-not-exist" / ".peerhub" / "core.db"
    spawned: list[Path] = []
    args = app.build_parser().parse_args(["statusline", "--format", "two-line", "--color", "never", "--glyphs", "ascii"])
    out = draw_statusline(
        args,
        stdin=io.BytesIO(b'{"model":{"display_name":"Fable 5.2"},"effort":{"level":"high"}}'),
        stdin_is_tty=False,
        stdout_is_tty=False,
        stdout_encoding="ascii",
        env={"COLUMNS": "120", "PEERHUB_CONFIG_HOME": str(tmp_path / "cfg")},
        deadline=1.5,
        store_selector=lambda cwd: missing_db,
        refresher_spawner=lambda path: spawned.append(path) or True,
    )
    assert "Fable 5.2/high" in out
    assert not missing_db.exists()
    assert len(spawned) == 1


def test_draw_statusline_deadline_drops_stalled_section(tmp_path: Path) -> None:
    started = time.monotonic()
    release = threading.Event()

    def stalled_reader(_db: str) -> tuple[dict[str, Any], list[dict[str, Any]]]:
        release.wait(timeout=5.0)
        return {}, []

    args = app.build_parser().parse_args(["statusline", "--format", "two-line", "--color", "never", "--glyphs", "ascii"])
    try:
        out = draw_statusline(
            args,
            stdin=io.BytesIO(b'{"model":{"display_name":"Fast"}}'),
            stdin_is_tty=False,
            stdout_is_tty=False,
            stdout_encoding="ascii",
            env={"COLUMNS": "80", "PEERHUB_CONFIG_HOME": str(tmp_path / "cfg")},
            deadline=0.15,
            store_selector=lambda cwd: tmp_path / "fake.db",
            frame_reader=stalled_reader,
            refresher_spawner=lambda path: True,
        )
    finally:
        release.set()
    elapsed = time.monotonic() - started
    assert elapsed < 1.0
    assert "Fast" in out
