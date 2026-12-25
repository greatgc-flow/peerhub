"""Shared resource fields for monitor SYSTEM and diag plan HOST/RUN."""
from __future__ import annotations

from collections.abc import Iterable, Mapping
from typing import Any

from peerhub.cli.monitor_layout import dict_items
from peerhub.core.scalars import finite_number
from peerhub.core.text import clean_text


def format_gib(value: object, *, whole: bool = False) -> str:
    number = finite_number(value, overflow_is_missing=True)
    if number is None:
        return "?"
    return str(int(number)) if whole else f"{number:.1f}"


def _percent(value: object) -> str:
    number = finite_number(value, overflow_is_missing=True)
    return "?" if number is None else f"{number:.0f}%"


def cpu_ram_fields(cpu: object, ram_free: object, ram_total: object, *, short: bool = False,
                   whole: bool = False) -> tuple[str, str]:
    if whole:
        return f"CPU {_percent(cpu)}", f"RAM {format_gib(ram_free, whole=True)}G"
    if short:
        return f"CPU {_percent(cpu)}", f"RAM {format_gib(ram_free)}G free"
    return f"CPU {_percent(cpu)}", f"RAM {format_gib(ram_free)}/{format_gib(ram_total)} GiB free"


def gpu_readings(data: Mapping[str, Any]) -> list[dict[str, Any]]:
    """Project the monitor's MiB samples into the plan's GiB fields."""
    def gib(mib: object) -> float | None:
        number = finite_number(mib, overflow_is_missing=True)
        return None if number is None else number / 1024

    return [{"index": gpu.get("index"), "util_pct": gpu.get("utilization_pct"),
             "vram_used_gib": gib(gpu.get("vram_used_mib")), "vram_total_gib": gib(gpu.get("vram_total_mib"))}
            for gpu in dict_items(data.get("gpus"))]


def gpu_fields(gpus: Iterable[Mapping[str, Any]], *, short: bool = False, whole: bool = False) -> list[str]:
    unit = "G" if short else " GiB"
    fields = [
        f"GPU{gpu['index'] if gpu['index'] is not None else '?'} {_percent(gpu['util_pct'])} "
        f"{format_gib(gpu['vram_used_gib'], whole=whole)}/{format_gib(gpu['vram_total_gib'], whole=whole)}{unit}"
        for gpu in gpus
    ]
    return fields if short else (fields or ["GPU n/a"])


def run_line(total: str, peers: Iterable[tuple[str, str]], *, compact: bool = False) -> str:
    sep = " " if compact else "  "
    padding = " " if compact else "   "
    return sep.join([f"RUN{padding}{total}", *(f"{clean_text(peer)} {used}" for peer, used in peers)])
