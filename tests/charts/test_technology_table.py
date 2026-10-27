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
    }
    for carrier, row in cases.items():
        assert table.row_of(carrier) == row, carrier
    # storage, grids and loads sit in no family
    for carrier in ("battery", "AC", "H2 pipeline", "urban central heat", "PHS"):
        assert table.row_of(carrier) is None


def test_every_family_names_a_reference_of_its_own() -> None:
    table = technology_table()
    for family in table.families.values():
        assert table.rows[family.reference].family == family.id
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
        # every reference is drawn: it has a per-kW investment
        unit = investment.loc[family.reference, "unit"]
        assert capacity_unit(str(unit), table.unit_aliases) is not None, family.id
