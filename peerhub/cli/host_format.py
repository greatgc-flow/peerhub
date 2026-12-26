"""Shared resource fields for monitor SYSTEM and diag plan HOST/RUN."""
from __future__ import annotations

from collections.abc import Iterable, Mapping
from typing import Any

from peerhub.cli.compact_units import PREFIXES, format_compact
from peerhub.cli.monitor_layout import dict_items
from peerhub.core.scalars import finite_number
from peerhub.core.text import clean_text


def format_gib(value: object) -> str:
    number = finite_number(value, overflow_is_missing=True)
    if number is None:
        return "?"
    return f"{number:.1f}"


def _compact_gib(value: object) -> str:
    number = finite_number(value, overflow_is_missing=True)
    return format_compact(None if number is None else number * 2**30, binary=True)


def _percent(value: object) -> str:
    number = finite_number(value, overflow_is_missing=True)
    return "?" if number is None else f"{number:.0f}%"


def cpu_ram_fields(cpu: object, ram_free: object, ram_total: object, *, short: bool = False,
                   show_free: bool = True) -> tuple[str, str]:
    if short:
        return f"CPU {_percent(cpu)}", f"RAM {_compact_gib(ram_free)}" + (" free" if show_free else "")
    return f"CPU {_percent(cpu)}", f"RAM {format_gib(ram_free)}/{format_gib(ram_total)} GiB free"


def gpu_readings(data: Mapping[str, Any]) -> list[dict[str, Any]]:
    """Project the monitor's MiB samples into the plan's GiB fields."""
    def gib(mib: object) -> float | None:
        number = finite_number(mib, overflow_is_missing=True)
        return None if number is None else number / 1024

    return [{"index": gpu.get("index"), "util_pct": gpu.get("utilization_pct"),
             "vram_used_gib": gib(gpu.get("vram_used_mib")), "vram_total_gib": gib(gpu.get("vram_total_mib"))}
            for gpu in dict_items(data.get("gpus"))]


def gpu_fields(gpus: Iterable[Mapping[str, Any]], *, short: bool = False) -> list[str]:
    fields: list[str] = []
    for gpu in gpus:
        used, total = gpu["vram_used_gib"], gpu["vram_total_gib"]
        if short:
            used_text, total_text = _compact_gib(used), _compact_gib(total)
            suffix = total_text[-1:]
            if suffix in PREFIXES[1:]:
                used_text = used_text.removesuffix(suffix)
            memory = f"{used_text}/{total_text}"
        else:
            memory = f"{format_gib(used)}/{format_gib(total)} GiB"
        index = gpu["index"] if gpu["index"] is not None else "?"
        fields.append(f"GPU{index} {_percent(gpu['util_pct'])} {memory}")
    return fields if short else (fields or ["GPU n/a"])


def run_line(total: str, peers: Iterable[tuple[str, str]], *, mine: int | None = None, compact: bool = False) -> str:
    sep = " " if compact else "  "
    padding = " " if compact else "   "
    own = "" if mine is None else f" (mine {mine})"
    return sep.join([f"RUN{padding}{total}{own}", *(f"{clean_text(peer)} {used}" for peer, used in peers)])
