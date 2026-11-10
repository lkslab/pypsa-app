"""Chart quantities as text, the Python mirror of `compilers/format.ts`.

Both read `tests/fixtures/quantities.json`, so change a table here and there together.
"""

import math
import re
from decimal import ROUND_HALF_UP, Context, Decimal

_PREFIXES = ("", "k", "M", "G", "T", "P")
_EXPONENT = {"": 0, "k": 3, "M": 6, "G": 9, "T": 12, "P": 15}
_SCALABLE = re.compile(r"^([kMGTP]?)(Wh|W|J|t)(.*)$")
_WORD_STEPS = ((1e12, "tn"), (1e9, "bn"), (1e6, "M"), (1e3, "k"))
_EXPONENT_FLOOR = 1e-3
_EXPONENT_CEIL = 1e15
_GROUP_FROM = 1000
_CO2 = re.compile(r"_co2$", re.IGNORECASE)
_THREE_SIG = Context(prec=3, rounding=ROUND_HALF_UP)


def _round3(value: float) -> float:
    """Round half away from zero on the exact binary value, as JS `toPrecision` does."""
    return float(_THREE_SIG.plus(Decimal(value)))


def _round3_shortest(value: float) -> float:
    """Round half away from zero on the shortest decimal, as `toLocaleString` does."""
    return float(_THREE_SIG.plus(Decimal(repr(float(value)))))


def format_number(value: float) -> str:
    """Three significant digits, grouped; exponent form at the extremes."""
    if not math.isfinite(value):
        return ""
    if value == 0:
        return "0"
    magnitude = abs(value)
    if magnitude >= _EXPONENT_CEIL or magnitude < _EXPONENT_FLOOR:
        mantissa, exponent = f"{_THREE_SIG.plus(Decimal(value)):.2e}".split("e")
        if "." in mantissa:
            mantissa = mantissa.rstrip("0").rstrip(".")
        return f"{mantissa}e{int(exponent)}"
    rounded = _round3_shortest(value)
    if abs(rounded) >= _GROUP_FROM:
        return f"{rounded:,.0f}"
    return f"{rounded:.6f}".rstrip("0").rstrip(".")


def display_unit(unit: str) -> str:
    """A unit as it is lettered: `t_co2` reads `t CO₂`."""
    return _CO2.sub(" CO₂", unit)


def scale_for(max_abs: float, unit: str | None) -> tuple[float, str]:
    """Divisor and scaled unit for an axis (or one value) of magnitude `max_abs`."""
    unit = (unit or "").strip()
    if not unit:
        return 1, ""
    shown = display_unit(unit)
    if "/" in unit or not math.isfinite(max_abs) or max_abs <= 0:
        return 1, shown
    rounded = _round3(max_abs)
    match = _SCALABLE.match(unit)
    if match:
        prefix, base, rest = match.groups()
        exponent = _EXPONENT[prefix] + math.floor(math.log10(rounded))
        step = min(max(exponent // 3, 0), len(_PREFIXES) - 1)
        divisor = 10 ** (step * 3 - _EXPONENT[prefix])
        return divisor, display_unit(f"{_PREFIXES[step]}{base}{rest}")
    for size, word in _WORD_STEPS:
        if rounded >= size:
            return size, f"{word} {shown}"
    return 1, shown


def format_quantity(value: float, unit: str | None) -> str:
    """`value unit`, scaled for that one value; the bare number without a unit."""
    if not math.isfinite(value):
        return ""
    if not (unit and unit.strip()):
        return format_number(value)
    divisor, scaled = scale_for(abs(value), unit)
    return f"{format_number(value / divisor)} {scaled}"
