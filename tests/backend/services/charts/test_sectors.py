"""The sector vocabulary: names placed by exact and substring rules."""

from __future__ import annotations

import json
from pathlib import Path
from typing import get_args

import pytest

from pypsa_app.backend.schemas.charts import Sector
from pypsa_app.backend.services.charts.sectors import (
    SECTORS,
    member_sector,
    sector_of,
)


@pytest.mark.parametrize(
    ("name", "sector"),
    [
        ("AC", "Power"),
        ("heat", "Heat"),
        ("H2", "Hydrogen"),
        ("gas", "Fuels"),
        ("co2", "Carbon"),
        ("H2 Electrolysis", "Hydrogen"),
        ("heat pump", "Heat"),
        ("OCGT", "Power"),
    ],
)
def test_sector_of(name: str, sector: str) -> None:
    assert sector_of(name) == sector


def test_sector_of_unsure_is_none() -> None:
    assert sector_of("unknown") is None


def test_member_sector_prefers_the_carrier() -> None:
    assert member_sector("heat pump", "AC") == "Heat"
    assert member_sector("unknown", "H2") == "Hydrogen"
    assert member_sector("unknown", None) == "Other"


def test_sectors_follow_the_literal_without_other() -> None:
    assert (*SECTORS, "Other") == get_args(Sector)


@pytest.mark.parametrize(
    ("name", "sector"),
    [
        ("ac", "Power"),
        ("dc", "Power"),
        ("low voltage", "Power"),
        ("electricity", "Power"),
        ("geothermal industry heat", "Industry"),
        ("process emissions", "Carbon"),
        ("hydrogen", "Hydrogen"),
        ("heat500+ industry", "Industry"),
        ("cement heat", "Industry"),
        ("water tank", "Heat"),
        ("solar thermal", "Heat"),
        ("land transport", "Transport"),
        ("ccgt", "Power"),
        ("clinker", "Industry"),
        ("lignite", "Fuels"),
        ("battery", "Power"),
        ("gas boiler", "Heat"),
    ],
)
def test_sector_of_rows_and_rules(name: str, sector: str) -> None:
    assert sector_of(name) == sector


TOKENS = Path(__file__).parents[4] / "frontend/app/src/lib/registry/chart-tokens.json"


@pytest.mark.parametrize(
    ("name", "sector"),
    [
        ("onwind", None),
        ("H2 Electrolysis", "Hydrogen"),
        ("urban central heat", "Heat"),
        ("BEV charger", "Transport"),
    ],
)
def test_token_carriers_expected_hits(name: str, sector: str | None) -> None:
    assert name in json.loads(TOKENS.read_text())["carriers"]
    assert sector_of(name) == sector


def test_every_token_carrier_classifies() -> None:
    for carrier in json.loads(TOKENS.read_text())["carriers"]:
        assert sector_of(carrier) in {None, *get_args(Sector)}
