"""The checked-in technology table: its rules, its units, and that it fits
the technology-data version it was reviewed against."""

from __future__ import annotations

import os
from pathlib import Path

import pandas as pd
import pytest

from pypsa_app.backend.services.charts.technology_table import (
    capacity_unit,
    technology_table,
)


def test_network_carriers_find_their_rows() -> None:
    table = technology_table()
    cases = {
        "rural air heat pump": "decentral air-sourced heat pump",
        "residential urban decentral gas boiler": "decentral gas boiler",
        "services rural ground heat pump": "decentral ground-sourced heat pump",
        "urban decentral solar thermal": "decentral solar thermal",
        "rural biomass boiler": "biomass boiler",
        "urban central air heat pump": "central air-sourced heat pump",
        "urban central gas boiler": "central gas boiler",
        "H2 Electrolysis": "electrolysis",
        "H2 Fuel Cell": "fuel cell",
        "offwind-ac": "offwind",
        "offwind-dc": "offwind",
        "solar": "solar-utility",
        "solar rooftop": "solar-rooftop",
        "SMR CC": "SMR CC",
        "CCGT": "CCGT",
        "biomass to liquid": "BtL",
        "heat100-200 industry gas": "gas boiler steam",
        "heat100-200 industry solid biomass": "solid biomass boiler steam",
        "heat100-200 industry electric boiler steam": "electric boiler steam",
        "heat100-200 industry industrial heat pump high temperature": (
            "industrial heat pump high temperature"
        ),
        "heat200-500 industry gas": "direct firing gas",
        "heat500+ industry gas": "direct firing gas",
        "heat200-500 industry solid biomass": "direct firing solid fuels",
    }
    for carrier, row in cases.items():
        assert table.row_of(carrier) == row, carrier
    # storage, grids and loads sit in no family
    for carrier in ("battery", "AC", "H2 pipeline", "urban central heat", "PHS"):
        assert table.row_of(carrier) is None
    # the capture variants add a capture plant the cost table does not hold,
    # and hydrogen firing is the model's placeholder
    for carrier in (
        "heat100-200 industry gas CC",
        "heat200-500 industry solid biomass CC",
        "heat500+ industry hydrogen",
    ):
        assert table.row_of(carrier) is None, carrier


def test_geothermal_industry_heat_has_no_row() -> None:
    # the fork prices the link into an industrial heat band off the region's
    # geothermal supply curve: no technology-data row, so the chart skips it
    # rather than matching it to a steam boiler or heat pump
    table = technology_table()
    assert table.row_of("geothermal industry heat") is None
    assert table.found(["geothermal industry heat"]) == {}
    # the rule is explicit, so a later rule never catches the carrier
    [rule] = [r for p, r in table.rules if p.match("geothermal industry heat")]
    assert rule not in table.rows
    # the band's own technologies still find their rows beside it
    assert table.found(["geothermal industry heat", "heat100-200 industry gas"]) == {
        "industry_steam": ["gas boiler steam"]
    }


def test_every_family_names_a_reference_of_its_own() -> None:
    table = technology_table()
    for family in table.families.values():
        assert table.rows[family.reference].family == family.id
        # drawn without a network: its own rows, the reference first
        assert family.shown[0] == family.reference
        assert len(family.shown) >= 2
        assert {table.rows[r].family for r in family.shown} == {family.id}
    assert {row.family for row in table.rows.values()} <= set(table.families)


def test_capacity_units_read_scale_carrier_and_typos() -> None:
    aliases = technology_table().unit_aliases
    smr = capacity_unit("EUR/MW_CH4", aliases)
    assert smr is not None
    assert (smr.scale, smr.carrier, smr.alias) == (1 / 1000, "gas", None)
    electrolysis = capacity_unit("EUR/kW_e", aliases)
    assert electrolysis is not None
    assert electrolysis.carrier == "electricity"
    offwind = capacity_unit("EUR/kW_e, 2020", aliases)
    assert offwind is not None
    assert offwind.carrier == "electricity"
    heater = capacity_unit("EUR/kWhth", aliases)
    assert heater is not None
    assert (heater.carrier, heater.alias) == ("heat", "EUR/kW_th")
    methanol = capacity_unit("EUR/kW_MeOH", aliases)
    assert methanol is not None
    assert methanol.carrier == "MeOH"
    bare = capacity_unit("EUR/kW", aliases)
    assert bare is not None
    assert bare.carrier is None
    compact = capacity_unit("EUR/kWel", aliases)
    assert compact is not None
    assert compact.carrier == "electricity"
    # per collector area, per vehicle, per energy stored: not a capacity
    for unit in ("EUR/1000m2", "EUR/PKW", "EUR/kWh", "EUR/kWh_th", "EUR/(tCO2/h)"):
        assert capacity_unit(unit, aliases) is None


def _real_costs() -> Path | None:
    """technology-data's own table at the reviewed version, from a store on
    this machine (or COSTS_CSV); the CI run has none and skips."""
    version = technology_table().version
    named = os.environ.get("COSTS_CSV")
    candidates = [Path(named)] if named else []
    candidates.append(
        Path.home()
        / ".local/share/pypsa-app/cache/datasets/costs"
        / version
        / "costs_2030.csv"
    )
    return next((p for p in candidates if p.is_file()), None)


def test_the_table_fits_its_technology_data_version() -> None:
    path = _real_costs()
    if path is None:
        pytest.skip("no technology-data table at the reviewed version here")
    costs = pd.read_csv(path)
    table = technology_table()
    known = set(costs["technology"])
    assert set(table.rows) <= known, sorted(set(table.rows) - known)
    investment = costs[costs["parameter"] == "investment"].set_index("technology")
    for family in table.families.values():
        # every row shown without a network is drawn: it has a per-kW investment
        for row in family.shown:
            unit = investment.loc[row, "unit"]
            assert capacity_unit(str(unit), table.unit_aliases) is not None, row
