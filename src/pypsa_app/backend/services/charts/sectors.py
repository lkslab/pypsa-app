"""The sector a carrier belongs to, read off its name, and the sector order.

`SECTORS` is the order a compare chart groups and lays sectors out in; `Other`
is the bin for what no rule places and is drawn last.
"""

from __future__ import annotations

from typing import Final

__all__ = ["OTHER", "SECTORS", "member_sector", "sector_of"]

SECTORS: Final[tuple[str, ...]] = (
    "Power",
    "Heat",
    "Transport",
    "Industry",
    "Hydrogen",
    "Fuels",
    "Carbon",
)
OTHER: Final = "Other"

_EXACT: Final[dict[str, str]] = {
    "ac": "Power",
    "dc": "Power",
    "low voltage": "Power",
    "electricity": "Power",
    # a converter belongs to its product: this link makes industry heat from
    # the `geothermal heat` bus, whose substring rule would read `heat` first
    "geothermal industry heat": "Industry",
}
# Ordered: the first rule with a needle in the name wins, so the specific
# rules sit before the general ones they overlap.
_RULES: Final[tuple[tuple[tuple[str, ...], str], ...]] = (
    (("co2", "process emissions", "emission"), "Carbon"),
    (("h2", "hydrogen"), "Hydrogen"),
    (("heat100-200 industry", "heat200-500 industry", "heat500+ industry"), "Industry"),
    (("heat for industry", "cement heat"), "Industry"),
    (("heat", "water tank", "water pits"), "Heat"),
    (("boiler", "heat pump", "resistive heater", "solar thermal"), "Heat"),
    (
        ("ev", "li ion", "land transport", "shipping", "aviation", "kerosene"),
        "Transport",
    ),
    # a gas turbine makes electricity: it goes before the fuels' `gas`
    (("ocgt", "ccgt"), "Power"),
    (
        (
            "industry",
            "steel",
            "hbi",
            "dri",
            "cement",
            "clinker",
            "hvc",
            "ammonia",
            "naphtha",
            "methanol",
        ),
        "Industry",
    ),
    (
        (
            "gas",
            "lng",
            "oil",
            "biomass",
            "coal",
            "lignite",
            "uranium",
            "solid",
            "waste",
            "bioliquid",
        ),
        "Fuels",
    ),
    (("battery", "electricity"), "Power"),
)


def sector_of(name: str) -> str | None:
    """The sector a carrier or bus carrier belongs to by its name, None if unsure."""
    key = name.lower().strip()
    if key in _EXACT:
        return _EXACT[key]
    for needles, sector in _RULES:
        if any(needle in key for needle in needles):
            return sector
    return None


def member_sector(carrier: str, bus_carrier: str | None) -> str:
    """A component's sector: its carrier's, then its bus carrier's, else `Other`."""
    by_carrier = sector_of(carrier)
    if by_carrier is not None:
        return by_carrier
    by_bus = sector_of(bus_carrier) if bus_carrier else None
    return by_bus or OTHER
