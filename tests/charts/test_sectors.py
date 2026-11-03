"""The sector rules every chart reads a bus carrier's sector off."""

from __future__ import annotations

import pytest

from pypsa_app.backend.services.charts.sectors import (
    _SECTOR_EXACT,
    _SECTOR_RULES,
    OTHER,
    PLACEMENT_RULES,
    SECTOR_OPTIONS,
    SECTOR_RUBRIC,
    SECTORS,
    sector_of,
    sector_rank,
)


@pytest.mark.parametrize(
    ("bus_carrier", "sector"),
    [
        ("AC", "Power"),
        ("low voltage", "Power"),
        ("home battery", "Power"),
        ("H2", "Hydrogen"),
        ("rural heat", "Heat"),
        ("urban central water tanks", "Heat"),
        ("heat for industry", "Industry"),
        ("heat200-500 industry", "Industry"),
        ("cement heat", "Industry"),
        ("Li ion", "Transport"),
        ("shipping methanol", "Transport"),
        ("gas for industry", "Industry"),
        ("steel", "Industry"),
        ("gas", "Fuels"),
        ("solid biomass", "Fuels"),
        ("co2 stored", "Carbon"),
        ("process emissions", "Carbon"),
        ("widgets", None),
        ("", None),
    ],
)
def test_sector_of_reads_the_name(bus_carrier: str, sector: str | None) -> None:
    assert sector_of(bus_carrier) == sector
    assert sector_of(bus_carrier.upper()) == sector


def test_industry_heat_goes_before_the_heat_rule() -> None:
    # a heat bus whose name says industry is industry demand, not buildings heat
    assert sector_of("low-temperature heat for industry") == "Industry"
    assert sector_of("residential rural heat") == "Heat"


def test_geothermal_industry_heat_is_industry_off_a_heat_bus() -> None:
    # the fork's link from a geothermal heat surface bus into an industrial
    # heat band belongs to its product: exact, since the substring rules
    # would read its `heat` before its `industry`
    assert sector_of("geothermal industry heat") == "Industry"
    assert sector_of("Geothermal Industry Heat") == "Industry"
    # the bus carrier it draws from, and the wells and reservoir named like
    # it, stay with heat
    assert sector_of("geothermal heat") == "Heat"
    assert sector_of("geothermal district heat") == "Heat"


def test_every_rule_names_a_sector_in_the_order() -> None:
    assert set(_SECTOR_EXACT.values()) <= set(SECTORS)
    assert {sector for _, sector in _SECTOR_RULES} <= set(SECTORS)
    assert len(set(SECTORS)) == len(SECTORS)


def test_rank_follows_the_order_and_puts_unknown_last() -> None:
    ranks = [sector_rank(s) for s in SECTORS]
    assert ranks == sorted(ranks)
    assert sector_rank("Power") < sector_rank("Carbon")
    assert sector_rank(None) == len(SECTORS)
    assert sector_rank("not a sector") == len(SECTORS)
    assert sector_rank(OTHER) == len(SECTORS)


def test_the_options_are_the_sectors_then_other_each_with_a_rubric() -> None:
    assert SECTOR_OPTIONS == (*SECTORS, OTHER)
    assert len(set(SECTOR_OPTIONS)) == len(SECTOR_OPTIONS)
    assert set(SECTOR_RUBRIC) == set(SECTOR_OPTIONS)
    assert all(line.strip() for line in SECTOR_RUBRIC.values())
    assert "main product" in PLACEMENT_RULES


def test_a_heat_converter_is_heat_whatever_fuel_it_burns() -> None:
    assert sector_of("urban decentral gas boiler") == "Heat"
    assert sector_of("rural biomass boiler") == "Heat"
    assert sector_of("urban central air heat pump") == "Heat"
    assert sector_of("unsustainable bioliquids") == "Fuels"
    assert sector_of("gas") == "Fuels"
