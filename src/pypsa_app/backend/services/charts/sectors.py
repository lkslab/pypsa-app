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

# The bin for what no sector describes; a chart draws it last, in grey.
OTHER: Final = "Other"
# What the decision model chooses from when it classifies a record's carriers.
SECTOR_OPTIONS: Final[tuple[str, ...]] = (*SECTORS, OTHER)

# One line per option, the rubric the decision model reads with the record.
SECTOR_RUBRIC: Final[dict[str, str]] = {
    "Power": (
        "electricity: grid and distribution buses (AC, DC, low voltage), power "
        "plants and renewable generators, batteries and pumped hydro, converters "
        "whose main product is electricity (gas turbines, fuel cells, the electric "
        "side of CHP)"
    ),
    "Heat": (
        "heat for buildings and district networks: residential and services heat "
        "buses (urban central, urban and rural decentral), heat pumps, boilers, "
        "resistive heaters, solar thermal, water tanks and pits, the heat side of CHP"
    ),
    "Transport": (
        "moving people and goods: EV batteries and chargers, vehicle-to-grid, land "
        "transport fuel demand, shipping and aviation fuels and their demand links"
    ),
    "Industry": (
        "industrial demand and processes: process heat bands, steel (DRI, HBI, "
        "EAF, BOF), cement and clinker, high-value chemicals, ammonia, naphtha, "
        "gas, biomass and hydrogen for industry, industrial carbon capture"
    ),
    "Hydrogen": (
        "hydrogen production, storage and transport: H2 buses, electrolysis, "
        "steam reforming with or without capture, hydrogen storage, pipelines, "
        "liquefaction"
    ),
    "Fuels": (
        "primary and synthetic fuel supply: natural gas and LNG, oil, coal and "
        "lignite, uranium, solid biomass and biogas, waste, and the processes that "
        "make fuels (methanation, Fischer-Tropsch, methanolisation, "
        "biomass-to-liquid, biogas upgrading)"
    ),
    "Carbon": (
        "CO2 accounting and handling: atmosphere and process-emission buses, "
        "captured and stored CO2, direct air capture, sequestration, CO2 pipelines "
        "and venting"
    ),
    OTHER: (
        "bookkeeping or nothing above: placeholder carriers such as 'none', "
        "markets, agriculture loads, anything unplaceable"
    ),
}

PLACEMENT_RULES: Final = (
    "A converter belongs to the sector of its main product; a bus carrier to what "
    "it carries; a store or storage unit to the carrier it stores; a load to the "
    "demand it serves."
)

_SECTOR_EXACT: dict[str, str] = {
    "ac": "Power",
    "dc": "Power",
    "low voltage": "Power",
    "electricity": "Power",
    # the fork's link from a region's geothermal heat surface bus into its
    # industrial process heat band: a converter belongs to its product, so
    # it is industry demand while the `geothermal heat` bus carrier it draws
    # from stays Heat (the substring rules would read its `heat` first)
    "geothermal industry heat": "Industry",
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
    # a converter belongs to its product: a gas boiler makes heat, not fuel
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
