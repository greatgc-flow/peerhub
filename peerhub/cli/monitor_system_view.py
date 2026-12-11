"""Render the monitor's local resource readings."""
from __future__ import annotations

from typing import Any, cast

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


def _fmt_gib(mib: float | None) -> str:
    if mib is None:
        return "?"
    gib = mib / 1024
    return str(int(gib)) if gib.is_integer() else f"{gib:.1f}"


def _gpu_card_wide(gpu: dict[str, Any]) -> str:
    idx = gpu.get("index", "?")
    pct = finite_number(gpu.get("utilization_pct"))
    used = finite_number(gpu.get("vram_used_mib"))
    total = finite_number(gpu.get("vram_total_mib"))
    pct_part = f"{pct:.0f}%" if pct is not None else "n/a"
    utilization = _bar(pct / 100, 10) if pct is not None else ""
    vram_part = "n/a" if (used is None and total is None) else f"{_fmt_gib(used)}/{_fmt_gib(total)} GiB"
    return f"GPU {idx}  {pct_part:>4}  {utilization:12}   VRAM {vram_part}"


def _gpu_card_narrow(gpu: dict[str, Any]) -> str:
    idx = gpu.get("index", "?")
    pct = finite_number(gpu.get("utilization_pct"))
    used = finite_number(gpu.get("vram_used_mib"))
    total = finite_number(gpu.get("vram_total_mib"))
    pct_part = f"{pct:.0f}%" if pct is not None else "n/a"
    vram_part = "n/a" if (used is None and total is None) else f"{_fmt_gib(used)}/{_fmt_gib(total)}GiB"
    return f"GPU{idx} {pct_part}  {vram_part}"


SYSTEM_INDENT = " " * len("SYSTEM ")  # continuation rows start under RAM


def _gpu_lines(data: dict[str, Any], width: int, indent: str = SYSTEM_INDENT) -> list[str]:
    """GPU rows aligned with the rows above them: under RAM after a SYSTEM heading, at the margin without one. A layout
    that cannot keep the indent keeps its own one-space margin."""
    if "gpu_status" not in data and "gpus" not in data:
        return []
    if indent:
        shifted = _gpu_rows(data, width - len(indent) + 1)
        if all(line.startswith(" ") for line in shifted):
            return [indent + line[1:] for line in shifted]
    return [line[1:] if not indent and line.startswith(" ") else line for line in _gpu_rows(data, width)]


def _gpu_rows(data: dict[str, Any], width: int) -> list[str]:
    raw_gpus: object = data.get("gpus")
    gpus: list[dict[str, Any]] = (
        [cast(dict[str, Any], item) for item in cast(list[object], raw_gpus) if isinstance(item, dict)]
        if isinstance(raw_gpus, list)
        else []
    )
    age = finite_number(data.get("gpu_age_seconds"))
    age_suffix = f" (age {round(age)}s)" if data.get("gpu_refreshing") and age is not None else ""
    if not gpus:
        reason = str(data.get("gpu_reason") or "unavailable")
        wide = f" GPU n/a ({reason}){age_suffix}"
        if cell_width(wide) <= width:
            return [wide]
        compact = f"GPU n/a ({reason})"
        return [compact if cell_width(compact) <= width else "GPU n/a"]
    wide_cards = [_gpu_card_wide(gpu) for gpu in gpus]
    wide_line = " " + "       ".join(wide_cards) + age_suffix
    if cell_width(wide_line) <= width:
        return [wide_line]
    narrow_cards = [_gpu_card_narrow(gpu) for gpu in gpus]
    narrow_line = " " + "   ".join(narrow_cards) + age_suffix
    if cell_width(narrow_line) <= width:
        return [narrow_line]
    if all(cell_width(f" {card}") <= width for card in wide_cards):
        lines = [f" {card}" for card in wide_cards]
        if age_suffix and cell_width(lines[-1] + age_suffix) <= width:
            lines[-1] += age_suffix
        return lines
    lines = [f" {card}" if cell_width(f" {card}") <= width else card for card in narrow_cards]
    if age_suffix and cell_width(lines[-1] + age_suffix) <= width:
        lines[-1] += age_suffix
    return lines


def system_lines(data: dict[str, Any], width: int) -> list[str]:
    free = finite_number(data.get("ram_free_gb"))
    total = finite_number(data.get("ram_total_gb"))
    state = ram_state(data)
    ram = f"RAM {state}"
    if free is not None and total is not None and total > 0:
        ram = f"RAM {free:.1f}/{total:.1f}G free {_bar(free / total, 22, mark=MIN_FREE_RAM_GB / total)} {state}"
    cpu = cpu_short = "CPU ?"
    if (busy := finite_number(data.get("cpu_busy_pct"))) is not None:
        bar = _bar(busy / 100, 14, mark=CPU_BUSY_WARN_PCT / 100)
        cpu = f"CPU {busy:.0f}% {bar} warn {CPU_BUSY_WARN_PCT}%"
        cpu_short = f"CPU {busy:.0f}% warn {CPU_BUSY_WARN_PCT}%"
    disk = "DISK ?"
    free = finite_number(data.get("disk_free_gb"))
    total = finite_number(data.get("disk_total_gb"))
    if free is not None and total is not None and total > 0:
        disk = f"DISK {free:.0f}/{total:.0f}G free {_bar(free / total, 22)}"
    first = f"SYSTEM {ram}   {cpu}   {disk}"
    if cell_width(first) <= width:
        base = [first]
    elif width < 60:
        free = finite_number(data.get("ram_free_gb"))
        total = finite_number(data.get("ram_total_gb"))
        ram = f"RAM {free:.1f}/{total:.1f}G" if free is not None and total is not None else f"RAM {state}"
        busy = finite_number(data.get("cpu_busy_pct"))
        cpu = f"CPU {busy:.0f}%" if busy is not None else "CPU ?"
        free = finite_number(data.get("disk_free_gb"))
        disk = f"DISK {free:.0f}G" if free is not None else "DISK ?"
        base = [f"{ram}  {cpu}  {disk}"]
    else:
        # The SYSTEM heading keeps its CPU field (the only row a folded block shows): the bar goes before the field.
        first = next((line for part in (cpu, cpu_short) if cell_width(line := f"SYSTEM {ram}   {part}") <= width), "")
        base = ([first, f"{SYSTEM_INDENT}{disk}"] if first
                else [f"SYSTEM {ram}", f"{SYSTEM_INDENT}{cpu}", f"{SYSTEM_INDENT}{disk}"])
    return [*base, *_gpu_lines(data, width, SYSTEM_INDENT if base[0].startswith("SYSTEM") else "")]
