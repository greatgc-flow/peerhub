"""Exercise the shared NVIDIA reader without a driver or child process."""
from __future__ import annotations

import argparse
import io
import struct
import threading
import time
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from peerhub.cli import statusline_cmd
from peerhub.extensions import monitor_system

_MIB = 1024**2


@pytest.fixture
def driver(monkeypatch):
    calls = []
    cards = [(b"RTX One", 0, 2048 * _MIB + 3 * _MIB // 4, 16384 * _MIB + _MIB // 2),
             (b"RTX Two", 72, 4096 * _MIB + _MIB // 4, 8192 * _MIB)]

    def init():
        calls.append("init")
        return 0

    def shutdown():
        calls.append("shutdown")
        return 0

    def count(out):
        out._obj.value = len(cards)
        return 0

    def handle(index, out):
        out._obj.value = index.value + 1
        return 0

    def name(device, out, size):
        out.value = cards[device.value - 1][0]
        assert len(out.value) < size.value
        return 0

    def utilization(device, out):
        out._obj.gpu = cards[device.value - 1][1]
        return 0

    def memory(device, out):
        out._obj.used = cards[device.value - 1][2] + 128 * _MIB
        out._obj.total = cards[device.value - 1][3]
        return 0

    def memory_v2(device, out):
        layout = struct.Struct("@IQQQQ")  # version, total, reserved, free, used
        version = layout.unpack_from(out._obj)[0]
        assert version == (layout.size | (2 << 24))
        used, total = cards[device.value - 1][2:]
        reserved = 128 * _MIB
        layout.pack_into(out._obj, 0, version, total, reserved, total - reserved - used, used)
        return 0

    nvml = SimpleNamespace(
        nvmlInit_v2=init, nvmlShutdown=shutdown, nvmlDeviceGetCount_v2=count,
        nvmlDeviceGetHandleByIndex_v2=handle, nvmlDeviceGetName=name,
        nvmlDeviceGetUtilizationRates=utilization, nvmlDeviceGetMemoryInfo=memory,
        nvmlDeviceGetMemoryInfo_v2=memory_v2,
    )
    monkeypatch.setattr(monitor_system, "_load_nvml", lambda: nvml)
    monkeypatch.setattr(monitor_system, "resolve_nvidia_smi", lambda: "nvidia-smi")

    def unexpected_process(*args, **kwargs):
        pytest.fail("GPU reader started a process")

    monkeypatch.setattr(monitor_system.subprocess, "Popen", unexpected_process)
    return nvml, cards, calls


def test_nvml_two_cards_without_a_process(driver):
    _, _, calls = driver
    result = monitor_system.probe_gpus(wall_fn=lambda: 100.0)
    assert result == {
        "gpu_status": "ok", "gpu_observed_at": 100.0, "gpu_reason": None,
        "gpus": [
            {"index": 0, "name": "RTX One", "utilization_pct": 0,
             "vram_used_mib": 2049, "vram_total_mib": 16385},
            {"index": 1, "name": "RTX Two", "utilization_pct": 72,
             "vram_used_mib": 4096, "vram_total_mib": 8192},
        ],
    }
    assert calls == ["init", "shutdown"]


def test_nvml_no_devices_without_a_process(driver):
    _, cards, calls = driver
    cards.clear()
    assert monitor_system.probe_gpus() == {
        "gpu_status": "unavailable", "gpu_observed_at": None,
        "gpu_reason": "no_devices", "gpus": [],
    }
    assert calls == ["init", "shutdown"]


@pytest.mark.parametrize("function,csv_row", [
    ("nvmlDeviceGetUtilizationRates", "1, RTX Two, [N/A], 4096, 8192\n"),
    ("nvmlDeviceGetMemoryInfo_v2", "1, RTX Two, 72, [N/A], [N/A]\n"),
])
def test_nvml_unsupported_field_keeps_both_cards(driver, monkeypatch, function, csv_row):
    nvml, _, calls = driver
    read = getattr(nvml, function)
    monkeypatch.setattr(nvml, function, lambda device, out: 3 if device.value == 2 else read(device, out))
    gpus, status, reason = monitor_system.parse_nvidia_smi_csv("0, RTX One, 0, 2049, 16385\n" + csv_row)
    assert monitor_system.probe_gpus(wall_fn=lambda: 100.0) == {
        "gpu_status": status, "gpu_observed_at": 100.0, "gpu_reason": reason, "gpus": gpus,
    }
    assert calls == ["init", "shutdown"]


@pytest.mark.parametrize("failure", ["missing", "missing-v2", "error"])
def test_nvml_failure_falls_back_once(driver, monkeypatch, failure):
    nvml, _, calls = driver
    fallback = []

    def missing():
        calls.append("load")
        raise OSError("NVML absent")

    def smi(_argv, **_kwargs):
        fallback.append("smi")
        return SimpleNamespace(returncode=0, communicate=lambda *, timeout: (b"0, RTX, 5, 1, 2\n", b""))

    if failure == "missing":
        monkeypatch.setattr(monitor_system, "_load_nvml", missing)
    elif failure == "missing-v2":
        del nvml.nvmlDeviceGetMemoryInfo_v2
    else:
        nvml.nvmlDeviceGetUtilizationRates = lambda *_: 4
    monkeypatch.setattr(monitor_system.subprocess, "Popen", smi)
    result = monitor_system.probe_gpus()
    assert calls == {"missing": ["load"], "missing-v2": [], "error": ["init", "shutdown"]}[failure]
    assert fallback == ["smi"]
    assert result["gpu_status"] == "ok"
    assert result["gpus"][0]["utilization_pct"] == 5


def test_nvidia_smi_skips_spawn_with_too_little_cleanup_time(driver):
    nvml, _, _ = driver
    nvml.nvmlInit_v2 = lambda: 4
    assert monitor_system.probe_gpus(timeout=0.05)["gpu_reason"] == "timeout"


def _draw() -> str:
    return statusline_cmd.draw_statusline(
        argparse.Namespace(color="never", glyphs="ascii", max_lines=2),
        stdin=io.BytesIO(b'{"model":{"display_name":"Test"}}'),
        stdout_encoding="ascii", env={"COLUMNS": "120"}, store_selector=lambda _: None,
    )


def test_statusline_and_monitor_share_nvml_reader(driver, monkeypatch):
    _, _, calls = driver
    monkeypatch.setattr(monitor_system, "host_readings", lambda **_: {
        "ram_free_gb": 6.0, "ram_total_gb": 32.0, "cpu_busy_pct": 10,
    })
    monkeypatch.setattr(monitor_system.shutil, "disk_usage", lambda _: SimpleNamespace(free=0, total=0))
    data = monitor_system.system_group("fixture.db")["data"]
    assert data["gpus"][1]["name"] == "RTX Two"
    assert "GPU0 0% 2/16G" in _draw()
    assert calls == ["init", "shutdown", "init", "shutdown"]


def test_no_fallback_starts_when_only_its_cleanup_time_is_left(driver, monkeypatch):
    nvml, _, _ = driver
    now = [0.0]
    resolved = []

    def failing_count(_out):
        now[0] = 1.99  # the caller may already have given up: clocks tick coarsely
        return 3

    nvml.nvmlDeviceGetCount_v2 = failing_count
    monkeypatch.setattr(monitor_system, "time", SimpleNamespace(monotonic=lambda: now[0], time=lambda: 0.0))
    monkeypatch.setattr(monitor_system, "resolve_nvidia_smi", lambda: resolved.append(True))
    assert monitor_system._read_gpus(2.0) == ([], "unavailable", "timeout")
    assert resolved == []


def test_hung_nvml_keeps_probe_and_draw_deadlines(driver, monkeypatch):
    nvml, _, calls = driver
    entered = threading.Event()
    release = threading.Event()
    stopped = threading.Event()
    late_processes = []
    readings = []

    def blocked_count(_out):
        entered.set()
        release.wait(10)
        return 3

    def shutdown():
        stopped.set()
        return 0

    nvml.nvmlDeviceGetCount_v2 = blocked_count
    nvml.nvmlShutdown = shutdown
    monkeypatch.setattr(monitor_system, "host_readings", lambda **_: {})
    monkeypatch.setattr(statusline_cmd, "GPU_PROBE_SECONDS", 0.05)
    monkeypatch.setattr(statusline_cmd, "GPU_WAIT_SECONDS", 0.1)
    monkeypatch.setattr(monitor_system, "resolve_nvidia_smi", lambda: late_processes.append(True))
    monitor_call = threading.Thread(target=lambda: readings.append(monitor_system.probe_gpus()), daemon=True)
    monitor_call.start()
    try:
        assert entered.wait(2)
        start = time.monotonic()
        assert monitor_system.probe_gpus(timeout=0.05)["gpu_reason"] == "timeout"
        assert time.monotonic() - start < 1
        assert "GPU" not in _draw()
        assert time.monotonic() - start < 1.5
        monitor_call.join(timeout=3)
        assert [reading["gpu_reason"] for reading in readings] == ["timeout"]
        assert calls == ["init"]
    finally:
        release.set()
        monitor_call.join(timeout=3)
        if entered.is_set():
            assert stopped.wait(1)
            result = monitor_system._gpu_in_flight
            assert result is not None
            assert result.result(timeout=1) == ([], "unavailable", "timeout")
    assert late_processes == []


@pytest.mark.parametrize("platform", ["win32", "linux"])
def test_nvml_loader_uses_fixed_system_paths(platform, monkeypatch):
    requested = []
    system = Path(Path.cwd().anchor) / "Windows" / "System32"
    program_files = Path(Path.cwd().anchor) / "Program Files"

    def cdll(filename, **flags):
        requested.append((filename, flags))
        raise OSError("absent")

    monkeypatch.setattr(monitor_system, "sys", SimpleNamespace(platform=platform))
    monkeypatch.setattr(monitor_system, "_windows_system_directory", lambda: system)
    monkeypatch.setattr(monitor_system, "_windows_program_files", lambda: program_files)
    monkeypatch.setattr(monitor_system.sysconfig, "get_config_var", lambda _: "x86_64-linux-gnu")
    monkeypatch.setattr(monitor_system.ctypes, "CDLL", cdll)
    with pytest.raises(OSError):
        monitor_system._load_nvml()
    if platform == "win32":
        assert requested == [
            (str(system / "nvml.dll"), {"winmode": 0x900}),
            (str(program_files / "NVIDIA Corporation" / "NVSMI" / "nvml.dll"), {"winmode": 0x900}),
        ]
    else:
        assert requested == [
            (f"{path}/libnvidia-ml.so.1", {}) for path in (
                "/usr/lib/x86_64-linux-gnu", "/lib/x86_64-linux-gnu",
                "/usr/lib64", "/usr/lib", "/lib64", "/lib", "/usr/lib/wsl/lib",
            )
        ]


def test_system_directory_query_preserves_gpu_lookup(monkeypatch, tmp_path):
    from peerhub.core import windows_system

    system = tmp_path / "system directory"

    def get_directory(buffer, size):
        assert size == len(buffer)
        buffer.value = str(system)
        return len(buffer.value)

    kernel = Mock(return_value=SimpleNamespace(GetSystemDirectoryW=Mock(side_effect=get_directory)))
    monkeypatch.setattr(monitor_system.ctypes, "WinDLL", kernel, raising=False)
    monkeypatch.setattr(monitor_system, "sys", SimpleNamespace(platform="win32"))
    nvml = Mock()
    monkeypatch.setattr(monitor_system.ctypes, "CDLL", nvml)
    assert monitor_system._windows_system_directory is windows_system.windows_system_directory
    assert monitor_system._load_nvml() is nvml.return_value
    kernel.assert_called_once_with("kernel32", winmode=0x800)
    nvml.assert_called_once_with(str(system / "nvml.dll"), winmode=0x900)
