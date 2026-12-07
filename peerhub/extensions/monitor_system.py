"""Read local system facts for a monitor frame."""
from __future__ import annotations

import shutil
from pathlib import Path
from typing import Any

import psutil

from peerhub import _version
from peerhub.core.load_limits import CPU_SAMPLE_SECONDS

_GB = 1024 ** 3


def system_group(db_path: str, *, cpu_interval: float | None = CPU_SAMPLE_SECONDS,
                 cpu_primed: bool = True) -> dict[str, Any]:
    ram_free = ram_total = cpu_busy = disk_free = disk_total = None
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
    try:
        disk = shutil.disk_usage(Path(db_path).resolve().parent)
        disk_free, disk_total = disk.free / _GB, disk.total / _GB
    except OSError:
        pass
    return {
        "status": "OK",
        "data": {"version": _version.__version__, "ram_free_gb": ram_free, "ram_total_gb": ram_total,
                 "cpu_busy_pct": cpu_busy, "disk_free_gb": disk_free, "disk_total_gb": disk_total},
        "coverage": {"read": "complete", "sample_size": None, "truncated": False, "reason": None},
    }
