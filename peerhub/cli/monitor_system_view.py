"""Render the monitor's local resource readings."""
from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from peerhub.cli.host_format import cpu_ram_fields, format_gib, gpu_fields, gpu_readings, run_line
from peerhub.cli.monitor_layout import as_dict, format_count
from peerhub.core.peer_kinds import DISPATCH_PEER_ORDER
from peerhub.core.scalars import finite_number


def running_counts(activity: Mapping[str, Any]) -> tuple[str, list[tuple[str, str]]]:
    """Return `(total, [(peer, count), ...])` for the monitor's RUN summary."""
    counts = as_dict(activity.get("counts"))
    total = counts.get("running")
    by_peer = counts.get("by_peer")
    peers = as_dict(by_peer)
    default = 0 if isinstance(by_peer, Mapping) or (not isinstance(total, bool) and total == 0) else None
    peer_order = dict.fromkeys((*DISPATCH_PEER_ORDER, *sorted(peers)))
    return format_count(total), [(peer, format_count(peers.get(peer, default))) for peer in peer_order]


def system_lines(data: Mapping[str, Any], activity: Mapping[str, Any]) -> list[str]:
    """Return the summary and the detail row. The document fits each to one line."""
    total, peer_counts = running_counts(activity)
    running = run_line(total, peer_counts, compact=True)
    cpu, ram = cpu_ram_fields(data.get("cpu_busy_pct"), data.get("ram_free_gb"), data.get("ram_total_gb"))
    gpus = gpu_fields(gpu_readings(data))
    age = finite_number(data.get("gpu_age_seconds"), overflow_is_missing=True)
    if data.get("gpu_refreshing") and age is not None:
        gpus.append(f"(age {round(age)}s)")
    summary = " ".join(["SYSTEM", cpu, ram, running, *gpus])
    disk = f"DISK {format_gib(data.get('disk_free_gb'))}/{format_gib(data.get('disk_total_gb'))} GiB free"
    return [summary, f"       {disk}"]
