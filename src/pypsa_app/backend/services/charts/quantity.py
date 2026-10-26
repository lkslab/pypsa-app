"""Amounts as a note prints them, the way the client's `format.ts` letters a
chart: three significant digits, the unit's SI prefix moved with the
magnitude (45,299,600 MWh reads 45.3 TWh), `t_co2` lettered "t CO₂". A unit
no prefix moves (money, counts) takes a word step (2.5 bn EUR).
"""

from __future__ import annotations

import math
import re
from typing import Final

__all__ = [
    "display_unit",
    "format_number",
    "format_quantity",
    "format_share",
    "scale_for",
]

_PREFIXES: Final = ("", "k", "M", "G", "T", "P")
_EXPONENT: Final = {"": 0, "k": 3, "M": 6, "G": 9, "T": 12, "P": 15}
# An SI prefix and a scalable base, anything after it (`_el`, `_co2`) kept.
_SCALABLE: Final = re.compile(r"^([kMGTP]?)(Wh|W|J|t)(.*)$")
_WORD_STEPS: Final = ((1e12, "tn"), (1e9, "bn"), (1e6, "M"), (1e3, "k"))


def display_unit(unit: str) -> str:
    """A unit as it is lettered: the record's `t_co2` reads "t CO₂"."""
    return re.sub(r"_co2$", " CO₂", unit, flags=re.IGNORECASE)


def _compact(value: float) -> str:
    """`value` with three significant digits and thousands separators."""
    if value == 0:
        return "0"
    if abs(value) >= 1e15 or abs(value) < 1e-3:  # noqa: PLR2004
        return f"{value:.2e}"
    digits = max(0, 2 - math.floor(math.log10(abs(value))))
    rounded = round(value, digits)
    text = f"{rounded:,.{digits}f}"
    return text.rstrip("0").rstrip(".") if "." in text else text


def format_quantity(value: float, unit: str | None) -> str:
    """`value unit`, the prefix moved so the number reads between 1 and 1000
    where the unit allows it; another unit takes a word step instead."""
    if not math.isfinite(value):
        return ""
    match = _SCALABLE.match(unit.strip()) if unit else None
    if match is None or value == 0:
        word = next(
            ((size, name) for size, name in _WORD_STEPS if abs(value) >= size), None
        )
        number = (
            _compact(value)
            if word is None
            else f"{_compact(value / word[0])} {word[1]}"
        )
        return f"{number} {display_unit(unit)}" if unit else number
    prefix, base, rest = match.groups()
    value = float(f"{value:.3g}")  # 999.6 MWh prints 1 GWh, not 1,000 MWh
    exponent = _EXPONENT[prefix] + math.floor(math.log10(abs(value)))
    step = min(max(exponent // 3, 0), len(_PREFIXES) - 1)
    scaled = value / 10 ** (step * 3 - _EXPONENT[prefix])
    return f"{_compact(scaled)} {display_unit(f'{_PREFIXES[step]}{base}{rest}')}"


def scale_for(magnitude: float, unit: str | None) -> tuple[float, str]:
    """The divisor and the lettered unit a set of amounts up to `magnitude`
    reads in, as `format_quantity` would letter the largest of them."""
    match = _SCALABLE.match(unit.strip()) if unit else None
    if match is None or not math.isfinite(magnitude) or magnitude == 0:
        word = next(
            ((size, name) for size, name in _WORD_STEPS if abs(magnitude) >= size),
            None,
        )
        if word is None:
            return 1.0, display_unit(unit) if unit else ""
        return word[0], f"{word[1]} {display_unit(unit)}" if unit else word[1]
    prefix, base, rest = match.groups()
    magnitude = float(f"{magnitude:.3g}")
    exponent = _EXPONENT[prefix] + math.floor(math.log10(abs(magnitude)))
    step = min(max(exponent // 3, 0), len(_PREFIXES) - 1)
    divisor = 10.0 ** (step * 3 - _EXPONENT[prefix])
    return divisor, display_unit(f"{_PREFIXES[step]}{base}{rest}")


def format_number(value: float) -> str:
    """`value` with three significant digits and thousands separators."""
    return _compact(value)


def format_share(share: float) -> str:
    """A share as a note prints it: 0.02 reads 2%, 0.005 reads 0.5%."""
    return f"{share * 100:.3g}%"
