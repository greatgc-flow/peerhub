"""Render the monitor's local resource readings."""
from __future__ import annotations

from typing import Any

from peerhub.cli.monitor_layout import cell_width
from peerhub.core.load_limits import CPU_BUSY_WARN_PCT, MIN_FREE_RAM_GB
from peerhub.core.scalars import finite_converted_number as finite_number


def ram_state(data: dict[str, Any]) -> str:
    free = finite_number(data.get("ram_free_gb"))
    return "?" if free is None else "ok" if free >= MIN_FREE_RAM_GB else "! low"


def _bar(share: float, cells: int, *, mark: float | None = None) -> str:
    filled = min(cells, max(0, round(share * cells)))
    body = "#" * filled + "." * (cells - filled)
    if mark is not None:
        tick = min(cells - 1, max(0, round(mark * cells)))
        body = body[:tick] + "|" + body[tick + 1:]
    return f"[{body}]"


def system_lines(data: dict[str, Any], width: int) -> list[str]:
    free = finite_number(data.get("ram_free_gb"))
    total = finite_number(data.get("ram_total_gb"))
    state = ram_state(data)
    ram = f"RAM {state}"
    if free is not None and total is not None and total > 0:
        ram = f"RAM {free:.1f}/{total:g}G free {_bar(free / total, 22, mark=MIN_FREE_RAM_GB / total)} {state}"
    cpu = "CPU ?"
    if (busy := finite_number(data.get("cpu_busy_pct"))) is not None:
        bar = _bar(busy / 100, 14, mark=CPU_BUSY_WARN_PCT / 100)
        cpu = f"CPU {busy:.0f}% {bar} warn {CPU_BUSY_WARN_PCT}%"
    disk = "DISK ?"
    free = finite_number(data.get("disk_free_gb"))
    total = finite_number(data.get("disk_total_gb"))
    if free is not None and total is not None and total > 0:
        disk = f"DISK {free:.0f}/{total:.0f}G free {_bar(free / total, 22)}"
    first = f"SYSTEM {ram}   {cpu}"
    if cell_width(first) <= width:
        return [first, f"       {disk}"]
    return [f"SYSTEM {ram}", f"       {cpu}", f"       {disk}"]
