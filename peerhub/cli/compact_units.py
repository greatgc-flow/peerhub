"""Shared display formatting for compact token counts and byte sizes."""
from __future__ import annotations

from decimal import ROUND_HALF_EVEN, Decimal

from peerhub.core.scalars import is_finite_number

PREFIXES = ("", "K", "M", "G", "T")


def format_compact(value: object, *, unit: str = "", binary: bool = False, missing: str = "?") -> str:
    """Show up to three significant digits and one decimal, with ties rounded to even."""
    if not is_finite_number(value, overflow_is_missing=True) or value < 0:
        return missing
    original = Decimal(str(value))
    amount = original
    divisor = 1024 if binary else 1000
    prefix = 0
    while prefix < len(PREFIXES) - 1 and amount >= divisor:
        amount /= divisor
        prefix += 1
    if prefix == len(PREFIXES) - 1 and amount >= Decimal("999.5"):
        mantissa, exponent = f"{original:.2E}".split("E")
        text, label = f"{mantissa.rstrip('0').rstrip('.')}e{int(exponent)}", unit
    else:
        precision = Decimal("0.1") if prefix > 0 and amount < 100 else Decimal(1)
        rounded = amount.quantize(precision, rounding=ROUND_HALF_EVEN)
        if rounded >= 1000:
            prefix += 1
            rounded = Decimal(1)
        text = format(rounded, "f").removesuffix(".0")
        label = PREFIXES[prefix] + unit
    return f"{text} {label}" if unit else text + label
