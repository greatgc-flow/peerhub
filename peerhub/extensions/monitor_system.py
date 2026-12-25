"""Read local system facts for a monitor frame."""
from __future__ import annotations

import csv
import io
import math
import os
import shutil
import subprocess
import threading
import time
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Any

import psutil

from peerhub import __version__
from peerhub.core.load_limits import CPU_SAMPLE_SECONDS
from peerhub.core.text import clean_text

_GB = 1024 ** 3
GPU_PROBE_TIMEOUT_SECONDS = 2.0
GPU_WATCH_CACHE_SECONDS = 5.0
GPU_WATCH_RETRY_SECONDS = 30.0
_MAX_NVIDIA_SMI_OUTPUT_BYTES = 64 * 1024
_NVIDIA_SMI_ARGS = (
    "--query-gpu=index,name,utilization.gpu,memory.used,memory.total",
    "--format=csv,noheader,nounits",
)


def resolve_nvidia_smi() -> str | None:
    """Resolve nvidia-smi from trusted system directories on Windows or PATH on POSIX."""
    if os.name == "nt":
        candidates: list[Path] = []
        sys_root = os.environ.get("SystemRoot") or r"C:\Windows"
        if Path(sys_root).is_absolute():
            candidates.append(Path(sys_root) / "System32" / "nvidia-smi.exe")
        prog_roots = [os.environ.get("ProgramW6432"), os.environ.get("ProgramFiles"), r"C:\Program Files"]
        seen_roots: set[str] = set()
        for root in prog_roots:
            if not root or root in seen_roots or not Path(root).is_absolute():
                continue
            seen_roots.add(root)
            candidates.append(Path(root) / "NVIDIA Corporation" / "NVSMI" / "nvidia-smi.exe")
        for candidate in candidates:
            if candidate.is_file():
                return str(candidate)
        return None
    return shutil.which("nvidia-smi")


def _parse_gpu_pct(raw: str) -> tuple[int | float | None, bool]:
    text = raw.strip()
    if text == "[N/A]":
        return None, False
    try:
        value = float(text)
    except ValueError:
        return None, False
    if not math.isfinite(value) or value < 0.0 or value > 100.0:
        return None, False
    return (int(value) if value.is_integer() else value), True


def _parse_gpu_mib(raw: str) -> tuple[int | float | None, bool]:
    text = raw.strip()
    if text == "[N/A]":
        return None, False
    try:
        value = float(text)
    except ValueError:
        return None, False
    if not math.isfinite(value) or value < 0.0:
        return None, False
    return (int(value) if value.is_integer() else value), True


def parse_nvidia_smi_csv(text: str) -> tuple[list[dict[str, Any]], str, str | None]:
    """Parse nvidia-smi CSV output into sorted GPU dicts with independent field validation."""
    by_index: dict[int, dict[str, Any]] = {}
    saw_non_empty = False
    had_partial = False
    for row in csv.reader(io.StringIO(text)):
        if not row or all(not cell.strip() for cell in row):
            continue
        saw_non_empty = True
        if len(row) != 5:
            had_partial = True
            continue
        raw_index = row[0].strip()
        if not raw_index.isdigit():
            had_partial = True
            continue
        index = int(raw_index)
        raw_name = row[1].strip()
        if raw_name == "[N/A]":
            name: str | None = None
            had_partial = True
        else:
            cleaned = clean_text(raw_name)
            name = cleaned if cleaned else None
            if name is None:
                had_partial = True
        pct, pct_ok = _parse_gpu_pct(row[2])
        used_mib, used_ok = _parse_gpu_mib(row[3])
        total_mib, total_ok = _parse_gpu_mib(row[4])
        if not (pct_ok and used_ok and total_ok):
            had_partial = True
        by_index[index] = {
            "index": index,
            "name": name,
            "utilization_pct": pct,
            "vram_used_mib": used_mib,
            "vram_total_mib": total_mib,
        }
    if not by_index:
        return [], "unavailable", ("invalid_output" if saw_non_empty else "no_devices")
    gpus = [by_index[idx] for idx in sorted(by_index)]
    return gpus, ("partial" if had_partial else "ok"), ("partial_fields" if had_partial else None)


def _run_nvidia_smi(exe: str, timeout: float) -> tuple[str | None, str | None]:
    creationflags = int(getattr(subprocess, "CREATE_NO_WINDOW", 0))
    try:
        proc = subprocess.Popen(
            [exe, *_NVIDIA_SMI_ARGS],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            creationflags=creationflags,
        )
    except PermissionError:
        return None, "permission_denied"
    except OSError:
        return None, "utility_unavailable"
    try:
        raw_out, raw_err = proc.communicate(timeout=timeout)
    except subprocess.TimeoutExpired:
        proc.kill()
        try:
            proc.communicate(timeout=1.0)
        except (OSError, subprocess.TimeoutExpired):
            pass
        return None, "timeout"
    if len(raw_out) > _MAX_NVIDIA_SMI_OUTPUT_BYTES:
        return None, "invalid_output"
    if proc.returncode != 0:
        err_text = raw_err.decode("utf-8", errors="replace").lower()
        if "permission" in err_text or "access is denied" in err_text:
            return None, "permission_denied"
        return None, "probe_failed"
    return raw_out.decode("utf-8", errors="replace"), None


def probe_gpus(*, wall_fn: Callable[[], float] | None = None,
               timeout: float = GPU_PROBE_TIMEOUT_SECONDS) -> dict[str, Any]:
    """Probe local NVIDIA GPUs once via nvidia-smi."""
    exe = resolve_nvidia_smi()
    if exe is None:
        return {"gpu_status": "unavailable", "gpu_observed_at": None, "gpu_reason": "utility_unavailable", "gpus": []}
    text, err = _run_nvidia_smi(exe, timeout)
    if err is not None or text is None:
        return {"gpu_status": "unavailable", "gpu_observed_at": None, "gpu_reason": err or "probe_failed", "gpus": []}
    gpus, status, reason = parse_nvidia_smi_csv(text)
    if status == "unavailable":
        return {"gpu_status": "unavailable", "gpu_observed_at": None, "gpu_reason": reason, "gpus": []}
    now = (wall_fn or time.time)()
    return {"gpu_status": status, "gpu_observed_at": now, "gpu_reason": reason, "gpus": gpus}


class GpuWatchSampler:
    """Non-blocking per-process GPU sampler with 5s cache and 30s failure retry."""

    def __init__(
        self,
        *,
        probe_fn: Callable[[], dict[str, Any]] = probe_gpus,
        monotonic_fn: Callable[[], float] = time.monotonic,
        cache_seconds: float = GPU_WATCH_CACHE_SECONDS,
        retry_seconds: float = GPU_WATCH_RETRY_SECONDS,
    ) -> None:
        self._probe_fn = probe_fn
        self._monotonic_fn = monotonic_fn
        self._cache_seconds = cache_seconds
        self._retry_seconds = retry_seconds
        self._lock = threading.Lock()
        self._in_flight: threading.Thread | None = None
        self._pending_result: dict[str, Any] | None = None
        self._last_result: dict[str, Any] | None = None
        self._last_checked_monotonic: float | None = None
        self._last_good_result: dict[str, Any] | None = None
        self._last_good_monotonic: float | None = None

    def _run_probe(self) -> None:
        try:
            result: dict[str, Any] = self._probe_fn()
        except Exception:
            result = {"gpu_status": "unavailable", "gpu_observed_at": None, "gpu_reason": "probe_failed", "gpus": []}
        finished = self._monotonic_fn()
        with self._lock:
            self._pending_result = result
            self._last_checked_monotonic = finished
            self._in_flight = None

    def _start_probe_locked(self) -> None:
        thread = threading.Thread(target=self._run_probe, daemon=True)
        self._in_flight = thread
        thread.start()

    def sample(self) -> dict[str, Any]:
        """Return cached or last-known GPU state immediately, refreshing in the background when due."""
        with self._lock:
            if self._pending_result is not None:
                self._last_result = self._pending_result
                self._pending_result = None
                if self._last_result.get("gpu_status") in ("ok", "partial"):
                    self._last_good_result = self._last_result
                    self._last_good_monotonic = self._last_checked_monotonic
            now = self._monotonic_fn()
            if self._in_flight is None:
                if self._last_result is None:
                    self._start_probe_locked()
                elif self._last_checked_monotonic is not None:
                    ttl = (
                        self._cache_seconds
                        if self._last_result.get("gpu_status") in ("ok", "partial")
                        else self._retry_seconds
                    )
                    if (now - self._last_checked_monotonic) >= ttl:
                        self._start_probe_locked()
            refreshing = self._in_flight is not None
            if self._last_result is None:
                return {
                    "gpu_status": "unavailable",
                    "gpu_observed_at": None,
                    "gpu_reason": "refreshing",
                    "gpus": [],
                    "gpu_refreshing": True,
                    "gpu_age_seconds": None,
                }
            if self._last_result.get("gpu_status") in ("ok", "partial"):
                out = dict(self._last_result)
                if refreshing and self._last_good_monotonic is not None:
                    out["gpu_refreshing"] = True
                    out["gpu_age_seconds"] = max(0.0, now - self._last_good_monotonic)
                return out
            out: dict[str, Any] = {
                "gpu_status": "unavailable",
                "gpu_observed_at": (
                    self._last_good_result.get("gpu_observed_at") if self._last_good_result is not None else None
                ),
                "gpu_reason": self._last_result.get("gpu_reason"),
                "gpus": [],
            }
            if refreshing:
                out["gpu_refreshing"] = True
                if self._last_good_monotonic is not None:
                    out["gpu_age_seconds"] = max(0.0, now - self._last_good_monotonic)
            return out


def host_readings(*, cpu_interval: float | None = CPU_SAMPLE_SECONDS,
                  cpu_primed: bool = True) -> dict[str, Any]:
    """Sample host CPU busy percentage and RAM free/total GiB."""
    ram_free: object = None
    ram_total: object = None
    cpu_busy: object = None
    try:
        ram = psutil.virtual_memory()
        ram_free, ram_total = ram.available / _GB, ram.total / _GB
    except (OSError, psutil.Error):
        pass
    try:
        sample = psutil.cpu_percent(interval=cpu_interval)
        if cpu_primed:
            cpu_busy = sample
    except (OSError, psutil.Error):
        pass
    return {"cpu_busy_pct": cpu_busy, "ram_free_gb": ram_free, "ram_total_gb": ram_total}


def system_group(db_path: str, *, cpu_interval: float | None = CPU_SAMPLE_SECONDS,
                 cpu_primed: bool = True, gpu_sampler: GpuWatchSampler | None = None,
                 load: Mapping[str, object] | None = None) -> dict[str, Any]:
    ram_free: object = None
    cpu_busy: object = None
    ram_total = disk_free = disk_total = None
    if load is not None:
        try:
            ram = psutil.virtual_memory()
            ram_total = ram.total / _GB
        except (OSError, psutil.Error):
            pass
        ram_free = load.get("ram_free_gb")
        cpu_busy = load.get("cpu_busy_pct")
    else:
        readings = host_readings(cpu_interval=cpu_interval, cpu_primed=cpu_primed)
        ram_free = readings["ram_free_gb"]
        ram_total = readings["ram_total_gb"]
        cpu_busy = readings["cpu_busy_pct"]
    try:
        disk = shutil.disk_usage(Path(db_path).resolve().parent)
        disk_free, disk_total = disk.free / _GB, disk.total / _GB
    except OSError:
        pass
    gpu_data = gpu_sampler.sample() if gpu_sampler is not None else probe_gpus()
    return {
        "status": "OK",
        "data": {
            "version": __version__,
            "ram_free_gb": ram_free,
            "ram_total_gb": ram_total,
            "cpu_busy_pct": cpu_busy,
            "disk_free_gb": disk_free,
            "disk_total_gb": disk_total,
            **gpu_data,
        },
        "coverage": {"read": "complete", "sample_size": None, "truncated": False, "reason": None},
    }
