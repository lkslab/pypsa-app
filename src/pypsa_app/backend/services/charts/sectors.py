"""The sector a bus carrier belongs to, read off its name, and the sector order.

`SECTORS` is the order charts group and lay sectors out in: the demand sectors
first, then the intermediate carriers, then carbon. A change to the rules here
that changes a drawn chart bumps `ENGINE_SALT` in `spec.py`, see `profile.py`.
"""

from __future__ import annotations

from typing import Final

SECTORS: Final[tuple[str, ...]] = (
    "Power",
    "Heat",
    "Transport",
    "Industry",
    "Hydrogen",
    "Fuels",
    "Carbon",
)

_SECTOR_EXACT: dict[str, str] = {
    "ac": "Power",
    "dc": "Power",
    "low voltage": "Power",
    "electricity": "Power",
}
_SECTOR_RULES: list[tuple[tuple[str, ...], str]] = [
    # the steel and cement routes' emission buses are CO2 in tonnes
    (("co2", "process emissions", "emission"), "Carbon"),
    (("h2", "hydrogen"), "Hydrogen"),
    # industrial process heat goes before the Heat rule: the fork's temperature
    # band buses, low-temperature heat for industry and the cement kiln's heat
    # bus are industry demand, not the buildings heat sector
    (("heat100-200 industry", "heat200-500 industry", "heat500+ industry"), "Industry"),
    (("heat for industry", "cement heat"), "Industry"),
    (("heat", "water tank", "water pits"), "Heat"),
    (
        ("ev", "li ion", "land transport", "shipping", "aviation", "kerosene"),
        "Transport",
    ),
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
        ),
        "Fuels",
    ),
    (("battery",), "Power"),
]


def sector_of(bus_carrier: str) -> str | None:
    """The sector a bus carrier belongs to by its name, None when unsure."""
    name = bus_carrier.lower().strip()
    if name in _SECTOR_EXACT:
        return _SECTOR_EXACT[name]
    for needles, sector in _SECTOR_RULES:
        if any(needle in name for needle in needles):
            return sector
    return None


def sector_rank(sector: str | None) -> int:
    """Where `sector` sits in `SECTORS`; an unknown sector sorts after them all."""
    return SECTORS.index(sector) if sector in SECTORS else len(SECTORS)
